"""*Save as menu entry* in the dialog that asks for options."""

import tomllib
from pathlib import Path
from typing import Any

import pytest

from menuforge.config import model
from menuforge.core import lock, paths
from menuforge.errors import CommandError, OptionError
from menuforge.shell import control, custom, launcher, menu, sendto
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import names
from tests.fakes import FakeUI
from tests.test_settings_window import on_hidden_desktop, windows

OWN = """# mine
[[menu]]
id = "new"
title = "New folders"   # a comment
command = "new-folder"
icon = "shell32.dll,43"
preview = {preview}

[menu.when]
background = true

[[menu]]
id = "last"
command = "checksum"
"""


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
    sendto.sendto_dir().mkdir(parents=True)
    memory = MemoryRegistry()
    monkeypatch.setattr(shell_registry, "WinRegistry", lambda: memory)
    return memory


def write(text: str) -> Path:
    path = paths.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")
    return path


def preset(reg: MemoryRegistry, entry_id: str, name: str, answers: dict[str, Any]) -> str:
    entry = model.load(None).find(entry_id)
    assert entry is not None
    return control.save_preset(None, entry, name, answers, reg)


class TestAnswered:
    def test_what_was_asked_is_not_asked_again(self) -> None:
        answers = {"find": "a", "replace": "b", "regex": False, "ignore_case": True}
        found = custom.answered("find-replace", answers)
        assert found == answers
        entry = model.MenuEntry(command="find-replace", options=found)
        assert launcher.prepare(entry)[2] == []

    def test_empty_ones_that_are_needed_are_asked_again(self) -> None:
        for command, answers in (
            ("copy-to", {"to": ""}),
            ("delete-pattern", {"patterns": ""}),
            ("sync", {"to": ""}),
        ):
            found = custom.answered(command, answers)
            assert found == {}, command
            asked = launcher.prepare(model.MenuEntry(command=command, options=found))[2]
            assert set(answers) <= {spec.name for spec in asked}
        # Here empty is an answer: keep the format.
        found = custom.answered("convert-image", {"format": "", "width": "800", "height": "0"})
        assert found == {"format": "", "width": 800, "height": 0}

    def test_never_a_password(self) -> None:
        assert "pw" not in str(custom.answered("encrypt", {"password": "pw"}))

    def test_wrong_value(self) -> None:
        with pytest.raises(OptionError):
            custom.answered("convert-image", {"width": "wide"})


class TestSavePreset:
    @pytest.mark.parametrize("preview", [True, False])
    def test_behind_the_entry_with_the_rest_untouched(
        self, reg: MemoryRegistry, preview: bool
    ) -> None:
        path = write(OWN.replace("{preview}", str(preview).lower()))
        before = path.read_text("utf-8")
        said = preset(reg, "new", " Year folders ", {"names": "2026;2027"})
        assert "'Year folders' is saved" in said and "shell install" in said
        menu_now = tomllib.loads(path.read_text("utf-8"))["menu"]
        assert [e["id"] for e in menu_now] == ["new", "year-folders", "last"]
        made = menu_now[1]
        assert made["options"] == {"names": ["2026", "2027"]} and made["command"] == "new-folder"
        assert made["icon"] == "shell32.dll,43"
        assert model.load(None).menu[1].when == model.load(None).menu[0].when
        assert made.get("preview") == (True if preview else None), "never without a preview"
        after = path.read_text("utf-8").splitlines()
        assert [line for line in before.splitlines() if line not in after] == []
        assert menu.owned_keys(reg) == [], "a menu that is not installed stays that way"

    def test_first_file_and_installed_menu(self, reg: MemoryRegistry) -> None:
        assert not paths.config_path().exists()
        menu.install(model.load(None), reg)
        entry = next(e for _p, e in custom.places(model.load(None)) if e.command == "rename")
        said = preset(reg, entry.id, "Lower", {"rules": "lower"})
        assert "was not changed" not in said
        assert "Lower" in str(reg.__dict__)
        made = model.load(None).find("lower")
        assert made is not None and made.options == {"rules": ["lower"]}

    def test_same_name_twice_and_switched_off_entries(self, reg: MemoryRegistry) -> None:
        write(OWN.replace("{preview}", "true"))
        model.state_path(paths.config_path()).write_bytes(model.state_bytes({"last"}))
        for _ in range(2):
            preset(reg, "new", "Again", {"names": "x"})
        config = model.load(None)
        assert [e.id for e in config.menu] == ["new", "again-2", "again", "last"]
        assert [e.enabled for e in config.menu] == [True, True, True, False]

    def test_full_submenu(self, reg: MemoryRegistry) -> None:
        items = "".join(f'[[menu.items]]\nid = "e{n}"\ncommand = "new-folder"\n' for n in range(16))
        write(f'[[menu]]\nid = "sub"\ntitle = "Sub"\n{items}[[menu]]\ncommand = "zip"\n')
        preset(reg, "e3", "Mine", {"names": "x"})
        config = model.load(None)
        assert [e.id for e in config.menu] == ["sub", "mine", "zip"]
        assert len(config.menu[0].items) == 16

    def test_password_is_not_saved(self, reg: MemoryRegistry) -> None:
        write('[[menu]]\nid = "enc"\ncommand = "encrypt"\n')
        said = preset(reg, "enc", "Mine", {"password": "hunter2"})
        assert "password is not saved" in said and "hunter2" not in said
        for file in paths.config_path().parent.rglob("*"):
            assert not file.is_file() or b"hunter2" not in file.read_bytes()

    @pytest.mark.parametrize("name", ["", "  "])
    def test_no_name(self, reg: MemoryRegistry, name: str) -> None:
        path = write(OWN.replace("{preview}", "true"))
        before = path.read_bytes()
        with pytest.raises(OptionError, match="name"):
            preset(reg, "new", name, {"names": "x"})
        assert path.read_bytes() == before

    def test_reads_and_writes_under_one_lock(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = write(OWN.replace("{preview}", "true"))
        before = path.read_bytes()
        entry = model.load(None).find("new")
        assert entry is not None

        def busy() -> object:
            raise CommandError("busy")

        def unlocked(*_args: object) -> None:
            raise AssertionError("read without the lock")

        monkeypatch.setattr(lock, "settings", busy)
        monkeypatch.setattr(control, "read", unlocked)
        with pytest.raises(CommandError, match="busy"):
            control.save_preset(None, entry, "x", {"names": "x"}, reg)
        assert path.read_bytes() == before


class TestFromTheDialog:
    def test_saving_does_not_run_it(self, reg: MemoryRegistry, tree: Path) -> None:
        write(OWN.replace("{preview}", "true"))
        config = model.load(None)
        entry = config.find("new")
        assert entry is not None
        ui, before = FakeUI(forms=[None]), names(tree)
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert ui.save is not None
        assert "is saved" in ui.save("Two", {"names": "a;b"})
        assert names(tree) == before
        made = model.load(None).find("two")
        assert made is not None and made.options == {"names": ["a", "b"]}

    def test_nothing_to_save_when_only_a_password_is_asked(
        self, reg: MemoryRegistry, tree: Path
    ) -> None:
        write('[[menu]]\nid = "enc"\ncommand = "encrypt"\nask = ["password"]\n')
        config = model.load(None)
        entry = config.find("enc")
        assert entry is not None and all(s.secret for s in launcher.prepare(entry)[2])
        ui = FakeUI(forms=[None])
        launcher.run_entry(config, entry, [str(tree / "a.txt")], ui)
        assert len(ui.form_calls) == 1 and ui.save is None


@windows
def test_button() -> None:
    out = on_hidden_desktop("""
        from tkinter import messagebox, simpledialog, ttk
        from menuforge.core.options import schema
        from menuforge.core.registry import registry
        from menuforge.errors import OptionError
        from menuforge.ui.lazy import LazyUI
        from menuforge.ui.tk import TkUI
        real = TkUI(); ui = LazyUI(lambda: real)
        def top():
            return [w for w in real.root.winfo_children() if w.winfo_class() == "Toplevel"][-1]
        def inside(w, kind):
            return [f for c in w.winfo_children()
                    for f in ([c] if isinstance(c, kind) else []) + inside(c, kind)]
        def button(w, text):
            return next((b for b in inside(w, ttk.Button) if b["text"] == text), None)
        SAVE = "Save as menu entry..."
        specs = schema(registry.get("new-folder").Options)
        failed, saved, said, errors = [], [], [], []
        def then(act):
            def run():
                w = top()
                try: act(w)
                except BaseException as exc: failed.append(repr(exc))
                if w.winfo_exists(): w.destroy()
            real.root.after(50, run)
        def save(name, values):
            if name == "bad": raise OptionError("not possible")
            saved.append((name, values["names"])); return "kept"
        messagebox.showinfo = lambda *a, **k: said.append(a[1])
        messagebox.showerror = lambda *a, **k: errors.append(a[1])
        answers = iter(["Mine", None, "bad", "By key"])
        simpledialog.askstring = lambda *a, **k: next(answers)
        def use(w):
            for _ in range(3): button(w, SAVE).invoke()
            assert w.winfo_exists() and w.grab_current() == w, "the dialog stays"
            w.focus_force(); button(w, SAVE).focus_force(); w.update()
            button(w, SAVE).event_generate("<Return>"); w.update()
            assert w.winfo_exists(), "Enter on this button does not run the command"
            button(w, "OK").invoke()
        then(use)
        values = ui.form("New", specs, {"names": ["a", "b"]}, save)
        assert not failed, failed
        assert values["names"] == "a;b", values
        assert saved == [("Mine", "a;b"), ("By key", "a;b")], saved
        assert said == ["kept", "kept"] and errors == ["not possible"]
        def without(w): assert button(w, SAVE) is None
        then(without); ui.form("New", specs, {})
        assert not failed, failed
        ui.close(); print("checked")
    """)
    assert out.strip() == "checked"
