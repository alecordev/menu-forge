"""Owner and access rules as text (SDDL), and the record that makes changing them reversible.

Everything here is plain text and files; reading and writing the rules of a real file is in
core/winapi.py. A record is written before each change. Files are only ever added to: giving an
item back adds a line that says so, so a run that is killed loses nothing. A whole file goes once
nothing depends on it any more, see ``Records.tidy``.
"""

import contextlib
import json
import os
import re
import time
from pathlib import Path
from typing import TextIO

from menuforge.core.util import is_within
from menuforge.errors import CommandError

FORMAT = 1
_SDDL = re.compile(r"O:(?P<owner>S-[0-9A-Fa-fx-]+|[A-Z]{2})D:(?P<flags>[A-Z_]*)(?P<aces>\(.*\))?")


def _split(sddl: str) -> tuple[str, str, list[str]]:
    """(owner, flags, rules) of a text like O:BAD:PAI(A;;FA;;;SY)."""
    match = _SDDL.fullmatch(sddl)
    if not match:
        raise OSError(f"access rules of an unknown kind: {sddl}")
    aces, depth, start, quoted = [], 0, 0, False
    text = match["aces"] or ""
    for at, char in enumerate(text):  # a conditional rule has brackets inside
        if char == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif char == "(":
            if not depth:
                start = at
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                aces.append(text[start : at + 1])
    return match["owner"], match["flags"], aces


def granted(sddl: str, sid: str, *, folder: bool) -> str:
    """The same rules with ``sid`` as the owner and full access for it."""
    _owner, flags, aces = _split(sddl)
    if flags == "NO_ACCESS_CONTROL":  # everybody may do everything already
        return f"O:{sid}D:{flags}"
    rule = f"(A;{'OICI' if folder else ''};FA;;;{sid})"
    if rule not in aces:
        # Windows expects rules that deny first, and inherited ones last.
        at = 0
        while at < len(aces):
            kind, inherit = aces[at][1:].split(";")[:2]
            if "D" not in kind or "ID" in inherit:
                break
            at += 1
        aces.insert(at, rule)
    return f"O:{sid}D:{flags}{''.join(aces)}"


def writable(sddl: str) -> tuple[str, bool]:
    """What to pass to Windows to get exactly ``sddl``, and whether it is cut off from the
    rules of the folder above."""
    owner, flags, aces = _split(sddl)
    protected = flags != "NO_ACCESS_CONTROL" and "P" in flags
    if "AI" in flags and "AR" not in flags:
        flags += "AR"  # without it Windows drops the mark that rules are inherited (AI)
    return f"O:{owner}D:{flags}{''.join(aces)}", protected


class Records:
    """What items were like before their owner was changed."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._file: TextIO | None = None

    def _write(self, line: dict[str, object]) -> None:
        if self._file is None:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.folder / f"{time.time_ns():020}-{os.getpid()}.jsonl"
            self._file = path.open("x", encoding="utf-8", newline="\n")
            self._file.write(json.dumps({"menuforge_ownership": FORMAT}) + "\n")
        self._file.write(json.dumps(line) + "\n")
        self._file.flush()

    def add(self, path: Path, sddl: str) -> None:
        self._write({"path": str(path), "sddl": sddl})

    def given_back(self, path: Path) -> None:
        self._write({"path": str(path), "restored": True})

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def under(self, items: list[Path]) -> list[tuple[Path, str]]:
        """The original rules of these items and everything in them, as far as recorded."""
        found: dict[str, tuple[Path, str]] = {}
        for file in sorted(self.folder.glob("*.jsonl")):
            for path, sddl in self._read(file):
                key = os.path.normcase(path)
                if sddl is None:
                    found.pop(key, None)
                else:
                    # Taken twice: the first record is the one from before MenuForge.
                    found.setdefault(key, (Path(path), sddl))
        return [
            (path, sddl)
            for path, sddl in found.values()
            if any(is_within(path, item) for item in items)
        ]

    def tidy(self) -> int:
        """Delete the files that ``under`` gives the same answers without. Returns how many.

        A file has to stay while it holds the original rules of an item that was not given back,
        and also while it says "given back" of an item that a file which stays has a record of:
        without that line the item would count as taken again.
        """
        files = []
        for file in sorted(self.folder.glob("*.jsonl")):
            size = file.stat().st_size
            files.append((file, size, self._read(file)))
        source: dict[str, Path] = {}  # item not given back -> the file with its first record
        for file, _size, rows in files:
            for path, sddl in rows:
                key = os.path.normcase(path)
                if sddl is None:
                    source.pop(key, None)
                else:
                    source.setdefault(key, file)
        needed, gone = set(source.values()), 0
        recorded: set[str] = set()
        for file, size, rows in files:  # the oldest first: a run that is killed does no harm
            taken = {os.path.normcase(path) for path, sddl in rows if sddl is not None}
            given_back = {os.path.normcase(path) for path, sddl in rows if sddl is None}
            if file not in needed and not given_back & recorded:
                # Windows does not delete what another run has open; and one that has just
                # finished has made its file longer.
                with contextlib.suppress(OSError):
                    if file.stat().st_size == size:
                        file.unlink()
                        gone += 1
                        continue
            recorded |= taken
        return gone

    @staticmethod
    def _read(file: Path) -> list[tuple[str, str | None]]:
        lines = file.read_text("utf-8").split("\n")
        # A run that was killed can leave half a line at the end. That item was not changed yet.
        lines.pop()
        try:
            if lines and json.loads(lines[0]) != {"menuforge_ownership": FORMAT}:
                raise ValueError("another format")
            rows = [json.loads(line) for line in lines[1:]]
            return [(row["path"], None if row.get("restored") else row["sddl"]) for row in rows]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise CommandError(f"{file}: not a record of owners ({exc!r})") from None
