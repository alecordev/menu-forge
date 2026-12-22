"""Execution context: selection, report, and the file-operation layer.

Commands mutate the file system only through ``ctx.fs``. That one choke point
gives every command dry-run, cancellation, per-item error reporting and undo
journalling without having to implement any of them.
"""

import contextlib
import dataclasses
import os
import shutil
import stat
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from typing import Any, Literal

from menuforge.config.model import Settings
from menuforge.core import paths, recycling, winapi
from menuforge.core.clipboard import Clipboard, ReadOnlyClipboard, SystemClipboard
from menuforge.core.journal import Journal
from menuforge.core.parallel import default_workers
from menuforge.core.util import (
    copy_file,
    copy_tree,
    discard,
    force_remove,
    is_cross_volume,
    move_across,
    rename_new,
    replace_file,
    temp_sibling,
    unique_path,
)
from menuforge.errors import Cancelled, OptionError
from menuforge.ui.prompt import NullPrompter, Prompter

Status = Literal["ok", "planned", "skipped", "error", "info"]
Conflict = Literal["skip", "overwrite", "rename", "newer", "error"]
CONFLICTS: tuple[str, ...] = ("skip", "overwrite", "rename", "newer", "error")
Check = Callable[[], None]  # raises OSError to leave an item as it is
_TO_BIN = "to Recycle Bin"
_RECYCLE_AT_ONCE = 100  # items per call to Windows; cancelling takes effect between calls


@dataclasses.dataclass(frozen=True, slots=True)
class Entry:
    action: str
    path: str
    detail: str = ""
    status: Status = "ok"


class Report:
    """Thread-safe record of what a command did (or would do)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.entries: list[Entry] = []
        self.counts: Counter[str] = Counter()
        self.data: dict[str, Any] = {}
        self.unconfirmed = False  # a question was not answered with yes, so work was left out

    def add(self, action: str, path: object, detail: str = "", status: Status = "ok") -> None:
        entry = Entry(action, str(path), detail, status)
        with self._lock:
            self.entries.append(entry)
            self.counts[status] += 1

    def skip(self, action: str, path: object, detail: str = "") -> None:
        self.add(action, path, detail, "skipped")

    def error(self, action: str, path: object, detail: str = "") -> None:
        self.add(action, path, detail, "error")

    def info(self, action: str, path: object, detail: str = "") -> None:
        self.add(action, path, detail, "info")

    @property
    def failed(self) -> bool:
        return self.counts["error"] > 0

    def __len__(self) -> int:
        return len(self.entries)

    def summary(self) -> str:
        order = ("ok", "planned", "info", "skipped", "error")
        parts = [f"{self.counts[s]} {s}" for s in order if self.counts[s]]
        return ", ".join(parts) or "nothing to do"

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": dict(self.counts),
            "entries": [dataclasses.asdict(e) for e in self.entries],
            "data": self.data,
        }

    def render(self, limit: int | None = None) -> str:
        lines = []
        shown = self.entries if limit is None else self.entries[:limit]
        for e in shown:
            mark = {"ok": " ", "planned": "~", "skipped": "-", "error": "!", "info": " "}[e.status]
            detail = f"  {e.detail}" if e.detail else ""
            lines.append(f"{mark} {e.action:<10} {e.path}{detail}")
        if limit is not None and len(self.entries) > limit:
            lines.append(f"  ... and {len(self.entries) - limit} more")
        lines.append(self.summary())
        return "\n".join(lines)


def is_link_dir(path: Path) -> bool:
    """True for a symlink or junction that points to a folder."""
    return path.is_dir() and (path.is_symlink() or path.is_junction())


class FileOps:
    """All file-system mutations go through here."""

    def __init__(self, ctx: "Context") -> None:
        self._ctx = ctx
        self._claimed: set[str] = set()
        self._replaceable: set[str] = set()
        self._planned_dirs: set[str] = set()
        self._bin_limits: dict[Path, int] = {}  # folder -> recycling.capacity
        self._lock = threading.Lock()

    def apply(self, action: str, path: object, fn: Callable[[], object], detail: str = "") -> bool:
        """Run one mutation, honouring dry-run and cancellation. Returns success."""
        ctx = self._ctx
        if ctx.cancel.is_set():
            raise Cancelled
        if ctx.dry_run:
            ctx.report.add(action, path, detail, "planned")
            return True
        try:
            fn()
        except (OSError, UnicodeError) as exc:
            # UnicodeError: text that cannot be encoded/decoded for this one file is
            # a per-item failure too, not a reason to abandon the rest of the batch.
            reason = getattr(exc, "strerror", None) or str(exc)
            ctx.report.error(action, path, f"{detail}: {reason}" if detail else reason)
            return False
        ctx.report.add(action, path, detail)
        return True

    def reserve(self, dst: Path, policy: str, src: Path | None = None) -> Path | None:
        """Resolve a name conflict at ``dst``. None means "do not write".

        Destinations handed out during this run count as taken, so parallel
        workers and dry runs never plan two writes to the same path.
        """
        with self._lock:
            key = os.path.normcase(dst)
            claimed = key in self._claimed
            exists = os.path.lexists(dst) or claimed
            if claimed and policy in ("overwrite", "newer"):
                # "overwrite" means replacing what was there before this run, never
                # letting two items of the same run land on one path.
                self._ctx.report.error(
                    "conflict", dst, "another item in this run already goes to this path"
                )
                return None
            if exists:
                if policy == "rename":
                    dst = unique_path(dst, self._claimed)
                elif policy == "newer":
                    try:
                        newer = src is not None and src.stat().st_mtime > dst.stat().st_mtime + 1
                    except OSError:
                        newer = True
                    if not newer:
                        self._ctx.report.skip("skip", dst, "destination is up to date")
                        return None
                elif policy == "skip":
                    self._ctx.report.skip("skip", dst, "already exists")
                    return None
                elif policy != "overwrite":
                    self._ctx.report.error("conflict", dst, "already exists")
                    return None
            key = os.path.normcase(dst)
            self._claimed.add(key)
            if policy == "overwrite" or (policy == "newer" and exists):
                self._replaceable.add(key)
            return dst

    def _may_replace(self, dst: Path) -> bool:
        """Whether ``reserve`` allowed replacing ``dst``. Otherwise a file that is there
        now appeared after the check: it belongs to somebody else and is left alone."""
        with self._lock:
            return os.path.normcase(dst) in self._replaceable

    def place(self, temp: Path, dst: Path) -> None:
        """Give a finished temp file its reserved name (call inside ``apply``)."""
        if self._may_replace(dst):
            replace_file(temp, dst)
        else:
            rename_new(temp, dst)

    def mkdir(self, path: Path) -> bool:
        if path.is_dir():
            return True
        if self._ctx.dry_run:
            # A dry run never creates it, so remember the plan or every later
            # request for the same folder would be reported again.
            with self._lock:
                key = os.path.normcase(path)
                if key in self._planned_dirs:
                    return True
                self._planned_dirs.add(key)

        def make() -> None:
            # Journal only the directories this call actually creates.
            missing = [p for p in (path, *path.parents) if not p.exists()]
            path.mkdir(parents=True, exist_ok=True)
            if self._ctx.journal:
                for created in reversed(missing):
                    self._ctx.journal.record("mkdir", str(created))

        return self.apply("mkdir", path, make)

    def move(self, src: Path, dst: Path, action: str = "move") -> bool:
        def do() -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            same = os.path.normcase(src) == os.path.normcase(dst)  # case-only rename
            if dst.is_dir() and not same:
                # shutil.move would silently nest src inside dst; callers merge explicitly.
                raise FileExistsError(17, "destination folder already exists", str(dst))
            replace = not same and self._may_replace(dst)
            try:
                if replace:
                    os.replace(src, dst)
                else:
                    rename_new(src, dst)
            except OSError as exc:
                # Only a cross-volume move may degrade to copy + delete. Doing that
                # for, say, a sharing violation would leave a half-moved duplicate.
                if not is_cross_volume(exc):
                    raise
                move_across(src, dst, replace=replace)
            if self._ctx.journal:
                self._ctx.journal.record("move", str(src), str(dst))

        return self.apply(action, src, do, f"-> {dst}")

    def copy(
        self,
        src: Path,
        dst: Path,
        action: str = "copy",
        *,
        replace: bool | None = None,
        check: Callable[[], None] | None = None,
    ) -> bool:
        """Copy a file or folder; an interrupted copy never shows up under ``dst``.

        ``replace`` defaults to what ``reserve`` allowed. For ``check`` see ``copy_file``.
        """

        def do() -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if is_link_dir(src):
                raise OSError("refusing to copy through a folder link")
            if src.is_dir():
                copy_tree(src, dst)
            elif dst.is_dir():
                raise FileExistsError(17, "a folder with that name already exists", str(dst))
            else:
                allowed = self._may_replace(dst) if replace is None else replace
                copy_file(src, dst, replace=allowed, check=check)

        return self.apply(action, src, do, f"-> {dst}")

    def delete(
        self,
        path: Path,
        *,
        recycle: bool = False,
        action: str = "delete",
        check: Callable[[], None] | None = None,
    ) -> bool:
        """``check`` runs right before the deletion and raises to keep the item."""
        if recycle:
            return bool(self.recycle([(path, check)], action))

        def do() -> None:
            if check is not None:
                check()
            if is_link_dir(path):
                path.rmdir()  # remove the link itself, never what it points to
            elif path.is_dir():
                shutil.rmtree(path, onexc=force_remove)
            else:
                try:
                    path.unlink()
                except PermissionError:
                    os.chmod(path, stat.S_IWRITE)
                    path.unlink()

        return self.apply(action, path, do)

    def recycle(
        self, items: Iterable[tuple[Path, Check | None]], action: str = "delete"
    ) -> list[Path]:
        """Send items to the Recycle Bin, many per call to Windows because each call is slow.

        No item may be inside another one of the same call. Returns those that went (in a
        dry run: that would go).
        """
        done: list[Path] = []
        todo = list(items)
        for start in range(0, len(todo), _RECYCLE_AT_ONCE):
            if self._ctx.cancel.is_set():
                raise Cancelled
            group = todo[start : start + _RECYCLE_AT_ONCE]
            ready = [item for item in group if self._can_recycle(*item, action)]
            if len(ready) > 1 and not self._ctx.dry_run:
                # Windows stops at the first item it cannot move and does not say which.
                # So see what is gone, and try the rest one by one for a reason each.
                with contextlib.suppress(OSError):
                    winapi.recycle(*(str(path) for path, _check in ready))
                left = []
                for path, check in ready:
                    if os.path.lexists(path):
                        left.append((path, check))
                    else:
                        self._ctx.report.add(action, path, _TO_BIN)
                        done.append(path)
                ready = left
            for path, check in ready:
                if self.apply(action, path, partial(self._recycle_one, path, check), _TO_BIN):
                    done.append(path)
        return done

    def _can_recycle(self, path: Path, check: Check | None, action: str) -> bool:
        """Report an item that must stay. Also in a dry run, which has to predict it."""
        try:
            if not os.path.lexists(path):
                raise FileNotFoundError(2, "no longer exists")
            if check is not None and not self._ctx.dry_run:
                check()
            if path.parent not in self._bin_limits:
                self._bin_limits[path.parent] = recycling.capacity(path.parent)
            limit = self._bin_limits[path.parent]
            if not limit:
                raise OSError("kept: no Recycle Bin here; --no-recycle deletes permanently")
            if not recycling.fits(path, limit):
                raise OSError("kept: too large for it; --no-recycle deletes permanently")
        except OSError as exc:
            self._ctx.report.error(action, path, f"{_TO_BIN}: {exc.strerror or exc}")
            return False
        return True

    @staticmethod
    def _recycle_one(path: Path, check: Check | None) -> None:
        if check is not None:
            check()
        winapi.recycle(str(path))
        if os.path.lexists(path):
            raise OSError("Windows did not move it")

    def rmdir(self, path: Path) -> bool:
        return self.apply("rmdir", path, path.rmdir)

    def write_bytes(self, path: Path, data: bytes, action: str = "write") -> bool:
        """Atomic write: temp file in the same folder, then replace.

        A path from ``reserve`` keeps to what was allowed there; any other is replaced.
        """

        def do() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = temp_sibling(path)
            try:
                temp.write_bytes(data)
                if os.path.normcase(path) in self._claimed:
                    self.place(temp, path)
                else:
                    replace_file(temp, path)
            finally:
                discard(temp)

        return self.apply(action, path, do)


@dataclasses.dataclass
class Context:
    selection: list[Path]
    cwd: Path = dataclasses.field(default_factory=Path.cwd)
    dry_run: bool = False
    assume_yes: bool = False
    workers: int = 0
    settings: Settings = dataclasses.field(default_factory=Settings)
    prompter: Prompter = dataclasses.field(default_factory=NullPrompter)
    clipboard: Clipboard = dataclasses.field(default_factory=SystemClipboard)
    report: Report = dataclasses.field(default_factory=Report)
    journal: Journal | None = None
    config_path: Path | None = None  # the file the settings came from; None: the usual place
    cancel: threading.Event = dataclasses.field(default_factory=threading.Event)
    fs: FileOps = dataclasses.field(init=False)

    def __post_init__(self) -> None:
        # Absolute, '..'-free and without exact repeats (order kept).
        unique = {os.path.normcase(os.path.abspath(p)): os.path.abspath(p) for p in self.selection}
        self.selection = [Path(p) for p in unique.values()]
        self.cwd = Path(os.path.abspath(self.cwd))
        if self.workers <= 0:
            self.workers = self.settings.workers if self.settings.workers > 0 else default_workers()
        if self.dry_run:
            # A dry run must not have side effects, the clipboard included, but it
            # still has to see what is on the clipboard to plan accurately.
            self.clipboard = ReadOnlyClipboard(self.clipboard)
        self.fs = FileOps(self)

    def confirm(self, message: str) -> bool:
        """Ask before something irreversible. Dry runs and --yes skip the question."""
        if self.dry_run or self.assume_yes:
            return True
        if self.prompter.confirm(message):
            return True
        hint = "" if self.prompter.interactive else "non-interactive; pass --yes to proceed"
        self.report.unconfirmed = True
        self.report.skip("confirm", message, hint or "declined")
        return False

    def require_recycle_bin(self, folders: Iterable[Path]) -> None:
        """Refuse up front where Windows would delete for good, or ask about every file."""
        for folder in folders:
            if not recycling.capacity(folder):
                raise OptionError(
                    f"{folder}: no Recycle Bin here (network folder, USB stick, or switched off "
                    "in Windows); nothing was changed. Turn the 'recycle' option off "
                    "(--no-recycle) to delete permanently"
                )

    def resolve(self, path: Path) -> Path:
        """Absolute, normalised form of a path option; relative paths are under ``cwd``."""
        return Path(os.path.abspath(self.cwd / path))

    def top_level(self) -> list[Path]:
        """The selection without items that lie inside another selected folder."""
        folders = [os.path.normcase(p) + os.sep for p in self.selection if p.is_dir()]
        return [
            p
            for p in self.selection
            if not any(os.path.normcase(p).startswith(folder) for folder in folders)
        ]

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled

    def walk_error(self, path: str, exc: OSError) -> None:
        """Error handler to pass to walk.scan / walk.iter_files."""
        self.report.error("read", path, exc.strerror or str(exc))


def make_journal(settings: Settings, label: str, dry_run: bool) -> Journal | None:
    if dry_run or not settings.journal:
        return None
    return Journal(paths.state_dir() / "journal", label, keep=settings.journal_keep)
