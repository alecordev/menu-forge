"""Undo journal: every move/rename/mkdir of a run is recorded as one batch.

A batch is written while the run goes on (``<time>-<command>.live``) and gets its final
name (``.jsonl``) when the run ends. So a run that is killed can still be undone. The
running command keeps its file open, which is how others tell a run that is still going
from one that died: no process ids, nothing to clean up after a crash.
"""

import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import BinaryIO

from menuforge.core import lock
from menuforge.core.util import is_cross_volume, move_across, rename_new

_LIVE = ".live"


class Journal:
    """Records the reversible operations of one command run, each as it happens."""

    def __init__(self, directory: Path, label: str, keep: int = 50) -> None:
        self._directory = directory
        self._label = label
        self._keep = keep
        self._file: BinaryIO | None = None
        self._path = directory
        self._lock = threading.Lock()
        self.problem = ""  # why the rest of the run could not be recorded

    def record(self, op: str, src: str, dst: str = "") -> None:
        """Call right after the operation. Never raises: the operation did succeed."""
        line = (json.dumps({"op": op, "src": src, "dst": dst}) + "\n").encode("ascii")
        with self._lock:
            if self.problem:
                return
            try:
                if self._file is None:
                    self._file = self._open()
                # Unbuffered, so it is out of this process even if that is killed next.
                if self._file.write(line) != len(line):
                    raise OSError("disk full")
            except OSError as exc:
                self.problem = exc.strerror or str(exc)

    def _open(self) -> BinaryIO:
        self._directory.mkdir(parents=True, exist_ok=True)
        while True:
            self._path = self._directory / f"{time.time_ns()}-{self._label}{_LIVE}"
            with contextlib.suppress(FileExistsError):  # another run in the same instant
                fh = open(self._path, "xb", buffering=0)  # noqa: SIM115 - open until close()
                _mark_in_use(fh)
                return fh

    def close(self) -> Path | None:
        """Finish the batch. Returns its file, or None if there is nothing to undo."""
        with self._lock:
            if self._file is None:
                return None
            self._file.close()
            self._file = None
            path = self._path
            # Named after the end of the run: "last" means finished last. If renaming
            # fails, the batch simply counts as one of an interrupted run.
            with contextlib.suppress(OSError):
                while path.suffix == _LIVE:
                    final = self._directory / f"{time.time_ns()}-{self._label}.jsonl"
                    with contextlib.suppress(FileExistsError):
                        rename_new(path, final)
                        path = final
        for old in batches(self._directory)[: -max(self._keep, 1)]:
            with contextlib.suppress(OSError):
                old.unlink()
        return path


def _mark_in_use(fh: BinaryIO) -> None:
    """Windows needs no mark: a file that Python has open cannot be renamed there."""
    if sys.platform != "win32":
        import fcntl

        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _in_use(path: Path) -> bool:
    """Whether the run that writes this batch is still going. Changes nothing."""
    try:
        if sys.platform == "win32":
            os.rename(path, path)
        else:
            import fcntl

            with open(path, "rb") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def _write(path: Path, ops: list[dict[str, str]]) -> None:
    """Write a batch atomically: a half-written journal is worse than none."""
    temp = path.with_suffix(".partial")
    with open(temp, "w", encoding="utf-8") as fh:
        for op in ops:
            fh.write(json.dumps(op) + "\n")
    os.replace(temp, path)


def batches(directory: Path) -> list[Path]:
    """Batches that can be undone, oldest first. Includes those of interrupted runs, but
    not of a run that is still going."""
    found: list[tuple[int, str, Path]] = []
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        for path in directory.iterdir():
            if path.suffix == ".jsonl":
                started = path.name.split("-", 1)[0]
                found.append((int(started) if started.isdecimal() else 0, path.name, path))
            elif path.suffix == _LIVE and not _in_use(path):
                with contextlib.suppress(FileNotFoundError):
                    # Its name says when it started; what counts is when it was last active.
                    found.append((path.stat().st_mtime_ns, path.name, path))
    return [path for _when, _name, path in sorted(found)]


def interrupted(batch: Path) -> bool:
    """True for the batch of a run that was killed before it finished."""
    return batch.suffix == _LIVE


def _read(path: Path) -> list[dict[str, str]]:
    """Operations of a batch. Damaged lines are dropped (the rest can still be undone)."""
    ops = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                op = json.loads(line)
            except ValueError:
                continue
            if isinstance(op, dict) and {"op", "src", "dst"} <= set(op):
                ops.append(op)
    return ops


def _move_back(dst: str, src: str) -> None:
    try:
        rename_new(Path(dst), Path(src))
    except OSError as exc:
        # The original move crossed volumes, so the way back does too.
        if not is_cross_volume(exc):
            raise
        move_across(Path(dst), Path(src))


def _drive_ready(path: str) -> bool:
    """False when the drive or share itself is missing (unplugged, offline)."""
    anchor = Path(path).anchor
    return not anchor or os.path.exists(anchor)


def undo_last(directory: Path, dry_run: bool = False) -> tuple[str, list[str], list[str]]:
    """Revert the most recent batch; see ``_undo_last``. One process at a time."""
    if dry_run:
        return _undo_last(directory, dry_run=True)
    with lock.undo():
        return _undo_last(directory, dry_run=False)


def _undo_last(directory: Path, *, dry_run: bool) -> tuple[str, list[str], list[str]]:
    """Revert the most recent batch.

    Returns (label, reverted descriptions, problems). Operations that could not
    be reverted stay in the batch so a later undo retries only those; the batch
    file is removed once nothing is left.
    """
    files = batches(directory)
    if not files:
        return "", [], []
    path = files[-1]
    label = path.stem.split("-", 1)[-1]
    ops = _read(path)
    done: list[str] = []
    problems: list[str] = []
    remaining: list[dict[str, str]] = []
    # A dry run has to see the effect of the reversals it has already planned
    # (undoing a->b, c->a frees "a" before it is needed), so it tracks them.
    freed: set[str] = set()
    taken: set[str] = set()

    def exists(name: str) -> bool:
        key = os.path.normcase(name)
        return key in taken or (key not in freed and os.path.lexists(name))

    for op in reversed(ops):
        src, dst = op["src"], op["dst"]
        where = dst if op["op"] == "move" else src
        if not _drive_ready(where):
            # Not the same as "deleted": it can still be undone once the drive is back.
            problems.append(f"drive not available, kept for a later undo: {where}")
            remaining.append(op)
            continue
        try:
            if op["op"] == "move":
                if not exists(dst):
                    problems.append(f"missing, cannot restore: {dst}")
                    continue  # gone for good: retrying cannot help, so it is dropped
                if exists(src) and os.path.normcase(src) != os.path.normcase(dst):
                    problems.append(f"original location is occupied: {src}")
                    remaining.append(op)
                    continue
                if dry_run:
                    freed.add(os.path.normcase(dst))
                    freed.discard(os.path.normcase(src))
                    taken.discard(os.path.normcase(dst))
                    taken.add(os.path.normcase(src))
                else:
                    Path(src).parent.mkdir(parents=True, exist_ok=True)
                    _move_back(dst, src)
                done.append(f"{dst} -> {src}")
            elif op["op"] == "mkdir" and os.path.isdir(src):
                # A dry run has not moved the contents back out, so it cannot judge emptiness.
                if not dry_run:
                    if os.listdir(src):
                        problems.append(f"folder not empty, kept: {src}")
                        remaining.append(op)
                        continue
                    os.rmdir(src)
                done.append(f"removed {src}")
        except OSError as exc:
            problems.append(f"{dst or src}: {exc}")
            remaining.append(op)
    if not dry_run:
        if remaining:
            _write(path, list(reversed(remaining)))
        else:
            path.unlink()
    return label, done, problems
