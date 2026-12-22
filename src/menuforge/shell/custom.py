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
    config = model.parse(tomllib.loads(text), path)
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


# --------------------------------------------------------------- the entries


@dataclasses.dataclass(slots=True)
class Item:
    """What the editor asks for."""

    title: str
    command: str = ""  # empty for a submenu
    options: dict[str, Any] = dataclasses.field(default_factory=dict)
    icon: str = ""
    when: model.When | None = None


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
    }
    if root != "sendto" and item.command:
        table["when"] = when
    return table


def _unique_id(config: model.Config, title: str) -> str:
    taken = {entry.id.lower() for _place, entry in places(config) if entry.id}
    base = model.slug(title) or "entry"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    return name


def add(text: str, path: Path, parent: Place, item: Item, submenu: str = "") -> str:
    """The draft with a new entry at the end of ``parent``, or in a new submenu there."""
    if not item.title.strip():
        raise OptionError("Give the entry a name.")
    config = model.parse(tomllib.loads(text), path)
    entry_id = _unique_id(config, item.title)
    table = {k: v for k, v in _table(item, parent[0]).items() if v is not None}
    table = {"id": entry_id, **table}
    if submenu.strip():
        if parent[0] == "sendto":
            raise OptionError("The Send to menu has no submenus.")
        table = {"id": _unique_id(config, submenu), "title": submenu.strip(), "items": [table]}
    return entries.add(text, parent, table)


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
    if place[0] == "sendto" and "name" in values and "title" in _raw(text, place):
        values["title"] = values.pop("name")
    if old.command and not _raw(text, place).get("id"):
        # The id came from the title or command. Write it down before those change, or the
        # keyboard shortcut and the installed menu would no longer find the entry.
        values = {"id": old.id, **values}
    return entries.update(text, place, values) if values else text


def _raw(text: str, place: Place) -> dict[str, Any]:
    found: Any = tomllib.loads(text)[place[0]][place[1]]
    for index in place[2:]:
        found = found["items"][index]
    return dict(found)


def switch_on(text: str, place: Place) -> str:
    """Take back an ``enabled = false`` written in the file itself."""
    return entries.update(text, place, {"enabled": None})


def whole(config: model.Config, place: Place) -> Place:
    """What has to go when ``place`` is deleted: a submenu cannot stay without entries."""
    everything = dict(places(config))
    while len(place) > 2:
        parent = everything[place[:-1]]
        if any(not e.separator and e is not everything[place] for e in parent.items):
            break
        place = place[:-1]
    return place


def delete(text: str, path: Path, place: Place) -> str:
    config = model.parse(tomllib.loads(text), path)
    gone = {e.id for e in dict(places(config))[place].walk() if e.command}
    keys = {raw: None for raw in tomllib.loads(text).get("hotkeys", {})
            if raw.lower() in {ref.lower() for ref in gone}}  # fmt: skip
    if keys:
        text = edit.edit(text, {"hotkeys": keys})
    return entries.delete(text, place)
