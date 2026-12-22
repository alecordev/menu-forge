"""The windows a click opens, on a desktop of their own that is never shown: the option form,
the preview that has to be approved, progress, and the rest of the settings window."""

from tests.test_settings_window import on_hidden_desktop, windows

pytestmark = windows


def test_forms_and_questions() -> None:
    out = on_hidden_desktop("""
        import tkinter as tk
        from tkinter import filedialog, messagebox, simpledialog, ttk
        from menuforge.core.options import schema
        from menuforge.core.registry import registry
        from menuforge.errors import Cancelled
        from menuforge.ui.tk import TkUI
        ui = TkUI()
        def top(): return [w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel"][-1]
        def inside(w, kind):
            found = [w] if isinstance(w, kind) and type(w) is kind else []
            return found + [f for c in w.winfo_children() for f in inside(c, kind)]
        def then(act): ui.root.after(50, lambda: act(top()))
        def button(w, text): return next(b for b in inside(w, ttk.Button) if b["text"] == text)

        # every kind of option, for the commands that have the most varied ones
        for name in ("find-replace", "attrib", "touch", "copy-to", "encrypt", "convert-image"):
            specs = schema(registry.get(name).Options)
            then(lambda w: button(w, "OK").invoke())
            values = ui.form(name, specs, {"find": "needle", "include": ["*.a", "*.b"]})
            assert set(values) == {s.name for s in specs}, name
            if name == "find-replace":
                assert values["find"] == "needle" and values["include"] == "*.a;*.b"
                assert values["regex"] is False
            if name == "attrib":
                assert values["readonly"] is None, "unchanged is neither yes nor no"
        specs = schema(registry.get("encrypt").Options)
        def hidden(w):
            assert [e["show"] for e in inside(w, ttk.Entry)].count("*") == 1, "the password"
            button(w, "Cancel").invoke()
        then(hidden); assert ui.form("x", specs, {}) is None, "cancel gives nothing"
        def choose(w):
            box = inside(w, ttk.Combobox)[0]; box.set("yes"); w.event_generate("<Return>")
        def pick_yes(w):
            w.focus_force(); w.update(); choose(w)
        then(lambda w: (inside(w, ttk.Combobox)[0].set("yes"), button(w, "OK").invoke()))
        assert ui.form("x", schema(registry.get("attrib").Options), {})["readonly"] == "yes"
        filedialog.askdirectory = lambda **k: "C:/chosen"
        filedialog.askopenfilename = lambda **k: "C:/file"
        then(lambda w: (button(w, "Browse...").invoke(), button(w, "OK").invoke()))
        assert ui.form("x", schema(registry.get("copy-to").Options), {})["to"] == "C:/chosen"

        # questions: closing a dialog is not an answer
        messagebox.askyesno = lambda *a, **k: k["default"] == "yes"
        assert ui.confirm("?") is False and ui.confirm("?", default=True) is True
        simpledialog.askstring = lambda *a, **k: k["show"] + k["initialvalue"]
        assert ui.input("?", default="d") == "d" and ui.input("?", secret=True) == "*"
        assert ui.pick_file("?") == "C:/file" and ui.pick_folder("?") == "C:/chosen"
        simpledialog.askstring = lambda *a, **k: None
        filedialog.asksaveasfilename = lambda **k: ""
        for ask in (lambda: ui.input("?"), lambda: ui.pick_file("?", save=True)):
            try: ask()
            except Cancelled: pass
            else: raise AssertionError("not cancelled")
        said = []
        messagebox.showinfo = lambda *a, **k: said.append(("info", *a))
        messagebox.showerror = lambda *a, **k: said.append(("error", *a))
        ui.message("t", "one"); ui.message("t", "two", error=True)
        assert [(s[0], s[2]) for s in said] == [("info", "one"), ("error", "two")]
        ui.close(); print("checked")
    """)
    assert out.strip() == "checked"


def test_preview_is_only_approved_by_its_button() -> None:
    out = on_hidden_desktop("""
        from tkinter import scrolledtext, ttk
        from menuforge.core.context import Report
        from menuforge.ui.tk import TkUI
        ui = TkUI()
        def top(): return [w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel"][-1]
        def inside(w, kind):
            return [f for c in w.winfo_children()
                    for f in ([c] if isinstance(c, kind) else []) + inside(c, kind)]
        def button(w, text): return next(b for b in inside(w, ttk.Button) if b["text"] == text)
        report = Report(); report.add("delete", "a.txt", "", "planned")
        seen = []
        def then(act):
            def run():
                w = top(); seen.append(inside(w, scrolledtext.ScrolledText)[0].get("1.0", "end"))
                act(w)
            ui.root.after(50, run)
        then(lambda w: button(w, "Apply").invoke())
        assert ui.show_report("Preview", report, ask_apply=True) is True
        for close in (lambda w: button(w, "Cancel").invoke(), lambda w: w.destroy(),
                      lambda w: (w.focus_force(), w.update(), w.event_generate("<Escape>"))):
            then(close); assert ui.show_report("Preview", report, ask_apply=True) is False
        def plain(w):
            assert "Apply" not in [b["text"] for b in inside(w, ttk.Button)]
            button(w, "Close").invoke()
        then(plain); assert ui.show_report("Done", report) is False
        assert all("a.txt" in text and "1 planned" in text for text in seen) and len(seen) == 5
        ui.close(); print("checked")
    """)
    assert out.strip() == "checked"


def test_progress_and_questions_from_the_work() -> None:
    out = on_hidden_desktop("""
        import threading, time
        from tkinter import messagebox, ttk
        from menuforge.core.context import Report
        from menuforge.ui.tk import TkUI
        ui = TkUI(); main = threading.get_ident(); seen = {}
        cancel, report = threading.Event(), Report()
        def ask(*a, **k): seen["asked"] = threading.get_ident(); return True
        messagebox.askyesno = ask
        def work():
            seen["work"] = threading.get_ident()
            return ui.confirm("go on?")
        assert ui.run_with_progress("w", work, cancel, report) is True
        assert seen["asked"] == main != seen["work"], "windows belong to one thread"

        def failing(): raise ValueError("boom")
        try: ui.run_with_progress("w", failing, cancel, report)
        except ValueError as exc: assert str(exc) == "boom"
        else: raise AssertionError

        # long work shows a window whose button cancels it
        def look():
            tops = [w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel"]
            if not tops: ui.root.after(30, look); return
            frame = tops[-1].winfo_children()[0]
            next(b for b in frame.winfo_children() if isinstance(b, ttk.Button)).invoke()
        ui.root.after(30, look)
        assert ui.run_with_progress("w", lambda: cancel.wait(20), cancel, report) is True
        ui.root.update()
        assert not [w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel"]
        ui.close(); print("checked")
    """)
    assert out.strip() == "checked"


def test_rest_of_the_settings_window() -> None:
    out = on_hidden_desktop("""
        import tempfile, time
        from pathlib import Path
        from tkinter import filedialog, messagebox, simpledialog
        from menuforge.config import model
        from menuforge.shell import control, share
        from menuforge.ui.settings import SettingsWindow
        from menuforge.ui.tk import TkUI
        errors, asked, answer = [], [], [True]
        messagebox.showerror = lambda title, text, **k: errors.append(text)
        messagebox.showinfo = lambda title, text, **k: errors.append(text)
        messagebox.askyesno = lambda title, text, **k: asked.append(text) or answer[0]
        ui = TkUI(); w = SettingsWindow(ui.root, None, ui)
        folder = Path(tempfile.mkdtemp())
        def pick(ref):
            rows = [row for row, r in w._rows.items() if r.ref == ref]
            w.tree.see(rows[0]); w.tree.selection_set(rows[0]); w.window.update()
            return rows[0]
        def ids(): return [r.entry.id for r in w._rows.values()]
        def finish(t):
            end = time.monotonic() + 20
            while t.busy and time.monotonic() < end: w.window.update(); time.sleep(0.01)
            assert not t.busy; return t.text.get("1.0", "end")

        # nothing selected: nothing happens
        w.tree.selection_set(()); w.window.update()
        for act in (w.edit, w.delete, w.duplicate, w.add_line, w.move_to, w.toggle, w.ask_keys):
            act()
        w.move(1); w.open_file(); assert "no settings file yet" in errors.pop()

        # keys through the question, and taking them away
        row = pick("uuid")
        simpledialog.askstring = lambda *a, **k: "" if k["initialvalue"] else "ctrl+alt+k"
        w.ask_keys(); assert "uuid" not in w._keys
        w.ask_keys(); assert w._keys["uuid"] == "Ctrl+Alt+K"
        simpledialog.askstring = lambda *a, **k: None
        w.ask_keys(); assert w._keys["uuid"] == "Ctrl+Alt+K"

        # double-click on the name edits; on the title of a menu it folds
        class Click: pass
        def click(row, column):
            x, y, width, height = w.tree.bbox(row, column); c = Click()
            c.x, c.y = x + min(width - 5, 90), y + height // 2; return c
        assert w._double_click(click(row, "#0")) == "break"; d = w.dialog

        # another command: its own options, places and form
        d.what.set(next(k for k, v in d._commands.items() if v == "secret")); d._command_changed()
        ui.form = lambda title, specs, initial: {**initial, "bytes": "64"}
        d.ask_options(); assert d.item().options == {"bytes": 64}
        ui.form = lambda *a: {"bytes": "many"}; d.ask_options(); assert errors.pop()
        ui.form = lambda *a: None; d.ask_options(); assert d.item().options == {"bytes": 64}
        d.what.set(next(iter(d._commands))); d._command_changed()
        filedialog.askopenfilename = lambda **k: "C:/Program Files/x.exe"; d._browse()
        assert d.line.get() == '"C:\\\\Program Files\\\\x.exe" {paths}'
        filedialog.askopenfilename = lambda **k: ""; d._browse(); assert "x.exe" in d.line.get()
        d.close()

        # a submenu has a name and an icon only
        pick("@convert-copied-text"); w.edit(); d = w.dialog; assert not d._commands
        d.title.set(""); d.accept(); assert "name" in errors.pop()
        d.title.set("Convert"); d.accept()
        assert "Convert" in w.tree.item(w.tree.selection()[0], "text")
        answer[0] = False; w.delete(); assert "submenu" in asked[-1]
        assert "convert-copied-text" in ids()
        w.move_to(); assert "Send to" not in w.dialog._places; w.dialog.close()

        # testing a command that asks and changes files: seeing the plan is the confirmation
        victim = folder / "v.tmp"; victim.write_text("x")
        w.add(); d = w.dialog
        d.what.set(next(k for k, v in d._commands.items() if v == "delete-pattern"))
        d._command_changed()
        d._options = {"recycle": False}
        calls = []
        ui.form = lambda title, specs, initial: calls.append(specs) or {"patterns": "*.tmp"}
        d.test(); t = d.trial
        filedialog.askdirectory = lambda **k: str(folder); t._folder()
        text = finish(t); assert "v.tmp" in text and victim.exists() and calls, text
        t.run(); finish(t); assert not victim.exists()
        filedialog.askopenfilenames = lambda **k: (); t._files(); assert t.paths == [folder]
        ui.form = lambda *a: None; t.plan(); assert not t.busy
        ui.form = lambda *a: {"patterns": ""}; t.plan(); finish(t)
        assert t.run_button.instate(["disabled"]); t.close(); d.close()

        # other files chosen while the first plan is being made; closing while it works
        w.add(); d = w.dialog; d.line.set("cmd {path}"); d.test(); t = d.trial
        t.use([folder]); t.use([folder / "b"])
        assert "\\\\b" in finish(t) and t.paths == [folder / "b"]
        t.plan(); t.close()
        while t.busy: w.window.update()
        assert not t.window.winfo_exists()
        d.close()

        # files that are not what they should be, and places that cannot be written
        filedialog.askopenfilename = lambda **k: str(folder / "none.toml")
        w.import_file(); assert errors.pop()
        filedialog.askopenfilename = lambda **k: ""; w.import_file()
        pick("uuid")
        filedialog.asksaveasfilename = lambda **k: ""; w.export_file()
        filedialog.asksaveasfilename = lambda **k: str(folder); w.export_file()
        assert errors.pop()
        assert not list(folder.parent.glob(folder.name + "?*")), "nothing left behind"
        assert w.save(), errors
        filedialog.asksaveasfilename = lambda **k: str(w._state.path); w.export_file()
        assert "settings file itself" in errors.pop()
        assert b"[settings]" in w._state.path.read_bytes()
        import os; opened = []; os.startfile = opened.append; w.open_file(); assert opened
        text = share.export(w._draft, [("quick", 0)]).decode()
        text += 'icon = "\\\\\\\\\\\\\\\\srv\\\\\\\\a.ico"\\n'
        (folder / "icon.toml").write_text(text)
        filedialog.askopenfilename = lambda **k: str(folder / "icon.toml"); w.import_file()
        assert "Not added" in w.dialog.text.get("1.0", "end"), errors; w.dialog.close()

        # a problem is shown with its remedy, and a refused undo changes nothing
        w._values["workers"].set("7"); w.save(); answer[0] = False; w._values["workers"].set("x")
        w.undo(); assert "not saved are lost" in asked[-1]
        assert control.read(None, backend).config.settings.workers == 7
        w._values["workers"].set("7")
        w._state.path.write_text(w._state.path.read_text("utf-8") + "\\n# elsewhere\\n", "utf-8")
        answer[0] = True; w.undo(); assert "somewhere else" in errors.pop()
        print("checked")
    """)
    assert out.strip() == "checked"
