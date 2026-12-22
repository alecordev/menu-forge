"""Change values in the user's TOML file and leave every other character alone.

Works on lines, and then proves the result: the edited text must parse to exactly the old
data plus the wanted changes, or nothing is returned. So an unusual layout can only lead to
a refusal, never to a damaged file.
"""

import copy
import dataclasses
import json
import tomllib
from collections.abc import Iterator, Mapping
from typing import Any

from menuforge.errors import ConfigError


@dataclasses.dataclass(frozen=True, slots=True)
class _Statement:
    section: str  # "" for anything but a plain [name]
    key: str  # "" for the section header itself
    first: int
    last: int


def _statements(lines: list[str]) -> Iterator[_Statement]:
    section, at = "", 0
    while at < len(lines):
        text = lines[at].strip()
        if not text or text.startswith("#"):
            at += 1
            continue
        if text.startswith("["):
            parsed = tomllib.loads(text)
            ((section, content),) = parsed.items()
            section = section if content == {} else ""
            yield _Statement(section, "", at, at)
            at += 1
            continue
        last = at
        while True:  # a value may go on over several lines
            try:
                parsed = tomllib.loads("\n".join(lines[at : last + 1]))
                break
            except tomllib.TOMLDecodeError:
                last += 1
                if last >= len(lines):
                    raise
        yield _Statement(section, next(iter(parsed)), at, last)
        at = last + 1


def _toml(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml, value)) + "]"
    if isinstance(value, bool | int):
        return json.dumps(value)
    return json.dumps(str(value), ensure_ascii=False)


def _comment(line: str) -> str:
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


def _set(lines: list[str], section: str, key: str, value: Any) -> None:
    """Set a key, or remove it when ``value`` is None."""
    there = [s for s in _statements(lines) if s.section == section]
    found = next((s for s in there if s.key == key), None)
    if found is None:
        if value is None:
            return
        name = key if key.replace("_", "").replace("-", "").isalnum() else json.dumps(key)
        if not there:
            while lines and not lines[-1].strip():
                lines.pop()
            lines += [*([""] if lines else []), f"[{section}]", f"{name} = {_toml(value)}", ""]
        else:
            lines.insert(there[-1].last + 1, f"{name} = {_toml(value)}")
        return
    if value is None:
        del lines[found.first : found.last + 1]
        return
    line = lines[found.first]
    comment = _comment(line) if found.first == found.last else ""
    lines[found.first : found.last + 1] = [f"{line[: line.index('=') + 1]} {_toml(value)}{comment}"]


def edit(text: str, changes: Mapping[str, Mapping[str, Any]]) -> str:
    """``changes`` is {section: {key: value, or None to remove it}}."""
    newline = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    refusal = ConfigError(
        "the configuration file is laid out in a way that cannot be edited safely from here; "
        "nothing was changed. Edit it by hand: menuforge config edit"
    )
    try:
        wanted = copy.deepcopy(tomllib.loads(text))
        lines = text.split("\n")
        for section, values in changes.items():
            table = wanted.setdefault(section, {}) if values else {}
            for key, value in values.items():
                _set(lines, section, key, value)
                if value is None:
                    table.pop(key, None)
                else:
                    table[key] = value
        result = "\n".join(lines)
        same = tomllib.loads(result) == wanted
    except (tomllib.TOMLDecodeError, ValueError, AttributeError, TypeError):
        raise refusal from None
    if not same:
        raise refusal
    return result.replace("\n", newline)
