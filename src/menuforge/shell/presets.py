"""Going from one of the menus that come with MenuForge to the other, in the settings window.

Nothing is lost on the way: the full menu adds what is missing, the short one only unticks.
"""

import copy
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from menuforge.config import edit, entries, model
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


def with_full_menu(draft: str, path: Path) -> str:
    """The draft with every entry of the full menu; what it has already stays as it is."""
    text = draft.replace("\r\n", "\n")
    data = tomllib.loads(text)
    full = model.default_text(full=True)
    if _untouched(text, data):
        # Then nothing of the user's is in the way of our own order and comments.
        result = _carry(full, data)
        return result.replace("\n", "\r\n") if "\r\n" in draft else result

    mine = list(custom.places(model.parse(data, path)))
    ids = {entry.id.lower() for _place, entry in mine if entry.command}
    submenus = {entry.id.lower(): place for place, entry in mine if entry.is_submenu}
    shipped = model.parse(tomllib.loads(full))
    for root in entries.ROOTS:
        for index, entry in enumerate(getattr(shipped, root)):
            if entry.separator:
                continue
            table = copy.deepcopy(custom.raw(full, (root, index)))
            if entry.command:
                if entry.id.lower() not in ids:
                    draft = entries.add(draft, (root,), table)
                continue
            missing = [
                item
                for item, known in zip(table["items"], entry.items, strict=True)
                if known.command and known.id.lower() not in ids
            ]
            if place := submenus.get(entry.id.lower()):
                for item in missing:
                    draft = entries.add(draft, place, item)
            elif missing:
                if len(missing) < sum(1 for known in entry.items if known.command):
                    table["items"] = missing
                draft = entries.add(draft, (root,), table)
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
