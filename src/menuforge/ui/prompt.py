"""Prompter protocol plus the console and non-interactive implementations.

Commands never talk to stdin or a GUI toolkit directly; they go through
``ctx.prompter`` so the same command works from the CLI, from Explorer and in
tests.
"""

import getpass
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from menuforge.core.options import OptionSpec
from menuforge.errors import Cancelled, CommandError


class Prompter(Protocol):
    interactive: bool

    def confirm(self, message: str, *, default: bool = False) -> bool: ...

    def input(self, message: str, *, default: str = "", secret: bool = False) -> str: ...

    def pick_file(self, message: str, *, save: bool = False) -> str: ...

    def pick_folder(self, message: str) -> str: ...

    def form(
        self, title: str, specs: Sequence[OptionSpec], initial: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Ask for several options at once. None means the user cancelled."""
        ...

    def message(self, title: str, text: str, *, error: bool = False) -> None: ...

    def open_settings(self, config: Path | None) -> None:
        """Show the settings window and return when it is closed."""
        ...


class NullPrompter:
    """Non-interactive: confirmations take their default, questions fail."""

    interactive = False

    def confirm(self, message: str, *, default: bool = False) -> bool:
        return default

    def input(self, message: str, *, default: str = "", secret: bool = False) -> str:
        if default:
            return default
        raise CommandError(f"input required but running non-interactively: {message}")

    def pick_file(self, message: str, *, save: bool = False) -> str:
        return self.input(message)

    def pick_folder(self, message: str) -> str:
        return self.input(message)

    def form(
        self, title: str, specs: Sequence[OptionSpec], initial: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        missing = [s.flag for s in specs if s.required and initial.get(s.name) in (None, "", [])]
        if missing:
            raise CommandError(f"missing required option(s): {', '.join(missing)}")
        return dict(initial)

    def message(self, title: str, text: str, *, error: bool = False) -> None:
        print(f"{title}: {text}", file=sys.stderr if error else sys.stdout)

    def open_settings(self, config: Path | None) -> None:
        raise CommandError("settings opens a window, so start it from a terminal or the menu")


class ConsolePrompter(NullPrompter):
    """Prompts on the terminal."""

    interactive = True

    def confirm(self, message: str, *, default: bool = False) -> bool:
        suffix = " [Y/n] " if default else " [y/N] "
        try:
            answer = input(message + suffix).strip().lower()
        except (EOFError, KeyboardInterrupt):
            raise Cancelled from None
        return default if not answer else answer in ("y", "yes")

    def input(self, message: str, *, default: str = "", secret: bool = False) -> str:
        label = f"{message} [{default}]: " if default and not secret else f"{message}: "
        try:
            answer = getpass.getpass(label) if secret else input(label)
        except (EOFError, KeyboardInterrupt):
            raise Cancelled from None
        return answer or default

    def form(
        self, title: str, specs: Sequence[OptionSpec], initial: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        values = dict(initial)
        for spec in specs:
            current = values.get(spec.name, spec.default)
            if spec.multiple and isinstance(current, list):
                current = ";".join(map(str, current))
            label = spec.help or spec.name
            if spec.choices:
                label += f" ({'/'.join(map(str, spec.choices))})"
            if spec.multiple:
                label += " (separate with ';')"
            default = "" if current is None or spec.secret else str(current)
            values[spec.name] = self.input(label, default=default, secret=spec.secret)
        return values

    def open_settings(self, config: Path | None) -> None:
        from menuforge.ui.tk import TkUI

        ui = TkUI()
        try:
            ui.open_settings(config)
        finally:
            ui.close()


def default_prompter() -> Prompter:
    return ConsolePrompter() if sys.stdin.isatty() and sys.stdout.isatty() else NullPrompter()
