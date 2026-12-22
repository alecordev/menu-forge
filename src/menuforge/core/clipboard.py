"""Clipboard abstraction so commands are testable without the real clipboard."""

from typing import Protocol

from menuforge.core import winapi


class Clipboard(Protocol):
    def get_text(self) -> str: ...

    def set_text(self, text: str) -> None: ...

    def set_secret(self, text: str) -> None:
        """Like set_text, but kept out of the clipboard history and cloud clipboard."""
        ...


class SystemClipboard:
    def get_text(self) -> str:
        return winapi.clipboard_get_text()

    def set_text(self, text: str) -> None:
        winapi.clipboard_set_text(text)

    def set_secret(self, text: str) -> None:
        winapi.clipboard_set_text(text, private=True)


class ReadOnlyClipboard:
    """Dry-run view of a clipboard: reads pass through, writes stay in memory."""

    def __init__(self, inner: Clipboard) -> None:
        self._inner = inner
        self._written: str | None = None

    def get_text(self) -> str:
        return self._inner.get_text() if self._written is None else self._written

    def set_text(self, text: str) -> None:
        self._written = text

    set_secret = set_text


class MemoryClipboard:
    """In-process clipboard for tests and dry runs."""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.private = False

    def get_text(self) -> str:
        return self.text

    def set_text(self, text: str) -> None:
        self.text, self.private = text, False

    def set_secret(self, text: str) -> None:
        self.text, self.private = text, True
