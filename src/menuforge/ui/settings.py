"""The settings window. What it reads and saves is in shell/control.py."""

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import Any

from menuforge import APP_NAME
from menuforge.config import model
from menuforge.core import hotkey
from menuforge.core.options import OptionSpec, build, schema
from menuforge.core.registry import registry
from menuforge.errors import MenuForgeError, OptionError
from menuforge.shell import control, hotkeys
from menuforge.shell.registry import RegistryBackend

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
}


def _backend() -> RegistryBackend:
    from menuforge.shell.registry import WinRegistry

    return WinRegistry()


class SettingsWindow:
    def __init__(self, root: tk.Misc, config: Path | None) -> None:
        self._path = config
        self._backend = _backend()
        self._state = control.read(config, self._backend)
        registry.load_plugins(self._state.config.settings.plugin_paths)
        self.window = window = tk.Toplevel(root)
        window.title(f"{APP_NAME} settings")
        window.minsize(620, 480)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        self.tabs = ttk.Notebook(window)
        self.tabs.grid(sticky="nsew", padx=12, pady=(12, 6))
        self._values: dict[str, tk.Variable] = {}
        self._shown: dict[str, bool] = {}
        self._keys: dict[str, str] = {}
        self._rows: dict[str, tuple[str, model.MenuEntry]] = {}  # tree row -> (ref, entry)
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
            "Tick what the menus should show. Double-click the second column to set keys.",
        )
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        self.tree = ttk.Treeview(frame, columns=("keys",), height=14, selectmode="browse")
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
        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.toggle_button = ttk.Button(buttons, text="Show or hide", command=self.toggle)
        self.toggle_button.pack(side="left")
        self.keys_button = ttk.Button(buttons, text="Keyboard shortcut...", command=self.ask_keys)
        self.keys_button.pack(side="left", padx=8)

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
            text="New entries, icons and Send To entries are added in the settings file.",
            foreground="#555555",
        ).grid(row=6, column=0, sticky="w", pady=(10, 0))

    def _build_footer(self) -> None:
        footer = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        footer.grid(sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.status = tk.StringVar(self.window)
        ttk.Label(footer, textvariable=self.status, wraplength=400).grid(sticky="w")
        ttk.Button(footer, text="Save", command=self.save, default="active").grid(row=0, column=1)
        ttk.Button(footer, text="Close", command=self.close).grid(row=0, column=2, padx=(8, 0))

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
        self.menu.set(state.menu)
        self.hotkeys.set(state.hotkeys)
        self.sendto.set(state.sendto)
        self._fill_tree()
        self._before = self._collect()

    def _fill_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._rows.clear()
        config = self._state.config
        refs = {id(entry): ref for ref, entry, _shown in model.refs(config)}
        for title, entries in (
            (config.settings.menu_title, config.menu),
            (config.settings.quick_title, config.quick),
            ("Send to", config.sendto),
        ):
            if entries:
                top = self.tree.insert("", "end", text=title, open=True)
                self._add(top, entries, refs)
        self._refresh()
        self._selected()

    def _add(self, parent: str, entries: list[model.MenuEntry], refs: dict[int, str]) -> None:
        for entry in entries:
            if entry.separator:
                continue
            row = self.tree.insert(parent, "end")
            self._rows[row] = (refs[id(entry)], entry)
            self._add(row, entry.items, refs)

    def _refresh(self) -> None:
        for row, (ref, entry) in self._rows.items():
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

    def _current(self) -> tuple[str, model.MenuEntry] | None:
        chosen = self.tree.selection()
        return self._rows.get(chosen[0]) if chosen else None

    def _selected(self) -> None:
        found = self._current()
        can_have_keys = found and hotkeys.can_have_keys(self._state.config, found[1])
        self.toggle_button.state(["!disabled" if found else "disabled"])
        self.keys_button.state(["!disabled" if can_have_keys else "disabled"])

    # -- actions ---------------------------------------------------------------

    def _click(self, event: Any) -> None:
        """One click on the box itself is enough. It is the first bit of an entry's text."""
        row, wide = self.tree.identify_row(event.y), 18
        near = self.tree.identify_element(event.x, event.y).endswith("text")
        if row in self._rows and near and self.tree.identify_column(event.x) == "#0":
            left = self.tree.identify_element(event.x - wide, event.y)
            if not left.endswith("text"):
                self.tree.selection_set(row)
                self.toggle()

    def _double_click(self, event: Any) -> str | None:
        if not self.tree.identify_row(event.y) or not self._current():
            return None  # a menu title: let it fold
        if self.tree.identify_column(event.x) == "#1":
            self.ask_keys()
        else:
            self.toggle()
        return "break"

    def toggle(self) -> None:
        if found := self._current():
            self._shown[found[0]] = not self._shown[found[0]]
            self._refresh()

    def ask_keys(self) -> None:
        if self.keys_button.instate(["disabled"]) or not (found := self._current()):
            return
        answer = simpledialog.askstring(
            "Keyboard shortcut",
            "Keys, for example Ctrl+Alt+U. Leave empty for none.",
            initialvalue=self._keys.get(found[0], ""),
            parent=self.window,
        )
        if answer is not None:
            self.set_keys(found[0], answer)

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
        try:
            changed = self._collect() != self._before
        except OptionError:
            changed = True
        if changed:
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
