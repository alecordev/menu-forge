"""Undo journal: every move/rename/mkdir of a run is recorded as one batch."""

import contextlib
import json
import os
import threading
import time
from pathlib import Path

from menuforge.core import lock
from menuforge.core.util import is_cross_volume, move_across, rename_new


class Journal:
    """Collects reversible operations for one command run."""

    def __init__(self, directory: Path, label: str, keep: int = 50) -> None:
        self._directory = directory
        self._label = label
        self._keep = keep
        self._ops: list[dict[str, str]] = []
        self._lock = threading.Lock()

    def record(self, op: str, src: str, dst: str = "") -> None:
        with self._lock:
            self._ops.append({"op": op, "src": src, "dst": dst})

    def close(self) -> Path | None:
        """Persist the batch. Returns the file written, or None if nothing to undo."""
        if not self._ops:
            return None
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / f"{time.time_ns()}-{self._label}.jsonl"
        _write(path, self._ops)
        self._ops = []
        for old in batches(self._directory)[: -max(self._keep, 1)]:
            with contextlib.suppress(OSError):
                old.unlink()
        return path


def _write(path: Path, ops: list[dict[str, str]]) -> None:
    """Write a batch atomically: a half-written journal is worse than none."""
    temp = path.with_suffix(".partial")
    with open(temp, "w", encoding="utf-8") as fh:
        for op in ops:
            fh.write(json.dumps(op) + "\n")
    os.replace(temp, path)


def batches(directory: Path) -> list[Path]:
    """Journal files, oldest first."""
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.jsonl"), key=lambda p: p.name)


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
