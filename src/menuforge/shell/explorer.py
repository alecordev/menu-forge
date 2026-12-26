r"""Settings of Explorer itself that commands change: what it shows, and drive icons.

Both live under HKCU and go through ``backup.guarded``, so ``menuforge shell restore`` puts them
back. A drive icon carries a marker value that Explorer ignores: it is how ``menuforge
uninstall`` recognises it. What Explorer shows is the user's own choice, the same as in its View
menu, so uninstall leaves that alone.
"""

import re

from menuforge.core import lock
from menuforge.shell import backup
from menuforge.shell.registry import RegistryBackend, WinRegistry

ADVANCED = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
# what: (value name, number for "show", number for "hide")
VIEW: dict[str, tuple[str, int, int]] = {
    "hidden-files": ("Hidden", 1, 2),
    "extensions": ("HideFileExt", 0, 1),
}
DRIVES = r"HKCU\Software\Classes\Applications\Explorer.exe\Drives"
MARKER = "SetByMenuForge"
_ICON_KEY = re.compile(re.escape(DRIVES) + r"\\[A-Z]\\DefaultIcon", re.IGNORECASE)


def registry() -> RegistryBackend:
    """The real one. Separate so that tests can put another in its place."""
    return WinRegistry()


def _find(values: dict[str, str | int], name: str) -> str | int | None:
    """Value names compare case-insensitively."""
    return next((v for n, v in values.items() if n.lower() == name.lower()), None)


def is_shown(backend: RegistryBackend, what: str) -> bool:
    name, show, _hide = VIEW[what]
    return _find(backend.values(ADVANCED), name) == show  # Windows hides both by default


@lock.settings()
def show(backend: RegistryBackend, what: str, wanted: bool) -> None:
    name, on, off = VIEW[what]
    if is_shown(backend, what) == wanted:
        return
    with backup.guarded(backend, f"explorer view {what}", value_refs=[(ADVANCED, name)]):
        backend.set_value(ADVANCED, name, on if wanted else off)


def _icon_key(letter: str) -> str:
    return f"{DRIVES}\\{letter.upper()}\\DefaultIcon"


def _refs(key: str) -> list[tuple[str, str]]:
    return [(key, ""), (key, MARKER)]


@lock.settings()
def set_drive_icon(backend: RegistryBackend, letter: str, icon: str | None) -> None:
    """Give a drive an icon for this user, or (None) take ours away again."""
    key = _icon_key(letter)
    values = backend.values(key)
    if _find(values, "") is not None and _find(values, MARKER) is None:
        raise OSError(f"its icon was set by something else, in {key}; left unchanged")
    if icon is None and not values:
        return
    with backup.guarded(backend, f"drive icon {letter}", value_refs=_refs(key)):
        if icon is None:
            _remove(backend, key)
        else:
            backend.set_value(key, "", icon)
            backend.set_value(key, MARKER, 1)


def _remove(backend: RegistryBackend, key: str) -> None:
    for _key, name in _refs(key):
        backend.delete_value(key, name)
    backup.delete_if_empty(backend, key)


def own_icons(backend: RegistryBackend) -> list[tuple[str, str]]:
    """The values behind every drive icon that carries our marker."""
    keys = [_icon_key(letter) for letter in backend.subkeys(DRIVES)]
    return [
        ref
        for key in keys
        if _ICON_KEY.fullmatch(key) and _find(backend.values(key), MARKER) is not None
        for ref in _refs(key)
    ]


def remove_icons(backend: RegistryBackend, refs: list[tuple[str, str]]) -> None:
    for key in dict.fromkeys(key for key, _name in refs):
        _remove(backend, key)


def may_restore(key: str, name: str) -> bool:
    """Whether a backup may name this value (see backup._check_allowed)."""
    if key.lower() == ADVANCED.lower():
        return name.lower() in {value.lower() for value, _show, _hide in VIEW.values()}
    return bool(_ICON_KEY.fullmatch(key)) and name.lower() in ("", MARKER.lower())
