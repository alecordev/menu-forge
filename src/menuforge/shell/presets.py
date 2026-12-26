"""Going from one of the menus that come with MenuForge to the other, in whole or in part.

Nothing is lost on the way: the full menu adds what is missing, the short one only unticks.
"""

import dataclasses
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from menuforge.config import edit, entries, model
from menuforge.errors import ConfigError
from menuforge.shell import custom


def _carry(text: str, data: Mapping[str, Any]) -> str:
    """One of our files with the settings and keyboard shortcuts of ``data``."""
    ours = tomllib.loads(text)
    settings = {k.replace("-", "_"): v for k, v in data.get("settings", {}).items()}
    keys = data.get("hotkeys", {})
    changes: dict[str, dict[str, Any]] = {
        "settings": {k: v for k, v in settings.items() if ours["settings"].get(k) != v},
        "hotkeys": {k: v for k, v in keys.items() if ours["hotkeys"].get(k) != v}
        | {k: None for k in ours["hotkeys"] if k not in keys},
    }
    return edit.edit(text, changes)


def _untouched(text: str, data: Mapping[str, Any]) -> bool:
    """Whether this is our short file with nothing but other settings and shortcuts."""
    return _carry(model.default_text(), data) == text


@dataclasses.dataclass(slots=True)
class _Lack:
    """An entry of the full menu, or what is in one of its submenus, that a file does not have."""

    root: str
    entry: model.MenuEntry
    table: dict[str, Any]
    inside: list[tuple[model.MenuEntry, dict[str, Any]]]  # of a submenu: what is missing in it


def _lacking(mine: model.Config) -> Iterator[_Lack]:
    ids = {entry.id.lower() for entry in mine.entries()}
    text = model.default_text(full=True)
    raw, shipped = tomllib.loads(text), model.parse(tomllib.loads(text))
    for root in entries.ROOTS:
        for entry, table in zip(getattr(shipped, root), raw[root], strict=True):
            if entry.command and entry.id.lower() not in ids:
                yield _Lack(root, entry, table, [])
            inside = [
                (item, values)
                for item, values in zip(entry.items, table.get("items", []), strict=True)
                if item.command and item.id.lower() not in ids
            ]
            if inside:
                yield _Lack(root, entry, table, inside)


def missing(draft: str, path: Path) -> list[tuple[str, str]]:
    """(reference, title) of what the full menu has and this file does not. A submenu is
    listed before what is missing in it."""
    found = []
    for lack in _lacking(model.parse(tomllib.loads(draft), path)):
        title = lack.entry.title or custom.usual_title(lack.entry.command)
        if lack.inside:
            found.append((f"@{lack.entry.id}", f"{title} >"))
            found += [
                (item.id, f"  {item.title or custom.usual_title(item.command)}")
                for item, _table in lack.inside
            ]
        else:
            found.append((lack.entry.id, title))
    return found


def with_full_menu(draft: str, path: Path, only: Sequence[str] | None = None) -> str:
    """The draft with every entry of the full menu, or with ``only`` those that have one of
    these references. What it has already stays as it is."""
    text = draft.replace("\r\n", "\n")
    data = tomllib.loads(text)
    if only is None and _untouched(text, data):
        # Then nothing of the user's is in the way of our own order and comments.
        result = _carry(model.default_text(full=True), data)
        return result.replace("\n", "\r\n") if "\r\n" in draft else result

    if only is not None:
        known = {ref.lower() for ref, _title in missing(draft, path)}
        if wrong := [ref for ref in only if ref.lower() not in known]:
            raise ConfigError(
                f"not among the entries your file lacks: {', '.join(wrong)}; see them with "
                "'menuforge config update'"
            )
    wanted = None if only is None else {ref.lower() for ref in only}
    mine = model.parse(data, path)
    submenus = {e.id.lower(): place for place, e in custom.places(mine) if e.is_submenu}
    for lack in _lacking(mine):
        name = lack.entry.id.lower()
        if not lack.inside:
            if wanted is None or name in wanted:
                draft = entries.add(draft, (lack.root,), lack.table)
            continue
        whole = wanted is None or f"@{name}" in wanted
        tables = [t for item, t in lack.inside if whole or item.id.lower() in (wanted or ())]
        if not tables:
            continue
        if place := submenus.get(name):
            for table in tables:
                draft = entries.add(draft, place, table)
        else:
            # With its lines between the entries, unless some of them stay out.
            all_of_it = len(tables) == sum(1 for item in lack.entry.items if item.command)
            items = lack.table["items"] if all_of_it else tables
            draft = entries.add(draft, (lack.root,), {**lack.table, "items": items})
    return draft


def ticks(config: model.Config, shown: Mapping[str, bool], *, full: bool) -> dict[str, bool]:
    """What to show for one of our menus. Entries that are not ours keep their tick.

    Only entries are switched off, not the submenus around them: an empty submenu does not
    show, and an entry of the user's in it still does.
    """
    ours, wanted = (
        {ref.lower() for ref, _entry, _on in model.refs(model.parse(tomllib.loads(text)))}
        for text in (model.default_text(full=True), model.default_text(full=full))
    )
    result = dict(shown)
    for ref, entry, _on in model.refs(config):
        if ref.lower() not in ours or not entry.enabled:  # "enabled = false" in the file wins
            continue
        if ref.lower() in wanted:
            result[ref] = True
        elif entry.command:
            result[ref] = False
    return result
