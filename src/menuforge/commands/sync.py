"""Folder synchronisation: update, mirror or two-way."""

import contextlib
import dataclasses
import hashlib
import os
from functools import partial
from pathlib import Path

from menuforge.core import lock
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import check_unchanged, is_temp_name, is_within, relative_to
from menuforge.core.walk import Matcher, scan
from menuforge.errors import CommandError

# FAT timestamps have 2-second resolution; treat anything closer as equal.
_MTIME_TOLERANCE = 2.0
Item = tuple[str, int, float, int]  # rel path, size, mtime, mtime in ns
Index = dict[str, Item]  # by normcased rel path


def index(root: Path, matcher: Matcher, ctx: Context) -> tuple[Index, int]:
    """Index the files under ``root``. Also returns how many entries could not be read."""
    result: Index = {}
    errors = 0

    def failed(path: str, exc: OSError) -> None:
        nonlocal errors
        errors += 1
        ctx.walk_error(path, exc)

    for entry in scan(root, matcher=matcher, on_error=failed):
        if is_temp_name(entry.name):
            # Copying it would spread a half-made file; whether it is still being
            # written by another command cannot be known, so it is not deleted either.
            ctx.report.info("leftover", entry.path, "from an interrupted copy; not synced")
            continue
        try:
            st = entry.stat()
        except OSError as exc:
            failed(entry.path, exc)
            continue
        rel = relative_to(entry.path, root)
        # normcase, not casefold: the key must equate exactly what the file system
        # equates ("strasse" and "straße" are different files).
        result[os.path.normcase(rel)] = (rel, st.st_size, st.st_mtime, st.st_mtime_ns)
    return result, errors


def _expect(path: Path, known: Item | None) -> None:
    """Fail unless ``path`` is still as it was when the folders were compared."""
    if known is not None:
        check_unchanged(path, (known[1], known[3]))
    elif os.path.lexists(path):
        raise OSError(f"{path.name} appeared meanwhile; it was left alone")


def file_hash(path: Path) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "blake2b").hexdigest()


@dataclasses.dataclass(slots=True)
class SyncOptions:
    to: Path | None = opt(None, prompt=True, help="Target folder (or select two folders)")
    mode: str = opt(
        "update",
        choices=("update", "mirror", "two-way"),
        prompt=True,
        help="update: copy new/changed; mirror: also delete extras; two-way: newest wins",
    )
    recycle: bool = opt(False, help="mirror: send extras to the Recycle Bin, not delete them")
    compare: str = opt(
        "mtime", choices=("mtime", "size", "hash"), help="How to decide that a file changed"
    )
    include: list[str] = opt(factory=list, help="Only files matching these globs")
    exclude: list[str] = opt(factory=list, help="Skip files and folders matching these globs")


class Sync(Command):
    name = "sync"
    title = "Synchronize folders..."
    description = "Synchronize two folders one-way (update, mirror) or two-way."
    group = "Copy & Move"
    accepts = Accepts(files=False, max=2)
    destructive = True
    Options = SyncOptions

    def run(self, ctx: Context, opts: SyncOptions) -> None:
        source = ctx.selection[0]
        if opts.to is not None:
            target = ctx.resolve(opts.to)
        elif len(ctx.selection) == 2:
            target = ctx.selection[1]
        else:
            raise CommandError("sync: give a target folder with --to, or select two folders")
        if is_within(target, source) or is_within(source, target):
            raise CommandError("sync: source and target must be separate folders")

        # Two syncs of overlapping folders would act on each other's half-done work.
        with contextlib.nullcontext() if ctx.dry_run else lock.folders(source, target):
            self._sync(ctx, opts, source, target)

    @staticmethod
    def _sync(ctx: Context, opts: SyncOptions, source: Path, target: Path) -> None:
        matcher = Matcher(opts.include, opts.exclude)
        left, unreadable = index(source, matcher, ctx)
        right = index(target, matcher, ctx)[0] if target.is_dir() else {}

        def differs(a: Item, b: Item) -> bool:
            if a[1] != b[1]:
                return True
            if opts.compare == "size":
                return False
            if opts.compare == "hash":
                return file_hash(source / a[0]) != file_hash(target / b[0])
            return abs(a[2] - b[2]) > _MTIME_TOLERANCE

        copies: list[tuple[Path, Path, Item | None]] = []  # from, to, what is there now
        for key, a in left.items():
            b = right.get(key)
            if b is None:
                copies.append((source / a[0], target / a[0], None))
            elif differs(a, b):
                if opts.mode == "two-way" and b[2] > a[2]:
                    copies.append((target / b[0], source / a[0], a))
                elif opts.mode == "update" and b[2] > a[2] + _MTIME_TOLERANCE:
                    ctx.report.skip("skip", target / b[0], "target is newer")
                else:
                    copies.append((source / a[0], target / b[0], b))
        extras = [b for key, b in right.items() if key not in left]
        if opts.mode == "two-way":
            copies.extend((target / b[0], source / b[0], None) for b in extras)

        if opts.mode == "mirror" and extras and not unreadable:
            if not left:
                # An unplugged drive or an unmounted share looks like an empty folder.
                raise CommandError(
                    f"sync: nothing to mirror in {source}, so every matching file in {target} "
                    "would be deleted; nothing was changed. Use a delete command if that is "
                    "what you want"
                )
            if opts.recycle:
                ctx.require_recycle_bin([target])
                question = (
                    f"Mirror will move {len(extras)} file(s) from {target} to the Recycle Bin"
                )
            else:
                question = f"Mirror will permanently delete {len(extras)} file(s) from {target}"
            if not ctx.confirm(f"{question}. Go on?"):
                return

        def copy(job: tuple[Path, Path, Item | None]) -> bool:
            origin, dest, known = job
            return ctx.fs.copy(
                origin,
                dest,
                action="sync",
                replace=known is not None,
                check=partial(_expect, dest, known),
            )

        for _ in pmap(copy, copies, workers=ctx.workers, cancel=ctx.cancel):
            pass

        if opts.mode == "mirror" and unreadable:
            # A file we could not see in the source looks exactly like a file that was
            # deleted there. Deleting on that evidence would destroy the only copy.
            ctx.report.error(
                "mirror",
                target,
                f"{unreadable} source item(s) could not be read; nothing was deleted",
            )
        elif opts.mode == "mirror":

            def still_extra(b: Item) -> None:
                _expect(source / b[0], None)
                _expect(target / b[0], b)

            if opts.recycle:
                ctx.fs.recycle([(target / b[0], partial(still_extra, b)) for b in extras])
            else:
                for b in extras:
                    ctx.fs.delete(target / b[0], check=partial(still_extra, b))
            if not ctx.dry_run and target.is_dir():
                # Drop folders that no longer exist in the source and are now empty.
                for entry in sorted(
                    scan(target, matcher=matcher, files=False, dirs=True),
                    key=lambda e: len(e.path),
                    reverse=True,
                ):
                    rel = Path(entry.path).relative_to(target)
                    if not (source / rel).exists():
                        with contextlib.suppress(OSError):
                            Path(entry.path).rmdir()
        ctx.report.data["sync"] = {"copied": len(copies), "extras": len(extras), "mode": opts.mode}
