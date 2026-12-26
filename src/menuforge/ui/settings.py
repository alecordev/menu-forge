"""The settings window. What it reads and saves is in shell/control.py."""

import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import TYPE_CHECKING, Any, NamedTuple

from menuforge import APP_NAME
from menuforge.config import entries, model, saved
from menuforge.core import hotkey
from menuforge.core.options import OptionSpec, build, schema
from menuforge.core.registry import registry
from menuforge.errors import MenuForgeError, OptionError
from menuforge.shell import control, custom, hotkeys, presets, share
from menuforge.shell.registry import RegistryBackend
from menuforge.ui.dialogs import PlaceWindow, ReviewWindow
from menuforge.ui.entry import EntryWindow

if TYPE_CHECKING:
    from menuforge.ui.tk import TkUI

_ON, _OFF = "\u2611 ", "\u2610 "  # a ticked and an empty box
_LABELS = {
    "menu_title": "Title of the file menu",
    "quick_title": "Title of the quick menu",
    "workers": "Worker threads (0 = auto)",
    "submenu": "Group the file menu",
    "debounce_ms": "Selection wait (ms)",
    "preview_destructive": "Preview before deleting",
    "show_summary": "Always show results",
    "journal": "Record for undo",
    "journal_keep": "Undo steps to keep",
    "plugin_paths": "Plugins (separate with ;)",
    "clear_secrets_after": "Clear secrets after (s)",
    "token_bytes": "Token length (bytes)",
}


def _backend() -> RegistryBackend:
    from menuforge.shell.registry import WinRegistry

    return WinRegistry()


class Row(NamedTuple):
    ref: str  # as in model.refs; empty for a separator
    entry: model.MenuEntry
    place: custom.Place


class SettingsWindow:
    def __init__(self, root: tk.Misc, config: Path | None, ui: "TkUI") -> None:
        self._path, self._ui = config, ui
        self._backend = _backend()
        self._state = control.read(config, self._backend)
        registry.load_plugins(self._state.config.settings.plugin_paths)
        self.window = window = tk.Toplevel(root)
        window.title(f"{APP_NAME} settings")
        window.minsize(700, 500)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        self.tabs = ttk.Notebook(window)
        self.tabs.grid(sticky="nsew", padx=12, pady=(12, 6))
        self._values: dict[str, tk.Variable] = {}
        self._shown: dict[str, bool] = {}
        self._keys: dict[str, str] = {}
        self._rows: dict[str, Row] = {}
        self._build_menus()
        self._build_general()
        self._build_windows()
        self._build_footer()
        self._fill()
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _event: self.close())
        window.bind("<Control-s>", lambda _event: self.save())

    # -- layout ----------------------------------------------------------------

    def _tab(self, title: str, intro: str) -> ttk.Frame:
        frame = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(frame, text=title)
        ttk.Label(frame, text=intro, wraplength=560, justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10)
        )
        return frame

    def _build_menus(self) -> None:
        frame = self._tab(
            "Menu entries",
            "Tick what the menus should show. What you untick stays here, so you can tick it again "
            "later. Double-click an entry to edit it.",
        )
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        self.tree = ttk.Treeview(frame, columns=("keys",), height=14, selectmode="extended")
        self.tree.heading("#0", text="Entry", anchor="w")
        self.tree.heading("keys", text="Keyboard shortcut", anchor="w")
        self.tree.column("#0", width=380)
        self.tree.column("keys", width=150, stretch=False)
        self.tree.tag_configure("off", foreground="#767676")
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        bar.grid(row=1, column=1, sticky="ns")
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<Double-1>", self._double_click)
        self.tree.bind("<space>", lambda _event: self.toggle())
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._selected())
        self.buttons: dict[str, ttk.Button] = {}
        rows: tuple[tuple[tuple[str, str, Callable[[], None]], ...], ...] = (
            (
                ("add", "Add...", self.add),
                ("edit", "Edit...", self.edit),
                ("duplicate", "Duplicate", self.duplicate),
                ("delete", "Delete", self.delete),
                ("toggle", "Show or hide", self.toggle),
                ("keys", "Keyboard shortcut...", self.ask_keys),
            ),
            (
                ("up", "Move up", lambda: self.move(-1)),
                ("down", "Move down", lambda: self.move(1)),
                ("to", "Move to...", self.move_to),
                ("line", "Add line", self.add_line),
                ("import", "Import...", self.import_file),
                ("export", "Export...", self.export_file),
            ),
            (
                ("full", "Show full menu", lambda: self.use_menu(full=True)),
                ("short", "Show short menu", lambda: self.use_menu(full=False)),
            ),
        )
        for at, row in enumerate(rows, start=2):
            line = ttk.Frame(frame)
            line.grid(row=at, column=0, columnspan=2, sticky="w", pady=(8 if at == 2 else 4, 0))
            for name, text, action in row:
                self.buttons[name] = ttk.Button(line, text=text, command=action)
                self.buttons[name].pack(side="left", padx=(0, 6))

    def _build_general(self) -> None:
        frame = self._tab("General", "Point at a setting to see what it does.")
        frame.columnconfigure(1, weight=1)
        hint = tk.StringVar()
        row = 0
        for row, spec in enumerate(schema(model.Settings), start=1):
            label = _LABELS.get(spec.name, spec.name.replace("_", " ").capitalize())
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=2)
            field = self._field(frame, spec)
            field.grid(row=row, column=1, sticky="ew", padx=(12, 0), pady=2)
            for event in ("<Enter>", "<FocusIn>"):
                field.bind(event, lambda _event, text=spec.help: hint.set(text))
        ttk.Label(frame, textvariable=hint, wraplength=560, foreground="#555555").grid(
            row=row + 1, column=0, columnspan=2, sticky="w", pady=(10, 0)
        )

    def _field(self, frame: ttk.Frame, spec: OptionSpec) -> ttk.Widget:
        if spec.type is bool:
            ticked = tk.BooleanVar(frame)
            self._values[spec.name] = ticked
            return ttk.Checkbutton(frame, variable=ticked)
        text = tk.StringVar(frame)
        self._values[spec.name] = text
        if spec.choices:
            return ttk.Combobox(
                frame, textvariable=text, values=[str(c) for c in spec.choices], state="readonly"
            )
        return ttk.Entry(frame, textvariable=text)

    def _build_windows(self) -> None:
        frame = self._tab(
            "Windows",
            "What MenuForge adds to Windows, for your user only. Each change is backed up first; "
            "untick and save to remove it.",
        )
        self.menu = tk.BooleanVar(frame)
        self.hotkeys = tk.BooleanVar(frame)
        self.sendto = tk.BooleanVar(frame)
        for row, (variable, text) in enumerate(
            (
                (self.menu, "Menus in Explorer (right-click)"),
                (self.hotkeys, "Keyboard shortcuts (a folder in the Start menu)"),
                (self.sendto, 'Entries in the "Send to" menu'),
            ),
            start=1,
        ):
            ttk.Checkbutton(frame, text=text, variable=variable).grid(
                row=row, column=0, sticky="w", pady=3
            )
        more = ttk.Frame(frame)
        more.grid(row=5, column=0, sticky="w", pady=(16, 0))
        ttk.Button(more, text="Check for problems", command=self.check).pack(side="left")
        ttk.Button(more, text="Open the settings file", command=self.open_file).pack(
            side="left", padx=8
        )
        ttk.Label(
            frame,
            text="The settings file has everything, with explanations, if you prefer to edit it.",
            foreground="#555555",
        ).grid(row=6, column=0, sticky="w", pady=(10, 0))

    def _build_footer(self) -> None:
        footer = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        footer.grid(sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.status = tk.StringVar(self.window)
        ttk.Label(footer, textvariable=self.status, wraplength=400).grid(sticky="w")
        ttk.Button(footer, text="Save", command=self.save, default="active").grid(row=0, column=2)
        ttk.Button(footer, text="Close", command=self.close).grid(row=0, column=3, padx=(8, 0))
        self.undo_button = ttk.Button(footer, text="Undo last save...", command=self.undo)
        self.undo_button.grid(row=0, column=1, padx=(0, 24))

    # -- contents --------------------------------------------------------------

    def _fill(self) -> None:
        """Show what is stored."""
        state = self._state
        for spec in schema(model.Settings):
            value = getattr(state.config.settings, spec.name)
            self._values[spec.name].set("; ".join(map(str, value)) if spec.multiple else value)
        # Its own switch only: an entry in a submenu that is off keeps its tick.
        self._shown = {ref: entry.enabled for ref, entry, _shown in model.refs(state.config)}
        self._keys = dict(state.config.hotkeys)
        self._draft = control.draft_text(state)
        self._config = custom.parse(self._draft, state.path)
        self.menu.set(state.menu)
        self.hotkeys.set(state.hotkeys)
        self.sendto.set(state.sendto)
        self._fill_tree()
        self._before = self._collect()
        self.undo_button.state(["!disabled" if control.previous(state) else "disabled"])

    def _fill_tree(self, select: custom.Place | None = None) -> None:
        self.tree.delete(*self.tree.get_children())
        self._rows.clear()
        config = self._config
        refs = {id(entry): ref for ref, entry, _shown in model.refs(config)}
        tops = {
            root: self.tree.insert("", "end", text=title, open=True)
            for root, title in self._menus().items()
            if getattr(config, root)
        }
        rows: dict[custom.Place, str] = {}
        for place, entry in custom.places(config):
            above = rows.get(place[:-1]) or tops[place[0]]
            row = rows[place] = self.tree.insert(above, "end")
            self._rows[row] = Row(refs.get(id(entry), ""), entry, place)
        self._refresh()
        if select in rows:
            self.tree.see(rows[select])
            self.tree.focus(rows[select])
            self.tree.selection_set(rows[select])
        self._selected()

    def _menus(self) -> dict[str, str]:
        settings = self._config.settings
        return {"menu": settings.menu_title, "quick": settings.quick_title, "sendto": "Send to"}

    def _refresh(self) -> None:
        for row, (ref, entry, _place) in self._rows.items():
            if entry.separator:
                self.tree.item(row, text="\u2500" * 12, tags="off")
                continue
            title = entry.title or self._title(entry.command)
            on = self._shown[ref]
            tags = (
                () if on and "off" not in self.tree.item(self.tree.parent(row), "tags") else "off"
            )
            keys = self._keys.get(ref, "")
            self.tree.item(row, text=(_ON if on else _OFF) + title, values=(keys,), tags=tags)

    @staticmethod
    def _title(command: str) -> str:
        try:
            return registry.get(command).title
        except MenuForgeError:  # gone; saving then says so
            return command

    def _current(self) -> "Row | None":
        chosen = self.tree.selection()
        return self._rows.get(chosen[0]) if len(chosen) == 1 else None

    def _chosen(self) -> list[custom.Place]:
        """All that is selected; the title of a menu stands for everything in it."""
        places = []
        for row in self.tree.selection():
            inside = [row] if row in self._rows else self.tree.get_children(row)
            places += [self._rows[r].place for r in inside]
        return places

    def _selected(self) -> None:
        found = self._current()
        entry = found.entry if found else None
        index, count = 0, 0
        if found:
            above = found.place[:-1]
            index = found.place[-1]
            count = sum(place[:-1] == above for place, _entry in custom.places(self._config))
        for name, on in {
            "edit": entry and not entry.separator,
            "duplicate": entry and not entry.separator,
            "delete": entry,
            "to": entry and not entry.separator,
            "line": found and found.place[0] != "sendto",
            "export": self._chosen(),
            "up": entry and index > 0,
            "down": entry and index < count - 1,
            "toggle": entry and not entry.separator,
            "keys": entry and not entry.separator and hotkeys.can_have_keys(self._config, entry),
        }.items():
            self.buttons[name].state(["!disabled" if on else "disabled"])

    # -- actions ---------------------------------------------------------------

    def _on_box(self, event: Any) -> bool:
        """Whether a click is on the box itself, the first bit of an entry's text."""

        def on_text(x: int) -> bool:
            return bool(self.tree.identify_element(x, event.y).endswith("text"))

        return (
            self.tree.identify_row(event.y) in self._rows
            and self.tree.identify_column(event.x) == "#0"
            and on_text(event.x)
            and not on_text(event.x - 18)
        )

    def _click(self, event: Any) -> None:
        if self._on_box(event):
            self.tree.selection_set(self.tree.identify_row(event.y))
            self.toggle()

    def _double_click(self, event: Any) -> str | None:
        if not self.tree.identify_row(event.y) or not self._current():
            return None  # a menu title: let it fold
        if self.tree.identify_column(event.x) == "#1":
            self.ask_keys()
        elif not self._on_box(event):
            self.edit()
        else:
            self.toggle()  # the second of two clicks on the box
        return "break"

    def toggle(self) -> None:
        found = self._current()
        if not found or found.entry.separator:
            return
        self._shown[found.ref] = on = not self._shown[found.ref]
        if on and not found.entry.enabled:  # the file itself says "enabled = false"
            try:
                self._change(custom.switch_on(self._draft, found.place), found.place, same=True)
            except MenuForgeError as exc:
                self._shown[found.ref] = False
                self._error(str(exc))
        self._refresh()

    def _change(self, text: str, select: custom.Place | None, *, same: bool = False) -> None:
        """Go on with a new draft. ``same``: every entry is still where it was, so its tick
        and keys stay even if its reference is another one now."""
        config = custom.parse(text, self._state.path)
        before = {row.place: row.ref for row in self._rows.values()}
        refs = {id(entry): ref for ref, entry, _shown in model.refs(config)}
        shown = {}
        for place, entry in custom.places(config):
            if ref := refs.get(id(entry)):
                old = before[place] if same else ref
                shown[ref] = self._shown.get(old, entry.enabled)
        self._draft, self._config, self._shown = text, config, shown
        self._keys = {ref: keys for ref, keys in self._keys.items() if ref in shown}
        self._fill_tree(select)

    def _targets(self) -> dict[str, custom.Place]:
        """Every menu and submenu an entry can be in, by the name to show."""
        names = self._menus()
        places: dict[str, custom.Place] = {names[root]: (root,) for root in ("menu", "quick")}
        labels = {place: name for name, place in places.items()}
        for place, entry in custom.places(self._config):
            if entry.is_submenu:
                name = f"{labels[place[:-1]]} > {entry.title}"
                while name in places:  # two of the same name
                    name += " "
                places[name], labels[place] = place, name
        places[names["sendto"]] = ("sendto",)
        return places

    def add(self) -> None:
        found = self._current()
        places = self._targets()
        if found:  # offer the menu that is selected first
            near = found.place if found.entry.is_submenu else found.place[:-1]
            places = dict(sorted(places.items(), key=lambda pair: pair[1] != near))

        def done(dialog: EntryWindow, item: custom.Item) -> None:
            parent = places[dialog.place.get()]
            text = custom.add(self._draft, parent, item, dialog.submenu.get())
            self._change(text, None)
            last = max(p for p, _e in custom.places(self._config) if p[: len(parent)] == parent)
            self._fill_tree(last)

        self.dialog: Any = EntryWindow(self.window, self._ui, self._config, done, places=places)

    def edit(self) -> None:
        found = self._current()
        if not found or found.entry.separator:
            return

        def done(_dialog: EntryWindow, item: custom.Item) -> None:
            text = custom.change(self._draft, self._state.path, found.place, item)
            self._change(text, found.place, same=True)

        sendto = found.place[0] == "sendto"
        self.dialog = EntryWindow(
            self.window, self._ui, self._config, done, found.entry, sendto=sendto
        )

    def delete(self) -> None:
        if not (found := self._current()):
            return
        place = custom.whole(self._draft, found.place)
        entry = dict(custom.places(self._config))[place]
        if not entry.separator:
            name = entry.title or self._title(entry.command)
            count = sum(1 for e in entry.walk() if e.command)
            what = f"the submenu '{name}' with {count} entries" if entry.is_submenu else f"'{name}'"
            question = f"Delete {what}?\n\nTo keep it for later, untick it instead."
            if not messagebox.askyesno(APP_NAME, question, parent=self.window, default="no"):
                return
        self._try(lambda: custom.delete(self._draft, self._state.path, place), None)

    def move(self, step: int) -> None:
        if found := self._current():
            place = (*found.place[:-1], found.place[-1] + step)
            self._try(lambda: entries.move(self._draft, found.place, step), place)

    def duplicate(self) -> None:
        if found := self._current():
            place = (*found.place[:-1], found.place[-1] + 1)
            self._try(lambda: custom.duplicate(self._draft, found.place), place)

    def add_line(self) -> None:
        if found := self._current():
            place = (*found.place[:-1], found.place[-1] + 1)
            self._try(lambda: custom.add_separator(self._draft, found.place), place)

    def move_to(self) -> None:
        if not (found := self._current()):
            return
        here = found.place
        places = {
            name: place
            for name, place in self._targets().items()
            if place != here[:-1]
            and place[: len(here)] != here
            and not (place[0] == "sendto" and found.entry.is_submenu)
        }

        def done(parent: custom.Place) -> None:
            try:
                # First under ids of their own, so that ticks and keys go with them.
                self._change(custom.pin(self._draft, here), here, same=True)
                pinned = dict(custom.places(self._config))[here]
                self._change(custom.relocate(self._draft, here, parent), None)
            except MenuForgeError as exc:
                self._error(str(exc))
                return
            # A submenu and an entry may have the same id.
            same = (pinned.id, pinned.is_submenu)
            found = (p for p, e in custom.places(self._config) if (e.id, e.is_submenu) == same)
            self._fill_tree(next(found))

        self.dialog = PlaceWindow(self.window, places, done)

    def use_menu(self, *, full: bool) -> None:
        """Show one of the two menus that come with MenuForge, and the user's own entries."""
        before = len(self._rows)
        try:
            if full:
                self._change(presets.with_full_menu(self._draft, self._state.path), None)
            self._shown = presets.ticks(self._config, self._shown, full=full)
        except MenuForgeError as exc:
            self._error(str(exc))
            return
        self._refresh()
        if full:
            added = len(self._rows) - before
            done = f"The full menu is ticked{', with new entries' if added else ''}."
        else:
            done = "Only the short menu and your own entries are ticked."
        self.status.set(f"{done} Save to use it.")

    def export_file(self) -> None:
        try:
            data = share.export(self._draft, self._chosen())
            chosen = filedialog.asksaveasfilename(
                parent=self.window, title="Export entries", defaultextension=".toml",
                initialfile="menuforge-entries.toml", filetypes=[("Menu entries", "*.toml")],
            )  # fmt: skip
            if not chosen:
                return
            if Path(chosen).resolve() == self._state.path.resolve():
                self._error("That is the settings file itself. Choose another name.")
                return
            saved.replace(Path(chosen), data)
        except (MenuForgeError, OSError) as exc:
            self._error(str(exc))
            return
        self.status.set(f"Exported to {chosen}")

    def import_file(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self.window, title="Import entries", filetypes=[("Menu entries", "*.toml")]
        )
        if not chosen:
            return
        try:
            with open(chosen, "rb") as file:
                tables, left_out = share.read(file.read(share.LIMIT + 1))
            text = share.describe(tables, self._menus())
        except (MenuForgeError, OSError) as exc:
            self._error(str(exc))
            return
        if left_out:
            text += "\n\nNot added:\n" + "\n".join(left_out)

        def done() -> None:
            before = len(self._rows)
            self._try(lambda: share.add(self._draft, tables), None)
            if len(self._rows) > before:
                self.status.set("Entries added. Save to keep them.")

        self.dialog = ReviewWindow(self.window, text, done)

    def undo(self) -> None:
        copy = control.previous(self._state)
        if copy is None:
            return
        made = datetime.strptime(copy.folder.name[:15], "%Y%m%d-%H%M%S")
        question = (
            f"Undo what was saved on {made:%Y-%m-%d at %H:%M}? Settings, menus, keyboard shortcuts "
            "and Send to entries go back to how they were before it.\n\n"
            "Doing this again brings the newer ones back."
        )
        if self._changed():
            question += "\n\nChanges you have not saved are lost."
        if not messagebox.askyesno(APP_NAME, question, parent=self.window, default="no"):
            return
        try:
            control.undo(self._state, self._backend)
            self._state = control.read(self._path, self._backend)
        except (MenuForgeError, OSError) as exc:
            self._error(str(exc))
            return
        self._fill()
        self.status.set("The earlier settings are back.")

    def _changed(self) -> bool:
        try:
            return self._collect() != self._before
        except OptionError:
            return True

    def _try(self, make: Callable[[], str], select: custom.Place | None) -> None:
        try:
            self._change(make(), select)
        except MenuForgeError as exc:
            self._error(str(exc))

    def ask_keys(self) -> None:
        if self.buttons["keys"].instate(["disabled"]) or not (found := self._current()):
            return
        answer = simpledialog.askstring(
            "Keyboard shortcut",
            "Keys, for example Ctrl+Alt+U. Leave empty for none.",
            initialvalue=self._keys.get(found.ref, ""),
            parent=self.window,
        )
        if answer is not None:
            self.set_keys(found.ref, answer)

    def set_keys(self, ref: str, text: str) -> None:
        if not text.strip():
            self._keys.pop(ref, None)
        else:
            try:
                keys = hotkey.name(hotkey.code(text))
            except ValueError as exc:
                self._error(str(exc))
                return
            if other := next((r for r, k in self._keys.items() if k == keys and r != ref), None):
                self._error(f"{keys} is already used for '{other}'.")
                return
            self._keys[ref] = keys
            self.hotkeys.set(True)
        self._refresh()

    def _collect(self) -> control.Wanted:
        raw = {name: variable.get() for name, variable in self._values.items()}
        settings = build(model.Settings, raw)
        return control.Wanted(
            settings={spec.name: getattr(settings, spec.name) for spec in schema(model.Settings)},
            shown=dict(self._shown),
            hotkeys=dict(self._keys),
            menu=self.menu.get(),
            install_hotkeys=self.hotkeys.get(),
            sendto=self.sendto.get(),
            draft=self._draft,
        )

    def save(self) -> bool:
        try:
            wanted = self._collect()
            done = control.save(self._state, wanted, self._backend)
            self._state = control.read(self._path, self._backend)
        except (MenuForgeError, OSError) as exc:
            self._error(str(exc))
            return False
        self._fill()
        self.status.set(" ".join(done) or "Nothing to save.")
        return True

    def close(self) -> None:
        if self._changed():
            answer = messagebox.askyesnocancel(
                APP_NAME, "Save your changes?", parent=self.window, default="yes"
            )
            if answer is None or (answer and not self.save()):
                return
        self.window.destroy()

    def check(self) -> None:
        from menuforge.shell import doctor

        found = doctor.examine(self._path, lambda: self._backend, [])
        problems = [f"{f.text}\nTo fix it: {f.fix}" for f in found if f.status == "problem"]
        messagebox.showinfo(
            APP_NAME, "\n\n".join(problems) or "No problems found.", parent=self.window
        )

    def open_file(self) -> None:
        import os

        if not self._state.path.exists():
            self._error("There is no settings file yet. It is made when you save a change.")
            return
        os.startfile(self._state.path)  # type: ignore[attr-defined,unused-ignore]  # noqa: S606

    def _error(self, text: str) -> None:
        messagebox.showerror(APP_NAME, text, parent=self.window)
