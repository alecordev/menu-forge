"""Folder synchronisation: update, mirror or two-way."""

import contextlib
import dataclasses
import hashlib
import os
from pathlib import Path

from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import is_within, relative_to
from menuforge.core.walk import Matcher, scan
from menuforge.errors import CommandError

# FAT timestamps have 2-second resolution; treat anything closer as equal.
_MTIME_TOLERANCE = 2.0
Index = dict[str, tuple[str, int, float]]  # normcased rel path -> (rel path, size, mtime)


def index(root: Path, matcher: Matcher, ctx: Context) -> tuple[Index, int]:
    """Index the files under ``root``. Also returns how many entries could not be read."""
    result: Index = {}
    errors = 0

    def failed(path: str, exc: OSError) -> None:
        nonlocal errors
        errors += 1
        ctx.walk_error(path, exc)

    for entry in scan(root, matcher=matcher, on_error=failed):
        try:
            st = entry.stat()
        except OSError as exc:
            failed(entry.path, exc)
            continue
        rel = relative_to(entry.path, root)
        # normcase, not casefold: the key must equate exactly what the file system
        # equates ("strasse" and "straße" are different files).
        result[os.path.normcase(rel)] = (rel, st.st_size, st.st_mtime)
    return result, errors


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

        matcher = Matcher(opts.include, opts.exclude)
        left, unreadable = index(source, matcher, ctx)
        right = index(target, matcher, ctx)[0] if target.is_dir() else {}

        def differs(a: tuple[str, int, float], b: tuple[str, int, float]) -> bool:
            if a[1] != b[1]:
                return True
            if opts.compare == "size":
                return False
            if opts.compare == "hash":
                return file_hash(source / a[0]) != file_hash(target / b[0])
            return abs(a[2] - b[2]) > _MTIME_TOLERANCE

        copies: list[tuple[Path, Path]] = []
        for key, a in left.items():
            b = right.get(key)
            if b is None:
                copies.append((source / a[0], target / a[0]))
            elif differs(a, b):
                if opts.mode == "two-way" and b[2] > a[2]:
                    copies.append((target / b[0], source / a[0]))
                elif opts.mode == "update" and b[2] > a[2] + _MTIME_TOLERANCE:
                    ctx.report.skip("skip", target / b[0], "target is newer")
                else:
                    copies.append((source / a[0], target / b[0]))
        extras = [b for key, b in right.items() if key not in left]
        if opts.mode == "two-way":
            copies.extend((target / b[0], source / b[0]) for b in extras)

        def copy(job: tuple[Path, Path]) -> bool:
            return ctx.fs.copy(job[0], job[1], action="sync")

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
            for b in extras:
                ctx.fs.delete(target / b[0])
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
