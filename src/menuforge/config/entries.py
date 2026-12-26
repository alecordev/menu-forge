"""Add, change, move and delete menu entries in the user's TOML file.

Like ``edit``: works on lines, keeps everything else, and proves the result against the data.
An entry is named by where it is: ("quick", 5, 2) is the third item of the sixth [[quick]].
"""

import copy
import dataclasses
import functools
import tomllib
from collections.abc import Mapping
from typing import Any

from menuforge.config.edit import Statement, comment_of, key_of, proven, put, statements, toml

ROOTS = ("menu", "quick", "sendto")
Path = tuple[Any, ...]  # a root name, then indexes


@dataclasses.dataclass(slots=True)
class _Block:
    path: Path
    first: int  # the [[header]]
    own: int  # one past its own last line
    end: int  # one past the last line of everything in it


@functools.lru_cache(maxsize=4096)
def _names(header: str) -> tuple[str, ...]:
    names, inner = [], tomllib.loads(header)
    while inner:
        ((name, inner),) = inner.items()
        names.append(name)
        inner = inner[0] if isinstance(inner, list) else inner
    return tuple(names)


def _blocks(lines: list[str]) -> list[_Block]:
    blocks: list[_Block] = []
    counts: dict[Path, int] = {}
    newest: dict[int, _Block] = {}  # depth -> the entry that further items belong to
    current: list[_Block] = []  # what the coming lines are part of
    direct: _Block | None = None  # the entry they are keys of
    for statement in statements(lines):
        header = lines[statement.first].strip()
        if not statement.key:
            names = _names(header)
            depth = len(names)
            current, direct = [], None
            if names[0] in ROOTS and header.startswith("[[") and set(names[1:]) <= {"items"}:
                above = newest[depth - 1].path if depth > 1 else (names[0],)
                index = counts.get(above, 0)
                counts[above] = index + 1
                block = _Block((*above, index), statement.first, 0, 0)
                blocks.append(block)
                newest[depth] = block
                for deeper in [d for d in newest if d > depth]:
                    del newest[deeper]
                block.own = statement.last + 1
                direct = block
                current = [newest[d] for d in range(1, depth + 1)]
            elif names[0] in ROOTS and newest:
                current = [newest[d] for d in sorted(newest) if d < depth]  # [menu.options]
        elif direct is not None:
            direct.own = statement.last + 1
        for block in current:
            block.end = statement.last + 1
    return blocks


def _find(blocks: list[_Block], path: Path) -> _Block:
    found = next((block for block in blocks if block.path == path), None)
    if found is None:
        raise ValueError("not written as a [[table]] of its own")
    return found


def _start(lines: list[str], block: _Block) -> int:
    """With the comment lines that stand directly above the entry."""
    first = block.first
    while first and lines[first - 1].lstrip().startswith("#"):
        first -= 1
    return first


def _cut(lines: list[str], first: int, end: int) -> None:
    if end < len(lines) and not lines[end].strip():
        end += 1  # and the blank line after it
    del lines[first:end]


def _siblings(data: dict[str, Any], path: Path) -> list[Any]:
    """The list that holds ``path``."""
    found: Any = data.setdefault(path[0], [])
    for index in path[1:-1]:
        found = found[index]["items"]
    if not isinstance(found, list):
        raise TypeError
    return found


def _written(root: str, depth: int, table: Mapping[str, Any]) -> list[str]:
    indent = "  " * depth
    lines = ["", f"{indent}[[{'.'.join([root, *['items'] * depth])}]]"]
    lines += [
        f"{indent}{key_of(key)} = {toml(value)}" for key, value in table.items() if key != "items"
    ]
    for item in table.get("items", []):
        lines += _written(root, depth + 1, item)
    return lines


def _end_of(lines: list[str], blocks: list[_Block], parent: Path) -> int:
    """The line where the next entry of a menu goes."""
    if len(parent) > 1:
        return _find(blocks, parent).end
    return max((b.end for b in blocks if b.path[0] == parent[0]), default=len(lines))


def _insert(lines: list[str], at: int, new: list[str]) -> None:
    """Put an entry in, after a blank line."""
    while at == len(lines) and lines and not lines[-1].strip():
        lines.pop()
        at -= 1
    lines[at:at] = ["", *new] if at < len(lines) else ["", *new, ""]


def add(text: str, parent: Path, table: Mapping[str, Any], after: Path | None = None) -> str:
    """Put a new entry last in ``parent``: a root such as ("quick",), or a submenu.
    ``after`` is an entry of that menu to put it behind instead."""

    def change(lines: list[str], data: dict[str, Any]) -> None:
        blocks = _blocks(lines)
        siblings = _siblings(data, (*parent, 0))
        siblings.insert(len(siblings) if after is None else after[-1] + 1, copy.deepcopy(table))
        at = _end_of(lines, blocks, parent) if after is None else _find(blocks, after).end
        _insert(lines, at, _written(parent[0], len(parent) - 1, table)[1:])

    return proven(text, change)


def duplicate(text: str, path: Path) -> str:
    """Repeat an entry right behind itself, ids included: the caller changes those."""

    def change(lines: list[str], data: dict[str, Any]) -> None:
        block = _find(_blocks(lines), path)
        siblings = _siblings(data, path)
        siblings.insert(path[-1] + 1, copy.deepcopy(siblings[path[-1]]))
        _insert(lines, block.end, lines[block.first : block.end])

    return proven(text, change)


def transfer(text: str, path: Path, parent: Path) -> str:
    """Take an entry to the end of another menu, with its comments and layout."""

    def change(lines: list[str], data: dict[str, Any]) -> None:
        blocks = _blocks(lines)
        block = _find(blocks, path)
        at, first = _end_of(lines, blocks, parent), _start(lines, block)
        if parent[: len(path)] == path:
            raise ValueError("into itself")
        new = lines[first : block.end]
        for statement in statements(lines):
            if not statement.key and block.first <= statement.first < block.end:
                line = lines[statement.first]
                names = [parent[0], *["items"] * (len(parent) - 1)]
                names += _names(line.strip())[len(path) - 1 :]
                left, right = ("[[", "]]") if line.lstrip().startswith("[[") else ("[", "]")
                new[statement.first - first] = (
                    line[: len(line) - len(line.lstrip())]
                    + f"{left}{'.'.join(map(key_of, names))}{right}{comment_of(line)}"
                )
        target, source = _siblings(data, (*parent, 0)), _siblings(data, path)
        target.append(source[path[-1]])
        del source[path[-1]]
        if not source:
            _drop_empty(data, path)
        if at > first:
            _insert(lines, at, new)
            _cut(lines, first, block.end)
        else:
            before = len(lines)
            _insert(lines, at, new)
            grown = len(lines) - before
            _cut(lines, first + grown, block.end + grown)

    return proven(text, change)


def update(text: str, path: Path, values: Mapping[str, Any]) -> str:
    """Set keys of an entry; None removes a key."""

    def change(lines: list[str], data: dict[str, Any]) -> None:
        entry = _siblings(data, path)[path[-1]]
        for key, value in values.items():
            block = _find(_blocks(lines), path)
            header = lines[block.first]
            there: list[Statement] = [
                s for s in statements(lines) if block.first <= s.first < block.own
            ]
            put(lines, there, key, value, header[: len(header) - len(header.lstrip())])
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value

    return proven(text, change)


def delete(text: str, path: Path) -> str:
    def change(lines: list[str], data: dict[str, Any]) -> None:
        block = _find(_blocks(lines), path)
        _cut(lines, _start(lines, block), block.end)
        siblings = _siblings(data, path)
        del siblings[path[-1]]
        if not siblings:
            _drop_empty(data, path)

    return proven(text, change)


def _drop_empty(data: dict[str, Any], path: Path) -> None:
    """In TOML an array of tables without a table is no array at all."""
    if len(path) == 2:
        del data[path[0]]
    else:
        del _siblings(data, path[:-1])[path[-2]]["items"]


def move(text: str, path: Path, step: int) -> str:
    """Swap an entry with the one before (-1) or after (+1) it in the same menu."""

    def change(lines: list[str], data: dict[str, Any]) -> None:
        blocks = _blocks(lines)
        index = path[-1]
        upper, lower = sorted((index, index + step))
        a, b = (_find(blocks, (*path[:-1], i)) for i in (upper, lower))
        a_first, b_first = _start(lines, a), _start(lines, b)
        lines[a_first : b.end] = [
            *lines[b_first : b.end],
            *lines[a.end : b_first],
            *lines[a_first : a.end],
        ]
        siblings = _siblings(data, path)
        siblings[upper], siblings[lower] = siblings[lower], siblings[upper]

    return proven(text, change)
