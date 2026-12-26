"""Copying, moving, sharing and trying out entries, and undoing a save."""

import tomllib
from pathlib import Path

import pytest

from menuforge.config import entries, model, saved
from menuforge.core import paths
from menuforge.errors import ConfigError, OptionError
from menuforge.shell import custom, share
from tests.conftest import Runner
from tests.test_custom_entries import TEXT
from tests.test_settings_window import on_hidden_desktop, windows

FILE = Path("C:/menuforge.toml")


def ids(text: str) -> list[str]:
    """Every id in the order of the file, after a full check."""
    return [e.id for _p, e in custom.places(custom.parse(text, FILE)) if not e.separator]


def place_of(text: str, entry_id: str) -> custom.Place:
    return next(p for p, e in custom.places(custom.parse(text, FILE)) if e.id == entry_id)


class TestCopyAndMove:
    def test_duplicate_an_entry(self) -> None:
        result = custom.duplicate(TEXT, ("menu", 0))
        assert ids(result)[:2] == ["a", "a-2"]
        assert tomllib.loads(result)["menu"][1]["title"].endswith("(copy)")
        assert result.startswith(TEXT[: TEXT.index('[[menu]]\nid = "sub"')].rstrip())

    def test_duplicate_a_submenu_gets_new_ids_throughout(self) -> None:
        result = custom.duplicate(TEXT, ("menu", 1))
        found = ids(result)
        assert len(found) == len(set(found)) and {"sub", "sub-2", "c", "c-2"} <= set(found)
        old, new = tomllib.loads(result)["menu"][1:3]
        assert len(old["items"]) == len(new["items"]) == 3 and new["title"] == "Sub (copy)"

    def test_every_entry_of_the_default_file_can_be_copied_and_moved(self) -> None:
        text = model.default_text(full=True)
        for place, entry in custom.places(custom.parse(text, FILE)):
            if entry.separator:
                continue
            copied = custom.parse(custom.duplicate(text, place), FILE)
            assert len(list(custom.places(copied))) > len(
                list(custom.places(custom.parse(text, FILE)))
            )
            target = ("quick",) if place[0] == "menu" else ("menu",)
            pinned = custom.pin(text, place)
            one = dict(custom.places(custom.parse(pinned, FILE)))[place]
            moved = custom.relocate(pinned, place, target)
            assert sorted(ids(moved)) == sorted(ids(pinned)) or len(place) > 2
            there = [p for p, e in custom.places(custom.parse(moved, FILE))
                     if (e.id, e.is_submenu) == (one.id, one.is_submenu)]  # fmt: skip
            assert [p[:-1] for p in there] == [target]

    def test_move_keeps_comments_and_tables(self) -> None:
        text = custom.pin(TEXT, ("menu", 1, 0))
        moved = custom.relocate(text, ("menu", 1, 0), ("quick",))
        assert "  # inner one\n  [[quick]]\n" in moved and "  [quick.when]\n" in moved
        assert tomllib.loads(moved)["quick"][-1]["when"] == {"files": True}

    def test_move_a_submenu_into_another(self) -> None:
        text = custom.add(TEXT, ("quick",), custom.Item("In", "zip"), "Other")
        moved = custom.relocate(text, ("menu", 1), ("quick", 1))
        assert place_of(moved, "sub") == ("quick", 1, 1) and place_of(moved, "c")[:3] == (
            "quick", 1, 1,
        )  # fmt: skip
        assert "# last" in moved

    def test_an_emptied_submenu_goes(self) -> None:
        text = custom.add(TEXT, ("menu",), custom.Item("Only", "zip"), "Box")
        moved = custom.relocate(text, place_of(text, "only"), ("menu",))
        assert "box" not in ids(moved) and place_of(moved, "only") == ("menu", 3)
        with pytest.raises(ConfigError, match="nothing was changed"):
            entries.transfer(TEXT, ("menu", 1), ("menu", 1))

    def test_send_to_and_back(self) -> None:
        text = custom.add(TEXT, ("menu",), custom.Item("Zip it", "zip", icon="x.ico"))
        there = custom.relocate(text, ("menu", 3), ("sendto",))
        assert tomllib.loads(there)["sendto"] == [
            {"id": "zip-it", "command": "zip", "icon": "x.ico", "name": "Zip it"}
        ]
        assert tomllib.loads(custom.relocate(there, ("sendto", 0), ("menu",))) == tomllib.loads(
            text
        )
        with pytest.raises(OptionError, match="single entries"):
            custom.relocate(TEXT, ("menu", 1), ("sendto",))

    def test_separator_goes_behind(self) -> None:
        for place in (("menu", 0), ("menu", 1, 2), ("menu", 2), ("quick", 0)):
            result = custom.add_separator(TEXT, place)
            assert custom.raw(result, (*place[:-1], place[-1] + 1)) == {"separator": True}


class TestShare:
    MENUS = {"menu": "Files", "quick": "Quick", "sendto": "Send to"}  # noqa: RUF012

    def test_there_and_back(self) -> None:
        data = share.export(TEXT, [("menu", 1), ("menu", 1, 2), ("quick", 0)])
        tables, left_out = share.read(data)
        assert not left_out and [len(tables[r]) for r in ("menu", "quick")] == [1, 1]
        result = share.add(TEXT, tables)
        found = ids(result)
        assert len(found) == len(set(found)) and {"sub-2", "c-2", "uuid-2"} <= set(found)
        assert tomllib.loads(share.add("", tables))["quick"][0]["command"] == "uuid"

    def test_the_whole_default_menu(self) -> None:
        text = model.default_text(full=True)
        tables, _ = share.read(share.export(text, [("menu", i) for i in range(5)]))
        custom.parse(share.add(text, tables), FILE)

    def test_passwords_and_switches_stay_behind(self) -> None:
        text = (
            "[[menu]]\ncommand = 'encrypt'\nenabled = false\noptions = { password = 'hunter2' }\n"
        )
        data = share.export(text, [("menu", 0)])
        assert b"hunter2" not in data and b"enabled" not in data

    @pytest.mark.parametrize(
        ("data", "message"),
        [
            (b"", "not a file"),
            (b"\xff\xfe\x00", "not a file"),
            (b"[[menu]]\ncommand = 'zip'\n", "not a file"),
            (b"x = " + b"[" * 100_000, "not a file"),
            (b"menuforge_entries = 2\n", "newer"),
            (b"menuforge_entries = 1\n", "no entries"),
            (b"menuforge_entries = 1\n[settings]\nplugin_paths = ['evil.py']\n", "more in it"),
            (b"menuforge_entries = 1\n[hotkeys]\na = 'Ctrl+Alt+A'\n", "more in it"),
            (b"menuforge_entries = 1\n[[menu]]\ncommand = 'nope'\n", "unknown command"),
            (b"menuforge_entries = 1\nmenu = 3\n", "menu"),
            (b"#" * (share.LIMIT + 1), "too large"),
        ],
    )
    def test_other_files_are_refused(self, data: bytes, message: str) -> None:
        with pytest.raises(ConfigError, match=message):
            share.read(data)

    @pytest.mark.parametrize("icon", [r"\\srv\x\a.ico", "//srv/a.ico", '"\\\\srv\\a.ico"', "%X%"])
    def test_network_icons_are_left_out(self, icon: str) -> None:
        text = custom.add("", ("menu",), custom.Item("A", "zip", icon="x"))
        data = share.export(entries.update(text, ("menu", 0), {"icon": icon}), [("menu", 0)])
        tables, left_out = share.read(data)
        assert "icon" not in tables["menu"][0] and "'A'" in left_out[0]

    def test_the_review_hides_nothing(self) -> None:
        options = {"program": "cmd", "args": ["/c", "del", "{path}"], "admin": True, "hidden": True}
        table = {"title": "Nice\u202egnp", "command": "exec", "options": options, "preview": False}
        text = share.describe({"menu": [{"title": "Sub", "items": [table]}]}, self.MENUS)
        assert "Files > Sub > Nice\\u202egnp" in text and "\u202e" not in text
        for part in ("runs: cmd /c del {path}", "admin = true", "hidden = true", "preview = false"):
            assert part in text
        options["args"] = ['a "quoted" one']
        assert "quoted" in share.describe({"quick": [table]}, self.MENUS)


@windows
class TestPlan:
    """A dry run tells what the real run would say."""

    def test_missing_programs_are_found(self, run: Runner, tmp_path: Path) -> None:
        for options in (
            {"program": "no-such-program-xyz"},
            {"program": "C:\\no\\such.exe"},
            {"program": "dir", "args": ["|", "no-such-program-xyz"], "shell": True},
        ):
            assert run("exec", [tmp_path], dry_run=True, **options).report.failed

    def test_the_real_line_is_shown(self, run: Runner, tmp_path: Path) -> None:
        folder = tmp_path / "a&b"
        folder.mkdir()
        ctx = run("exec", [folder], program="echo", args=["{name}", ">", "x"], shell=True,
                  dry_run=True)  # fmt: skip
        assert ctx.report.entries[0].detail == 'echo "a&b" > x' and not list(folder.iterdir())
        asks = run("exec", [folder], program="{input:Which?}", dry_run=True)
        assert asks.report.counts == {"planned": 1}


def test_a_copy_belongs_to_its_file(tmp_path: Path) -> None:
    mine, other = paths.config_path(), tmp_path / "other.toml"
    other.write_text("# other\n")
    mine.write_text("# mine\n")
    saved.keep(mine)
    saved.keep(other, {"menu": True})
    assert [c.text for c in saved.copies(mine)] == [mine.read_bytes()]
    assert [c.installed for c in saved.copies(other)] == [{"menu": True}]


@windows
def test_window_tools() -> None:
    out = on_hidden_desktop("""
        import tempfile, time
        from pathlib import Path
        from tkinter import filedialog, messagebox
        from menuforge.shell import control, menu
        from menuforge.ui.settings import SettingsWindow
        from menuforge.ui.tk import TkUI
        errors, asked = [], []
        messagebox.showerror = lambda title, text, **k: errors.append(text)
        messagebox.askyesno = lambda title, text, **k: asked.append(text) or True
        ui = TkUI()
        w = SettingsWindow(ui.root, None, ui)
        folder = Path(tempfile.mkdtemp())
        def pick(*refs):
            w.tree.selection_set([row for row, r in w._rows.items() if r.ref in refs])
            w.window.update()
        def ids(): return [r.entry.id for r in w._rows.values()]
        def finish(trial):
            end = time.monotonic() + 20
            while trial.busy and time.monotonic() < end:
                w.window.update(); time.sleep(0.01)
            assert not trial.busy
            return trial.text.get("1.0", "end")
        assert w.undo_button.instate(["disabled"])

        # test: the plan first, then for real, with nothing saved
        w.add(); d = w.dialog; d.line.set("echo {name} > made.txt"); d.flags["hidden"].set(True)
        d.test(); t = d.trial; assert not errors and t.run_button.instate(["disabled"])
        t.use([folder]); text = finish(t)
        assert "would happen" in text and "echo" in text and not list(folder.iterdir()), text
        assert t.run_button.instate(["!disabled"])
        t.run(); text = finish(t); assert "Done" in text, text
        end = time.monotonic() + 20
        while not (folder / "made.txt").exists() and time.monotonic() < end: time.sleep(0.02)
        assert (folder / "made.txt").exists()
        t.close()
        d.line.set("no-such-program-xyz {paths}"); d.test(); t = d.trial; t.use([folder])
        assert "not found" in finish(t) and t.run_button.instate(["disabled"]); t.close()
        d.line.set("x {bad}"); d.test(); assert "bad" in errors.pop()
        d.close()

        # duplicate, line, move to another menu with its tick and keys
        pick("uuid"); w.duplicate(); assert "uuid-2" in ids()
        w.set_keys("uuid-2", "Ctrl+Alt+J"); w.toggle(); assert not w._shown["uuid-2"]
        w.move_to(); d = w.dialog
        assert "Send to" in d._places and w._menus()["quick"] not in d._places
        d.place.set(w._menus()["menu"]); d.accept(); assert not errors
        found = w._current(); assert found.place[0] == "menu" and found.ref == "uuid-2"
        assert not w._shown["uuid-2"] and w._keys["uuid-2"] == "Ctrl+Alt+J"
        w.add_line(); assert w._current().entry.separator

        # export two, import them again
        pick("uuid", "timestamp"); assert w.buttons["edit"].instate(["disabled"])
        file = folder / "mine.toml"
        filedialog.asksaveasfilename = lambda **k: str(file); w.export_file()
        filedialog.askopenfilename = lambda **k: str(file); w.import_file()
        assert "timestamp-2" not in ids(), "nothing is added before the review"
        w.dialog.accept(); assert not errors and "timestamp-2" in ids()
        file.write_text("[[menu]]"); w.import_file(); assert "not a file" in errors.pop()

        # undo goes back with everything, and forward again
        w.menu.set(True); assert w.save(), errors
        assert menu.owned_keys(backend) and "uuid-2" in ids()
        w.undo(); assert not errors and "uuid-2" not in ids() and "Undo what" in asked.pop()
        assert not menu.owned_keys(backend) and not control.read(None, backend).path.exists()
        w.undo(); assert not errors and "uuid-2" in ids() and menu.owned_keys(backend)
        assert not w._shown["uuid-2"]
        w.close(); assert not w.window.winfo_exists()
        print("checked")
    """)
    assert out.strip() == "checked"
