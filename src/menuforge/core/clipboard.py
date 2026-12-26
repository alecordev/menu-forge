"""Clipboard abstraction so commands are testable without the real clipboard."""

import secrets
from typing import Protocol

from menuforge.core import winapi


class Clipboard(Protocol):
    def get_text(self) -> str: ...

    def set_text(self, text: str) -> None: ...

    def set_secret(self, text: str) -> str:
        """Like set_text, but kept out of the clipboard history and cloud clipboard.
        Returns the token that ``forget`` needs."""
        ...

    def forget(self, token: str, seconds: int) -> None:
        """Clear that secret after a while, unless something else was copied since."""
        ...

    def is_private(self) -> bool:
        """Whether what is there now was marked as a secret."""
        ...


class SystemClipboard:
    def get_text(self) -> str:
        return winapi.clipboard_get_text()

    def set_text(self, text: str) -> None:
        winapi.clipboard_set_text(text)

    def set_secret(self, text: str) -> str:
        token = secrets.token_hex(16)
        winapi.clipboard_set_text(text, private=True, token=token)
        return token

    def forget(self, token: str, seconds: int) -> None:
        from menuforge.shell import forget

        forget.start(token, seconds)

    def is_private(self) -> bool:
        return winapi.clipboard_is_private()


class ReadOnlyClipboard:
    """Dry-run view of a clipboard: reads pass through, writes stay in memory."""

    def __init__(self, inner: Clipboard) -> None:
        self._inner = inner
        self._written: str | None = None

    def get_text(self) -> str:
        return self._inner.get_text() if self._written is None else self._written

    def set_text(self, text: str) -> None:
        self._written = text

    def set_secret(self, text: str) -> str:
        self._written = text
        return ""

    def forget(self, token: str, seconds: int) -> None:
        """Nothing was written, so there is nothing to clear."""

    def is_private(self) -> bool:
        return self._inner.is_private()


class MemoryClipboard:
    """In-process clipboard for tests, and for output that goes to the terminal instead."""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.private = False
        self.forgets: list[tuple[str, int]] = []

    def get_text(self) -> str:
        return self.text

    def set_text(self, text: str) -> None:
        self.text, self.private = text, False

    def set_secret(self, text: str) -> str:
        self.text, self.private = text, True
        return "token"

    def forget(self, token: str, seconds: int) -> None:
        self.forgets.append((token, seconds))

    def is_private(self) -> bool:
        return self.private
