"""What happens when something is wrong: bad options, files that cannot be read, failures
half-way. One bad item must never stop the others, and nothing may be lost on the way."""

import contextlib
import ctypes
import dataclasses
import errno
import json
import os
import stat
import sys
import tarfile
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.commands import launch
from menuforge.config import edit, entries, model, saved
from menuforge.core import journal, lock, options, paths, programs, util, walk, winapi
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context, Report
from menuforge.core.registry import Registry
from menuforge.core.template import Expander
from menuforge.errors import CommandError, ConfigError, MenuForgeError, OptionError
from menuforge.shell import backup, control, custom, forget, hotkeys, menu, share, shortcuts
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui.prompt import ConsolePrompter, NullPrompter
from tests.conftest import Runner, names
from tests.fakes import FakeUI

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


@contextlib.contextmanager
def held(path: Path) -> Iterator[None]:
    """Open a file the way some programs do: nobody else can read, change or delete it."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        yield
    finally:
        kernel32.CloseHandle(handle)


def fail_for(*names: str, real: Callable[..., Any], error: OSError) -> Callable[..., Any]:
    """``real``, except that it raises for paths that end in one of ``names``."""

    def call(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith(names):
            raise error
        return real(path, *args, **kwargs)

    return call


# --------------------------------------------------------------- wrong options


@pytest.mark.parametrize(
    ("command", "options", "message"),
    [
        ("delete-pattern", {"patterns": [""]}, "pattern"),
        ("shred", {"passes": 0}, "at least 1"),
        ("find-replace", {"find": ""}, "required"),
        ("new-folder", {"names": []}, "name"),
        ("change-icon", {}, "icon"),
        ("convert-image", {"format": "png", "quality": 0}, "quality"),
        ("duplicate", {"count": 0}, "at least 1"),
        ("copy-path", {"template": "{nope}"}, "bad template"),
        ("touch", {"reference": "missing.txt"}, "reference"),
        ("split", {"size": "0"}, "size"),
        ("exec", {"program": " "}, "required"),
    ],
)
@pytest.mark.parametrize("dry_run", [True, False])
def test_wrong_options_change_nothing(
    run: Runner, tmp_path: Path, command: str, options: dict[str, Any], message: str, dry_run: bool
) -> None:
    item = tmp_path / "one"
    if command in ("new-folder", "change-icon"):
        item.mkdir()
    else:
        item.write_bytes(b"content")
    with pytest.raises(MenuForgeError, match=message):
        run(command, [item], dry_run=dry_run, **options)
    assert names(tmp_path) == ["one"] and (item.is_dir() or item.read_bytes() == b"content")


def test_checksum_requests_that_make_no_sense(run: Runner, tree: Path) -> None:
    with pytest.raises(OptionError, match="exactly one"):
        run("checksum", [tree / "a.txt", tree / "c.log"], verify="00")
    with pytest.raises(OptionError, match="not folders"):
        run("checksum", [tree], check=True)


def test_encrypt_needs_a_password(run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMPTY", "")
    with pytest.raises(OptionError, match="EMPTY is empty"):
        run("encrypt", [tree / "a.txt"], password_env="EMPTY")
    run.prompter = FakeUI(inputs=[""])
    with pytest.raises(OptionError, match="password is required"):
        run("encrypt", [tree / "a.txt"])
    run.prompter = FakeUI(inputs=["one", "two"])
    with pytest.raises(OptionError, match="do not match"):
        run("encrypt", [tree / "a.txt"])
    assert "a.txt.mfenc" not in names(tree)


# ------------------------------------------------------- files that are in use


@windows
class TestFilesInUse:
    @pytest.mark.parametrize(
        ("command", "options"),
        [
            ("checksum", {}),
            ("find-replace", {"find": "alpha", "replace": "x"}),
            ("gzip", {}),
            ("encrypt", {"password": "pw"}),
            ("copy-to", {"to": "../out"}),
        ],
    )
    def test_the_others_are_still_done(
        self, run: Runner, tree: Path, command: str, options: dict[str, Any]
    ) -> None:
        (tree / "c.log").write_bytes(b"alpha\n")
        with held(tree / "a.txt"):
            report = run(command, [tree / "a.txt", tree / "c.log"], **options).report
        errors = [e for e in report.entries if e.status == "error"]
        assert len(errors) == 1 and "a.txt" in errors[0].path + errors[0].detail
        assert any(e.status != "error" and "c.log" in e.path for e in report.entries)
        assert (tree / "a.txt").read_bytes() == b"alpha\n"
        assert not list(tree.rglob("*.mftmp"))

    def test_archive_with_an_unreadable_file_is_not_made(self, run: Runner, tree: Path) -> None:
        with held(tree / "a.txt"):
            report = run("zip", [tree], delete_original=True).report
        assert report.failed and names(tree.parent) == ["root"], "and nothing was deleted"

    def test_dedupe_reads_what_it_can(self, run: Runner, tree: Path) -> None:
        for name in ("x1", "x2", "x3"):
            (tree / name).write_bytes(b"same")
        with held(tree / "x2"):
            report = run("dedupe", [tree], action="delete").report
        assert report.failed and (tree / "x2").exists()
        assert len([n for n in ("x1", "x3") if (tree / n).exists()]) == 1

    def test_delete_locked_names_the_program_or_schedules(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        scheduled: list[str] = []
        monkeypatch.setattr(winapi, "delete_on_reboot", scheduled.append)
        target = tree / "a.txt"
        assert run("delete-locked", [target], dry_run=True).report.counts == {"planned": 1}
        with held(target):
            report = run("delete-locked", [target]).report
            assert report.failed and f"pid {os.getpid()}" in report.entries[0].detail
            report = run("delete-locked", [target], on_reboot=True).report
            assert scheduled == [str(target)] and not report.failed

            def refuse(path: str) -> None:
                raise PermissionError(13, "Access is denied")

            monkeypatch.setattr(winapi, "delete_on_reboot", refuse)
            report = run("delete-locked", [target], on_reboot=True).report
            assert "run as administrator" in report.entries[0].detail
        assert target.exists()

    def test_a_rename_that_fails_half_way_gives_the_name_back(
        self, run: Runner, tmp_path: Path
    ) -> None:
        """a->b and b->c while b is in use: b cannot go, so a must not be left without a name."""
        for name in ("n1", "n2"):
            (tmp_path / name).write_text(name)
        with held(tmp_path / "n2"):
            report = run("rename", [tmp_path / "n1", tmp_path / "n2"],
                         rules=["regex:n2:n3", "regex:n1:n2"], scope="name").report  # fmt: skip
        assert report.failed and names(tmp_path) == ["n1", "n2"]
        assert [(tmp_path / n).read_text() for n in ("n1", "n2")] == ["n1", "n2"]


# ----------------------------------------------------- wrong or damaged content


class TestContent:
    def test_checksum_list_with_comments_and_problems(self, run: Runner, tree: Path) -> None:
        run("checksum", [tree / "a.txt"], write=True)
        listing = next(p for p in tree.iterdir() if p.name.startswith("a.txt."))
        listing.write_text(f"# made by hand\n\n{listing.read_text()}", "utf-8")
        assert not run("checksum", [listing], check=True).report.failed
        (tree / "a.txt").write_bytes(b"changed")
        assert run("checksum", [listing], check=True).report.failed

    def test_not_really_encrypted(self, run: Runner, tmp_path: Path) -> None:
        for name, data in (("a.mfenc", b"no"), ("b.mfenc", b"MFENC1" + b"\xff" * 200)):
            (tmp_path / name).write_bytes(data)
            assert run("decrypt", [tmp_path / name], password="x").report.failed
        assert names(tmp_path) == ["a.mfenc", "b.mfenc"]

    def test_find_replace_with_the_wrong_encoding(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "f.txt").write_bytes(b"caf\xe9 alpha")
        report = run("find-replace", [tmp_path / "f.txt"], find="alpha", replace="x",
                     encoding="utf-8").report  # fmt: skip
        assert report.counts["skipped"] == 1 and (tmp_path / "f.txt").read_bytes()[3] == 0xE9

    def test_not_a_csv(self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import csv

        (tmp_path / "f.csv").write_text("a,b\n1,2\n")

        def broken(*_args: object, **_kwargs: object) -> None:
            raise csv.Error("field larger than field limit")

        monkeypatch.setattr(csv, "reader", broken)
        report = run("csv-to-json", [tmp_path / "f.csv"]).report
        assert report.failed and "not valid CSV" in report.entries[0].detail

    def test_json_of_plain_values(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "f.json").write_text('["x", 2]')
        run("json-to-csv", [tmp_path / "f.json"])
        assert (tmp_path / "f.csv").read_text("utf-8-sig").split() == ["value", "x", "2"]

    def test_split_and_join_refuse_nonsense(self, run: Runner, tmp_path: Path) -> None:
        empty, big = tmp_path / "empty", tmp_path / "big"
        empty.touch()
        big.write_bytes(b"x" * 200_000)
        report = run("split", [empty, big], size="1").report
        assert report.counts == {"skipped": 1, "error": 1} and "larger parts" in report.render()
        assert names(tmp_path) == ["big", "empty"]
        run("split", [big], parts=3)
        big.unlink()
        (tmp_path / "big.002").unlink()
        manifest = next(p for p in tmp_path.iterdir() if p.name.endswith(".mfsplit.json"))
        manifest.unlink()
        report = run("join", [tmp_path / "big.001"]).report
        assert report.failed and "missing or not consecutive" in report.entries[0].detail
        manifest.write_text("[]")
        report = run("join", [tmp_path / "big.001"]).report
        assert report.failed and "not a split manifest" in report.entries[0].detail
        assert not big.exists()

    def test_extract_something_else(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "a.zip").write_bytes(b"not a zip")
        unnamed = tmp_path / "backup"  # an archive without a telling extension
        with tarfile.open(unnamed, "w") as tar:
            (tmp_path / "in.txt").write_text("in")
            tar.add(tmp_path / "in.txt", "in.txt")
        report = run("extract", [tmp_path / "a.zip", unnamed], out=tmp_path / "o").report
        assert report.counts["error"] == 1 and len(list((tmp_path / "o").rglob("in.txt"))) == 1

    def test_zip_of_a_drive_is_refused(self, run: Runner, tmp_path: Path) -> None:
        with pytest.raises(OptionError, match="whole drive"):
            run("zip", [Path(tmp_path.anchor)], dry_run=True)

    def test_images(self, run: Runner, tmp_path: Path) -> None:
        from PIL import Image

        (tmp_path / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\nxxxx")
        (tmp_path / "notes.txt").write_text("no image")
        exif = Image.Exif()
        exif[0x010E] = "described"
        Image.new("RGB", (8, 8)).save(tmp_path / "ok.jpg", exif=exif)
        items = [tmp_path / n for n in ("broken.png", "notes.txt", "ok.jpg")]
        report = run("convert-image", items, format="webp").report
        assert report.counts["ok"] == 1 and report.counts["error"] >= 1
        with Image.open(tmp_path / "ok.webp") as made:
            assert made.getexif()[0x010E] == "described"
        assert not (tmp_path / "broken.webp").exists()

    def test_clip_append_to_something_binary(self, run: Runner, tmp_path: Path) -> None:
        run.clipboard.text = "more"
        (tmp_path / "f.bin").write_bytes(b"\x00\x01\x02\xff" * 50)
        assert run("clip-append", [tmp_path / "f.bin"]).report.failed
        assert (tmp_path / "f.bin").read_bytes() == b"\x00\x01\x02\xff" * 50


class TestClipboardImage:
    @pytest.fixture
    def image(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        from PIL import Image, ImageGrab

        picture = Image.new("RGB", (4, 3), "red")
        monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: picture)
        return picture

    def test_saved_under_the_right_kind(self, run: Runner, tmp_path: Path, image: Any) -> None:
        from PIL import Image

        run("clip-save", [tmp_path], name="shot")
        run("clip-save", [tmp_path], name="shot.jpg")
        with Image.open(tmp_path / "shot.png") as png, Image.open(tmp_path / "shot.jpg") as jpg:
            assert (png.format, jpg.format, png.size) == ("PNG", "JPEG", (4, 3))
        with pytest.raises(OptionError, match="holds an image"):
            run("clip-save", [tmp_path], name="shot.txt")
        assert run("clip-save", [tmp_path], name="b.png", dry_run=True).report.counts["planned"]
        assert names(tmp_path) == ["shot.jpg", "shot.png"]

    def test_a_failed_save_leaves_nothing(
        self, run: Runner, tmp_path: Path, image: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def half(path: Path, format: str) -> None:
            Path(path).write_bytes(b"half")
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(image, "save", half)
        assert run("clip-save", [tmp_path], name="shot.png").report.failed
        assert names(tmp_path) == []

    def test_nothing_to_save(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from PIL import ImageGrab

        monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: None)
        with pytest.raises(CommandError, match="no text or image"):
            run("clip-save", [tmp_path])


# --------------------------------------------------------- folders and names


class TestFolders:
    def test_recycle_instead_of_deleting(self, run: Runner, tree: Path, recycle_bin: Path) -> None:
        run("delete-permanent", [tree / "a.txt", tree / "sub"], recycle=True)
        assert names(recycle_bin) == ["a.txt", "sub"] and names(tree) == ["b.TXT", "c.log", "empty"]
        run("delete-empty", [tree], recycle=True)
        assert "empty" in names(recycle_bin)

    def test_delete_pattern_takes_a_folder_once(self, run: Runner, tree: Path) -> None:
        (tree / "build" / "build").mkdir(parents=True)
        (tree / "build" / "build" / "x").touch()
        report = run("delete-pattern", [tree], patterns=["build"], dirs=True, recycle=False).report
        assert not report.failed and not (tree / "build").exists()

    def test_pack_and_unpack_with_the_folders_own_name(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "x").mkdir()
        (tmp_path / "x" / "x").write_text("inner")
        run("unpack", [tmp_path / "x"])
        (left,) = tmp_path.iterdir()
        assert left.is_file() and left.read_text() == "inner"
        run("pack", [left], name=left.name)
        assert [p.read_text() for p in tmp_path.rglob("*") if p.is_file()] == ["inner"]

    def test_junction_to_a_file_is_reported(self, run: Runner, tree: Path) -> None:
        report = run("symlink", [tree / "a.txt"], kind="junction", to=tree / "empty").report
        assert report.failed and names(tree / "empty") == []

    def test_new_folder_with_a_wrong_date(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[Any] = []
        monkeypatch.setattr(os, "startfile", opened.append, raising=False)
        run("new-folder", [tmp_path], names=["made"], open_after=True)
        assert [Path(p).name for p in opened] == ["made"]
        run("copy-to", [tmp_path / "made"], to=tmp_path / "there", open_after=True)
        assert [Path(p).name for p in opened] == ["made", "there"]

    @pytest.mark.parametrize(
        ("rule", "result"),
        [("case:sentence", "Hello world.txt"), ("replace:o:?|sanitize", "HELL_ W_RLD.txt")],
    )
    def test_rename_rules(self, run: Runner, tmp_path: Path, rule: str, result: str) -> None:
        (tmp_path / "HELLO WORLD.txt").touch()
        rules = ["case:sentence"] if rule == "case:sentence" else ["replace:O:?", "sanitize"]
        run("rename", [tmp_path / "HELLO WORLD.txt"], rules=rules)
        assert names(tmp_path) == [result]

    def test_touch_now_and_sync_by_size(self, run: Runner, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        (a / "f").write_bytes(b"123")
        (b / "f").write_bytes(b"456")
        os.utime(a / "f", (1, 1))
        run("touch", [a / "f"], time="now")
        assert (a / "f").stat().st_mtime > 1e9
        run("sync", [a], to=b, compare="size")
        assert (b / "f").read_bytes() == b"456", "the same size counts as the same file"


# ----------------------------------------------------------------- the engine


class TestCore:
    def test_command_limits(self, run: Runner, tree: Path) -> None:
        with pytest.raises(CommandError, match="at most"):
            run("terminal", [tree / "a.txt", tree / "c.log"], dry_run=True)
        with pytest.raises(CommandError, match="not folders"):
            run("encrypt", [tree], password="x")

    def test_report_is_cut_only_for_show(self) -> None:
        report = Report()
        for n in range(5):
            report.add("x", n)
        assert "and 3 more" in report.render(limit=2) and "more" not in report.render()

    @pytest.mark.parametrize("kind", [int | str, list[dict]])
    def test_option_types_that_make_no_sense(self, kind: Any) -> None:
        cls = dataclasses.make_dataclass("O", [("x", kind, options.opt(None, help="x"))])
        with pytest.raises(TypeError):
            options.schema(cls)
        with pytest.raises(TypeError, match="dataclass"):
            options.schema(int)

    def test_option_values(self) -> None:
        @dataclasses.dataclass
        class O:  # noqa: E742
            n: int = options.opt(help="n")
            p: Path = options.opt(Path("x"), help="p")
            s: str = options.opt("", help="s")
            many: list[str] = options.opt(factory=list, help="many")

        assert options.build(O, {"n": "3", "many": None}).many == []
        for wrong in ({}, {"n": True}, {"n": 1, "p": 3}, {"n": 1, "s": []}):
            with pytest.raises(OptionError):
                options.build(O, wrong)

    def test_template_values(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MY_VALUE", "v&1")
        file = tmp_path / "A b.txt"
        expander = Expander([file], NullPrompter())
        assert expander.expand("{env:MY_VALUE}{name|lower}{name|quote}") == 'v&1a b.txt"A b.txt"'
        assert expander.expand("{path|unc}")
        assert Path(expander.expand("{namesfile}")).read_text("utf-8") == "A b.txt\n"
        expander.cleanup()
        for wrong in ("{name|regex:(:x}", "{name|nope}", "{name|replace:x}"):
            with pytest.raises(OptionError):
                expander.expand(wrong)
        with pytest.raises(OptionError, match="needs a selection"):
            Expander([], NullPrompter()).expand("{folder}")

    def test_read_only_files_can_be_moved_away(self, tmp_path: Path) -> None:
        """To another drive a move is a copy and a deletion, also of what is read-only."""
        folder, file = tmp_path / "f", tmp_path / "x"
        folder.mkdir()
        (folder / "in").write_text("in")
        file.write_text("x")
        for path in (folder / "in", file):
            path.chmod(stat.S_IREAD)
        util.move_across(folder, tmp_path / "f2")
        util.move_across(file, tmp_path / "x2")
        assert names(tmp_path) == ["f2", "x2"] and (tmp_path / "f2" / "in").read_text() == "in"
        for path in (tmp_path / "f2", tmp_path / "x2"):
            util.discard(path)
        assert names(tmp_path) == []

    def test_common_parent(self, tmp_path: Path) -> None:
        assert util.common_parent([]) == Path.cwd()
        if sys.platform == "win32":
            assert util.common_parent([Path("C:/a/b"), Path("D:/c")]) == Path("C:/a")

    def test_walk_goes_on_after_an_unreadable_entry(self, tree: Path) -> None:
        class Bad:
            name, path = "bad", str(tree / "bad")

            def is_dir(self, *, follow_symlinks: bool) -> bool:
                raise OSError(errno.EIO, "I/O error")

        real = os.scandir

        @contextlib.contextmanager
        def scandir(path: str) -> Iterator[Any]:
            with real(path) as found:
                yield [Bad(), *found] if path == str(tree) else list(found)

        seen: list[str] = []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(walk.os, "scandir", scandir)
            found = [e.name for e in walk.scan(tree, on_error=lambda p, _e: seen.append(p))]
        assert seen == [Bad.path] and sorted(found) == ["a.txt", "b.TXT", "c.log", "d.txt", "e.bin"]

    def test_plugins(self, tmp_path: Path) -> None:
        class Nameless(Command):
            description = "x"

        found = Registry({})
        with pytest.raises(TypeError, match="must define"):
            found.register(Nameless)
        with pytest.raises(CommandError, match="plugin not found"):
            found.load_plugins([str(tmp_path / "none.py")])

    def test_a_cancelled_run_does_nothing_more(self, tree: Path) -> None:
        ctx = Context([tree / "a.txt"])
        ctx.cancel.set()
        with pytest.raises(MenuForgeError):
            ctx.fs.delete(tree / "a.txt")
        with pytest.raises(MenuForgeError):
            ctx.check_cancel()
        assert (tree / "a.txt").exists()

    def test_undo_keeps_a_folder_that_was_filled(self, run: Runner, tree: Path) -> None:
        run("pack", [tree / "a.txt"], name="box")
        (tree / "box" / "new.txt").write_text("mine")
        done, problems = cli_undo()
        assert (tree / "a.txt").exists() and (tree / "box" / "new.txt").read_text() == "mine"
        assert done and any("not empty" in p for p in problems)

    def test_undo_reports_what_it_cannot_move(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run("rename", [tree / "a.txt"], rules=["prefix:x_"])

        def refuse(src: str, dst: str) -> None:
            raise PermissionError(13, "in use")

        with monkeypatch.context() as patch:
            patch.setattr(journal, "_move_back", refuse)
            _done, problems = cli_undo()
        assert "in use" in problems[0] and (tree / "x_a.txt").exists()
        cli_undo()
        assert (tree / "a.txt").exists(), "it could still be undone later"


def cli_undo() -> tuple[list[str], list[str]]:
    result = journal.undo_last(paths.state_dir() / "journal")
    return result[-2], result[-1]


# ----------------------------------------------------------- Windows and locks


@windows
class TestLocks:
    def test_a_lock_of_an_elevated_program_counts_as_busy(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        def refuse(name: str) -> tuple[int, bool]:
            raise PermissionError(5, name)

        monkeypatch.setattr(lock, "WAIT", 0.05)
        monkeypatch.setattr(lock, "_SLICE", 0.01)
        monkeypatch.setattr(winapi, "create_mutex", refuse)
        with pytest.raises(CommandError, match="nothing was changed"), lock.settings():
            pytest.fail("not ours")

    def test_a_sync_folder_of_an_elevated_program(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        real, start = winapi.create_mutex, lock._name("sync-start")

        def only_start(name: str) -> tuple[int, bool]:
            if name == start:
                return real(name)
            raise PermissionError(5, name)

        monkeypatch.setattr(winapi, "create_mutex", only_start)
        with pytest.raises(CommandError, match="another sync"), lock.folders(tmp_path):
            pytest.fail("not ours")

    def test_elsewhere_there_are_no_locks(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(winapi, "IS_WINDOWS", False)
        with lock.settings(), lock.undo(), lock.folders(tmp_path):
            pass


@windows
class TestWindowsCalls:
    @pytest.mark.parametrize("code", [5, 42])
    def test_elevation(self, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
        """5: the user said no. Nothing is started here."""
        calls: list[tuple[Any, ...]] = []

        class Shell:
            class ShellExecuteW:
                argtypes: Any = None
                restype: Any = None

                def __new__(cls, *args: Any) -> Any:
                    calls.append(args)
                    return code

        monkeypatch.setattr(winapi, "_dll", lambda name: Shell)
        if code > 32:
            winapi.run_elevated("C:\\x.exe", ["a b", "c"], "C:\\w")
        else:
            with pytest.raises(OSError, match="could not start elevated"):
                winapi.run_elevated("C:\\x.exe", "raw & line", "C:\\w")
        verb, program, line = calls[0][1:4]
        assert (verb, program) == ("runas", "C:\\x.exe")
        assert line == ('"a b" c' if code > 32 else "raw & line")

    def test_python_for_scripts_in_a_built_program(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(programs, "find", lambda name: "C:\\py.exe" if name == "py" else None)
        assert launch.python_program() == "C:\\py.exe"
        monkeypatch.setattr(programs, "find", lambda name: None)
        with pytest.raises(CommandError, match="no Python"):
            launch.python_program()

    def test_a_file_that_is_no_program(self, tmp_path: Path) -> None:
        (tmp_path / "x.exe").write_bytes(b"no program")
        with pytest.raises(OSError, match="cannot start"):
            launch.start([str(tmp_path / "x.exe")])

    def test_forgetting_without_a_launcher(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import importlib

        def missing() -> list[str]:
            raise CommandError("menuforgew.exe is missing")

        monkeypatch.setattr(menu, "launcher_argv", missing)
        real = importlib.reload(forget)  # the fixture replaced start()
        with pytest.raises(OSError, match="until you copy something else"):
            real.start("token", 5)

    def test_shortcut_rollback_says_what_it_could_not_do(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder, copy = tmp_path / "links", tmp_path / "copy.lnk"
        folder.mkdir()
        copy.write_bytes(b"old")
        in_use = PermissionError(13, "in use")
        broken = fail_for("new.lnk", real=lambda p: None, error=in_use)
        monkeypatch.setattr(shortcuts, "_remove", broken)
        problems = shortcuts._roll_back(
            {str(folder / "a.lnk"): copy, str(folder / "no" / "deep" / "b.lnk"): copy},
            [str(folder / "new.lnk")],
        )
        assert len(problems) == 2 and "copy kept in" in problems[1]
        assert (folder / "a.lnk").read_bytes() == b"old"
        assert not shortcuts.is_ours(folder / "none.lnk") and shortcuts.keys_of("none.lnk") == 0

    def test_keys_of_an_unknown_command(self) -> None:
        config = model.parse({"quick": [{"command": "gone"}]})
        assert hotkeys.can_have_keys(config, config.quick[0]) is False


# ------------------------------------------------------------- configuration


class TestConfigErrors:
    @pytest.mark.parametrize(
        "data",
        [
            {"settings": 3},
            {"menu": [{"separator": True, "command": "zip"}]},
            {"sendto": [{"name": "x"}]},
            {"sendto": [{"name": "x", "command": "zip", "when": {"files": True}}]},
        ],
    )
    def test_refused(self, data: dict[str, Any]) -> None:
        with pytest.raises(ConfigError):
            model.parse(data)

    def test_from_bytes(self) -> None:
        for text in (b"[settings", b"\xff\xfe"):
            with pytest.raises(ConfigError):
                model.from_bytes(text, None, Path("x.toml"))
        config = model.from_bytes(None, b'{"disabled": ["uuid"]}', Path("x.toml"))
        assert next(e for e in config.entries() if e.id == "uuid").enabled is False

    def test_editing_odd_files(self) -> None:
        with pytest.raises(ConfigError, match="nothing was changed"):
            edit.edit('x = """\nnever closed', {"settings": {"workers": 1}})
        text = "[settings]\nworkers = 1 # not a # comment = 3\n"
        assert edit.edit(text, {"settings": {"workers": 2}}) == text.replace("1", "2", 1)
        with pytest.raises(ConfigError, match="nothing was changed"):
            entries.add("menu = 'text'\n", ("menu",), {"command": "zip"})

    def test_copies_of_every_age(self, monkeypatch: pytest.MonkeyPatch) -> None:
        path = paths.config_path()
        path.write_text("# 1\n")
        made = [saved.keep(path), saved.keep(path), saved.keep(path)]
        (made[0] / "about.json").unlink()  # as an earlier version made them
        (made[1] / "about.json").write_text("[]")
        assert [c.folder for c in saved.copies(path)] == [made[2], made[0]]
        monkeypatch.setattr(saved.shutil, "copy2", fail_for("toml", real=print, error=OSError(28)))
        with pytest.raises(CommandError, match="nothing was changed"):
            saved.keep(path)

    @windows
    def test_undo_that_cannot_work(self) -> None:
        reg = MemoryRegistry()
        with pytest.raises(CommandError, match="no earlier save"):
            control.undo(control.read(None, reg), reg)
        path = paths.config_path()
        path.write_text("[[menu]]\ncommand = 'gone'\n")
        saved.keep(path)
        path.write_text("[[menu]]\ncommand = 'zip'\n")
        with pytest.raises(ConfigError, match="gone"):
            control.undo(control.read(None, reg), reg)
        assert "zip" in path.read_text()

    def test_entries_the_editor_refuses(self) -> None:
        one = custom.Item("A", "zip")
        with pytest.raises(OptionError, match="no submenus"):
            custom.add("", ("sendto",), one, "Sub")
        text = custom.add("", ("sendto",), one)
        with pytest.raises(OptionError, match="name"):
            custom.change(text, Path("x"), ("sendto", 0), custom.Item(" ", "zip"))
        titled = "[[sendto]]\ntitle = 'A'\ncommand = 'zip'\nenabled = false\n"
        changed = custom.change(titled, Path("x"), ("sendto", 0), custom.Item("B", "zip"))
        assert model.parse(__import__("tomllib").loads(changed)).sendto[0].title == "B"
        assert "enabled" not in custom.switch_on(titled, ("sendto", 0))

    def test_where_an_entry_shows(self) -> None:
        shown = dataclasses.replace(custom.default_when("zip"), shift=True, files=False)
        text = custom.add("", ("menu",), custom.Item("A", "zip", when=shown))
        assert custom.parse(text, Path("x")).menu[0].when == shown
        assert "when" not in custom.add("", ("menu",), custom.Item("A", "zip",
                                        when=custom.default_when("zip")))  # fmt: skip

    def test_review_shows_submenu_icons_and_skips_lines(self) -> None:
        items = [{"separator": True}, {"command": "zip"}]
        text = share.describe({"menu": [{"title": "S", "icon": "x.ico", "items": items}]},
                              {"menu": "M", "quick": "Q", "sendto": "T"})  # fmt: skip
        assert 'icon = "x.ico"' in text and text.count("command:") == 1

    def test_backups_that_are_not_ours(self, tmp_path: Path) -> None:
        folder = backup.backups_dir()
        folder.mkdir(parents=True)
        for number, data in enumerate(("[]", '{"format": 1}', "{", '{"format": 9, "trees": {}}')):
            (folder / f"20260101-00000{number}-000000.json").write_text(data)
        for name in [p.stem for p in backup.listing()]:
            with pytest.raises(MenuForgeError):
                backup.restore(MemoryRegistry(), name)


# ------------------------------------------------------------------ the CLI


class TestCli:
    def test_undo_help_and_interruption(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["help"]) == 0 and "Usage:" in capsys.readouterr().out

        def interrupt(_args: list[str]) -> int:
            raise KeyboardInterrupt

        monkeypatch.setitem(cli.MANAGEMENT, "undo", interrupt)
        assert cli.main(["undo"]) == 130 and "Cancelled" in capsys.readouterr().err

    def test_run_as_a_module(self) -> None:
        import subprocess

        done = subprocess.run([sys.executable, "-m", "menuforge", "--version"],
                              capture_output=True, text=True, check=False)  # fmt: skip
        assert done.returncode == 0 and done.stdout.startswith("MenuForge ")

    def test_questions_on_the_console(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spec = options.schema(dataclasses.make_dataclass("O", [
            ("names", list[str], options.opt(factory=list, help="Names")),
            ("kind", str, options.opt("a", choices=("a", "b"), help="Kind")),
        ]))  # fmt: skip
        asked: list[str] = []
        answers = iter(["x;y", ""])
        monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or next(answers))
        assert ConsolePrompter().form("t", spec, {}) == {"names": "x;y", "kind": "a"}
        assert "(a/b)" in asked[1] and "separate" in asked[0]

    @windows
    def test_status_with_a_broken_configuration(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        reg = MemoryRegistry()
        monkeypatch.setattr(cli, "_backend", lambda: reg, raising=False)
        monkeypatch.setattr("menuforge.shell.registry.WinRegistry", lambda: reg)
        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        assert cli.main(["shell", "install"]) == 0
        paths.config_path().write_text("[[menu]]\ncommand = 'gone'\n")
        cli.main(["shell", "status"])
        out = capsys.readouterr()
        assert "gone" in out.out + out.err
        assert cli.main(["shell", "install"]) == 2, "and the menu in place stays"
        assert menu.owned_keys(reg)


def test_json_report_of_a_failure(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tree / "x.zip").write_bytes(b"no")
    assert cli.main(["extract", str(tree / "x.zip"), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["summary"]["error"] == 1
    assert not zipfile.is_zipfile(tree / "x.zip") and Accepts().files
