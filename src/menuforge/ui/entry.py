"""The dialog that makes or changes one menu entry. Its logic is in shell/custom.py."""

import dataclasses
import tkinter as tk
from collections.abc import Callable, Mapping
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING

from menuforge import APP_NAME
from menuforge.config.model import Config, MenuEntry, When
from menuforge.core.registry import registry
from menuforge.errors import MenuForgeError
from menuforge.shell import custom
from menuforge.ui.dialogs import TestWindow

if TYPE_CHECKING:
    from menuforge.ui.tk import TkUI

RUN = "Run a program or command"
_MODES = {
    "once": "Once, with everything selected",
    "each": "For each item, one after the other",
    "parallel": "For each item, all at the same time",
}
_PLACES = {
    "files": "Files",
    "dirs": "Folders",
    "background": "Empty space, desktop",
    "drives": "Drives",
    "computer": "This PC",
}
_HELP = (
    "{paths} is everything selected, {path} the first item, {folder} the folder. "
    "Examples:  code {paths}   or   git status   or   dir | more"
)


class EntryWindow:
    """``done`` applies the result and raises to keep the dialog open."""

    def __init__(
        self,
        parent: tk.Toplevel,
        ui: "TkUI",
        config: Config,
        done: Callable[["EntryWindow", custom.Item], None],
        entry: MenuEntry | None = None,
        places: Mapping[str, custom.Place] | None = None,
        sendto: bool = False,
    ) -> None:
        self._parent, self._ui, self._config, self._done = parent, ui, config, done
        self._entry = entry or MenuEntry(command="exec")
        self._places = places or {}
        self._options = dict(self._entry.options)
        self._when = self._entry.when
        self._sendto = sendto
        self.window = window = tk.Toplevel(parent)
        window.title(f"{'Edit' if entry else 'Add'} entry - {APP_NAME}")
        window.transient(parent)
        window.resizable(True, False)
        window.columnconfigure(0, weight=1)
        self._frame = frame = ttk.Frame(window, padding=14)
        frame.grid(sticky="nsew")
        frame.columnconfigure(1, weight=1)
        self._row = 0
        self.title = tk.StringVar(frame, self._entry.title)
        self.icon = tk.StringVar(frame, self._entry.icon)
        self.place = tk.StringVar(frame, next(iter(self._places), ""))
        self.submenu = tk.StringVar(frame)
        first = ttk.Entry(frame, textvariable=self.title, width=56)
        usual = self._entry.command and registry.get(self._entry.command).title
        blank = entry is not None and not self._entry.title and not sendto
        self._add("Name", first, f"Empty: the usual name, '{usual}'." if blank else "")
        if self._places:
            box = ttk.Combobox(
                frame, textvariable=self.place, values=list(self._places), state="readonly"
            )
            box.bind("<<ComboboxSelected>>", lambda _event: self._show())
            self._add("Menu", box)
            self._add("In a new submenu", ttk.Entry(frame, textvariable=self.submenu),
                      "Optional: the name of a submenu to make for it.")  # fmt: skip
        self._commands: dict[str, str] = {}
        if not self._entry.is_submenu:
            self._build_command()
        self._add("Icon", ttk.Entry(frame, textvariable=self.icon),
                  "Optional: a file such as C:\\tool.ico, or shell32.dll,43")  # fmt: skip
        buttons = ttk.Frame(frame)
        buttons.grid(row=self._row, column=0, columnspan=2, sticky="e", pady=(12, 0))
        if self._commands:
            ttk.Button(buttons, text="Test...", command=self.test).pack(side="left", padx=(0, 24))
        ttk.Button(buttons, text="OK", command=self.accept, default="active").pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.close).pack(side="left", padx=(8, 0))
        window.bind("<Return>", lambda _event: self.accept())
        window.bind("<Escape>", lambda _event: self.close())
        window.protocol("WM_DELETE_WINDOW", self.close)
        first.focus_set()
        window.update_idletasks()
        window.geometry(f"+{parent.winfo_rootx() + 30}+{parent.winfo_rooty() + 20}")
        window.grab_set()

    # -- layout ----------------------------------------------------------------

    def _add(self, label: str, widget: tk.Widget, hint: str = "") -> list[tk.Widget]:
        name = ttk.Label(self._frame, text=label)
        name.grid(row=self._row, column=0, sticky="nw", padx=(0, 12), pady=4)
        widget.grid(row=self._row, column=1, sticky="ew", pady=4)
        made: list[tk.Widget] = [name, widget]
        self._row += 1
        if hint:
            note = ttk.Label(self._frame, text=hint, foreground="#555555", wraplength=460)
            note.grid(row=self._row, column=1, sticky="w")
            made.append(note)
            self._row += 1
        return made

    def _build_command(self) -> None:
        frame, options = self._frame, self._options
        self._commands = {RUN: "exec"} | {
            f"{cls.title.rstrip('. ')} ({cls.name})": cls.name
            for cls in sorted(registry.all(), key=lambda cls: cls.title.lower())
            if cls.name != "exec"
        }
        label = next((k for k, v in self._commands.items() if v == self._entry.command), RUN)
        self.what = tk.StringVar(frame, label)
        box = ttk.Combobox(
            frame, textvariable=self.what, values=list(self._commands), state="readonly", height=20
        )
        box.bind("<<ComboboxSelected>>", lambda _event: self._command_changed())
        self._add("Does", box)

        is_run = self._entry.command == "exec"
        line = custom.command_line(options) if is_run and options else ""
        self.line = tk.StringVar(frame, line or "")
        self._fixed = line is None  # has quotes inside an argument: only the file can say that
        run = ttk.Frame(frame)
        run.columnconfigure(0, weight=1)
        entry = ttk.Entry(run, textvariable=self.line)
        entry.grid(row=0, column=0, sticky="ew")
        ttk.Button(run, text="Browse...", command=self._browse).grid(row=0, column=1, padx=(6, 0))
        if self._fixed:
            entry.state(["disabled"])
        self.cwd = tk.StringVar(frame, options.get("cwd", "") if is_run else "")
        self.mode = tk.StringVar(frame, _MODES[options.get("mode", "once") if is_run else "once"])
        self.flags = {
            name: tk.BooleanVar(frame, bool(is_run and options.get(name)))
            for name in ("shell", "keep_open", "hidden", "admin")
        }
        ticks = ttk.Frame(frame)
        for at, (name, text) in enumerate(
            (
                ("shell", "In Command Prompt"),
                ("keep_open", "Keep its window open"),
                ("hidden", "Hide the window"),
                ("admin", "As administrator"),
            )
        ):
            ttk.Checkbutton(ticks, text=text, variable=self.flags[name]).grid(
                row=at // 2, column=at % 2, sticky="w", padx=(0, 16)
            )
        self._run_rows = [
            *self._add("Command", run, "This line can only be changed in the settings file."
                       if self._fixed else _HELP),
            *self._add("How", ticks),
            *self._add("Run it", ttk.Combobox(frame, textvariable=self.mode,
                                              values=list(_MODES.values()), state="readonly")),
            *self._add("Start in", ttk.Entry(frame, textvariable=self.cwd),
                       "Optional: a folder. Without it, the folder you clicked in."),
        ]  # fmt: skip
        self._option_rows = self._add(
            "Options", ttk.Button(frame, text="Set options...", command=self.ask_options),
            "What you do not set is asked for, or left at its default.",
        )  # fmt: skip

        self.shown = {name: tk.BooleanVar(frame) for name in _PLACES}
        self.shift = tk.BooleanVar(frame)
        self.extensions = tk.StringVar(frame)
        where = ttk.Frame(frame)
        for at, (name, text) in enumerate(_PLACES.items()):
            ttk.Checkbutton(where, text=text, variable=self.shown[name]).grid(
                row=at // 3, column=at % 3, sticky="w"
            )
        ttk.Checkbutton(where, text="Only with Shift", variable=self.shift).grid(
            row=1, column=2, sticky="w"
        )
        self._when_rows = [
            *self._add("Show on", where),
            *self._add("Only for", ttk.Entry(frame, textvariable=self.extensions),
                       "Optional: file extensions, for example .jpg;.png"),
        ]  # fmt: skip
        self._fill_when(self._when or custom.default_when(self._entry.command))
        self._show()

    def _fill_when(self, when: When) -> None:
        self._base = when
        for name, variable in self.shown.items():
            variable.set(getattr(when, name))
        self.shift.set(when.shift)
        self.extensions.set(";".join(when.extensions))

    def _show(self) -> None:
        """Only the fields that mean something for the chosen command and menu."""
        if not self._commands:
            return
        running = self.command() == "exec"
        sendto = self._sendto or self._places.get(self.place.get(), ("",))[0] == "sendto"
        for rows, on in (
            (self._run_rows, running),
            (self._option_rows, not running and bool(custom.form_specs(self.command()))),
            (self._when_rows, not sendto),
        ):
            for widget in rows:
                if on:
                    widget.grid()
                else:
                    widget.grid_remove()

    # -- actions ---------------------------------------------------------------

    def command(self) -> str:
        return self._commands[self.what.get()]

    def _command_changed(self) -> None:
        same = self.command() == self._entry.command
        self._options = dict(self._entry.options) if same else {}
        self._fill_when(custom.default_when(self.command()))
        self._show()

    def _browse(self) -> None:
        if chosen := filedialog.askopenfilename(parent=self.window, title="Program"):
            program = chosen.replace("/", "\\")
            self.line.set((f'"{program}"' if " " in program else program) + " {paths}")

    def ask_options(self) -> None:
        specs = custom.form_specs(self.command())
        initial = {key.replace("-", "_"): value for key, value in self._options.items()}
        answers = self._ui.form(self.what.get(), specs, initial)
        self.window.grab_set()
        if answers is not None:
            try:
                self._options = custom.presets(self.command(), answers)
            except MenuForgeError as exc:
                self._error(str(exc))

    def item(self) -> custom.Item:
        """What is filled in now. Raises OptionError for what cannot be."""
        title, icon = self.title.get(), self.icon.get()
        if not self._commands:
            return custom.Item(title, icon=icon)
        options = self._options
        if self.command() == "exec":
            others = {key.replace("-", "_"): value for key, value in options.items()}
            others |= {name: variable.get() for name, variable in self.flags.items()}
            others["cwd"] = self.cwd.get()
            others["mode"] = next(k for k, v in _MODES.items() if v == self.mode.get())
            options = (
                custom.presets("exec", others)
                if self._fixed
                else custom.exec_options(self.line.get(), others)
            )
        when = dataclasses.replace(
            self._base,
            **{name: variable.get() for name, variable in self.shown.items()},
            shift=self.shift.get(),
            extensions=[e.strip() for e in self.extensions.get().split(";") if e.strip()],
        )
        return custom.Item(title, self.command(), options, icon, when)

    def test(self) -> None:
        """Try what is filled in now, without adding or saving anything."""
        try:
            item = self.item()
            draft = custom.add("", ("menu",), dataclasses.replace(item, title=item.title or "Test"))
            entry = custom.parse(draft, Path("test")).menu[0]
        except MenuForgeError as exc:
            self._error(str(exc))
            return
        if self.command() == self._entry.command:
            entry.ask = self._entry.ask
        self.trial = TestWindow(self.window, self._ui, self._config, entry)

    def accept(self) -> None:
        try:
            self._done(self, self.item())
        except MenuForgeError as exc:
            self._error(str(exc))
            return
        self.close()

    def close(self) -> None:
        self.window.destroy()
        self._parent.grab_set()

    def _error(self, text: str) -> None:
        messagebox.showerror(APP_NAME, text, parent=self.window)
