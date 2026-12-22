"""Deletion commands: permanent, by pattern, empty folders, locked files, shred."""

import dataclasses
import os
import secrets
import stat
from functools import partial
from pathlib import Path

from menuforge.core import winapi
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.walk import Matcher, iter_files, scan
from menuforge.errors import OptionError

_JUNK = ("thumbs.db", "desktop.ini", ".ds_store")
_CHUNK = 1 << 20


@dataclasses.dataclass(slots=True)
class DeletePermanentOptions:
    recycle: bool = opt(False, help="Send to the Recycle Bin instead")


class DeletePermanent(Command):
    name = "delete-permanent"
    title = "Delete permanently"
    description = "Delete the selection without going through the Recycle Bin."
    group = "Delete"
    destructive = True
    Options = DeletePermanentOptions

    def run(self, ctx: Context, opts: DeletePermanentOptions) -> None:
        items = ctx.top_level()  # a folder takes its selected children with it
        if opts.recycle:
            ctx.require_recycle_bin(items)
            ctx.fs.recycle([(item, None) for item in items])
            return
        if not ctx.confirm(f"Permanently delete {len(items)} item(s)?"):
            return
        for item in items:
            ctx.fs.delete(item)


@dataclasses.dataclass(slots=True)
class DeletePatternOptions:
    patterns: list[str] = opt(factory=list, prompt=True, help="Globs to delete, e.g. *.tmp;*.bak")
    exclude: list[str] = opt(factory=list, help="Never delete names matching these globs")
    recursive: bool = opt(True, help="Search sub-folders")
    dirs: bool = opt(False, help="Also delete matching folders")
    recycle: bool = opt(True, help="Send to the Recycle Bin (off: delete permanently)")


class DeletePattern(Command):
    name = "delete-pattern"
    title = "Delete files by pattern..."
    description = "Recursively delete files matching wildcards inside the selected folders."
    group = "Delete"
    accepts = Accepts(files=False)
    destructive = True
    Options = DeletePatternOptions

    @staticmethod
    def _recycle(ctx: Context, matches: list[os.DirEntry[str]]) -> None:
        """Outermost folders first; what is inside one goes with it, unless it has to stay."""
        pending = [(Path(e.path), e.is_dir(follow_symlinks=False)) for e in matches]
        while pending:
            folders = {path for path, is_dir in pending if is_dir}
            outermost = [path for path, _ in pending if folders.isdisjoint(path.parents)]
            gone = set(ctx.fs.recycle([(path, None) for path in outermost]))
            tried = set(outermost)
            pending = [
                (path, is_dir)
                for path, is_dir in pending
                if path not in tried and gone.isdisjoint(path.parents)
            ]

    def run(self, ctx: Context, opts: DeletePatternOptions) -> None:
        if not opts.patterns:
            raise OptionError("delete-pattern: give at least one pattern")
        matcher = Matcher(opts.patterns, opts.exclude)
        # Materialise first: deleting a folder mid-walk would make the walk fail on it,
        # and the question below needs the number.
        found = [
            sorted(
                scan(
                    folder,
                    recursive=opts.recursive,
                    matcher=matcher,
                    dirs=opts.dirs,
                    on_error=ctx.walk_error,
                ),
                key=lambda entry: entry.path,
            )
            for folder in ctx.selection
        ]
        if count := sum(map(len, found)):
            if opts.recycle:
                ctx.require_recycle_bin(ctx.selection)
                question = f"Move {count} match(es) to the Recycle Bin?"
            else:
                question = f"Permanently delete {count} match(es)?"
            if not ctx.confirm(question):
                return
        for matches in found:
            if opts.recycle:
                self._recycle(ctx, matches)
                continue
            removed: list[str] = []
            for entry in matches:
                # Skip anything inside a folder this run already deleted.
                if any(entry.path.startswith(prefix) for prefix in removed):
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if ctx.fs.delete(Path(entry.path)) and is_dir:
                    removed.append(entry.path + os.sep)


@dataclasses.dataclass(slots=True)
class DeleteEmptyOptions:
    ignore_junk: bool = opt(True, help="Treat folders holding only Thumbs.db/desktop.ini as empty")
    include_root: bool = opt(
        False, help="Also delete the selected folder itself if it ends up empty"
    )
    recycle: bool = opt(False, help="Send to the Recycle Bin instead of deleting")


class DeleteEmpty(Command):
    name = "delete-empty"
    title = "Delete empty folders"
    description = "Recursively delete folders that contain no files."
    group = "Delete"
    accepts = Accepts(files=False)
    destructive = True
    Options = DeleteEmptyOptions

    @staticmethod
    def _remove(folder: Path, junk: bool) -> None:
        """Unlike a recursive delete, rmdir fails if something was put in meanwhile."""
        with os.scandir(folder) as it:
            entries = list(it)
        if any(not (junk and e.name.lower() in _JUNK) for e in entries):
            raise OSError("no longer empty; kept")
        for entry in entries:
            os.chmod(entry.path, stat.S_IWRITE)
            os.unlink(entry.path)
        os.rmdir(folder)

    def run(self, ctx: Context, opts: DeleteEmptyOptions) -> None:
        if opts.recycle:
            ctx.require_recycle_bin(ctx.selection)
        elif not ctx.confirm("Permanently delete all empty folders found?"):
            return
        for root in ctx.selection:
            removed: set[str] = set()
            # Bottom-up: a folder is empty when all its sub-folders were removed
            # and it has no (non-junk) files. Tracking `removed` keeps dry runs exact.
            for current, dirs, files in os.walk(root, topdown=False):
                ctx.check_cancel()
                if current == str(root) and not opts.include_root:
                    continue
                if any(os.path.join(current, d) not in removed for d in dirs):
                    continue
                if any(not (opts.ignore_junk and f.lower() in _JUNK) for f in files):
                    continue
                folder = Path(current)
                if opts.recycle:
                    done = ctx.fs.delete(folder, recycle=True)
                else:
                    done = ctx.fs.apply(
                        "delete", folder, partial(self._remove, folder, opts.ignore_junk)
                    )
                if done:
                    removed.add(current)


@dataclasses.dataclass(slots=True)
class DeleteLockedOptions:
    on_reboot: bool = opt(False, help="If still locked, schedule deletion at next restart (admin)")


class DeleteLocked(Command):
    name = "delete-locked"
    title = "Delete locked file"
    description = "Delete files in use; reports which programs hold them open."
    group = "Delete"
    accepts = Accepts(dirs=False)
    destructive = True
    Options = DeleteLockedOptions

    def run(self, ctx: Context, opts: DeleteLockedOptions) -> None:
        question = f"Permanently delete {len(ctx.selection)} file(s)?"
        if opts.on_reboot:
            question += " A deletion scheduled for the next restart cannot be cancelled here."
        if not ctx.confirm(question):
            return
        for item in ctx.selection:
            if ctx.dry_run:
                ctx.report.add("delete", item, status="planned")
                continue
            try:
                try:
                    item.unlink()
                except PermissionError:
                    os.chmod(item, stat.S_IWRITE)
                    item.unlink()
                ctx.report.add("delete", item)
                continue
            except OSError as exc:
                reason = exc.strerror or str(exc)
            holders = winapi.locking_processes(str(item)) if winapi.IS_WINDOWS else []
            who = ", ".join(f"{name} (pid {pid})" for pid, name in holders) or "unknown process"
            if opts.on_reboot:
                try:
                    winapi.delete_on_reboot(str(item))
                    ctx.report.add("scheduled", item, f"deleted at next restart; in use by {who}")
                    continue
                except OSError as exc:
                    reason = f"cannot schedule ({exc.strerror or exc}); run as administrator"
            ctx.report.error("delete", item, f"{reason}; in use by {who}")


@dataclasses.dataclass(slots=True)
class ShredOptions:
    passes: int = opt(1, help="Overwrite passes with random data")
    zero: bool = opt(False, help="Add a final pass of zeros")


class Shred(Command):
    name = "shred"
    title = "Shred files"
    description = (
        "Overwrite files before deleting them. Effective on hard disks; on SSDs and "
        "copy-on-write file systems old blocks may survive."
    )
    group = "Delete"
    destructive = True
    Options = ShredOptions

    @staticmethod
    def shred_file(path: Path, passes: int, zero: bool) -> None:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            # Overwriting "through" a link would destroy a file outside the selection.
            path.unlink()
            return
        if info.st_nlink > 1:
            raise OSError(
                f"has {info.st_nlink - 1} other hard link(s); overwriting would destroy "
                "that data too. Use delete-permanent to remove just this name"
            )
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        size = info.st_size
        with open(path, "r+b", buffering=0) as fh:
            for number in range(passes + (1 if zero else 0)):
                fh.seek(0)
                remaining = size
                while remaining > 0:
                    n = min(_CHUNK, remaining)
                    fh.write(bytes(n) if number >= passes else secrets.token_bytes(n))
                    remaining -= n
                os.fsync(fh.fileno())
            fh.truncate(0)
        # Rename so the original name does not linger in the directory entry.
        anonymous = path.with_name(secrets.token_hex(8))
        os.rename(path, anonymous)
        anonymous.unlink()

    def run(self, ctx: Context, opts: ShredOptions) -> None:
        if opts.passes < 1:
            raise OptionError("shred: passes must be at least 1")
        if not ctx.confirm(f"Shred {len(ctx.selection)} item(s)? This cannot be undone."):
            return

        def one(path: str) -> None:
            ctx.fs.apply("shred", path, lambda: self.shred_file(Path(path), opts.passes, opts.zero))

        roots = ctx.top_level()  # a file selected along with its folder is shredded once
        files = iter_files(roots, on_error=ctx.walk_error)
        for _ in pmap(one, files, workers=min(ctx.workers, 4), cancel=ctx.cancel):
            pass
        for item in roots:
            if item.is_dir() and not ctx.report.failed:
                ctx.fs.delete(item, action="rmdir")
