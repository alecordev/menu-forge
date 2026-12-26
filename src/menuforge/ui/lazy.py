"""A user interface that only loads the window toolkit when there is something to show.

Loading it takes longer than most menu actions, and most of them never show anything.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Any

from menuforge.core.options import OptionSpec

if TYPE_CHECKING:
    from menuforge.core.context import Report
    from menuforge.ui.tk import TkUI

_PATIENCE = 0.4  # seconds of work before a progress window is worth it


def _tk() -> "TkUI":
    from menuforge.ui.tk import TkUI

    return TkUI()


class LazyUI:
    interactive = True

    def __init__(self, make: Callable[[], "TkUI"] = _tk) -> None:
        self._make = make
        self._ui: TkUI | None = None
        self._thread = threading.get_ident()
        self._news = threading.Event()  # the work is done, or it needs a window
        self._opened = threading.Event()

    def _open(self) -> "TkUI":
        """The real thing. Windows belong to the thread this object was made on."""
        if self._ui is None:
            if threading.get_ident() == self._thread:
                try:
                    self._ui = self._make()
                finally:
                    self._opened.set()  # also on failure: nobody may wait forever
            else:
                self._news.set()
                self._opened.wait()
        if self._ui is None:
            raise RuntimeError("no window could be opened")
        return self._ui

    def run_with_progress[T](
        self, title: str, work: Callable[[], T], cancel: threading.Event, report: "Report"
    ) -> T:
        if self._ui is not None:
            return self._ui.run_with_progress(title, work, cancel, report)
        future: Future[T] = Future()
        self._news.clear()

        def target() -> None:
            try:
                future.set_result(work())
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                self._news.set()

        threading.Thread(target=target, name="menuforge-command", daemon=True).start()
        self._news.wait(_PATIENCE)
        if future.done():
            return future.result()
        return self._open().run_with_progress(title, future.result, cancel, report)

    def confirm(self, message: str, *, default: bool = False) -> bool:
        return self._open().confirm(message, default=default)

    def input(self, message: str, *, default: str = "", secret: bool = False) -> str:
        return self._open().input(message, default=default, secret=secret)

    def pick_file(self, message: str, *, save: bool = False) -> str:
        return self._open().pick_file(message, save=save)

    def pick_folder(self, message: str) -> str:
        return self._open().pick_folder(message)

    def form(
        self,
        title: str,
        specs: Sequence[OptionSpec],
        initial: Mapping[str, Any],
        save: Callable[[str, dict[str, Any]], str] | None = None,
    ) -> dict[str, Any] | None:
        return self._open().form(title, specs, initial, save)

    def message(self, title: str, text: str, *, error: bool = False) -> None:
        self._open().message(title, text, error=error)

    def show_report(self, title: str, report: "Report", *, ask_apply: bool = False) -> bool:
        return self._open().show_report(title, report, ask_apply=ask_apply)

    def open_settings(self, config: Path | None) -> None:
        self._open().open_settings(config)

    def close(self) -> None:
        if self._ui is not None:
            self._ui.close()
