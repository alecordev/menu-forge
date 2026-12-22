"""Menu entries as a file of their own, to share them or to use them on another PC.

An imported entry can run anything, so ``describe`` shows all that is in it and nothing is
added before the user has seen that. A file is data from somewhere else: it is checked like
the configuration itself, and what would act without a click is left out.
"""

import copy
import tomllib
from collections.abc import Iterator, Sequence
from typing import Any

from menuforge.config import entries, model
from menuforge.config.edit import toml
from menuforge.core.options import schema
from menuforge.core.registry import registry
from menuforge.errors import ConfigError
from menuforge.shell import custom

KEY, VERSION = "menuforge_entries", 1
LIMIT = 1_000_000  # bytes
Tables = dict[str, list[dict[str, Any]]]


def _all(tables: Sequence[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for table in tables:
        yield table
        yield from _all(table.get("items", []))


def export(text: str, places: Sequence[custom.Place]) -> bytes:
    """The entries at ``places`` of a draft. What lies in a chosen submenu goes with it."""
    chosen = [p for p in sorted(set(places)) if not any(p[:n] in places for n in range(2, len(p)))]
    result = f"# Menu entries exported from MenuForge\n{KEY} = {VERSION}\n"
    for place in chosen:
        table = copy.deepcopy(custom.raw(text, place))
        for entry in _all([table]):
            entry.pop("enabled", None)
            if command := entry.get("command"):
                secret = {s.name for s in schema(registry.get(command).Options) if s.secret}
                options = entry.get("options", {})
                for name in [n for n in options if n.replace("-", "_") in secret]:
                    del options[name]
        result = entries.add(result, (place[0],), table)
    return result.encode("utf-8")


def read(data: bytes) -> tuple[Tables, list[str]]:
    """The entries in a file, checked, and what was left out of it."""
    if len(data) > LIMIT:
        raise ConfigError("this file is too large to be exported menu entries")
    try:
        found = tomllib.loads(data.decode("utf-8-sig").replace("\r\n", "\n"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError):
        raise ConfigError("this is not a file with exported menu entries") from None
    version = found.pop(KEY, None)
    if version is None:
        raise ConfigError("this is not a file with exported menu entries")
    if version != VERSION:
        raise ConfigError("this file was made by a newer MenuForge")
    if unknown := set(found) - set(entries.ROOTS):
        raise ConfigError(f"this file has more in it than menu entries: {sorted(unknown)}")
    custom.checked(model.parse(found))
    left_out = []
    for tables in found.values():
        for table in _all(tables):
            table.pop("enabled", None)
            # Explorer opens an icon as soon as the menu is shown: one on another computer
            # would tell that computer who you are.
            icon = table.get("icon", "").strip(" \t\"'@").replace("/", "\\")
            if icon.startswith("\\\\") or "%" in icon:
                del table["icon"]
                left_out.append(f"The icon of '{_name(table)}', because it may be on a network.")
    if not any(found.values()):
        raise ConfigError("there are no entries in this file")
    return found, left_out


def _plain(text: str) -> str:
    """Nothing invisible, and nothing that turns the reading direction around."""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)


def _name(table: dict[str, Any]) -> str:
    name = table.get("title") or table.get("name") or custom.usual_title(table["command"])
    return _plain(name)


def describe(tables: Tables, menus: dict[str, str]) -> str:
    """Everything the entries say, for the user to judge."""
    lines: list[str] = []

    def walk(items: list[dict[str, Any]], above: str) -> None:
        for table in items:
            if table.get("separator"):
                continue
            where = f"{above} > {_name(table)}"
            if "items" not in table:
                lines.append(where)
                options = dict(table.get("options", {}))
                line = custom.command_line(options) if table["command"] == "exec" else None
                if line is not None:
                    lines.append(f"    runs: {_plain(line)}")
                    options.pop("program")
                    options.pop("args", None)
                else:
                    lines.append(f"    command: {_plain(table['command'])}")
                rest = {k: v for k, v in table.items() if k in ("icon", "when", "ask", "preview")}
                for key, value in (options | rest).items():
                    lines.append(f"    {_plain(key)} = {_plain(toml(value))}")
                lines.append("")
            else:
                if icon := table.get("icon"):
                    lines.append(f"{where}\n    icon = {_plain(toml(icon))}\n")
                walk(table["items"], where)

    for root in entries.ROOTS:
        walk(tables.get(root, []), menus[root])
    return "\n".join(lines).rstrip()


def add(text: str, tables: Tables) -> str:
    """The draft with the entries added at the end of their menus, under ids of their own."""
    taken = custom.taken_ids(text)
    for root in entries.ROOTS:
        for table in copy.deepcopy(tables.get(root, [])):
            for entry in _all([table]):
                if not entry.get("separator"):
                    entry["id"] = custom.fresh(entry.get("id") or _name(entry), taken)
            text = entries.add(text, (root,), table)
    return text
