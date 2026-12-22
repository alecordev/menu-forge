"""Prompters, app directories, the real-registry backend (against a fake winreg),
Send To shortcut planning and the side-effect-free Win32 wrappers."""

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from menuforge.config import model
from menuforge.core import paths, winapi
from menuforge.core.clipboard import MemoryClipboard, SystemClipboard
from menuforge.core.options import schema
from menuforge.errors import Cancelled, CommandError, UnsupportedError
from menuforge.ui import prompt

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


# ------------------------------------------------------------------ prompters


class TestPrompters:
    def test_null_prompter(self, capsys: pytest.CaptureFixture[str]) -> None:
        p = prompt.NullPrompter()
        assert p.confirm("sure?") is False and p.confirm("sure?", default=True) is True
        assert p.input("name", default="x") == "x"
        for ask in (p.input, p.pick_file, p.pick_folder):
            with pytest.raises(CommandError, match="non-interactively"):
                ask("needed")
        p.message("Title", "hello")
        p.message("Title", "bad", error=True)
        captured = capsys.readouterr()
        assert "Title: hello" in captured.out and "Title: bad" in captured.err

    def test_null_form(self) -> None:
        from menuforge.commands.transfer import TransferOptions

        specs = schema(TransferOptions)
        p = prompt.NullPrompter()
        assert p.form("t", specs, {"to": "x"}) == {"to": "x"}
        with pytest.raises(CommandError, match="--to"):
            p.form("t", specs, {})

    def test_console_confirm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        p = prompt.ConsolePrompter()
        answers = iter(["y", "YES", "n", "", ""])
        monkeypatch.setattr("builtins.input", lambda _label: next(answers))
        assert p.confirm("?") and p.confirm("?") and not p.confirm("?")
        assert p.confirm("?", default=True) and not p.confirm("?", default=False)

    def test_console_input_and_secret(self, monkeypatch: pytest.MonkeyPatch) -> None:
        p = prompt.ConsolePrompter()
        labels: list[str] = []

        def fake_input(label: str) -> str:
            labels.append(label)
            return ""

        monkeypatch.setattr("builtins.input", fake_input)
        assert p.input("Name", default="dflt") == "dflt" and labels == ["Name [dflt]: "]
        monkeypatch.setattr("getpass.getpass", lambda label: "hunter2")
        assert p.input("Password", secret=True) == "hunter2"

    @pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
    def test_console_interrupt_is_cancel(
        self, monkeypatch: pytest.MonkeyPatch, error: type
    ) -> None:
        def boom(_label: str) -> str:
            raise error

        monkeypatch.setattr("builtins.input", boom)
        with pytest.raises(Cancelled):
            prompt.ConsolePrompter().confirm("?")
        with pytest.raises(Cancelled):
            prompt.ConsolePrompter().input("?")

    def test_console_form(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from menuforge.commands.sync import SyncOptions

        specs = [s for s in schema(SyncOptions) if s.name in ("mode", "include")]
        labels: list[str] = []

        def fake_input(label: str) -> str:
            labels.append(label)
            return "mirror" if "mirror" in label else "*.a;*.b"

        monkeypatch.setattr("builtins.input", fake_input)
        values = prompt.ConsolePrompter().form("Sync", specs, {"include": ["*.old"]})
        assert values == {"mode": "mirror", "include": "*.a;*.b"}
        assert "(update/mirror/two-way)" in labels[0] and "[*.old]" in labels[1]

    def test_default_prompter_follows_tty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        assert isinstance(prompt.default_prompter(), prompt.ConsolePrompter)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: False, raising=False)
        assert type(prompt.default_prompter()) is prompt.NullPrompter


# ---------------------------------------------------------------- directories


class TestPaths:
    @pytest.fixture(autouse=True)
    def clean_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("MENUFORGE_HOME", "MENUFORGE_CONFIG_DIR", "MENUFORGE_STATE_DIR"):
            monkeypatch.delenv(name, raising=False)

    def test_portable_home(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("MENUFORGE_HOME", str(tmp_path))
        assert paths.config_dir() == tmp_path and paths.state_dir() == tmp_path / "state"
        assert paths.config_path() == tmp_path / "menuforge.toml"

    def test_individual_overrides(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("MENUFORGE_CONFIG_DIR", str(tmp_path / "c"))
        monkeypatch.setenv("MENUFORGE_STATE_DIR", str(tmp_path / "s"))
        assert paths.config_dir() == tmp_path / "c" and paths.state_dir() == tmp_path / "s"

    def test_windows_defaults(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
        assert paths.config_dir() == tmp_path / "Roaming" / "menuforge"
        assert paths.state_dir() == tmp_path / "Local" / "menuforge"
        monkeypatch.delenv("APPDATA")
        monkeypatch.delenv("LOCALAPPDATA")
        assert paths.config_dir() == Path.home() / "AppData" / "Roaming" / "menuforge"
        assert paths.state_dir() == Path.home() / "AppData" / "Local" / "menuforge"

    def test_xdg_defaults(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
        assert paths.config_dir() == tmp_path / "cfg" / "menuforge"
        assert paths.state_dir() == tmp_path / "st" / "menuforge"
        monkeypatch.delenv("XDG_CONFIG_HOME")
        monkeypatch.delenv("XDG_STATE_HOME")
        assert paths.config_dir() == Path.home() / ".config" / "menuforge"
        assert paths.state_dir() == Path.home() / ".local" / "state" / "menuforge"


# ------------------------------------------------- WinRegistry on a fake winreg


class FakeWinreg(types.ModuleType):
    """Just enough of the winreg API, backed by a dict, to exercise WinRegistry."""

    HKEY_CURRENT_USER, HKEY_CLASSES_ROOT, HKEY_LOCAL_MACHINE = "HKCU", "HKCR", "HKLM"
    KEY_READ, KEY_WRITE, REG_SZ, REG_DWORD = 1, 2, 1, 4

    def __init__(self) -> None:
        super().__init__("winreg")
        self.keys: dict[str, dict[str, tuple[object, int]]] = {}
        self.writes: list[str] = []

    class Handle:
        def __init__(self, path: str) -> None:
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def Close(self) -> None:
            return None

    def _path(self, hive: str, sub: str) -> str:
        return f"{hive}\\{sub}".lower()

    def CreateKeyEx(self, hive: str, sub: str, _reserved: int, _access: int):
        parts = self._path(hive, sub).split("\\")
        for depth in range(1, len(parts) + 1):
            self.keys.setdefault("\\".join(parts[:depth]), {})
        return self.Handle(self._path(hive, sub))

    def OpenKey(self, hive: str, sub: str, _reserved: int, _access: int):
        if self._path(hive, sub) not in self.keys:
            raise FileNotFoundError(sub)
        return self.Handle(self._path(hive, sub))

    def _children(self, path: str) -> list[str]:
        prefix = path + "\\"
        return sorted(
            k[len(prefix) :]
            for k in self.keys
            if k.startswith(prefix) and "\\" not in k[len(prefix) :]
        )

    def QueryInfoKey(self, handle):
        return len(self._children(handle.path)), len(self.keys[handle.path]), 0

    def EnumKey(self, handle, index: int) -> str:
        return self._children(handle.path)[index]

    def EnumValue(self, handle, index: int):
        name, (value, kind) = list(self.keys[handle.path].items())[index]
        return name, value, kind

    def SetValueEx(self, handle, name: str, _reserved: int, kind: int, value: object) -> None:
        self.writes.append(handle.path)
        self.keys[handle.path][name] = (value, kind)

    def DeleteValue(self, handle, name: str) -> None:
        if name not in self.keys[handle.path]:
            raise FileNotFoundError(name)
        del self.keys[handle.path][name]

    def DeleteKey(self, hive: str, sub: str) -> None:
        path = self._path(hive, sub)
        if self._children(path):
            raise PermissionError("key has subkeys")
        del self.keys[path]


class TestWinRegistry:
    @pytest.fixture
    def fake(self, monkeypatch: pytest.MonkeyPatch) -> FakeWinreg:
        fake = FakeWinreg()
        monkeypatch.setitem(sys.modules, "winreg", fake)
        monkeypatch.setattr(sys, "platform", "win32")
        return fake

    def test_roundtrip(self, fake: FakeWinreg) -> None:
        from menuforge.shell.registry import WinRegistry

        reg = WinRegistry()
        root = "HKCU\\Software\\Classes\\*\\shell\\MenuForge"
        reg.set_value(f"{root}\\shell\\01_a\\command", "", 'x "%1"')
        reg.set_value(f"{root}\\shell\\01_a", "CommandFlags", 0x20)
        reg.set_value(root, "MUIVerb", "MenuForge")
        assert reg.exists(root) and not reg.exists(root + "\\nope")
        assert reg.subkeys(f"{root}\\shell") == ["01_a"] and reg.subkeys(root + "\\nope") == []
        assert reg.values(f"{root}\\shell\\01_a") == {"CommandFlags": 0x20}
        assert reg.values(root + "\\nope") == {}
        assert fake.keys[f"{root}\\shell\\01_a".lower()]["CommandFlags"] == (0x20, fake.REG_DWORD)
        assert fake.keys[root.lower()]["MUIVerb"] == ("MenuForge", fake.REG_SZ)

        reg.delete_value(root, "MUIVerb")
        reg.delete_value(root, "MUIVerb")  # already gone: silent
        assert reg.values(root) == {}
        reg.delete_tree(root)
        reg.delete_tree(root)  # already gone: silent
        assert not reg.exists(root) and reg.exists("HKCU\\Software\\Classes\\*\\shell")

    def test_writes_outside_hkcu_refused(self, fake: FakeWinreg) -> None:
        from menuforge.shell.registry import WinRegistry

        reg = WinRegistry()
        fake.CreateKeyEx("HKLM", "Software\\X", 0, 0)
        for action in (
            lambda: reg.set_value("HKLM\\Software\\X", "a", "b"),
            lambda: reg.delete_value("HKCR\\*\\shell\\x", "a"),
            lambda: reg.delete_tree("HKLM\\Software\\X"),
        ):
            with pytest.raises(PermissionError, match="outside HKCU"):
                action()
        assert fake.writes == [] and "hklm\\software\\x" in fake.keys
        with pytest.raises(ValueError):
            reg.exists("HKEY_USERS\\x")

    def test_menu_install_through_real_backend_class(self, fake: FakeWinreg) -> None:
        from menuforge.shell import menu
        from menuforge.shell.registry import WinRegistry

        reg = WinRegistry()
        count = menu.install(model.load(), reg, ["pythonw.exe", "-m", "menuforge.shell.launcher"])
        assert count > 100 and all(
            path.startswith("hkcu\\software\\classes\\") for path in fake.writes
        )
        assert len(menu.owned_keys(reg)) == 4  # files, folders, empty space, Quick
        assert menu.uninstall(reg) == 4 and menu.owned_keys(reg) == []
        assert not any("menuforge" in key for key in fake.keys)

    def test_unavailable_off_windows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from menuforge.shell.registry import WinRegistry

        monkeypatch.setattr(sys, "platform", "linux")
        with pytest.raises(UnsupportedError):
            WinRegistry()


# ----------------------------------------------------------------- Send To


class TestSendTo:
    CONFIG = {  # noqa: RUF012
        "sendto": [
            {
                "name": "Backup: here?",
                "command": "copy-to",
                "options": {"to": "D:/b"},
                "icon": "i.ico",
            },
            {"name": "Off", "command": "copy-to", "options": {"to": "D:/c"}, "enabled": False},
        ]
    }

    @pytest.fixture
    def calls(self, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
        from menuforge.shell import sendto

        calls: list[dict] = []

        def fake_run(argv: list[str], **kwargs: object):
            specs = json.loads(kwargs["env"]["MENUFORGE_SENDTO"])  # type: ignore[index]
            calls.append({"argv": argv, "specs": specs})
            for spec in specs:
                # A real .lnk holds its description as UTF-16; that is how ours are recognised.
                Path(spec["path"]).write_bytes(spec["description"].encode("utf-16-le"))
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(sendto.subprocess, "run", fake_run)
        return calls

    def test_specs(self, tmp_path: Path) -> None:
        from menuforge.shell import sendto

        (spec,) = sendto.shortcut_specs(model.parse(self.CONFIG), tmp_path)
        assert spec["path"] == str(tmp_path / "Backup_ here_.lnk")
        assert Path(spec["target"]).name.lower() in (
            "pythonw.exe",
            "python.exe",
            "python",
            "python3",
        )
        assert spec["arguments"].endswith("--entry sendto-backup-here --target sendto")
        assert spec["icon"] == "i.ico" and "copy-to" in spec["description"]

    def test_sync_creates_then_removes_only_its_own(
        self, tmp_path: Path, calls: list[dict]
    ) -> None:
        from menuforge.shell import sendto

        folder = tmp_path / "SendTo"
        folder.mkdir()
        foreign = folder / "Bluetooth device.lnk"
        foreign.write_bytes(b"not ours")
        assert sendto.sync(model.parse(self.CONFIG), folder) == (1, 0)
        assert (
            calls[0]["argv"][0].lower().endswith("\\v1.0\\powershell.exe")
            and "-NoProfile" in calls[0]["argv"]
        )
        assert sorted(p.name for p in folder.iterdir()) == [
            "Backup_ here_.lnk",
            "Bluetooth device.lnk",
        ]
        assert sendto.sync(model.parse(self.CONFIG), folder) == (1, 0), "re-sync keeps the shortcut"
        assert sendto.sync(model.parse({}), folder) == (0, 1)
        assert [p.name for p in folder.iterdir()] == ["Bluetooth device.lnk"]
        assert len(calls) == 2, "nothing to create: PowerShell is not started"

    def test_powershell_failure_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from menuforge.shell import sendto

        monkeypatch.setattr(
            sendto.subprocess,
            "run",
            lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "denied"),
        )
        with pytest.raises(CommandError, match="denied"):
            sendto.sync(model.parse(self.CONFIG), tmp_path)

    def test_sendto_dir(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from menuforge.shell import sendto

        monkeypatch.setenv("APPDATA", str(tmp_path))
        assert sendto.sendto_dir() == tmp_path / "Microsoft" / "Windows" / "SendTo"
        monkeypatch.delenv("APPDATA")
        with pytest.raises(CommandError):
            sendto.sendto_dir()


# ------------------------------------------------------------ Win32 wrappers


class TestWinapi:
    def test_everything_refuses_off_windows(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(winapi, "IS_WINDOWS", False)
        target = str(tmp_path / "x")
        for call in (
            winapi.clipboard_get_text,
            lambda: winapi.clipboard_set_text("x"),
            lambda: winapi.recycle(target),
            lambda: winapi.set_creation_time(target, 0),
            lambda: winapi.get_attributes(target),
            lambda: winapi.set_attributes(target, 0),
            lambda: winapi.delete_on_reboot(target),
            lambda: winapi.locking_processes(target),
            lambda: winapi.run_elevated("x", []),
        ):
            with pytest.raises(UnsupportedError):
                call()
        winapi.notify_shell_changed()  # a no-op, not an error
        assert winapi.unc_path("\\\\server\\share\\f") == "\\\\server\\share\\f"

    def test_system_clipboard_delegates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        store = {"text": "before"}
        monkeypatch.setattr(winapi, "clipboard_get_text", lambda: store["text"])
        monkeypatch.setattr(winapi, "clipboard_set_text", lambda text: store.update(text=text))
        clip = SystemClipboard()
        clip.set_text("after")
        assert clip.get_text() == "after"
        memory = MemoryClipboard("m")
        memory.set_text("n")
        assert memory.get_text() == "n"

    @windows
    def test_attributes_roundtrip(self, tmp_path: Path) -> None:
        f = tmp_path / "f.txt"
        f.write_text("x")
        before = winapi.get_attributes(str(f))
        winapi.set_attributes(str(f), before | winapi.FILE_ATTRIBUTE_HIDDEN)
        assert winapi.get_attributes(str(f)) & winapi.FILE_ATTRIBUTE_HIDDEN
        winapi.set_attributes(str(f), before)
        assert winapi.get_attributes(str(f)) == before
        with pytest.raises(OSError):
            winapi.set_attributes(str(tmp_path / "missing"), 0)

    @windows
    def test_creation_time_for_file_and_folder(self, tmp_path: Path) -> None:
        f = tmp_path / "f.txt"
        f.write_text("x")
        for target in (f, tmp_path):
            winapi.set_creation_time(str(target), 1_000_000_000.5)
            assert target.stat().st_birthtime == pytest.approx(1_000_000_000.5, abs=0.001)
        with pytest.raises(OSError):
            winapi.set_creation_time(str(tmp_path / "missing"), 0)

    @windows
    def test_unc_path_and_admin(self, tmp_path: Path) -> None:
        import socket

        unc = winapi.unc_path(str(tmp_path / "a b.txt"))
        drive = tmp_path.drive.rstrip(":")
        assert unc.endswith("\\a b.txt")
        assert unc.startswith("\\\\"), unc
        if unc.lower().startswith(f"\\\\{socket.gethostname().lower()}\\"):
            assert f"\\{drive}$\\" in unc
        assert isinstance(winapi.is_admin(), bool)

    @windows
    def test_locking_processes_none_for_free_file(self, tmp_path: Path) -> None:
        f = tmp_path / "free.txt"
        f.write_text("x")
        assert winapi.locking_processes(str(f)) == []
