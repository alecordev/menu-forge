"""Keyboard shortcuts for menu entries, without a program running in the background.

Windows itself watches the keys of shortcuts in the Start menu. So each ``[hotkeys]`` line
becomes one shortcut in a Start menu folder that belongs to MenuForge, and to nobody else.
"""

import os
from collections.abc import Iterator
from pathlib import Path

from menuforge.config.model import Config, MenuEntry
from menuforge.core import hotkey, lock, winapi
from menuforge.core.registry import registry
from menuforge.errors import CommandError
from menuforge.shell import shortcuts

PLACE = shortcuts.Place("hotkeys", "The MenuForge Quick folder in the Start menu", own_folder=True)


def folder() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise CommandError("keyboard shortcuts are only available on Windows")
    return Path(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "MenuForge Quick")


def needs_selection(entry: MenuEntry) -> bool:
    return registry.get(entry.command).accepts.min > 0


def can_have_keys(config: Config, entry: MenuEntry) -> bool:
    """Whether a keyboard shortcut for ``entry`` makes sense."""
    if entry.is_submenu or entry in config.sendto:
        return False
    try:
        return not needs_selection(entry)
    except CommandError:  # a command that does not exist (any more)
        return False


def shortcut_specs(config: Config, where: Path) -> list[dict[str, str]]:
    """Entries that are switched off have no shortcut."""
    registry.load_plugins(config.settings.plugin_paths)

    def rows() -> Iterator[tuple[MenuEntry, str, str]]:
        for ref, keys in config.hotkeys.items():
            entry = config.find(ref)
            if entry is None or not config.shown(entry):
                continue
            if needs_selection(entry):
                raise CommandError(
                    f"hotkeys: '{ref}' works on selected files, and a keyboard shortcut has none"
                )
            yield entry, entry.title or registry.get(entry.command).title, keys

    return shortcuts.specs(config, where, "hotkey", rows())


def notes(wanted: list[dict[str, str]]) -> list[str]:
    """Reasons why a new shortcut may not do what the user expects. Ask before writing it."""
    found = []
    held = {shortcuts.keys_of(path) for path in shortcuts.own(folder())}
    for spec in wanted:
        code = hotkey.code(spec["hotkey"])
        if code in held:
            continue  # by our own shortcut
        if typed := winapi.typed_with(code):
            found.append(
                f"{spec['hotkey']} types {typed!r} on your keyboard and will not any more, "
                "because AltGr is the same as Ctrl+Alt. Add Shift or choose another key"
            )
        elif not winapi.hotkey_is_free(code):
            found.append(f"{spec['hotkey']} is already used by another program, so it may not work")
    return found


@lock.settings()
def sync(config: Config, where: Path | None = None) -> tuple[int, int]:
    """Make the shortcuts match the configuration. Returns (wanted, removed)."""
    where = where or folder()
    specs = shortcut_specs(config, where)
    shortcuts.check_foreign(PLACE, specs)
    keep = {os.path.normcase(spec["path"]) for spec in specs}
    stale = [path for path in shortcuts.own(where) if os.path.normcase(path) not in keep]
    shortcuts.change(PLACE, where, specs, stale)
    return len(specs), len(stale)


@lock.settings()
def remove(where: Path | None = None) -> int:
    """Remove every keyboard shortcut MenuForge made; copied first, put back on failure."""
    where = where or folder()
    stale = shortcuts.own(where)
    shortcuts.change(PLACE, where, [], stale)
    return len(stale)
