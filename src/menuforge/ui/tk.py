"""Tk implementation of the Prompter protocol, used when launched from Explorer.

Tk is single-threaded. Commands run on a worker thread while the progress
window is up, so every prompter method funnels through ``_call``, which hands
the work to the Tk thread when invoked from anywhere else.
"""

import queue
import threading
import tkinter as tk
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
from typing import Any

from menuforge import APP_NAME
from menuforge.core.context import Report
from menuforge.core.options import OptionSpec
from menuforge.errors import Cancelled, MenuForgeError

_FOLDER_OPTIONS = {"to", "out", "folder", "dest", "destination"}
_UNCHANGED = "(unchanged)"


def _label(spec: OptionSpec) -> str:
    return spec.name.replace("_", " ").capitalize()


class TkUI:
    interactive = True

    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self._thread = threading.get_ident()
        self._requests: queue.Queue[tuple[Callable[[], Any], Future[Any]]] = queue.Queue()

    # -- thread marshalling --------------------------------------------------

    _busy = 0  # prompts currently being served on behalf of the worker thread

    def _call[T](self, fn: Callable[[], T]) -> T:
        if threading.get_ident() == self._thread:
            return fn()
        future: Future[T] = Future()
        self._requests.put((fn, future))
        return future.result()

    def serve(self) -> None:
        """Answer what worker threads asked for in the meantime. For the Tk thread only."""
        self._drain()

    def _drain(self) -> None:
        while True:
            try:
                fn, future = self._requests.get_nowait()
            except queue.Empty:
                return
            self._busy += 1
            try:
                future.set_result(fn())
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                self._busy -= 1

    def _dialog(self, title: str) -> tk.Toplevel:
        window = tk.Toplevel(self.root)
        window.title(f"{title} - {APP_NAME}")
        window.attributes("-topmost", True)
        window.after(300, lambda: window.attributes("-topmost", False))
        return window

    def _modal(self, window: tk.Toplevel) -> None:
        window.update_idletasks()
        x = (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2
        y = (window.winfo_screenheight() - window.winfo_reqheight()) // 3
        window.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        window.focus_force()
        window.grab_set()
        self.root.wait_window(window)

    # -- Prompter ------------------------------------------------------------

    def confirm(self, message: str, *, default: bool = False) -> bool:
        return self._call(
            lambda: messagebox.askyesno(
                APP_NAME, message, parent=self.root, default="yes" if default else "no"
            )
        )

    def input(self, message: str, *, default: str = "", secret: bool = False) -> str:
        def ask() -> str:
            answer = simpledialog.askstring(
                APP_NAME,
                message,
                parent=self.root,
                initialvalue=default,
                show="*" if secret else "",
            )
            if answer is None:
                raise Cancelled  # Cancel is not the same as an empty answer
            return answer

        return self._call(ask)

    def pick_file(self, message: str, *, save: bool = False) -> str:
        dialog = filedialog.asksaveasfilename if save else filedialog.askopenfilename
        return self._call(lambda: _chosen(dialog(parent=self.root, title=message)))

    def pick_folder(self, message: str) -> str:
        return self._call(lambda: _chosen(filedialog.askdirectory(parent=self.root, title=message)))

    def message(self, title: str, text: str, *, error: bool = False) -> None:
        show = messagebox.showerror if error else messagebox.showinfo
        self._call(lambda: show(f"{title} - {APP_NAME}", text, parent=self.root))

    def form(
        self,
        title: str,
        specs: Sequence[OptionSpec],
        initial: Mapping[str, Any],
        save: Callable[[str, dict[str, Any]], str] | None = None,
    ) -> dict[str, Any] | None:
        """``save`` gets a name and what is filled in, for a button that keeps it as a menu
        entry. It returns what to tell the user."""
        return self._call(lambda: self._form(title, specs, initial, save))

    def open_settings(self, config: Path | None) -> None:
        from menuforge.ui.settings import SettingsWindow

        self._call(lambda: self._modal(SettingsWindow(self.root, config, self).window))

    # -- form ----------------------------------------------------------------

    def _form(
        self,
        title: str,
        specs: Sequence[OptionSpec],
        initial: Mapping[str, Any],
        save: Callable[[str, dict[str, Any]], str] | None,
    ) -> dict[str, Any] | None:
        window = self._dialog(title)
        frame = ttk.Frame(window, padding=14)
        frame.grid(sticky="nsew")
        window.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        getters: dict[str, Callable[[], Any]] = {}
        first: tk.Widget | None = None

        row = 0
        for spec in specs:
            value = initial.get(spec.name, spec.default)
            ttk.Label(frame, text=_label(spec)).grid(row=row, column=0, sticky="w", padx=(0, 12))
            widget: tk.Widget
            if spec.type is bool and not spec.multiple:
                if spec.nullable:
                    text = _UNCHANGED if value is None else ("yes" if value else "no")
                    var: tk.Variable = tk.StringVar(value=text)
                    widget = ttk.Combobox(
                        frame, textvariable=var, values=(_UNCHANGED, "yes", "no"), state="readonly"
                    )

                    def tristate(v: tk.Variable = var) -> str | None:
                        return None if v.get() == _UNCHANGED else str(v.get())

                    getters[spec.name] = tristate
                else:
                    var = tk.BooleanVar(value=bool(value))
                    widget = ttk.Checkbutton(frame, variable=var)
                    getters[spec.name] = var.get
                widget.grid(row=row, column=1, sticky="w", pady=3)
            else:
                if spec.multiple and isinstance(value, list | tuple):
                    value = ";".join(map(str, value))
                var = tk.StringVar(value="" if value is None else str(value))
                if spec.choices and not spec.multiple:
                    widget = ttk.Combobox(
                        frame,
                        textvariable=var,
                        values=[str(c) for c in spec.choices],
                        state="readonly",
                    )
                else:
                    widget = ttk.Entry(
                        frame, textvariable=var, width=52, show="*" if spec.secret else ""
                    )
                widget.grid(row=row, column=1, sticky="ew", pady=3)
                getters[spec.name] = var.get
                if spec.type.__name__.endswith("Path"):
                    folder = spec.name in _FOLDER_OPTIONS

                    def browse(v: tk.Variable = var, folder: bool = folder) -> None:
                        picker = filedialog.askdirectory if folder else filedialog.askopenfilename
                        if chosen := picker(parent=window):
                            v.set(chosen)

                    ttk.Button(frame, text="Browse...", command=browse).grid(
                        row=row, column=2, padx=(6, 0)
                    )
            first = first or widget
            row += 1
            hint = spec.help + (" Separate several with ';'." if spec.multiple else "")
            if hint:
                ttk.Label(frame, text=hint, foreground="#666", wraplength=440, justify="left").grid(
                    row=row, column=1, columnspan=2, sticky="w", pady=(0, 6)
                )
                row += 1

        result: dict[str, Any] | None = None

        def accept(_event: object = None) -> None:
            nonlocal result
            result = {name: get() for name, get in getters.items()}
            window.destroy()

        def keep() -> None:
            """The dialog stays open: saving is not running."""
            assert save is not None
            name = simpledialog.askstring(
                "Save as menu entry",
                "Name of the new entry. It will run with what is filled in here.",
                parent=window,
                initialvalue=f"{title} (my options)",
            )
            window.grab_set()
            if name is None:
                return
            try:
                said = save(name, {option: get() for option, get in getters.items()})
            except (MenuForgeError, OSError) as exc:
                messagebox.showerror(APP_NAME, str(exc), parent=window)
            else:
                messagebox.showinfo(APP_NAME, said, parent=window)

        buttons = ttk.Frame(frame)
        if save is not None:
            button = ttk.Button(buttons, text="Save as menu entry...", command=keep)
            button.pack(side="left", padx=(0, 24))

            def pressed(_event: object) -> str:
                keep()
                return "break"  # Enter in the rest of the window is OK, which runs it

            button.bind("<Return>", pressed)
        buttons.grid(row=row, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="OK", command=accept, default="active").pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left")
        window.bind("<Return>", accept)
        window.bind("<Escape>", lambda _e: window.destroy())
        if first is not None:
            first.focus_set()
        self._modal(window)
        return result

    # -- report --------------------------------------------------------------

    def show_report(self, title: str, report: Report, *, ask_apply: bool = False) -> bool:
        """Show a report. With ``ask_apply`` it is a preview: returns True to go ahead."""

        def show() -> bool:
            window = self._dialog(title)
            window.geometry("820x460")
            window.rowconfigure(0, weight=1)
            window.columnconfigure(0, weight=1)
            text = scrolledtext.ScrolledText(window, wrap="none", font=("Consolas", 10))
            text.grid(row=0, column=0, sticky="nsew", padx=10, pady=(10, 0))
            text.insert("1.0", report.render(limit=5000))
            text.configure(state="disabled")
            approved = False

            def apply() -> None:
                nonlocal approved
                approved = True
                window.destroy()

            def copy() -> None:
                window.clipboard_clear()
                window.clipboard_append(report.render())

            buttons = ttk.Frame(window, padding=10)
            buttons.grid(row=1, column=0, sticky="e")
            ttk.Button(buttons, text="Copy", command=copy).pack(side="left", padx=4)
            if ask_apply:
                ttk.Button(buttons, text="Apply", command=apply).pack(side="left", padx=4)
                ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left")
            else:
                ttk.Button(buttons, text="Close", command=window.destroy).pack(side="left")
            window.bind("<Escape>", lambda _e: window.destroy())
            self._modal(window)
            return approved

        return self._call(show)

    # -- progress ------------------------------------------------------------

    def run_with_progress[T](
        self, title: str, work: Callable[[], T], cancel: threading.Event, report: Report
    ) -> T:
        """Run ``work`` on a worker thread, showing a cancellable progress window.

        The window only appears if the work takes longer than a moment.
        """
        future: Future[T] = Future()

        def target() -> None:
            try:
                future.set_result(work())
            except BaseException as exc:
                future.set_exception(exc)

        worker = threading.Thread(target=target, name="menuforge-command", daemon=True)
        window: tk.Toplevel | None = None
        status = tk.StringVar(value="Working...")

        def show() -> None:
            nonlocal window
            if future.done():
                return
            if self._busy:
                # The worker is waiting for an answer; do not cover that dialog.
                self.root.after(400, show)
                return
            window = self._dialog(title)
            window.protocol("WM_DELETE_WINDOW", cancel.set)
            frame = ttk.Frame(window, padding=16)
            frame.pack(fill="both", expand=True)
            ttk.Label(frame, textvariable=status, width=48).pack(anchor="w")
            bar = ttk.Progressbar(frame, mode="indeterminate", length=360)
            bar.pack(pady=10)
            bar.start(12)
            ttk.Button(frame, text="Cancel", command=cancel.set).pack(anchor="e")

        def poll() -> None:
            self._drain()
            if future.done():
                self.root.quit()
                return
            status.set("Cancelling..." if cancel.is_set() else f"Working... {len(report)} item(s)")
            self.root.after(40, poll)

        worker.start()
        self.root.after(400, show)
        self.root.after(10, poll)
        self.root.mainloop()
        self._drain()
        if window is not None:
            window.destroy()
        return future.result()

    def close(self) -> None:
        self.root.destroy()


def _chosen(answer: Any) -> str:
    """A file-dialog result; closing the dialog cancels the command."""
    if not answer:
        raise Cancelled
    return str(answer)
