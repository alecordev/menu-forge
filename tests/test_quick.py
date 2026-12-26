"""The Quick menu and the commands that put a new value on the clipboard."""

import json
import re
import string
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.commands import generate
from menuforge.config import model
from menuforge.core import context, paths
from menuforge.core.clipboard import MemoryClipboard
from menuforge.core.registry import registry
from menuforge.errors import ConfigError, OptionError
from menuforge.shell import backup, launcher, menu
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import Runner, full_config
from tests.fakes import FakeUI

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
PRIVATE = [("secret", {}), ("secret", {"format": "url"}), ("token-hex", {}), ("password", {})]


# ----------------------------------------------------------------- commands


class TestCommands:
    def test_uuid(self, run: Runner) -> None:
        seen = set()
        for _ in range(3):
            ctx = run("uuid", [])
            assert uuid.UUID(run.clipboard.text).version == 4 and not run.clipboard.private
            assert ctx.report.data["text"] == run.clipboard.text
            seen.add(run.clipboard.text)
        assert len(seen) == 3

    def test_timestamp(self, run: Runner) -> None:
        run("timestamp", [])
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", run.clipboard.text)

    def test_secret(self, run: Runner) -> None:
        run("secret", [])
        assert re.fullmatch(r"[0-9a-f]{64}", run.clipboard.text)
        run("secret", [], format="url")
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", run.clipboard.text)
        run("secret", [], bytes=64)
        assert len(run.clipboard.text) == 128

    def test_token_hex(self, run: Runner) -> None:
        run("token-hex", [])
        assert re.fullmatch(r"[0-9a-f]{16}", run.clipboard.text), "8 bytes unless set otherwise"
        run.settings.token_bytes = 12
        run("token-hex", [])
        assert len(run.clipboard.text) == 24
        run("token-hex", [], bytes=1)
        assert len(run.clipboard.text) == 2, "an entry's own length wins"
        for wrong in (0, 1025):
            with pytest.raises(ConfigError, match="token_bytes"):
                model.parse({"settings": {"token_bytes": wrong}})

    def test_token_hex_takes_its_length_from_the_file(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = model.default_text(full=True).replace("token_bytes = 8", "token_bytes = 20")
        paths.config_path().write_text(text, "utf-8")
        clipboard, ui = MemoryClipboard(), FakeUI()
        monkeypatch.setattr(
            context.SystemClipboard, "set_secret", lambda _s, t: clipboard.set_secret(t)
        )
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        argv = ["--entry", "token-hex", "--target", "background", str(tree)]
        assert launcher.main(argv) == 0 and len(clipboard.text) == 40
        assert ui.messages == [] and ui.form_calls == []

    def test_password_has_every_kind_of_character(self, run: Runner) -> None:
        kinds = (string.ascii_lowercase, string.ascii_uppercase, string.digits, generate._SYMBOLS)
        for _ in range(50):
            run("password", [], length=12)
            value = run.clipboard.text
            assert len(value) == 12 and all(set(kind) & set(value) for kind in kinds)
        run("password", [], symbols=False)
        assert len(run.clipboard.text) == 20 and run.clipboard.text.isalnum()

    @pytest.mark.parametrize(
        ("command", "options"),
        [
            ("secret", {"bytes": 15}),
            ("secret", {"bytes": 1025}),
            ("token-hex", {"bytes": 0}),
            ("token-hex", {"bytes": 1025}),
            ("password", {"length": 11}),
            ("password", {"length": 257}),
        ],
    )
    @pytest.mark.parametrize("dry_run", [True, False])
    def test_limits(
        self, run: Runner, command: str, options: dict[str, Any], dry_run: bool
    ) -> None:
        with pytest.raises(OptionError, match="between"):
            run(command, [], dry_run=dry_run, **options)
        assert run.clipboard.text == ""

    @pytest.mark.parametrize(("command", "options"), PRIVATE)
    def test_secrets_are_private_and_never_reported(
        self, run: Runner, command: str, options: dict[str, Any]
    ) -> None:
        ctx = run(command, [], **options)
        assert run.clipboard.private and run.clipboard.text
        assert run.clipboard.text not in json.dumps(ctx.report.to_dict())
        assert ctx.report.counts["ok"] == 2, "copied, and will be cleared"
        assert run.clipboard.forgets == [("token", 60)]

    @pytest.mark.parametrize("command", ["uuid", "timestamp", "secret", "token-hex", "password"])
    def test_dry_run(self, run: Runner, command: str) -> None:
        run.clipboard.text = "mine"
        ctx = run(command, [], dry_run=True)
        assert run.clipboard.text == "mine" and run.clipboard.forgets == []
        assert set(ctx.report.counts) == {"planned"}

    @pytest.mark.parametrize(("command", "options"), [("uuid", {}), *PRIVATE])
    def test_busy_clipboard_is_reported_without_the_value(
        self,
        run: Runner,
        monkeypatch: pytest.MonkeyPatch,
        command: str,
        options: dict[str, Any],
    ) -> None:
        tried: list[str] = []

        def busy(text: str) -> None:
            tried.append(text)
            raise OSError(5, "cannot open the clipboard")

        monkeypatch.setattr(run.clipboard, "set_text", busy)
        monkeypatch.setattr(run.clipboard, "set_secret", busy)
        ctx = run(command, [], **options)
        assert ctx.report.failed and "cannot open the clipboard" in ctx.report.entries[0].detail
        assert ctx.report.data == {}
        if options or command != "uuid":
            assert tried[0] not in json.dumps(ctx.report.to_dict())

    def test_cli(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        clipboard = MemoryClipboard()
        monkeypatch.setattr(
            context.SystemClipboard, "set_text", lambda _s, t: clipboard.set_text(t)
        )
        monkeypatch.setattr(
            context.SystemClipboard, "set_secret", lambda _s, t: clipboard.set_secret(t)
        )
        assert cli.main(["uuid"]) == 0 and clipboard.text in capsys.readouterr().out
        assert cli.main(["secret", "--bytes", "64"]) == 0
        assert len(clipboard.text) == 128 and clipboard.text not in capsys.readouterr().out
        assert cli.main(["secret", "--bytes", "1"]) == 2


# --------------------------------------------------------------------- menu


class TestMenu:
    ROOT = "HKCU\\Software\\Classes\\Directory\\Background\\shell\\MenuForge.Quick"

    def plan(self, config: model.Config) -> dict[str, dict[str, Any]]:
        return {key.path: key.values for key in menu.build_plan(config, ["x.exe"])}

    def test_default(self) -> None:
        plan = self.plan(full_config())
        assert plan[self.ROOT]["MUIVerb"] == "MenuForge Quick"
        titles = [v["MUIVerb"] for k, v in plan.items() if k.startswith(f"{self.ROOT}\\shell\\")
                  and "MUIVerb" in v]  # fmt: skip
        assert titles[:6] == [
            *("UUID", "Secret (hex)", "Secret (URL-safe)", "Token (hex)", "Password", "Timestamp")
        ]
        tops = [entry for entry in full_config().quick if not entry.separator]
        at = next(i for i, entry in enumerate(tops) if entry.id == "windows")
        assert [e.id for e in tops[at:]] == [
            *("windows", "windows-tools", "power", "select-all", "settings")
        ]
        rest = [e for top in tops[at:] for e in top.walk()]
        assert titles[6:] == [
            "Convert copied text",
            *("Format JSON", "Minify JSON", "Base64 encode", "Base64 decode"),
            *("URL encode", "URL decode", "Remove formatting", "SHA-256 of the text"),
        ] + [entry.title or registry.get(entry.command).title for entry in rest]
        others = [k for k in plan if "MenuForge.Quick" in k and not k.startswith(self.ROOT)]
        assert others == [], "only on empty space unless asked for"
        assert not any("uuid" in k for k in plan if "MenuForge.Quick" not in k)

    @pytest.mark.parametrize("submenu", ["true", "false"])
    def test_title_place_and_flat_first_menu(self, submenu: str) -> None:
        paths.config_path().write_text(
            f"[settings]\nquick_title = 'Mine'\nsubmenu = {submenu}\n"
            "[[menu]]\ncommand = 'rename'\n"
            "[[quick]]\ncommand = 'uuid'\nwhen = { files = true, dirs = true }\n",
            "utf-8",
        )
        plan = self.plan(model.load())
        tops = {key for key in plan if key.endswith("\\MenuForge.Quick")}
        assert len(tops) == 2 and all(plan[key]["MUIVerb"] == "Mine" for key in tops)
        assert all(plan[key]["MultiSelectModel"] == "Player" for key in tops)

    def test_config_without_the_section_has_no_second_menu(self) -> None:
        paths.config_path().write_text("[[menu]]\ncommand = 'rename'\n", "utf-8")
        assert not any("Quick" in key for key in self.plan(model.load()))

    def test_config_errors(self) -> None:
        for text, message in (
            ("[settings]\nquick_title = ' '\n", "quick_title"),
            ("[[quick]]\nnonsense = 1\n", r"quick\[0\]"),
            ("[[menu]]\ncommand = 'uuid'\n[[quick]]\ncommand = 'uuid'\n", "duplicate entry id"),
        ):
            paths.config_path().write_text(text, "utf-8")
            with pytest.raises(ConfigError, match=message):
                model.load()

    def test_switching_off(self) -> None:
        model.set_enabled(None, ["password"], False)
        assert not any("password" in key for key in self.plan(model.load()))
        model.set_enabled(None, ["uuid", "timestamp", "settings"], False)
        assert not any("Quick" in key for key in self.plan(model.load()))

    def test_install_restore_and_uninstall_cover_it(self) -> None:
        reg = MemoryRegistry()
        menu.install(model.load(), reg, ["x.exe"])
        assert self.ROOT in menu.owned_keys(reg)
        backup.restore(reg)
        assert menu.owned_keys(reg) == []
        backup.restore(reg)
        assert self.ROOT in menu.owned_keys(reg)
        menu.uninstall(reg)
        assert menu.owned_keys(reg) == [] and "quick" not in repr(reg._keys).lower()

    @pytest.mark.parametrize("target", ["background", "files"])
    def test_click(self, tree: Path, monkeypatch: pytest.MonkeyPatch, target: str) -> None:
        paths.config_path().write_text(model.default_text(full=True), "utf-8")
        clipboard, ui = MemoryClipboard(), FakeUI()
        monkeypatch.setattr(
            context.SystemClipboard, "set_secret", lambda _s, t: clipboard.set_secret(t)
        )
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        clicked = [str(tree)] if target == "background" else [str(tree / "a.txt")]
        assert launcher.main(["--entry", "secret-hex", "--target", target, *clicked]) == 0
        assert len(clipboard.text) == 64 and clipboard.private
        assert ui.messages == [] and ui.reports == [] and ui.form_calls == [], (
            "one click, no window"
        )
        assert clipboard.text not in (paths.state_dir() / "launcher.log").read_text("utf-8")


# ------------------------------------------------------ the real clipboard code


@windows
def test_real_clipboard_calls_on_a_clipboard_of_their_own() -> None:
    """Each window station has its own clipboard, so the user's is never touched."""
    code = """
        import ctypes, struct, sys
        from ctypes import wintypes as wt
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.CreateWindowStationW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p]
        user32.CreateWindowStationW.restype = wt.HANDLE
        user32.SetProcessWindowStation.argtypes = [wt.HANDLE]
        user32.GetProcessWindowStation.restype = wt.HANDLE
        station = user32.CreateWindowStationW(None, 0, 0x37F, None)
        if not station or not user32.SetProcessWindowStation(station):
            sys.exit("no window station of our own")
        if user32.GetProcessWindowStation() != station:
            sys.exit("still on the user's window station")

        from menuforge.core import winapi
        user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
        user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
        marks = [user32.RegisterClipboardFormatW(n) for n in winapi._PRIVATE_FORMATS]
        def marked():
            return [bool(user32.IsClipboardFormatAvailable(m)) for m in marks]
        def value(mark):
            user32.GetClipboardData.argtypes, user32.GetClipboardData.restype = [wt.UINT], wt.HANDLE
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wt.HANDLE], ctypes.c_void_p
            winapi._open_clipboard(user32)
            try:
                pointer = kernel32.GlobalLock(user32.GetClipboardData(mark))
                return struct.unpack("<I", ctypes.string_at(pointer, 4))[0]
            finally:
                user32.CloseClipboard()

        text = "MenuForge \\u2713 \\U0001F600"
        winapi.clipboard_set_text(text)
        assert winapi.clipboard_get_text() == text and marked() == [False] * 3
        winapi.clipboard_set_text("secret", private=True)
        assert winapi.clipboard_get_text() == "secret" and marked() == [True] * 3
        assert [value(mark) for mark in marks] == [0, 0, 0]
        assert winapi.clipboard_is_private() and not winapi.clipboard_has("")
        winapi.clipboard_set_text("normal")
        assert winapi.clipboard_get_text() == "normal" and marked() == [False] * 3
        assert not winapi.clipboard_is_private()

        from menuforge.shell import forget
        winapi.clipboard_set_text("one", private=True, token="aa")
        assert winapi.clipboard_has("aa") and not winapi.clipboard_has("a")
        forget.run("bb", 0)
        assert winapi.clipboard_get_text() == "one", "another secret is not touched"
        forget.run("aa", 0.05)
        assert winapi.clipboard_get_text() == "" and marked() == [False] * 3
        winapi.clipboard_set_text("two", private=True, token="cc")
        winapi.clipboard_set_text("copied since")
        forget.run("cc", 0)
        assert winapi.clipboard_get_text() == "copied since"
        print("checked")
    """
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True
    )
    if "window station" in done.stderr:
        pytest.skip(done.stderr.strip())
    assert done.returncode == 0 and done.stdout.strip() == "checked", done.stderr


# ------------------------------------------------------- for scripts: --print


class TestPrint:
    @pytest.fixture(autouse=True)
    def no_clipboard(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def touched(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("the clipboard was used")

        for name in ("get_text", "set_text", "set_secret", "forget"):
            monkeypatch.setattr(context.SystemClipboard, name, touched)

    @pytest.mark.parametrize(
        ("argv", "pattern"),
        [
            (["token-hex"], r"[0-9a-f]{16}"),
            (["token-hex", "--bytes", "3", "-q"], r"[0-9a-f]{6}"),
            (["uuid"], r"[0-9a-f-]{36}"),
            (["timestamp"], r"[0-9TZ:-]{20}"),
        ],
    )
    def test_only_the_value(
        self, argv: list[str], pattern: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main([*argv, "--print"]) == 0
        out, err = capsys.readouterr()
        assert re.fullmatch(pattern + "\n", out) and err == ""

    @pytest.mark.parametrize("other", ["--json", "--dry-run"])
    def test_not_with_a_report(self, other: str, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["token-hex", "--print", other]) == 2
        out, err = capsys.readouterr()
        assert out == "" and "--print" in err

    def test_nothing_on_an_error(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["token-hex", "--print", "--bytes", "0"]) == 2
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("command", ["password", "secret", "copy-ip"])
    def test_not_for_every_command(self, command: str) -> None:
        with pytest.raises(SystemExit):
            cli.main([command, "--print"])
