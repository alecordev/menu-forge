"""What the Recycle Bin accepts, and sending many items to it at once."""

import ctypes
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from menuforge.core import context, recycling, winapi
from menuforge.core.context import Context
from menuforge.errors import Cancelled, OptionError
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import Runner, names

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")

REAL_RECYCLE = winapi.recycle  # taken before the recycle_bin fixture replaces it
VOLUME = "{01234567-89ab-cdef-0123-456789abcdef}"
MB = 1 << 20


# ----------------------------------------------------------------- capacity


class TestCapacity:
    @pytest.fixture
    def reg(self, monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
        backend = MemoryRegistry()
        monkeypatch.setattr(recycling, "_registry", lambda: backend)
        monkeypatch.setattr(winapi, "has_recycle_bin", lambda path: True)
        monkeypatch.setattr(winapi, "volume_id", lambda path: VOLUME)
        usage = type("Usage", (), {"total": 1000 * MB})
        monkeypatch.setattr(recycling.shutil, "disk_usage", lambda path: usage)
        return backend

    def configure(self, reg: MemoryRegistry, **values: int) -> None:
        for name, value in values.items():
            reg.set_value(f"{recycling._VOLUMES}\\{VOLUME}", name, value)

    def test_never_configured_assumes_a_small_bin(self, reg: MemoryRegistry) -> None:
        assert recycling.capacity(Path("C:\\x")) == 50 * MB

    def test_configured_size(self, reg: MemoryRegistry) -> None:
        self.configure(reg, MaxCapacity=300, NukeOnDelete=0)
        assert recycling.capacity(Path("C:\\x")) == 300 * MB

    def test_switched_off_by_the_user(self, reg: MemoryRegistry) -> None:
        self.configure(reg, MaxCapacity=300, NukeOnDelete=1)
        assert recycling.capacity(Path("C:\\x")) == 0

    @pytest.mark.parametrize("hive", ["HKCU", "HKLM"])
    def test_policies(self, reg: MemoryRegistry, hive: str) -> None:
        self.configure(reg, MaxCapacity=300)
        policies = f"{hive}\\{recycling._POLICIES}"
        reg.set_value(policies, "RecycleBinSize", 2)
        assert recycling.capacity(Path("C:\\x")) == 20 * MB
        reg.set_value(policies, "norecyclefiles", 1)
        assert recycling.capacity(Path("C:\\x")) == 0

    def test_no_bin_or_unknown_volume(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unknown(path: str) -> str:
            raise OSError("no such volume")

        with monkeypatch.context() as patch:
            patch.setattr(winapi, "volume_id", unknown)
            assert recycling.capacity(Path("C:\\x")) == 0
        monkeypatch.setattr(winapi, "has_recycle_bin", lambda path: False)
        assert recycling.capacity(Path("C:\\x")) == 0

    def test_nothing_is_written_to_the_registry(self, reg: MemoryRegistry) -> None:
        self.configure(reg, MaxCapacity=300)
        before = repr(reg._keys)
        recycling.capacity(Path("C:\\x"))
        assert repr(reg._keys) == before

    def test_real_volume_id(self, tmp_path: Path) -> None:
        found = winapi.volume_id(str(tmp_path))
        assert found.startswith("{") and found.endswith("}") and len(found) == len(VOLUME)


def test_fits_counts_a_folder_with_its_contents(tree: Path) -> None:
    assert recycling.fits(tree / "a.txt", 6) and not recycling.fits(tree / "a.txt", 5)
    size = sum(p.stat().st_size for p in tree.rglob("*") if p.is_file())
    assert recycling.fits(tree, size) and not recycling.fits(tree, size - 1)


# ----------------------------------------------------------- the Windows call


class TestWindowsCall:
    @pytest.fixture
    def shell(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """Replaces shell32: records what it is handed and moves nothing."""
        seen: dict[str, Any] = {"result": 0, "aborted": False}

        def operation(reference: Any) -> int:
            op = reference._obj
            size = seen["size"]
            seen.update(raw=ctypes.string_at(op.pFrom, size), flags=op.fFlags, func=op.wFunc)
            op.fAnyOperationsAborted = seen["aborted"]
            return int(seen["result"])

        library = type("Shell32", (), {"SHFileOperationW": staticmethod(operation)})
        monkeypatch.setattr(winapi, "_dll", lambda name: library)
        return seen

    def test_paths_are_a_double_null_terminated_list(self, shell: dict[str, Any]) -> None:
        paths = ["C:\\t\\a.txt", "C:\\t\\ünï 工具.txt"]
        expected = "".join(f"{path}\0" for path in paths).encode("utf-16-le") + b"\0\0"
        shell["size"] = len(expected)
        REAL_RECYCLE(*paths)
        assert shell["raw"] == expected and shell["func"] == 3
        assert shell["flags"] & 0x40, "allow undo: this is what makes it the Recycle Bin"
        assert shell["flags"] & 0x4000, "never delete for good without a word"

    @pytest.mark.parametrize("failure", [{"result": 0x78}, {"aborted": True}])
    def test_failure_is_an_error(self, shell: dict[str, Any], failure: dict[str, Any]) -> None:
        shell.update(size=2, **failure)
        with pytest.raises(OSError, match="Recycle Bin"):
            REAL_RECYCLE("C:\\t\\a.txt")


# --------------------------------------------------------- many items at once


class TestManyItems:
    @pytest.fixture
    def calls(self, monkeypatch: pytest.MonkeyPatch, recycle_bin: Path) -> list[list[str]]:
        """The file names handed to Windows, one list per call."""
        seen: list[list[str]] = []
        fake = winapi.recycle

        def recycle(*paths: str) -> None:
            seen.append([Path(path).name for path in paths])
            fake(*paths)

        monkeypatch.setattr(winapi, "recycle", recycle)
        return seen

    def files(self, folder: Path, count: int) -> list[Path]:
        paths = [folder / f"{n:03}.tmp" for n in range(count)]
        for path in paths:
            path.write_bytes(b"x")
        return paths

    def test_grouped_into_few_calls(
        self,
        run: Runner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        calls: list[list[str]],
        recycle_bin: Path,
    ) -> None:
        monkeypatch.setattr(context, "_RECYCLE_AT_ONCE", 10)
        self.files(tmp_path, 25)
        ctx = run("delete-pattern", [tmp_path], patterns=["*.tmp"])
        assert [len(call) for call in calls] == [10, 10, 5]
        assert ctx.report.counts["ok"] == 25 and not ctx.report.failed
        assert len(names(recycle_bin)) == 25 and names(tmp_path) == []

    def test_one_bad_item_does_not_stop_the_others(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recycle_bin: Path
    ) -> None:
        paths = self.files(tmp_path, 5)
        fake = winapi.recycle

        def recycle(*items: str) -> None:
            for item in items:  # like Windows: stops at the locked one
                if item.endswith("002.tmp"):
                    raise OSError(32, "in use")
                fake(item)

        monkeypatch.setattr(winapi, "recycle", recycle)
        ctx = Context(paths)
        gone = ctx.fs.recycle([(path, None) for path in paths])
        assert sorted(gone) == [p for p in paths if p.name != "002.tmp"]
        assert names(tmp_path) == ["002.tmp"] and len(names(recycle_bin)) == 4
        assert ctx.report.counts["ok"] == 4 and ctx.report.counts["error"] == 1

    def test_success_without_effect_is_an_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        paths = self.files(tmp_path, 2)
        monkeypatch.setattr(winapi, "recycle", lambda *items: None)
        ctx = Context(paths)
        assert ctx.fs.recycle([(path, None) for path in paths]) == []
        assert ctx.report.counts["error"] == 2 and ctx.report.counts["ok"] == 0

    def test_item_whose_check_fails_is_never_sent(
        self, tmp_path: Path, calls: list[list[str]]
    ) -> None:
        paths = self.files(tmp_path, 3)

        def edited() -> None:
            raise OSError("was changed")

        ctx = Context(paths)
        ctx.fs.recycle([(paths[0], None), (paths[1], edited), (paths[2], None)])
        assert calls == [["000.tmp", "002.tmp"]] and names(tmp_path) == ["001.tmp"]

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_too_large_item_stays_and_a_dry_run_says_so(
        self,
        run: Runner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        calls: list[list[str]],
        dry_run: bool,
    ) -> None:
        self.files(tmp_path, 3)
        (tmp_path / "001.tmp").write_bytes(b"x" * 100)
        monkeypatch.setattr(recycling, "capacity", lambda folder: 50)
        ctx = run("delete-pattern", [tmp_path], patterns=["*.tmp"], dry_run=dry_run)
        (refused,) = [e for e in ctx.report.entries if e.status == "error"]
        assert refused.path.endswith("001.tmp") and "too large" in refused.detail
        assert ctx.report.counts["planned" if dry_run else "ok"] == 2
        assert (tmp_path / "001.tmp").exists() and len(names(tmp_path)) == (3 if dry_run else 1)
        assert calls == ([] if dry_run else [["000.tmp", "002.tmp"]])

    def test_folder_that_must_stay_does_not_keep_its_matching_files(
        self,
        run: Runner,
        tree: Path,
        monkeypatch: pytest.MonkeyPatch,
        calls: list[list[str]],
    ) -> None:
        monkeypatch.setattr(recycling, "capacity", lambda folder: 100)
        # "sub" holds the 1024 bytes of e.bin, so it is too large, and so is "deep".
        ctx = run("delete-pattern", [tree], patterns=["sub", "deep", "d.txt"], dirs=True)
        assert calls == [["d.txt"]] and (tree / "sub" / "deep" / "e.bin").exists()
        assert ctx.report.counts["error"] == 2 and ctx.report.counts["ok"] == 1

    def test_contents_go_with_their_folder(
        self, run: Runner, tree: Path, calls: list[list[str]]
    ) -> None:
        ctx = run("delete-pattern", [tree], patterns=["sub", "*.txt"], dirs=True)
        assert [sorted(call) for call in calls] == [["a.txt", "b.TXT", "sub"]]
        assert ctx.report.counts["ok"] == 3 and not ctx.report.failed

    def test_dedupe_checks_each_file_and_sends_them_together(
        self, run: Runner, tmp_path: Path, calls: list[list[str]]
    ) -> None:
        for number, path in enumerate(self.files(tmp_path, 4)):
            os.utime(path, (1_000_000 + number, 1_000_000 + number))
        ctx = run("dedupe", [tmp_path], action="recycle", keep="oldest")
        assert [sorted(call) for call in calls] == [["001.tmp", "002.tmp", "003.tmp"]]
        assert names(tmp_path) == ["000.tmp"] and not ctx.report.failed

    def test_cancelling_stops_between_groups(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recycle_bin: Path
    ) -> None:
        monkeypatch.setattr(context, "_RECYCLE_AT_ONCE", 2)
        paths = self.files(tmp_path, 6)
        ctx = Context(paths)
        fake = winapi.recycle

        def then_cancel(*items: str) -> None:
            fake(*items)
            ctx.cancel.set()

        monkeypatch.setattr(winapi, "recycle", then_cancel)
        with pytest.raises(Cancelled):
            ctx.fs.recycle([(path, None) for path in paths])
        assert len(names(recycle_bin)) == 2 and len(names(tmp_path)) == 4


def test_switched_off_bin_is_refused_before_anything_happens(
    run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch, recycle_bin: Path
) -> None:
    monkeypatch.setattr(recycling, "capacity", lambda folder: 0)
    with pytest.raises(OptionError, match="switched off in Windows"):
        run("delete-pattern", [tree], patterns=["*.txt"])
    assert (tree / "a.txt").exists() and names(recycle_bin) == []
