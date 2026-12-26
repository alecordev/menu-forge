"""Everything the settings window reads and saves, and the window itself."""

import os
import subprocess
import sys
import textwrap
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.config import edit, model, saved
from menuforge.core import paths, winapi
from menuforge.core.options import schema
from menuforge.errors import CommandError, ConfigError
from menuforge.shell import backup, control, hotkeys, menu, sendto, shortcuts
from menuforge.shell.registry import MemoryRegistry

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


# ---------------------------------------------------------- editing the file


class TestEdit:
    TEXT = """# my file
[settings]   # general
menu_title = "Tools"  # with a # inside
  workers = 0
plugin_paths = [
  "a",  # one
  "[settings]",
]

# about keys
[hotkeys]
"uuid" = 'Ctrl+Alt+U'

[[menu]]
command = "zip"
title = '''
[hotkeys]
password = "no"
'''
"""

    def test_only_the_wanted_lines_change(self) -> None:
        result = edit.edit(
            self.TEXT,
            {
                "settings": {"menu_title": 'A "b" # \\ ñ', "workers": 4, "journal": False},
                "hotkeys": {"uuid": None, "password": "Ctrl+Alt+P"},
            },
        )
        expected = (
            self.TEXT.replace('"Tools"', r'"A \"b\" # \\ ñ"')
            .replace("workers = 0", "workers = 4")
            .replace('  "[settings]",\n]\n', '  "[settings]",\n]\njournal = false\n')
            .replace("\"uuid\" = 'Ctrl+Alt+U'\n", 'password = "Ctrl+Alt+P"\n')
        )
        assert result == expected

    def test_a_value_over_several_lines_is_replaced_whole(self) -> None:
        result = edit.edit(self.TEXT, {"settings": {"plugin_paths": ["c;d", "e"]}})
        assert '\nplugin_paths = ["c;d", "e"]\n\n# about keys' in result

    @pytest.mark.parametrize("text", ["", "# only a comment", "[[menu]]\ncommand = 'zip'\n\n\n"])
    def test_missing_sections_are_added(self, text: str) -> None:
        result = edit.edit(text, {"settings": {"workers": 2}, "hotkeys": {"a.b": "x"}})
        assert result.startswith(text.rstrip("\n"))
        data = tomllib.loads(result)
        assert data["settings"] == {"workers": 2} and data["hotkeys"] == {"a.b": "x"}

    def test_line_endings_are_kept(self) -> None:
        text = "[settings]\r\nworkers = 0 # n\r\n"
        assert edit.edit(text, {"settings": {"workers": 1}}) == text.replace("0", "1")

    @pytest.mark.parametrize(
        "text",
        [
            "settings = { workers = 0 }\n",
            "settings.workers = 0\n",
            "[settings\n",
            'settings = "text"\n',
        ],
    )
    def test_a_layout_it_does_not_understand_is_refused(self, text: str) -> None:
        with pytest.raises(ConfigError, match="nothing was changed"):
            edit.edit(text, {"settings": {"workers": 3}})

    def test_every_setting_of_the_default_file(self) -> None:
        text = model.default_text()
        for spec in schema(model.Settings):
            old = getattr(model.Settings(), spec.name)
            new: Any = ["C:\\x"] if spec.multiple else not old if spec.type is bool else (
                old + 1 if spec.type is int
                else next((c for c in spec.choices or () if c != old), "New")
            )  # fmt: skip
            result = edit.edit(text, {"settings": {spec.name: new}})
            assert getattr(model.parse(tomllib.loads(result)).settings, spec.name) == new
            changed = [a for a, b in zip(text.split("\n"), result.split("\n"), strict=True)
                       if a != b]  # fmt: skip
            assert len(changed) == 1 and changed[0].startswith(spec.name)
            comment = changed[0].partition("#")[2]
            assert comment in result, "the comment beside it stays"


# --------------------------------------------------------- copies of settings


class TestSaved:
    def test_there_and_back(self, capsys: pytest.CaptureFixture[str]) -> None:
        path = paths.config_path()
        assert cli.main(["config", "restore"]) == 1 and "no earlier copy" in capsys.readouterr().err
        saved.keep(path)  # when there was no file at all
        path.write_bytes(b"[settings]\nworkers = 1\n")
        model.set_enabled(None, [], False)
        assert cli.main(["config", "restore"]) == 0
        assert not path.exists() and not model.state_path(None).exists()
        assert cli.main(["config", "restore"]) == 0
        assert path.read_bytes() == b"[settings]\nworkers = 1\n" and model.state_path(None).exists()

    def test_failure_puts_the_files_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        path = paths.config_path()
        saved.keep(path)
        path.write_bytes(b"# mine\n")
        model.set_enabled(None, [], False)
        real, state = saved.replace, model.state_path(path)
        failed: list[Path] = []

        def replace(target: Path, data: bytes | None) -> None:
            if target == state and not failed:
                failed.append(target)
                raise OSError(5, "in use")
            real(target, data)

        monkeypatch.setattr(saved, "replace", replace)
        with pytest.raises(CommandError, match="in use"):
            saved.restore(path)
        assert path.read_bytes() == b"# mine\n" and state.exists()

    def test_old_copies_go(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(backup, "KEEP", 2)
        made = [saved.keep(paths.config_path()) for _ in range(4)]
        assert saved._copies() == made[:1:-1]


# -------------------------------------------------------------------- saving


@windows
class TestSave:
    @pytest.fixture
    def reg(self, monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        sendto.sendto_dir().mkdir(parents=True)
        return MemoryRegistry()

    def wanted(self, state: control.State, **changes: Any) -> control.Wanted:
        values: dict[str, Any] = {
            "settings": {
                s.name: getattr(state.config.settings, s.name) for s in schema(model.Settings)
            },
            "shown": {ref: entry.enabled for ref, entry, _on in model.refs(state.config)},
            "hotkeys": dict(state.config.hotkeys),
            "menu": state.menu,
            "install_hotkeys": state.hotkeys,
            "sendto": state.sendto,
        }
        for name in ("settings", "shown"):
            values[name] |= changes.pop(name, {})
        return control.Wanted(**(values | changes))

    @staticmethod
    def everything(reg: MemoryRegistry) -> object:
        """All that a save can change."""
        files = [paths.config_path(), model.state_path(None), sendto.manifest()]
        links = [shortcuts.snapshot(f) for f in (hotkeys.folder(), sendto.sendto_dir())]
        owned = {key: reg.export(key) for key in menu.owned_keys(reg)}
        return [saved.read(f) for f in files], links, owned, hotkeys.folder().exists()

    def test_nothing_changed_writes_nothing(self, reg: MemoryRegistry) -> None:
        state = control.read(None, reg)
        assert not (state.menu or state.hotkeys or state.sendto)
        assert control.save(state, self.wanted(state), reg) == []
        assert not paths.config_path().exists() and not paths.state_dir().exists()

    def test_all_of_it_and_back(self, reg: MemoryRegistry) -> None:
        clean = self.everything(reg)
        state = control.read(None, reg)
        done = control.save(
            state,
            self.wanted(
                state,
                settings={"quick_title": "Mine", "clear_secrets_after": 30},
                shown={"password": False, "@compress": False},
                hotkeys={"uuid": "Ctrl+Alt+U", "timestamp": "Ctrl+Alt+T"},
                menu=True,
                install_hotkeys=True,
            ),
            reg,
        )
        assert done == ["Settings saved.", "Explorer menu updated.", "Keyboard shortcuts updated."]
        state = control.read(None, reg)
        assert state.menu and state.hotkeys and state.config.settings.quick_title == "Mine"
        assert menu.in_sync(reg, menu.build_plan(state.config))
        assert {p.name for p in hotkeys.folder().iterdir()} == {"UUID.lnk", "Timestamp.lnk"}
        off = {ref for ref, entry, _on in model.refs(state.config) if not entry.enabled}
        assert off == {"password", "@compress"}
        assert "# A second menu for small actions" in paths.config_path().read_text("utf-8")

        done = control.save(state, self.wanted(state, menu=False, install_hotkeys=False), reg)
        assert done == ["Explorer menu removed.", "Keyboard shortcuts removed."]
        assert cli.main(["config", "restore"]) == 0
        assert self.everything(reg) == clean

    def test_send_to(self, reg: MemoryRegistry) -> None:
        paths.config_path().write_text("[[sendto]]\nname = 'Zip'\ncommand = 'zip'\n", "utf-8")
        state = control.read(None, reg)
        assert control.save(state, self.wanted(state, sendto=True), reg) == ["Send To updated."]
        state = control.read(None, reg)
        assert state.sendto
        done = control.save(state, self.wanted(state, shown={"sendto-zip": False}), reg)
        assert done == ["Settings saved.", "Send To updated."]
        assert list(sendto.sendto_dir().iterdir()) == []

    @pytest.mark.parametrize("broken", ["", "menu", "hotkeys"])
    def test_undo(self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
        clean = self.everything(reg)
        state = control.read(None, reg)
        assert control.previous(state) is None
        wanted = self.wanted(state, shown={"password": False}, menu=True, install_hotkeys=True)
        control.save(state, wanted, reg)
        full, state = self.everything(reg), control.read(None, reg)

        def names(everything: Any) -> object:  # a shortcut holds the time it was made
            files, links, *rest = everything
            return files, [sorted(folder) for folder in links], rest

        def fail(*_args: object, **_kwargs: object) -> None:
            raise CommandError("it broke")

        if broken:
            # The menu goes first, so when the shortcuts fail it has to come back.
            monkeypatch.setattr(*((menu, "uninstall") if broken == "menu" else
                                  (hotkeys, "remove")), fail)  # fmt: skip
            with pytest.raises(CommandError, match="Nothing was changed"):
                control.undo(state, reg)
            assert self.everything(reg) == full
            return
        control.undo(state, reg)
        assert self.everything(reg) == clean
        control.undo(control.read(None, reg), reg)
        assert names(self.everything(reg)) == names(full), "undoing the undo"

    def test_undo_of_what_is_installed_only(self, reg: MemoryRegistry) -> None:
        state = control.read(None, reg)
        control.save(state, self.wanted(state, menu=True), reg)
        assert menu.owned_keys(reg)
        control.undo(control.read(None, reg), reg)
        assert not menu.owned_keys(reg)
        model.set_enabled(None, ["rename"], False)
        with pytest.raises(CommandError, match="changed somewhere else"):
            control.undo(state, reg)

    @pytest.mark.parametrize("before", ["clean", "installed"])
    @pytest.mark.parametrize("broken", ["state", "menu", "hotkeys", "sendto"])
    def test_any_failure_leaves_everything_as_it_was(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch, before: str, broken: str
    ) -> None:
        if before == "installed":
            paths.config_path().write_text(
                model.default_text() + "\n[[sendto]]\nname = 'Zip'\ncommand = 'zip'\n", "utf-8"
            )
            state = control.read(None, reg)
            control.save(
                state, self.wanted(state, menu=True, install_hotkeys=True, sendto=True), reg
            )
        state, start = control.read(None, reg), self.everything(reg)
        assert before == "clean" or (state.menu and state.hotkeys and state.sendto)

        def fail(*_args: object, **_kwargs: object) -> None:
            raise CommandError("it broke")

        if broken == "state":
            real, target = saved.replace, model.state_path(state.path)
            calls: list[int] = []

            def replace(path: Path, data: bytes | None) -> None:
                if path == target:
                    calls.append(1)
                    if len(calls) == 1:
                        raise OSError(5, "it broke")
                real(path, data)

            monkeypatch.setattr(saved, "replace", replace)
        elif broken == "menu":
            monkeypatch.setattr(menu, "install", fail)
        elif broken == "hotkeys":
            monkeypatch.setattr(hotkeys, "sync", fail)
        else:
            monkeypatch.setattr(sendto, "remove", fail)
            monkeypatch.setattr(sendto, "sync", fail)
            if before == "clean":
                return  # nothing to do for Send To, so nothing can fail
        wanted = self.wanted(
            state,
            settings={"menu_title": "New"},
            shown={"uuid": False},
            hotkeys={"timestamp": "Ctrl+Alt+T"},
            menu=True,
            install_hotkeys=True,
            sendto=before == "clean",
        )
        with pytest.raises(CommandError, match=r"Nothing was changed: .*it broke"):
            control.save(state, wanted, reg)
        assert self.everything(reg) == start

    @pytest.mark.parametrize(
        ("changes", "message"),
        [
            ({"settings": {"workers": 9999}}, "between 0 and 256"),
            ({"settings": {"menu_title": " "}}, "must not be empty"),
            ({"hotkeys": {"rename": "Ctrl+Alt+R"}}, "works on selected files"),
        ],
    )
    def test_wrong_values_are_found_before_anything_changes(
        self, reg: MemoryRegistry, changes: dict[str, Any], message: str
    ) -> None:
        state, start = control.read(None, reg), self.everything(reg)
        with pytest.raises(ConfigError, match=message):
            control.save(state, self.wanted(state, menu=True, **changes), reg)
        assert self.everything(reg) == start and not backup.backups_dir().exists()

    def test_a_change_made_elsewhere_is_not_overwritten(self, reg: MemoryRegistry) -> None:
        state = control.read(None, reg)
        model.set_enabled(None, ["rename"], False)
        with pytest.raises(CommandError, match="changed somewhere else"):
            control.save(state, self.wanted(state, settings={"workers": 2}), reg)
        assert not paths.config_path().exists() and model.read_disabled(None) == {"rename"}

    def test_the_files_own_spelling_is_used(self, reg: MemoryRegistry) -> None:
        paths.config_path().write_text(
            "[settings]\nmenu-title = 'A'\n[hotkeys]\nUUID = 'ctrl+alt+u'\n"
            "[[quick]]\ncommand = 'uuid'\n[[quick]]\ncommand = 'password'\nenabled = false\n",
            "utf-8",
        )
        state = control.read(None, reg)
        keys = {"uuid": "Alt+Shift+U"}
        control.save(state, self.wanted(state, settings={"menu_title": "B"}, hotkeys=keys), reg)
        text = paths.config_path().read_text("utf-8")
        assert 'menu-title = "B"' in text and 'UUID = "Alt+Shift+U"' in text
        assert "menu_title" not in text and "\nuuid" not in text
        state = control.read(None, reg)
        with pytest.raises(ConfigError, match="enabled = false"):
            control.save(state, self.wanted(state, shown={"password": True}), reg)


# -------------------------------------------------------------------- window


def on_hidden_desktop(code: str) -> str:
    """Run code whose windows appear on a desktop of their own, which is never shown."""
    prelude = """
        import ctypes, os, sys
        from ctypes import wintypes as wt
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.CreateDesktopW.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
                                          wt.DWORD, ctypes.c_void_p]
        user32.CreateDesktopW.restype = wt.HANDLE
        user32.SetThreadDesktop.argtypes = [wt.HANDLE]
        desktop = user32.CreateDesktopW(f"menuforge-{os.getpid()}", None, None, 0, 0x1FF, None)
        if not desktop or not user32.SetThreadDesktop(desktop):
            sys.exit("no desktop of our own")
        from menuforge.core import lock, winapi
        lock.NAMESPACE = f"MenuForge-test-{os.getpid()}"
        winapi.notify_shell_changed = lambda path=None: None
        winapi.notify_shortcut = lambda path, created: None
        winapi.hotkey_is_free, winapi.typed_with = lambda code: True, lambda code: ""
        from menuforge.shell import registry
        backend = registry.MemoryRegistry()
        registry.WinRegistry = lambda: backend
    """
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(prelude) + textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if "no desktop of our own" in done.stderr:
        pytest.skip(done.stderr.strip())
    assert done.returncode == 0, done.stderr
    return done.stdout


@windows
def test_window() -> None:
    sendto.sendto_dir().mkdir(parents=True)
    out = on_hidden_desktop("""
        import tkinter as tk
        from tkinter import messagebox
        from menuforge.shell import control, hotkeys, menu
        from menuforge.ui.settings import SettingsWindow
        errors, answers = [], []
        messagebox.showerror = lambda title, text, **k: errors.append(text)
        messagebox.showinfo = lambda title, text, **k: errors.append(text)
        messagebox.askyesnocancel = lambda *a, **k: answers.pop(0)
        root = tk.Tk(); root.withdraw()
        def pick(w, ref):
            row = next(row for row, (r, _e, _p) in w._rows.items() if r == ref)
            w.tree.see(row); w.tree.selection_set(row); w.window.update()
            return row

        w = SettingsWindow(root, None, None)
        w.window.update()
        assert w._collect() == w._before, "opening it is not a change"
        assert w.save() and w.status.get() == "Nothing to save."

        row = pick(w, "password")
        w.buttons['toggle'].invoke()
        assert w.tree.item(row, "text") == "\\u2610 Password"
        x, y, _w, height = w.tree.bbox(row, "#0")
        def element(at):
            return w.tree.identify_element(at, y + height // 2)
        left = next(at for at in range(x, 300) if element(at).endswith("text"))
        def click(at):
            w.tree.event_generate("<Button-1>", x=at, y=y + height // 2)
            w.window.update()
        click(left + 6); assert w._shown["password"], "one click on the box"
        click(left + 40); assert w._shown["password"], "but not on the name"
        w.toggle()
        inner = pick(w, "zip")
        pick(w, "@compress"); w.toggle()
        assert "off" in w.tree.item(inner, "tags"), "entries in a hidden submenu are greyed out"
        assert w.buttons["keys"].instate(["disabled"])
        pick(w, "rename"); assert w.buttons["keys"].instate(["disabled"])
        pick(w, "timestamp"); assert w.buttons["keys"].instate(["!disabled"])
        w.set_keys("timestamp", "ctrl+alt+u"); assert "already used" in errors.pop()
        w.set_keys("timestamp", "u"); assert "at least two" in errors.pop()
        w.set_keys("timestamp", "alt+ctrl+t"); assert w.hotkeys.get()
        w.menu.set(True)
        w._values["workers"].set("many")
        assert not w.save() and "workers" in errors.pop() and not menu.owned_keys(backend)
        w._values["workers"].set("3")
        assert w.save(), errors
        assert "Settings saved." in w.status.get() and "Explorer menu updated." in w.status.get()
        state = control.read(None, backend)
        assert state.menu and state.hotkeys and state.config.settings.workers == 3
        assert state.config.hotkeys == {"uuid": "Ctrl+Alt+U", "timestamp": "Ctrl+Alt+T"}
        w.check(); assert errors.pop() == "No problems found."

        w._values["workers"].set("5")
        answers[:] = [None]; w.close(); assert w.window.winfo_exists(), "cancel keeps it open"
        answers[:] = [False]; w.close(); assert not w.window.winfo_exists()
        assert control.read(None, backend).config.settings.workers == 3

        # The way it is opened for real: from a command on a worker thread.
        import threading
        from menuforge.core.context import Context
        from menuforge.core.registry import registry as commands
        from menuforge.ui.lazy import LazyUI
        import menuforge.ui.settings as module
        seen = []
        class Auto(SettingsWindow):
            def __init__(self, *args):
                super().__init__(*args)
                self.window.after(100, lambda: (seen.append(threading.get_ident()), self.close()))
        module.SettingsWindow = Auto
        root.destroy()
        ui = LazyUI()
        ctx = Context([], prompter=ui)
        ui.run_with_progress("t", lambda: commands.get("settings")().execute(ctx, None),
                             ctx.cancel, ctx.report)
        ui.close()
        assert seen == [threading.get_ident()] and not errors
        print("checked")
    """)
    assert out.strip() == "checked"
    assert os.environ["MENUFORGE_HOME"] in str(paths.config_path()) and paths.config_path().exists()


@windows
def test_window_edits_entries() -> None:
    out = on_hidden_desktop("""
        import tkinter as tk
        from tkinter import messagebox
        from menuforge.config import model
        from menuforge.shell import control
        from menuforge.ui.settings import SettingsWindow
        errors, asked = [], []
        messagebox.showerror = lambda title, text, **k: errors.append(text)
        messagebox.askyesno = lambda title, text, **k: asked.append(text) or True
        root = tk.Tk(); root.withdraw()
        w = SettingsWindow(root, None, None)
        def pick(ref):
            row = next(row for row, r in w._rows.items() if r.ref == ref)
            w.tree.see(row); w.tree.selection_set(row); w.window.update()
        def ids():
            return [r.entry.id for r in w._rows.values()]

        # add
        w.add(); d = w.dialog; d.window.update()
        d.accept(); assert errors.pop() and d.window.winfo_exists(), "an error keeps it open"
        d.title.set("Git status"); d.line.set("git status {bad}"); d.accept()
        assert "bad" in errors.pop() and "git-status" not in ids()
        d.line.set("git status"); d.flags["keep_open"].set(True)
        d.shown["background"].set(True); d.submenu.set("Git"); d.accept()
        assert not errors and not d.window.winfo_exists() and "git-status" in ids()
        assert w._current().entry.id == "git-status", "the new entry is selected"

        # change, hide, move
        w.edit(); d = w.dialog
        assert d.line.get() == "git status" and d.flags["keep_open"].get()
        d.title.set("State"); d.accept(); assert not errors
        pick("git-status"); w.toggle(); assert not w._shown["git-status"]
        order = ids(); pick("uuid"); w.move(1); assert ids() != order and not errors
        assert w._keys["uuid"] == "Ctrl+Alt+U"
        assert w.save(), errors
        config = control.read(None, control_backend := backend).config
        entry = next(e for e in config.entries() if e.id == "git-status")
        assert entry.title == "State" and not entry.enabled, "hidden, but kept"
        assert entry.options == {"program": "git", "args": ["status"], "keep_open": True}

        # tick again, then delete (its submenu goes with it)
        pick("git-status"); w.toggle(); assert w.save() and not errors
        assert next(e for e in control.read(None, backend).config.entries()
                    if e.id == "git-status").enabled
        pick("git-status"); w.delete(); assert "Git" in asked.pop()
        assert w.save() and "git-status" not in ids() and "git" not in ids(), errors
        print("checked")
    """)
    assert out.strip() == "checked"


def test_settings_needs_somebody_to_show_it_to(
    run: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("settings", [], dry_run=True).report.counts == {"planned": 1}
    with pytest.raises(CommandError, match="opens a window"):
        run("settings", [])


@windows
def test_choosing_a_menu() -> None:
    sendto.sendto_dir().mkdir(parents=True)
    out = on_hidden_desktop("""
        import tkinter as tk
        from tkinter import messagebox
        from menuforge.config import model
        from menuforge.core import paths
        from menuforge.shell import control
        from menuforge.ui.settings import SettingsWindow
        errors = []
        messagebox.showerror = lambda title, text, **k: errors.append(text)
        root = tk.Tk(); root.withdraw()
        w = SettingsWindow(root, None, None)
        def shown():
            config = control.read(None, backend).config
            return {e.id for _r, e, on in model.refs(config) if on and e.command}
        short = shown()
        w._values["token_bytes"].set("12")
        w.buttons["full"].invoke()
        assert "with new entries" in w.status.get() and not paths.config_path().exists(), errors
        assert w.save(), errors
        full = shown()
        assert "token-hex" in full and short < full
        assert control.read(None, backend).config.settings.token_bytes == 12
        w.buttons["short"].invoke(); assert w.save(), errors
        assert shown() == short
        w.buttons["full"].invoke(); assert "new entries" not in w.status.get()
        assert w.save() and shown() == full and not errors
        w.window.update()
        assert w.window.winfo_reqheight() <= 720, w.window.winfo_reqheight()
        print("checked")
    """)
    assert out.strip() == "checked"
