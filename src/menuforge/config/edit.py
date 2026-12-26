"""Change values in the user's TOML file and leave every other character alone.

Works on lines, and then proves the result: the edited text must parse to exactly the old
data plus the wanted changes, or nothing is returned. So an unusual layout can only lead to
a refusal, never to a damaged file.
"""

import copy
import dataclasses
import functools
import json
import tomllib
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from menuforge.errors import ConfigError


@dataclasses.dataclass(frozen=True, slots=True)
class Statement:
    section: str  # "" for anything but a plain [name]
    key: str  # "" for the section header itself
    first: int
    last: int


# One edit reads the same lines many times over, and most lines are the same in the next one.
@functools.lru_cache(maxsize=4096)
def _section(header: str) -> str:
    ((name, content),) = tomllib.loads(header).items()
    return name if content == {} else ""


@functools.lru_cache(maxsize=4096)
def _key(statement: str) -> str:
    """The key of a whole ``key = value``; an error if it goes on after this text."""
    return next(iter(tomllib.loads(statement)))


def statements(lines: list[str]) -> Iterator[Statement]:
    section, at = "", 0
    while at < len(lines):
        text = lines[at].strip()
        if not text or text.startswith("#"):
            at += 1
            continue
        if text.startswith("["):
            section = _section(text)
            yield Statement(section, "", at, at)
            at += 1
            continue
        last = at
        while True:  # a value may go on over several lines
            try:
                key = _key("\n".join(lines[at : last + 1]))
                break
            except tomllib.TOMLDecodeError:
                last += 1
                if last >= len(lines):
                    raise
        yield Statement(section, key, at, last)
        at = last + 1


def toml(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(map(toml, value)) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key_of(k)} = {toml(v)}" for k, v in value.items()) + " }"
    if isinstance(value, bool | int | float):
        return json.dumps(value)
    return json.dumps(str(value), ensure_ascii=False)


def comment_of(line: str) -> str:
    """The comment after a value, with the space before it."""
    for at, char in enumerate(line):
        if char == "#":
            try:
                same = tomllib.loads(line[:at]) == tomllib.loads(line)
            except tomllib.TOMLDecodeError:
                continue
            if same:
                return line[len(line[:at].rstrip()) :]
    return ""


def key_of(name: str) -> str:
    plain = name.isascii() and name.replace("_", "").replace("-", "").isalnum()
    return name if plain else toml(name)


def put(lines: list[str], there: list[Statement], key: str, value: Any, indent: str = "") -> None:
    """Set a key among the statements of one table, or remove it when ``value`` is None."""
    found = next((s for s in there if s.key == key), None)
    if found is None:
        if value is not None:
            lines.insert(there[-1].last + 1, f"{indent}{key_of(key)} = {toml(value)}")
        return
    if value is None:
        del lines[found.first : found.last + 1]
        return
    line = lines[found.first]
    comment = comment_of(line) if found.first == found.last else ""
    lines[found.first : found.last + 1] = [f"{line[: line.index('=') + 1]} {toml(value)}{comment}"]


def proven(text: str, change: Callable[[list[str], dict[str, Any]], None]) -> str:
    """Let ``change`` edit the lines and, separately, the data; both must come to the same."""
    newline = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    try:
        lines, wanted = text.split("\n"), copy.deepcopy(tomllib.loads(text))
        change(lines, wanted)
        result = "\n".join(lines)
        same = tomllib.loads(result) == wanted
    except (ValueError, LookupError, AttributeError, TypeError):
        same = False
    if not same:
        raise ConfigError(
            "the configuration file is laid out in a way that cannot be edited safely from here; "
            "nothing was changed. Edit it by hand: menuforge config edit"
        )
    return result.replace("\n", newline)


def edit(text: str, changes: Mapping[str, Mapping[str, Any]]) -> str:
    """``changes`` is {section: {key: value, or None to remove it}}."""

    def change(lines: list[str], data: dict[str, Any]) -> None:
        for section, values in changes.items():
            table = data.setdefault(section, {}) if values else {}
            for key, value in values.items():
                there = [s for s in statements(lines) if s.section == section]
                if not there and value is not None:
                    while lines and not lines[-1].strip():
                        lines.pop()
                    lines += [*([""] if lines else []), f"[{section}]", ""]
                    there = [s for s in statements(lines) if s.section == section]
                put(lines, there, key, value)
                if value is None:
                    table.pop(key, None)
                else:
                    table[key] = value

    return proven(text, change)
