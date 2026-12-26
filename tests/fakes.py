"""Test doubles for the GUI."""

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from menuforge.core.context import Report
from menuforge.core.options import OptionSpec


class FakeUI:
    """Scriptable stand-in for TkUI: records what was shown, answers from queues."""

    interactive = True

    def __init__(
        self,
        forms: Sequence[dict[str, Any] | None] = (),
        apply: bool = True,
        confirm: bool = True,
        inputs: Sequence[str] = (),
    ) -> None:
        self.forms = list(forms)
        self.apply = apply
        self.confirm_answer = confirm
        self.inputs = list(inputs)
        self.form_calls: list[tuple[str, list[str], dict[str, Any]]] = []
        self.messages: list[tuple[str, str, bool]] = []
        self.reports: list[tuple[str, Report, bool]] = []
        self.confirms: list[str] = []
        self.worker_threads: list[int] = []
        self.closed = False
        self.save: Callable[[str, dict[str, Any]], str] | None = None

    def confirm(self, message: str, *, default: bool = False) -> bool:
        self.confirms.append(message)
        return self.confirm_answer

    def input(self, message: str, *, default: str = "", secret: bool = False) -> str:
        return self.inputs.pop(0) if self.inputs else default

    def pick_file(self, message: str, *, save: bool = False) -> str:
        return self.input(message)

    def pick_folder(self, message: str) -> str:
        return self.input(message)

    def form(
        self,
        title: str,
        specs: Sequence[OptionSpec],
        initial: Mapping[str, Any],
        save: Callable[[str, dict[str, Any]], str] | None = None,
    ) -> dict[str, Any] | None:
        self.save = save
        self.form_calls.append((title, [s.name for s in specs], dict(initial)))
        return self.forms.pop(0) if self.forms else {}

    def message(self, title: str, text: str, *, error: bool = False) -> None:
        self.messages.append((title, text, error))

    def show_report(self, title: str, report: Report, *, ask_apply: bool = False) -> bool:
        self.reports.append((title, report, ask_apply))
        return self.apply if ask_apply else False

    def run_with_progress(
        self, title: str, work: Callable[[], Any], cancel: threading.Event, report: Report
    ) -> Any:
        self.worker_threads.append(threading.get_ident())
        return work()

    def close(self) -> None:
        self.closed = True
