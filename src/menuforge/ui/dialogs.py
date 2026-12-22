"""Smaller windows of the settings window: try an entry, choose a menu, review an import."""

import threading
import tkinter as tk
from collections.abc import Callable, Mapping
from pathlib import Path
from tkinter import filedialog, scrolledtext, ttk
from typing import TYPE_CHECKING, Any

from menuforge import APP_NAME
from menuforge.config.model import Config, MenuEntry
from menuforge.core.options import build
from menuforge.errors import Cancelled, MenuForgeError
from menuforge.shell import launcher

if TYPE_CHECKING:
    from menuforge.core.context import Report
    from menuforge.ui.tk import TkUI


class Dialog:
    """A window on top of another one, which waits until this one is closed."""

    def __init__(self, parent: tk.Toplevel, title: str) -> None:
        self._parent = parent
        self.window = window = tk.Toplevel(parent)
        window.title(f"{title} - {APP_NAME}")
        window.transient(parent)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        self.frame = ttk.Frame(window, padding=14)
        self.frame.grid(sticky="nsew")
        self.frame.columnconfigure(0, weight=1)
        window.bind("<Escape>", lambda _event: self.close())
        window.protocol("WM_DELETE_WINDOW", self.close)

    def _show(self) -> None:
        self.window.update_idletasks()
        x, y = self._parent.winfo_rootx() + 30, self._parent.winfo_rooty() + 20
        self.window.geometry(f"+{x}+{y}")
        self.window.grab_set()
        self.window.focus_set()

    def close(self) -> None:
        self.window.destroy()
        if self._parent.winfo_exists():
            self._parent.grab_set()


class TestWindow(Dialog):
    """Shows what an entry would do with real files, and does it when asked to."""

    __test__ = False  # not for pytest

    def __init__(self, parent: tk.Toplevel, ui: "TkUI", config: Config, entry: MenuEntry) -> None:
        super().__init__(parent, "Test entry")
        self._ui, self._config, self._entry = ui, config, entry
        self._cls, self._raw, self._asked = launcher.prepare(entry)
        self._answers: dict[str, Any] = {}
        self.paths: list[Path] = []
        self.busy = False
        self._planning = self._again = False  # again: other files were chosen in the meantime
        self._closing = False
        self._cancel = threading.Event()
        frame = self.frame
        frame.rowconfigure(2, weight=1)
        self.chosen = tk.StringVar(frame, "Choose what to try it on.")
        ttk.Label(frame, textvariable=self.chosen, wraplength=600).grid(sticky="w")
        pick = ttk.Frame(frame)
        pick.grid(sticky="w", pady=8)
        ttk.Button(pick, text="Files...", command=self._files).pack(side="left")
        ttk.Button(pick, text="Folder...", command=self._folder).pack(side="left", padx=8)
        ttk.Label(pick, text="Choosing only shows what would happen.").pack(side="left")
        self.text = scrolledtext.ScrolledText(
            frame, width=88, height=12, wrap="word", font=("Consolas", 10), state="disabled"
        )
        self.text.grid(row=2, column=0, sticky="nsew")
        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, sticky="e", pady=(12, 0))
        self.run_button = ttk.Button(buttons, text="Run it for real", command=self.run)
        self.run_button.pack(side="left", padx=8)
        self.run_button.state(["disabled"])
        ttk.Button(buttons, text="Close", command=self.close).pack(side="left")
        if self._cls.accepts.min == 0:
            self.plan()  # it may work without any file
        self._show()

    def _files(self) -> None:
        self.use([Path(p) for p in filedialog.askopenfilenames(parent=self.window)])

    def _folder(self) -> None:
        if chosen := filedialog.askdirectory(parent=self.window, mustexist=True):
            self.use([Path(chosen)])

    def use(self, paths: list[Path]) -> None:
        if paths and (self._planning or not self.busy):
            self.paths = paths
            more = f" and {len(paths) - 1} more" if len(paths) > 1 else ""
            self.chosen.set(f"Trying it on {paths[0]}{more}")
            if self.busy:
                self._again = True
                self._cancel.set()
            else:
                self.plan()

    def plan(self) -> None:
        if self._asked:  # what a click would ask for
            answers = self._ui.form("Options", self._asked, self._raw | self._answers)
            self.window.grab_set()
            if answers is None:
                return
            self._answers = answers
        self._start(dry_run=True)

    def run(self) -> None:
        self._start(dry_run=False)

    def _start(self, *, dry_run: bool) -> None:
        """Do the work on a thread, as a click would, and keep the window alive."""
        if self.busy:
            return
        try:
            options = build(self._cls.Options, self._raw | self._answers)
        except MenuForgeError as exc:
            self._write(str(exc), ready=False)
            return
        self.busy, self._planning = True, dry_run
        self._cancel = threading.Event()
        # Seeing the plan first is the confirmation, as with the preview of a click.
        approved = self._cls.destructive and not dry_run
        ctx = launcher.make_context(
            self._config, self._cls, self.paths, self._ui, self._cancel,
            dry_run=dry_run, approved=approved,
        )  # fmt: skip
        outcome: list[Report | BaseException] = []

        def work() -> None:
            try:
                self._cls().execute(ctx, options)
                outcome.append(ctx.report)
            except BaseException as exc:
                outcome.append(exc)

        worker = threading.Thread(target=work, name="menuforge-test", daemon=True)
        self._write("Working...", ready=False)
        worker.start()

        def poll() -> None:
            self._ui.serve()  # questions the command asks
            if worker.is_alive():
                self.window.after(40, poll)
                return
            self.busy = self._planning = False
            again, self._again = self._again, False
            if self._closing:
                self.close()
                return
            if again:
                self.plan()
                return
            self._finished(outcome[0], dry_run)

        self.window.after(10, poll)

    def _finished(self, outcome: "Report | BaseException", dry_run: bool) -> None:
        self.window.grab_set()
        if isinstance(outcome, Cancelled):
            self._write("Cancelled.", ready=False)
        elif isinstance(outcome, MenuForgeError | OSError):
            head = "" if self.paths else "Without any file or folder chosen: "
            self._write(f"{head}{outcome}", ready=False)
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            head = "This would happen:" if dry_run else "Done:"
            ready = dry_run and not outcome.failed and bool(outcome.entries)
            self._write(f"{head}\n\n{outcome.render(limit=500)}", ready=ready)

    def _write(self, text: str, *, ready: bool) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.configure(state="disabled")
        self.run_button.state(["!disabled" if ready else "disabled"])

    def close(self) -> None:
        if self.busy:  # let it stop first
            self._closing = True
            self._cancel.set()
            return
        super().close()


class PlaceWindow(Dialog):
    """Choose one of some menus."""

    def __init__(
        self, parent: tk.Toplevel, places: Mapping[str, Any], done: Callable[[Any], None]
    ) -> None:
        super().__init__(parent, "Move to")
        self._places, self._done = places, done
        self.window.resizable(True, False)
        self.place = tk.StringVar(self.frame, next(iter(places)))
        ttk.Label(self.frame, text="Move it to the end of:").grid(sticky="w")
        ttk.Combobox(
            self.frame, textvariable=self.place, values=list(places), state="readonly", width=50
        ).grid(sticky="ew", pady=8)
        buttons = ttk.Frame(self.frame)
        buttons.grid(sticky="e", pady=(6, 0))
        ttk.Button(buttons, text="Move", command=self.accept, default="active").pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.close).pack(side="left", padx=(8, 0))
        self.window.bind("<Return>", lambda _event: self.accept())
        self._show()

    def accept(self) -> None:
        place = self._places[self.place.get()]
        self.close()
        self._done(place)


class ReviewWindow(Dialog):
    """Everything an imported file contains, before any of it is added."""

    def __init__(self, parent: tk.Toplevel, text: str, done: Callable[[], None]) -> None:
        super().__init__(parent, "Import entries")
        self._done = done
        self.frame.rowconfigure(1, weight=1)
        ttk.Label(
            self.frame,
            text="Menu entries can run any program. Add them only if you trust where the file "
            "comes from and recognise the commands below.",
            wraplength=600,
        ).grid(sticky="w", pady=(0, 8))
        self.text = scrolledtext.ScrolledText(
            self.frame, width=88, height=20, wrap="word", font=("Consolas", 10)
        )
        self.text.insert("1.0", text)
        self.text.configure(state="disabled")
        self.text.grid(row=1, column=0, sticky="nsew")
        buttons = ttk.Frame(self.frame)
        buttons.grid(row=2, column=0, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Add these entries", command=self.accept).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.close, default="active").pack(
            side="left", padx=(8, 0)
        )
        self._show()

    def accept(self) -> None:
        self.close()
        self._done()
