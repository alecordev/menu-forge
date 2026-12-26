"""Several processes at once, files that change meanwhile, interrupted runs, planted programs."""

import os
import shutil
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.commands import launch
from menuforge.config import model
from menuforge.core import journal, lock, programs, util, winapi
from menuforge.core.context import Context
from menuforge.errors import CommandError
from menuforge.shell import apps, backup, menu, sendto
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import Runner, names

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def temps(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if util.is_temp_name(p.name)]


# -------------------------------------------------------------------- locks


@pytest.fixture
def holder() -> Iterator[Callable[[str], subprocess.Popen[str]]]:
    """Hold a lock in another process, e.g. holder("settings()"). Kill it to let go."""
    started: list[subprocess.Popen[str]] = []

    def hold(call: str) -> subprocess.Popen[str]:
        code = f"""
            import sys
            from pathlib import Path
            from menuforge.core import lock
            lock.NAMESPACE = {lock.NAMESPACE!r}
            with lock.{call}:
                print("held", flush=True)
                sys.stdin.read()
        """
        process = subprocess.Popen(
            [sys.executable, "-c", textwrap.dedent(code)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )  # fmt: skip
        started.append(process)
        assert process.stdout and process.stdout.readline().strip() == "held"
        return process

    yield hold
    for process in started:
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        process.wait(10)
        if process.stdout:
            process.stdout.close()


@windows
class TestLocks:
    CONFIG = model.parse({"menu": [{"command": "copy-path"}]})

    def test_settings_changes_wait_then_refuse(
        self, holder: Callable[[str], subprocess.Popen[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = MemoryRegistry()
        backend.set_value("HKCR\\*\\shell\\edit", "", "Edit")
        menu.install(self.CONFIG, backend, ["x.exe"])
        before, backups = repr(backend._keys), backup.listing()
        monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
        monkeypatch.setattr(lock, "WAIT", 0.3)
        holder("settings()")
        blocked: list[Callable[[], object]] = [
            lambda: menu.install(self.CONFIG, backend, ["y.exe"]),
            lambda: menu.uninstall(backend),
            lambda: backup.restore(backend),
            lambda: apps.set_enabled(backend, "*/verb/edit", False),
            lambda: model.set_enabled(None, ["rename"], False),
            lambda: sendto.sync(self.CONFIG, Path("unused")),
            lambda: sendto.remove([]),
        ]
        for change in blocked:
            with pytest.raises(CommandError, match="another MenuForge is changing settings"):
                change()
        assert cli.main(["config", "init"]) == 1 and cli.main(["config", "path"]) == 0
        assert repr(backend._keys) == before and backup.listing() == backups
        assert model.read_disabled(None) == set()

    def test_waits_for_a_short_change_to_finish(
        self, holder: Callable[[str], subprocess.Popen[str]]
    ) -> None:
        process = holder("settings()")
        assert process.stdin
        threading.Timer(0.3, process.stdin.close).start()
        assert model.set_enabled(None, ["rename"], False) == ["rename"]

    def test_a_killed_owner_does_not_leave_it_locked(
        self, holder: Callable[[str], subprocess.Popen[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The venv's python.exe is a stub around the real one, so end it from the inside.
        code = f"""
            import os
            from menuforge.core import lock
            lock.NAMESPACE = {lock.NAMESPACE!r}
            with lock.settings():
                os._exit(9)
        """
        assert subprocess.run([sys.executable, "-c", textwrap.dedent(code)]).returncode == 9
        monkeypatch.setattr(lock, "WAIT", 0.0)
        with lock.settings(), lock.settings():  # and the owner may take it twice
            pass

    def test_parallel_changes_are_all_kept(self) -> None:
        refs = ["copy-to", "rename", "zip", "extract"]
        code = f"""
            import sys
            from menuforge.config import model
            from menuforge.core import lock
            lock.NAMESPACE = {lock.NAMESPACE!r}
            model.set_enabled(None, [sys.argv[1]], False)
        """
        running = [
            subprocess.Popen([sys.executable, "-c", textwrap.dedent(code), ref]) for ref in refs
        ]
        assert [process.wait(60) for process in running] == [0] * len(refs)
        assert model.read_disabled(None) == set(refs)

    def test_undo_is_exclusive(
        self,
        tmp_path: Path,
        holder: Callable[[str], subprocess.Popen[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(lock, "WAIT", 0.2)
        holder("undo()")
        with pytest.raises(CommandError, match="another 'menuforge undo'"):
            journal.undo_last(tmp_path)
        assert journal.undo_last(tmp_path, dry_run=True) == ("", [], [])

    @pytest.mark.parametrize("other", ["src", "dst", "src/sub", "."])
    def test_overlapping_sync_is_refused(
        self,
        run: Runner,
        tmp_path: Path,
        holder: Callable[[str], subprocess.Popen[str]],
        other: str,
    ) -> None:
        source, target = tmp_path / "src", tmp_path / "dst"
        (source / "sub").mkdir(parents=True)
        (source / "a").write_bytes(b"a")
        holder(f"folders(Path({str(tmp_path / other)!r}))")
        with pytest.raises(CommandError, match="another sync is using"):
            run("sync", [source], to=target)
        assert not target.exists()
        assert run("sync", [source], to=target, dry_run=True).report.counts["planned"] == 1
        run("copy-to", [source / "a"], to=target)  # other commands are not held up

    def test_unrelated_syncs_run_side_by_side(
        self, run: Runner, tmp_path: Path, holder: Callable[[str], subprocess.Popen[str]]
    ) -> None:
        source = tmp_path / "src"
        source.mkdir()
        (source / "a").write_bytes(b"a")
        (tmp_path / "elsewhere").mkdir()
        holder(f"folders(Path({str(tmp_path / 'elsewhere')!r}))")
        for _ in range(2):  # and nothing stays marked afterwards
            assert not run("sync", [source], to=tmp_path / "dst").report.failed

    def test_elevated_owner_counts_as_busy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def denied(name: str) -> tuple[int, bool]:
            raise PermissionError(5, name)

        monkeypatch.setattr(winapi, "create_mutex", denied)
        monkeypatch.setattr(lock, "WAIT", 0.0)
        with pytest.raises(CommandError, match="nothing was changed"), lock.settings():
            pass


class TestCliUnderChange:
    def test_uninstall_refuses_when_things_changed_after_the_question(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from menuforge.ui import prompt

        backend = MemoryRegistry()
        monkeypatch.setenv("APPDATA", str(tmp_path))
        monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        menu.install(TestLocks.CONFIG, backend, ["x.exe"])
        backend.set_value("HKCR\\*\\shell\\edit", "", "Edit")

        class Slow(prompt.NullPrompter):
            interactive = True

            def confirm(self, message: str, *, default: bool = False) -> bool:
                apps.set_enabled(backend, "*/verb/edit", False)
                return True

        monkeypatch.setattr(prompt, "default_prompter", Slow)
        assert cli.main(["uninstall"]) == 1 and menu.owned_keys(backend)

    def test_trial_leaves_a_menu_installed_meanwhile(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        backend = MemoryRegistry()
        monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(
            cli, "_wait_for_enter", lambda: menu.install(TestLocks.CONFIG, backend, ["new.exe"])
        )
        assert cli.main(["shell", "try"]) == 0
        assert "left alone" in capsys.readouterr().out
        assert menu.in_sync(backend, menu.build_plan(TestLocks.CONFIG, ["new.exe"]))


# ------------------------------------------------- files that change meanwhile


class TestUnexpectedFiles:
    @pytest.mark.parametrize("action", ["copy", "move"])
    @pytest.mark.parametrize("policy", ["rename", "skip", "error", "newer"])
    def test_file_that_appears_after_the_check_is_kept(
        self, tmp_path: Path, action: str, policy: str
    ) -> None:
        source, wanted = tmp_path / "s", tmp_path / "d"
        source.write_bytes(b"new")
        ctx = Context([source])
        target = ctx.fs.reserve(wanted, policy)
        assert target == wanted
        wanted.write_bytes(b"theirs")
        assert not getattr(ctx.fs, action)(source, target)
        assert wanted.read_bytes() == b"theirs" and source.read_bytes() == b"new"
        assert ctx.report.failed and names(tmp_path) == ["d", "s"]

    @pytest.mark.parametrize("action", ["copy", "move"])
    def test_overwrite_still_replaces(self, tmp_path: Path, action: str) -> None:
        source, target = tmp_path / "s", tmp_path / "d"
        source.write_bytes(b"new")
        target.write_bytes(b"old")
        ctx = Context([source])
        assert ctx.fs.reserve(target, "overwrite") and getattr(ctx.fs, action)(source, target)
        assert target.read_bytes() == b"new" and not temps(tmp_path)

    @pytest.mark.parametrize(
        ("command", "source", "result", "options"),
        [
            ("zip", "a.json", "a.zip", {}),
            ("gzip", "a.json", "a.json.gz", {}),
            ("json-to-csv", "a.json", "a.csv", {}),
            ("encrypt", "a.json", "a.json.mfenc", {"password": "x"}),
            ("convert-image", "p.png", "p.jpg", {"format": "jpg"}),
        ],
    )
    def test_commands_that_create_files(
        self,
        run: Runner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        command: str,
        source: str,
        result: str,
        options: dict[str, Any],
    ) -> None:
        from PIL import Image

        (tmp_path / "a.json").write_bytes(b'[{"a": 1}]')
        Image.new("RGB", (2, 2)).save(tmp_path / "p.png")
        real = Context.__post_init__

        def spy(self: Context) -> None:
            real(self)
            reserve = self.fs.reserve

            def and_then_it_appears(dst: Path, *args: Any) -> Path | None:
                got = reserve(dst, *args)
                (tmp_path / result).write_bytes(b"theirs")
                return got

            self.fs.reserve = and_then_it_appears  # type: ignore[method-assign]

        monkeypatch.setattr(Context, "__post_init__", spy)
        assert run(command, [tmp_path / source], **options).report.failed
        assert (tmp_path / result).read_bytes() == b"theirs" and not temps(tmp_path)

    def test_encrypt_spares_a_file_named_like_its_old_temp(
        self, run: Runner, tmp_path: Path
    ) -> None:
        (tmp_path / "a").write_bytes(b"x")
        (tmp_path / "a.mfenc.mftmp").write_bytes(b"mine")
        assert not run("encrypt", [tmp_path / "a"], password="x").report.failed
        assert (tmp_path / "a.mfenc.mftmp").read_bytes() == b"mine"

    def test_find_replace_keeps_an_edit_made_meanwhile(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from menuforge.commands import find_replace

        path = tmp_path / "a.txt"
        path.write_bytes(b"foo")
        real = find_replace.detect_encoding

        def edited(data: bytes) -> str | None:
            path.write_bytes(b"foo and the user's edit")
            return real(data)

        monkeypatch.setattr(find_replace, "detect_encoding", edited)
        assert run("find-replace", [path], find="foo", replace="bar").report.failed
        assert path.read_bytes() == b"foo and the user's edit" and not temps(tmp_path)

    @pytest.mark.parametrize("action", ["delete", "hardlink"])
    @pytest.mark.parametrize("edited", ["a", "b"])
    def test_dedupe_keeps_files_edited_after_hashing(
        self,
        run: Runner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        action: str,
        edited: str,
    ) -> None:
        from menuforge.commands.dedupe import Dedupe

        for name in "ab":
            (tmp_path / name).write_bytes(b"x" * 5000)
        real = Dedupe._refine

        def then_edit(*args: Any) -> Any:
            groups = real(*args)
            (tmp_path / edited).write_bytes(b"edited")
            return groups

        # Only after the last pass, or the file would simply not match any more.
        passes = iter([real, then_edit])
        monkeypatch.setattr(Dedupe, "_refine", lambda self, *a: next(passes)(self, *a))
        assert run("dedupe", [tmp_path], action=action).report.failed
        assert (tmp_path / edited).read_bytes() == b"edited" and names(tmp_path) == ["a", "b"]

    def test_delete_empty_keeps_a_folder_that_got_a_file(self, tmp_path: Path) -> None:
        from menuforge.commands.delete import DeleteEmpty

        folder = tmp_path / "f"
        folder.mkdir()
        (folder / "Thumbs.db").write_bytes(b"")
        (folder / "new.txt").write_bytes(b"just saved")
        with pytest.raises(OSError, match="no longer empty"):
            DeleteEmpty._remove(folder, True)
        assert names(folder) == ["Thumbs.db", "new.txt"]


# --------------------------------------------------------------------- sync


class TestSyncSafety:
    @pytest.fixture
    def pair(self, tmp_path: Path) -> tuple[Path, Path]:
        source, target = tmp_path / "src", tmp_path / "dst"
        source.mkdir()
        target.mkdir()
        (source / "db").write_bytes(b"N" * 100_000)
        (target / "db").write_bytes(b"previous")
        os.utime(source / "db", (2_000_000, 2_000_000))
        os.utime(target / "db", (1_000_000, 1_000_000))
        return source, target

    def test_killed_during_a_copy(self, run: Runner, pair: tuple[Path, Path]) -> None:
        source, target = pair
        code = """
            import os, shutil, sys
            def half(src, dst, **kw):
                with open(src, "rb") as a, open(dst, "wb") as b:
                    b.write(a.read(1000))
                    b.flush()
                    os._exit(9)
            shutil.copy2 = half
            from menuforge.cli import main
            main(["sync", sys.argv[1], "--to", sys.argv[2]])
        """
        argv = [sys.executable, "-c", textwrap.dedent(code), str(source), str(target)]
        assert subprocess.run(argv).returncode == 9
        assert (target / "db").read_bytes() == b"previous", "never a half-made file"
        assert len(temps(target)) == 1

        ctx = run("sync", [source], to=target, mode="two-way")
        assert not ctx.report.failed and names(source) == ["db"], "leftovers are not spread"
        assert any(entry.action == "leftover" for entry in ctx.report.entries)
        assert (target / "db").read_bytes() == (source / "db").read_bytes() == b"N" * 100_000

    def test_target_edited_after_the_comparison_is_kept(
        self, run: Runner, pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source, target = pair
        (target / "extra").write_bytes(b"old")
        real = shutil.copy2

        def meanwhile(src: Any, dst: Any, **kw: Any) -> Any:
            (target / "db").write_bytes(b"edited")
            (source / "extra").write_bytes(b"created in the source")
            return real(src, dst, **kw)

        monkeypatch.setattr(shutil, "copy2", meanwhile)
        ctx = run("sync", [source], to=target, mode="mirror")
        assert ctx.report.counts["error"] == 2
        assert (target / "db").read_bytes() == b"edited" and (target / "extra").exists()
        assert not temps(target)

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_mirror_from_an_empty_source_is_refused(
        self, run: Runner, pair: tuple[Path, Path], dry_run: bool
    ) -> None:
        source, target = pair
        (source / "db").unlink()
        with pytest.raises(CommandError, match="nothing to mirror"):
            run("sync", [source], to=target, mode="mirror", dry_run=dry_run)
        assert names(target) == ["db"]

    def test_mirror_replaces_a_read_only_result_cleanly(
        self, run: Runner, pair: tuple[Path, Path]
    ) -> None:
        source, target = pair
        os.chmod(source / "db", 0o444)
        assert not run("sync", [source], to=target).report.failed
        assert (target / "db").read_bytes() == b"N" * 100_000 and not temps(target)
        os.chmod(source / "db", 0o666)
        os.chmod(target / "db", 0o666)


@windows
def test_replacing_a_file_keeps_its_access_rules(tmp_path: Path) -> None:
    source, target = tmp_path / "s", tmp_path / "d"
    source.write_bytes(b"new")
    target.write_bytes(b"old")

    def rules(*args: str) -> str:
        done = subprocess.run(
            ["icacls", str(target), *args], capture_output=True, text=True, check=True
        )
        return done.stdout

    user = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
    rules("/inheritance:r", "/grant:r", f"{user}:F", "*S-1-5-32-545:R")
    before = rules()
    assert "(I)" not in before
    util.copy_file(source, target, replace=True)
    assert target.read_bytes() == b"new" and rules() == before


# ------------------------------------------------------ questions before deleting


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("delete-pattern", {"patterns": ["*.tmp"]}),
        ("delete-empty", {}),
        ("dedupe", {"action": "delete"}),
        ("sync", {"mode": "mirror"}),
        ("delete-locked", {}),
    ],
)
def test_bulk_deletes_ask_first(
    run: Runner, tmp_path: Path, command: str, options: dict[str, Any]
) -> None:
    root, source = tmp_path / "root", tmp_path / "source"
    (root / "empty").mkdir(parents=True)
    source.mkdir()
    (source / "keep").write_bytes(b"1")
    for name in ("a.tmp", "b.tmp"):
        (root / name).write_bytes(b"x" * 5000)
    selection = {"sync": source, "delete-locked": root / "a.tmp"}.get(command, root)
    if command == "sync":
        options = {**options, "to": root}
    ctx = run(command, [selection], yes=False, **options)
    assert names(root) == ["a.tmp", "b.tmp", "empty"]
    assert any(e.action == "confirm" and e.status == "skipped" for e in ctx.report.entries)
    assert not run(command, [selection], yes=True, **options).report.failed
    assert names(root) != ["a.tmp", "b.tmp", "empty"]


# --------------------------------------------------------- planted programs


@windows
class TestPlantedPrograms:
    @pytest.fixture(autouse=True)
    def planted(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """The clicked folder holds programs with the names we start."""
        for name in ("powershell.exe", "cmd.exe", "regsvr32.exe", "wt.exe", "tool.exe"):
            (tmp_path / name).write_bytes(b"planted")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
        monkeypatch.setenv("PATH", os.pathsep.join([".", "", os.environ["PATH"]]))
        return tmp_path

    def test_system_programs_come_from_windows(self) -> None:
        system = winapi.system_folder().lower()
        for name in ("powershell.exe", "PowerShell", "cmd", "regsvr32.exe"):
            found = programs.require(name)
            assert found.lower().startswith(system) and Path(found).is_file()

    def test_others_come_from_path_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert programs.find("tool") is None
        with pytest.raises(OSError, match="not found on PATH"):
            launch.start(["tool.exe"])
        installed = tmp_path / "installed"
        installed.mkdir()
        (installed / "tool.cmd").write_bytes(b"")
        monkeypatch.setenv("PATH", f'"{installed}"')
        assert (programs.find("tool") or "").lower() == str(installed / "tool.cmd").lower()
        assert programs.find("C:\\x\\tool.exe") == "C:\\x\\tool.exe"

    def test_menu_command_does_not_import_from_the_clicked_folder(self, planted: Path) -> None:
        (planted / "menuforge").mkdir()
        (planted / "menuforge" / "__init__.py").write_text("print('PLANTED')", "utf-8")
        argv = menu.launcher_argv()
        argv[0] = sys.executable  # pythonw has no output to look at
        done = subprocess.run([*argv, "--help"], capture_output=True, text=True, cwd=planted)
        assert done.returncode == 0 and "PLANTED" not in done.stdout + done.stderr
