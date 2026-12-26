"""Keyboard shortcuts, clearing secrets, converting copied text, and starting without a window."""

import base64
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.commands import convert_text
from menuforge.config import model
from menuforge.core import context, hotkey, paths, winapi
from menuforge.core.clipboard import MemoryClipboard, SystemClipboard
from menuforge.core.context import Report
from menuforge.errors import CommandError, ConfigError
from menuforge.shell import backup, doctor, forget, hotkeys, launcher, removal, shortcuts
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui.lazy import LazyUI
from tests.conftest import Runner, full_config, names
from tests.fakes import FakeUI

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
REAL_START, REAL_TYPED = forget.start, winapi.typed_with  # before conftest replaces them


def config_from(text: str) -> model.Config:
    paths.config_path().write_text(text, "utf-8")
    return model.load()


QUICK = "[[quick]]\ncommand = 'uuid'\n[[quick]]\ncommand = 'password'\n"


# --------------------------------------------------------------------- keys


class TestKeys:
    @pytest.mark.parametrize(
        ("text", "code", "shown"),
        [
            ("Ctrl+Alt+U", 0x0655, "Ctrl+Alt+U"),
            (" shift + CONTROL + 7 ", 0x0337, "Ctrl+Shift+7"),
            ("alt+shift+ctrl+f12", 0x077B, "Ctrl+Alt+Shift+F12"),
        ],
    )
    def test_text_and_number(self, text: str, code: int, shown: str) -> None:
        assert hotkey.code(text) == code and hotkey.name(code) == shown

    @pytest.mark.parametrize("text", ["", "U", "Ctrl+C", "Ctrl+Alt+", "Win+Alt+U", "Ctrl+Alt+F13",
                                      "Ctrl+Alt+é", "Ctrl+Ctrl+U", "Ctrl+Alt+UU"])  # fmt: skip
    def test_refused(self, text: str) -> None:
        with pytest.raises(ValueError, match=r"use|key"):
            hotkey.code(text)

    @pytest.mark.parametrize(
        ("lines", "message"),
        [
            ("nope = 'Ctrl+Alt+U'", "no menu entry"),
            ("uuid = 'Ctrl+U'", "at least two"),
            ("uuid = 5", "expected str"),
            ("uuid = 'Ctrl+Alt+U'\npassword = 'alt+ctrl+u'", "already used for 'uuid'"),
            ("uuid = 'Ctrl+Alt+U'\nUUID = 'Ctrl+Alt+I'", "listed twice"),
        ],
    )
    def test_config_errors(self, lines: str, message: str) -> None:
        with pytest.raises(ConfigError, match=message):
            config_from(f"[hotkeys]\n{lines}\n{QUICK}")

    def test_an_entry_that_needs_files_is_refused(self) -> None:
        config = config_from("[hotkeys]\nzip = 'Ctrl+Alt+Z'\n[[menu]]\ncommand = 'zip'\n")
        (problem,) = model.validate_commands(config)
        assert "works on selected files" in problem
        with pytest.raises(CommandError, match="works on selected files"):
            hotkeys.sync(config)
        assert not hotkeys.folder().exists()

    @windows
    def test_typed_character_is_asked_from_windows(self) -> None:
        assert REAL_TYPED(hotkey.code("Ctrl+Alt+F5")) == ""


# ------------------------------------------------------ shortcuts in Windows


@windows
class TestHotkeyShortcuts:
    ON = f"[hotkeys]\nuuid = 'Ctrl+Alt+U'\npassword = 'Ctrl+Alt+P'\n{QUICK}"

    def test_written_files(self) -> None:
        config = config_from(self.ON)
        assert hotkeys.sync(config) == (2, 0)
        assert names(hotkeys.folder()) == ["Password.lnk", "UUID.lnk"]
        link = str(hotkeys.folder() / "UUID.lnk")
        assert shortcuts.keys_of(link) == 0x0655 and shortcuts.is_ours(link)
        found = winapi.read_shortcut(link)
        assert found.arguments.endswith("--entry uuid --target hotkey")
        assert found.folder == "%USERPROFILE%" and found.description == "MenuForge: uuid"
        assert not backup.backups_dir().exists(), "nothing was replaced"

    def test_only_what_changed_is_written_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        hotkeys.sync(config_from(self.ON))
        written: list[str] = []
        real = winapi.write_shortcut

        def write(path: str, shortcut: winapi.Shortcut) -> None:
            written.append(Path(path).stem)
            real(path, shortcut)

        monkeypatch.setattr(winapi, "write_shortcut", write)
        assert hotkeys.sync(config_from(self.ON)) == (2, 0) and written == []
        hotkeys.sync(config_from(self.ON.replace("Alt+P", "Shift+P")))
        assert written == ["Password"]
        assert shortcuts.keys_of(str(hotkeys.folder() / "Password.lnk")) == 0x0350

    def test_switched_off_or_unlisted_entries_lose_their_keys(self) -> None:
        hotkeys.sync(config_from(self.ON))
        model.set_enabled(None, ["uuid"], False)
        assert hotkeys.sync(model.load()) == (1, 1) and names(hotkeys.folder()) == ["Password.lnk"]
        assert hotkeys.sync(config_from(QUICK)) == (0, 1)
        assert not hotkeys.folder().exists() and hotkeys.folder().parent.exists()

    def test_nothing_configured_makes_no_folder(self) -> None:
        assert hotkeys.sync(config_from(QUICK)) == (0, 0) and hotkeys.remove() == 0
        assert not hotkeys.folder().parent.exists()

    def test_other_files_in_the_folder_are_kept(self) -> None:
        hotkeys.sync(config_from(self.ON))
        mine = hotkeys.folder() / "Mine.lnk"
        mine.write_bytes(b"the user's own")
        assert hotkeys.remove() == 2 and mine.read_bytes() == b"the user's own"
        (hotkeys.folder() / "UUID.lnk").write_bytes(b"also the user's")
        with pytest.raises(CommandError, match="not created by MenuForge"):
            hotkeys.sync(config_from(self.ON))
        assert names(hotkeys.folder()) == ["Mine.lnk", "UUID.lnk"]

    @pytest.mark.parametrize("existing", [False, True])
    def test_failure_puts_everything_back(
        self, monkeypatch: pytest.MonkeyPatch, existing: bool
    ) -> None:
        if existing:
            hotkeys.sync(config_from(self.ON))
        before = shortcuts.snapshot(hotkeys.folder())
        real = winapi.write_shortcut

        def write(path: str, shortcut: winapi.Shortcut) -> None:
            if path.endswith("Password.lnk"):
                raise OSError(28, "No space left on device")
            real(path, shortcut)

        monkeypatch.setattr(winapi, "write_shortcut", write)
        changed = self.ON.replace("Ctrl+Alt+", "Ctrl+Shift+")
        with pytest.raises(CommandError, match=r"rolled back.*No space"):
            hotkeys.sync(config_from(changed))
        assert shortcuts.snapshot(hotkeys.folder()) == before
        assert hotkeys.folder().exists() == existing

    def test_a_shortcut_that_does_not_read_back_is_a_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            winapi, "write_shortcut", lambda path, shortcut: Path(path).write_bytes(b"MZ")
        )
        with pytest.raises(CommandError, match="does not hold what was just written"):
            hotkeys.sync(config_from(self.ON))
        assert not hotkeys.folder().exists()

    def test_notes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        config = config_from(self.ON)
        monkeypatch.setattr(winapi, "typed_with", lambda code: "ú" if code & 0xFF == 0x55 else "")
        monkeypatch.setattr(winapi, "hotkey_is_free", lambda code: False)
        typed, taken = hotkeys.notes(hotkeys.shortcut_specs(config, hotkeys.folder()))
        assert "types 'ú'" in typed and "AltGr" in typed and "another program" in taken
        hotkeys.sync(config)
        assert hotkeys.notes(hotkeys.shortcut_specs(config, hotkeys.folder())) == []

    def test_cli_doctor_and_removal(self, capsys: pytest.CaptureFixture[str]) -> None:
        def report() -> dict[str, str]:
            found = doctor.examine(None, MemoryRegistry, [])
            return {f.status: f.text for f in found if f.area == "hotkeys"}

        config_from(self.ON)
        assert "2 configured, none created" in report()["note"]
        assert cli.main(["hotkeys", "list"]) == 0 and "Ctrl+Alt+U" in capsys.readouterr().out
        assert cli.main(["hotkeys", "sync"]) == 0 and "2 set up" in capsys.readouterr().out
        assert "2 shortcut(s) match" in report()["ok"]
        config_from(self.ON.replace("Alt+P", "Shift+P"))
        assert "Password (out of date)" in report()["problem"]
        assert len(removal.build_plan(MemoryRegistry()).hotkeys) == 2
        paths.config_path().write_text("broken [", "utf-8")
        assert cli.main(["hotkeys", "remove"]) == 0, "removal does not need the configuration"
        assert not removal.build_plan(MemoryRegistry())

    def test_shortcut_file_with_names_outside_the_code_page(self, tmp_path: Path) -> None:
        target = tmp_path / "工具 ✓" / "tool.exe"
        target.parent.mkdir()
        target.write_bytes(b"x")
        link = tmp_path / "ссылка.lnk"
        wanted = winapi.Shortcut(str(target), "--x ñ", "d", "a.dll", -3, "C:\\", 0x0655)
        winapi.write_shortcut(str(link), wanted)
        assert winapi.read_shortcut(str(link)) == wanted

    def test_program_in_a_users_folder(self, tmp_path: Path) -> None:
        """Windows stores a path under C:\\Users in two parts, so bytes prove nothing."""
        target = tmp_path / "tool.exe"
        target.write_bytes(b"x")
        spec = {
            "path": str(tmp_path / "a.lnk"),
            "target": str(target).upper(),
            **{"arguments": "", "description": "MenuForge: x", "icon": "x.dll,2", "hotkey": ""},
        }
        assert not shortcuts.is_current(spec)
        winapi.write_shortcut(spec["path"], shortcuts._wanted(spec))
        assert shortcuts.is_current(spec)
        for other in ({"icon": ""}, {"hotkey": "Ctrl+Alt+U"}, {"target": sys.executable}):
            assert not shortcuts.is_current({**spec, **other})

    def test_impossible_place_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(OSError, match="gone"):
            winapi.write_shortcut(str(tmp_path / "gone" / "a.lnk"), winapi.Shortcut(sys.executable))


# ---------------------------------------------------------- clearing secrets


class TestForget:
    def test_started_apart_from_us(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[tuple[list[str], dict[str, Any]]] = []

        def popen(argv: list[str], **kwargs: Any) -> None:
            calls.append((argv, kwargs))
            if len(calls) == 1:
                raise PermissionError(5, "job does not allow breakaway")

        monkeypatch.setattr(forget.subprocess, "Popen", popen)
        monkeypatch.setattr(winapi, "system_folder", lambda: "C:\\Windows\\System32")
        REAL_START("abc", 60)
        argv, kwargs = calls[1]
        assert argv[-3:] == ["--forget", "abc", "60"] and len(calls) == 2
        assert kwargs["cwd"] == "C:\\Windows\\System32", "the clicked folder stays deletable"
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert {kwargs[name] for name in ("stdin", "stdout", "stderr")} == {subprocess.DEVNULL}

    @pytest.mark.parametrize("copied_since", [True, False])
    def test_waiting_ends_early_when_something_else_was_copied(
        self, monkeypatch: pytest.MonkeyPatch, copied_since: bool
    ) -> None:
        now, cleared = [0.0], []

        def sleep(seconds: float) -> None:
            now[0] += seconds

        monkeypatch.setattr(forget.time, "monotonic", lambda: now[0])
        monkeypatch.setattr(forget.time, "sleep", sleep)
        monkeypatch.setattr(
            winapi, "clipboard_sequence", lambda: int(copied_since and now[0] > 5), raising=False
        )
        monkeypatch.setattr(winapi, "clipboard_has", lambda token: False)
        monkeypatch.setattr(winapi, "clipboard_forget", lambda token: cleared.append(token))
        forget.run("abc", 60)
        assert (now[0], cleared) == ((6.0, []) if copied_since else (60.0, ["abc"]))

    def test_a_busy_clipboard_is_tried_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        tries: list[str] = []

        def busy(token: str) -> bool:
            tries.append(token)
            if len(tries) < 3:
                raise OSError(5, "busy")
            return True

        monkeypatch.setattr(winapi, "clipboard_sequence", lambda: 1)
        monkeypatch.setattr(winapi, "clipboard_forget", busy)
        monkeypatch.setattr(forget.time, "sleep", lambda seconds: None)
        forget.run("abc", 0)
        assert len(tries) == 3

    def test_launcher_runs_it_without_anything_else(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[tuple[str, float]] = []
        monkeypatch.setattr(forget, "run", lambda token, seconds: seen.append((token, seconds)))
        assert launcher.main(["--forget", "abc", "60"]) == 0 and seen == [("abc", 60.0)]
        assert not paths.state_dir().exists()

    def test_failure_to_start_is_reported_and_the_secret_is_still_copied(
        self, run: Runner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(token: str, seconds: int) -> None:
            raise OSError("cannot start")

        monkeypatch.setattr(run.clipboard, "forget", broken)
        ctx = run("secret", [])
        assert len(run.clipboard.text) == 64 and ctx.report.failed
        assert "cannot start" in ctx.report.entries[1].detail

    def test_can_be_switched_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        config_from(f"[settings]\nclear_secrets_after = 0\n{QUICK}")
        monkeypatch.setattr(SystemClipboard, "set_secret", lambda _s, text: "t")
        monkeypatch.setattr(forget, "start", lambda *a: pytest.fail("must not start"))
        assert cli.main(["secret"]) == 0


# ---------------------------------------------------------------- converting


class TestConvert:
    def convert(self, run: Runner, text: str, to: str, **more: Any) -> str:
        run.clipboard.set_text(text)
        run("clip-convert", [], to=to, **more)
        return run.clipboard.text

    @pytest.mark.parametrize(
        ("to", "text", "result"),
        [
            ("base64-encode", "ñ ✓", "w7Eg4pyT"),
            ("base64-decode", "w7Eg\r\n4pyT", "ñ ✓"),
            ("base64-decode", "Pz8_Pg", "???>"),
            ("url-encode", "a b/ñ?&", "a%20b%2F%C3%B1%3F%26"),
            ("url-decode", "a%20b%2F%C3%B1", "a b/ñ"),
            ("plain", "as it is\r\n", "as it is\r\n"),
            ("sha256", "abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
            ("json-minify", ' { "a b" : [ 1.10 , "x : y" ] } ', '{"a b":[1.10,"x : y"]}'),
            ("json-format", '{"a":[1,{"b":null}],"c":{},"d":[]}',
             '{\n  "a": [\n    1,\n    {\n      "b": null\n    }\n  ],\n  "c": {},\n  "d": []\n}'),
            ("json-format", "\ufeff3", "3"),
        ],
    )  # fmt: skip
    def test_results(self, run: Runner, to: str, text: str, result: str) -> None:
        assert self.convert(run, text, to) == result

    def test_json_is_kept_as_written(self, run: Runner) -> None:
        """Numbers beyond a float, repeated keys and escapes all survive."""
        text = r'{"n":1.10,"big":' + "9" * 5000 + r',"e":1E400,"k":1,"k":2,"s":"\"{,}\u00e9\\"}'
        formatted = self.convert(run, text, "json-format")
        assert self.convert(run, formatted, "json-minify") == text
        assert (
            json.loads('{"s":"\\"{,}\\u00e9\\\\"}')["s"]
            in json.loads(formatted, parse_int=str)["s"]
        )

    @pytest.mark.parametrize(
        ("to", "text"),
        [
            ("json-format", '{"hunter2": }'),
            ("json-format", "[NaN, 'hunter2']"),
            ("json-minify", "[" * 200_000),
            ("base64-decode", "hunter2!"),
            ("base64-decode", base64.b64encode(b"\xff\xfehunter2").decode()),
            ("url-decode", "hunter2%FF"),
            ("base64-encode", "hunter2\ud800"),
            ("sha256", "hunter2\ud800"),
        ],
    )
    def test_wrong_input_changes_nothing_and_is_not_quoted(
        self, run: Runner, to: str, text: str
    ) -> None:
        with pytest.raises(CommandError, match="was not changed") as caught:
            self.convert(run, text, to)
        assert run.clipboard.text == text and "hunter2" not in str(caught.value)

    def test_empty_clipboard(self, run: Runner) -> None:
        with pytest.raises(CommandError, match="holds no text"):
            self.convert(run, "", "plain")

    def test_what_is_made_from_a_secret_is_one(self, run: Runner) -> None:
        run("secret", [])
        secret = run.clipboard.text
        ctx = run("clip-convert", [], to="base64-encode")
        assert base64.b64decode(run.clipboard.text).decode() == secret and run.clipboard.private
        assert len(run.clipboard.forgets) == 2
        assert run.clipboard.text not in json.dumps(ctx.report.to_dict())

    def test_dry_run(self, run: Runner) -> None:
        assert self.convert(run, "a b", "url-encode", dry_run=True) == "a b"
        with pytest.raises(CommandError):
            self.convert(run, "{", "json-format", dry_run=True)

    def test_every_conversion_is_in_the_full_menu(self) -> None:
        used = {e.options["to"] for e in full_config().entries() if e.command == "clip-convert"}
        assert used == set(convert_text.CONVERSIONS)


# ------------------------------------------------------- starting from a key


class TestLauncher:
    def test_key_press_needs_no_selection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clipboard, ui = MemoryClipboard(), FakeUI()
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        monkeypatch.setattr(SystemClipboard, "set_text", lambda _s, t: clipboard.set_text(t))
        assert launcher.main(["--entry", "uuid", "--target", "hotkey"]) == 0
        assert len(clipboard.text) == 36 and ui.messages == []
        model.set_enabled(None, ["uuid"], False)
        assert launcher.main(["--entry", "uuid", "--target", "hotkey"]) == 1
        assert "switched off" in ui.messages[0][1]

    @pytest.mark.parametrize("target", ["background", "hotkey"])
    def test_does_not_wait_for_more_files(
        self, target: str, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "make_ui", FakeUI)
        monkeypatch.setattr(launcher, "collect", lambda *a: pytest.fail("nothing more can come"))
        monkeypatch.setattr(SystemClipboard, "set_text", lambda _s, t: None)
        assert launcher.main(["--entry", "uuid", "--target", target, str(tree)]) == 0

    def test_quick_action_never_loads_the_window_toolkit(self) -> None:
        code = (
            "import sys\nfrom menuforge.core import winapi\n"
            "winapi.clipboard_set_text = lambda *a, **k: None\n"
            "from menuforge.shell import launcher\n"
            "assert launcher.main(['--entry', 'uuid', '--target', 'hotkey']) == 0\n"
            "assert 'tkinter' not in sys.modules\n"
        )
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr

    def test_settings_entry_gets_the_config_in_use(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[Path | None] = []
        ui = FakeUI()
        monkeypatch.setattr(ui, "open_settings", opened.append, raising=False)
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        other = tmp_path / "other.toml"
        other.write_text("[[quick]]\ncommand = 'settings'\n", "utf-8")
        for more in ([], ["--config", str(other)]):
            assert launcher.main(["--entry", "settings", "--target", "hotkey", *more]) == 0
        assert opened == [None, other]


class TestLazyUI:
    def progress(self, ui: LazyUI, work: Any) -> Any:
        return ui.run_with_progress("t", work, threading.Event(), Report())

    def test_quick_work_opens_nothing(self) -> None:
        ui = LazyUI(lambda: pytest.fail("no window needed"))  # type: ignore[arg-type,return-value]
        assert self.progress(ui, lambda: 5) == 5
        with pytest.raises(ZeroDivisionError):
            self.progress(ui, lambda: 1 // 0)
        ui.close()

    def test_a_question_from_the_work_opens_it_on_the_right_thread(self) -> None:
        made: list[int] = []
        real = FakeUI(inputs=["answer"])

        def make() -> Any:
            made.append(threading.get_ident())
            return real

        ui = LazyUI(make)
        assert self.progress(ui, lambda: ui.input("?")) == "answer"
        assert made == [threading.get_ident()] and len(real.worker_threads) == 1
        ui.close()
        assert real.closed

    def test_long_work_gets_a_progress_window(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("menuforge.ui.lazy._PATIENCE", 0.01)
        real, go = FakeUI(), threading.Event()

        def make() -> Any:
            go.set()
            return real

        assert self.progress(LazyUI(make), lambda: go.wait(10)) is True
        assert len(real.worker_threads) == 1

    def test_no_window_possible_is_an_error_and_not_a_hang(self) -> None:
        def make() -> Any:
            raise RuntimeError("no display")

        ui = LazyUI(make)
        with pytest.raises(RuntimeError, match="no display"):
            self.progress(ui, lambda: ui.input("?"))


def test_context_type_is_complete() -> None:
    assert context.Context([]).config_path is None
