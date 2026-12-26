"""Making and changing menu entries for the settings window, without window code.

Everything works on a draft: the text of the configuration file with the changes so far.
Nothing reaches the disk before ``control.save``.
"""

import dataclasses
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from menuforge.commands.launch import split_args
from menuforge.config import edit, entries, model
from menuforge.core import cmdline
from menuforge.core.options import OptionSpec, coerce, schema
from menuforge.core.registry import registry
from menuforge.core.template import Expander
from menuforge.errors import ConfigError, OptionError
from menuforge.shell import menu
from menuforge.ui.prompt import NullPrompter

Place = entries.Path


def parse(text: str, path: Path) -> model.Config:
    """The configuration a draft stands for, or an error that says what is wrong with it."""
    return checked(model.parse(tomllib.loads(text), path))


def checked(config: model.Config) -> model.Config:
    if problems := model.validate_commands(config):
        raise ConfigError("\n".join(problems))
    for entry in config.entries():
        if entry.command == "exec":
            _check_templates(entry)
    return config


def _check_templates(entry: model.MenuEntry) -> None:
    # Enough items for {path9}; what is really selected is only known at click time.
    probe = Expander([Path(f"C:/{n}") for n in range(9)], NullPrompter(), plan_only=True)
    options = entry.options
    try:
        probe.expand_args(
            [options["program"], *(options.get("args") or []), options.get("cwd", "")]
        )
    except OptionError as exc:
        raise ConfigError(f"'{entry.title or entry.id}': {exc}") from None


def places(config: model.Config) -> Iterator[tuple[Place, model.MenuEntry]]:
    """Every entry, submenu and separator with where it is in the file."""

    def walk(above: Place, items: list[model.MenuEntry]) -> Iterator[tuple[Place, model.MenuEntry]]:
        for index, entry in enumerate(items):
            yield (*above, index), entry
            yield from walk((*above, index), entry.items)

    for root in entries.ROOTS:
        yield from walk((root,), getattr(config, root))


# ------------------------------------------------------------- command lines


def command_line(options: Mapping[str, Any]) -> str | None:
    """Program and arguments as one line to edit; None if that cannot be written as one."""
    args = options.get("args")
    words = [str(options.get("program", "")), *(["{paths}"] if args is None else args)]
    line = " ".join(f'"{w}"' if not w or " " in w or "\t" in w else w for w in words)
    return line if split_args(line) == words else None


def exec_options(line: str, others: Mapping[str, Any]) -> dict[str, Any]:
    """Options for ``exec`` from an edited line; only what differs from the defaults."""
    words = split_args(line)
    if not words or not words[0]:
        raise OptionError("Say what to run.")
    options = {**others, "program": words[0], "args": words[1:]}
    if words[0].lower() in cmdline.INTERNAL or cmdline.OPERATORS & set(words):
        options["shell"] = True  # it cannot work without
    if options["args"] == ["{paths}"]:
        del options["args"]
    return presets("exec", options)


def form_specs(command: str) -> list[OptionSpec]:
    """Options that can be preset. A password never is: the file is not a safe place."""
    return [spec for spec in schema(registry.get(command).Options) if not spec.secret]


def presets(command: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Values from a form as they go in the file: the right types, and no defaults."""
    found: dict[str, Any] = {}
    for spec in form_specs(command):
        value = raw.get(spec.name, raw.get(spec.name.replace("_", "-")))
        if value is None or (spec.required and value in ("", [])):
            continue  # asked for when the entry is used
        value = coerce(spec, value)
        if spec.required or value != spec.default:
            if isinstance(value, Path):
                value = str(value)
            elif isinstance(value, list):
                value = [str(v) if isinstance(v, Path) else v for v in value]
            found[spec.name] = value
    return found


def answered(command: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Like ``presets``, for a dialog that was filled in to use the command: what it asked for is
    kept even where it is the default, or it would be asked for again."""
    found = presets(command, raw)
    for spec in form_specs(command):
        if spec.prompt and not spec.required and spec.name in raw and spec.name not in found:
            value = coerce(spec, raw[spec.name])
            if value not in (None, []):  # nothing was given, so it is asked for again
                found[spec.name] = value
    return found


# --------------------------------------------------------------- the entries


@dataclasses.dataclass(slots=True)
class Item:
    """What the editor asks for."""

    title: str
    command: str = ""  # empty for a submenu
    options: dict[str, Any] = dataclasses.field(default_factory=dict)
    icon: str = ""
    when: model.When | None = None
    preview: bool | None = None  # not in the editor, which leaves it as it is


def default_when(command: str) -> model.When:
    return menu.effective_when(model.MenuEntry(command=command))


def _table(item: Item, root: str) -> dict[str, Any]:
    """The TOML keys of an item; None where there is nothing to say."""
    when: dict[str, Any] | None = None
    if item.command and item.when is not None and item.when != default_when(item.command):
        usual = dataclasses.asdict(model.When())
        when = {k: v for k, v in dataclasses.asdict(item.when).items() if v != usual[k]}
        when = when or {"files": True}
    table: dict[str, Any] = {
        "name" if root == "sendto" else "title": item.title.strip() or None,
        "command": item.command or None,
        "options": item.options or None,
        "icon": item.icon.strip() or None,
        "preview": item.preview,
    }
    if root != "sendto" and item.command:
        table["when"] = when
    return table


def _entries_only(text: str) -> model.Config:
    """What a draft has in its menus. Without the plugin folders: they may be relative to the
    file, whose place is not known here, and ids do not depend on them."""
    data = tomllib.loads(text)
    settings = data.get("settings", {})
    for key in [key for key in settings if key.replace("-", "_") == "plugin_paths"]:
        del settings[key]
    return model.parse(data)


def taken_ids(text: str) -> set[str]:
    config = _entries_only(text)
    return {entry.id.lower() for _place, entry in places(config) if entry.id}


def fresh(wish: str, taken: set[str]) -> str:
    """An id nobody has yet; it is taken from now on."""
    base = model.slug(wish) or "entry"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    taken.add(name)
    return name


def usual_title(command: str) -> str:
    return registry.get(command).title.rstrip(". ")


def add(text: str, parent: Place, item: Item, submenu: str = "", after: Place | None = None) -> str:
    """The draft with a new entry at the end of ``parent`` (or behind ``after``, which is in it),
    or in a new submenu there."""
    if not item.title.strip():
        raise OptionError("Give the entry a name.")
    taken = taken_ids(text)
    entry_id = fresh(item.title, taken)
    table = {k: v for k, v in _table(item, parent[0]).items() if v is not None}
    table = {"id": entry_id, **table}
    if submenu.strip():
        if parent[0] == "sendto":
            raise OptionError("The Send to menu has no submenus.")
        table = {"id": fresh(submenu, taken), "title": submenu.strip(), "items": [table]}
    return entries.add(text, parent, table, after)


def change(text: str, path: Path, place: Place, item: Item) -> str:
    """The draft with an entry changed. Keys the editor does not show stay as they are."""
    config = model.parse(tomllib.loads(text), path)
    old = dict(places(config))[place]
    before = Item(old.title, old.command, old.options, old.icon, old.when)
    if not item.title.strip() and (old.is_submenu or place[0] == "sendto"):
        raise OptionError("Give the entry a name.")
    if item.command and item.when is None:
        item = dataclasses.replace(item, when=default_when(item.command))
    if old.command and before.when is None:
        before.when = default_when(old.command)
    was, now = _table(before, place[0]), _table(item, place[0])
    values = {key: value for key, value in now.items() if value != was.get(key)}
    if place[0] == "sendto" and "name" in values and "title" in raw(text, place):
        values["title"] = values.pop("name")
    if old.command and not raw(text, place).get("id"):
        # The id came from the title or command. Write it down before those change, or the
        # keyboard shortcut and the installed menu would no longer find the entry.
        values = {"id": old.id, **values}
    return entries.update(text, place, values) if values else text


def raw(text: str, place: Place) -> dict[str, Any]:
    found: Any = tomllib.loads(text)[place[0]][place[1]]
    for index in place[2:]:
        found = found["items"][index]
    return dict(found)


def switch_on(text: str, place: Place) -> str:
    """Take back an ``enabled = false`` written in the file itself."""
    return entries.update(text, place, {"enabled": None})


def whole(text: str, place: Place) -> Place:
    """What has to go when ``place`` does: a submenu cannot stay without entries."""
    while len(place) > 2:
        items = raw(text, place[:-1])["items"]
        if any(i != place[-1] and not item.get("separator") for i, item in enumerate(items)):
            break
        place = place[:-1]
    return place


def _entries_in(text: str, place: Place) -> list[tuple[Place, model.MenuEntry]]:
    """The entry at ``place`` and all in it, without separators."""
    config = _entries_only(text)
    return [(p, e) for p, e in places(config) if p[: len(place)] == place and not e.separator]


def add_separator(text: str, after: Place) -> str:
    return entries.add(text, after[:-1], {"separator": True}, after)


def duplicate(text: str, place: Place) -> str:
    """A copy right behind the original, under ids of its own."""
    taken, found = taken_ids(text), _entries_in(text, place)
    text = entries.duplicate(text, place)
    at = len(place) - 1
    for old, entry in found:
        new = (*place[:-1], place[-1] + 1, *old[at + 1 :])
        values = {"id": fresh(entry.id or entry.title, taken)}
        if old == place:
            key = "name" if "name" in raw(text, new) else "title"
            values[key] = f"{entry.title or usual_title(entry.command)} (copy)"
        text = entries.update(text, new, values)
    return text


def pin(text: str, place: Place) -> str:
    """Write down the ids that follow from titles or places, before those change."""
    taken = taken_ids(text)
    for where, entry in _entries_in(text, place):
        if not raw(text, where).get("id"):
            text = entries.update(text, where, {"id": entry.id or fresh(entry.title, taken)})
    return text


def relocate(text: str, place: Place, parent: Place) -> str:
    """Take an entry to the end of another menu. ``pin`` it first."""
    table = raw(text, place)
    if parent[0] == "sendto" != place[0]:
        if "command" not in table:
            raise OptionError("The Send to menu takes only single entries.")
        values: dict[str, Any] = {key: None for key in ("when", "preview", "title") if key in table}
        name = table.get("title") or usual_title(table["command"])
        text = entries.update(text, place, {**values, "name": name})
    elif place[0] == "sendto" != parent[0] and "name" in table:
        text = entries.update(text, place, {"name": None, "title": table["name"]})
    text = entries.transfer(text, place, parent)
    above = place[:-1]
    while len(above) > 1 and all(i.get("separator") for i in raw(text, above).get("items", [])):
        text, above = entries.delete(text, above), above[:-1]
    return text


def delete(text: str, path: Path, place: Place) -> str:
    config = model.parse(tomllib.loads(text), path)
    gone = {e.id for e in dict(places(config))[place].walk() if e.command}
    keys = {raw: None for raw in tomllib.loads(text).get("hotkeys", {})
            if raw.lower() in {ref.lower() for ref in gone}}  # fmt: skip
    if keys:
        text = edit.edit(text, {"hotkeys": keys})
    return entries.delete(text, place)
