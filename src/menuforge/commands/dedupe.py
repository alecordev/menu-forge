"""Find duplicate files: group by size, then a head hash, then a full hash."""

import contextlib
import dataclasses
import hashlib
import os
import stat
from collections import defaultdict
from pathlib import Path

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import human_size, parse_size, temp_sibling
from menuforge.core.walk import Matcher, iter_files

_HEAD = 64 * 1024


def _head_hash(path: str) -> str:
    with open(path, "rb", buffering=0) as fh:
        return hashlib.blake2b(fh.read(_HEAD)).hexdigest()


def _full_hash(path: str) -> str:
    with open(path, "rb", buffering=0) as fh:
        return hashlib.file_digest(fh, "blake2b").hexdigest()


@dataclasses.dataclass(slots=True)
class DedupeOptions:
    action: str = opt(
        "report",
        choices=("report", "delete", "recycle", "hardlink"),
        help="What to do with the extra copies",
    )
    keep: str = opt(
        "oldest", choices=("oldest", "newest", "shortest-path"), help="Which copy to keep"
    )
    min_size: str = opt("1", help="Ignore files smaller than this")
    include: list[str] = opt(factory=list)
    exclude: list[str] = opt(factory=list)


class Dedupe(Command):
    name = "dedupe"
    title = "Find duplicate files"
    description = "Find byte-identical files; report, delete, recycle or hard-link the extras."
    group = "Content"
    destructive = True
    informational = True
    Options = DedupeOptions

    def _refine(self, ctx: Context, groups: list[list[str]], fn: object) -> list[list[str]]:
        """Split candidate groups by a hash function, dropping singletons."""
        candidates = [(index, path) for index, group in enumerate(groups) for path in group]

        def one(item: tuple[int, str]) -> tuple[int, str, str | None]:
            try:
                return item[0], item[1], fn(item[1])  # type: ignore[operator]
            except OSError as exc:
                ctx.report.error("read", item[1], exc.strerror or str(exc))
                return item[0], item[1], None

        buckets: dict[tuple[int, str], list[str]] = defaultdict(list)
        for index, path, digest in pmap(one, candidates, workers=ctx.workers, cancel=ctx.cancel):
            if digest is not None:
                buckets[index, digest].append(path)
        return [paths for paths in buckets.values() if len(paths) > 1]

    def run(self, ctx: Context, opts: DedupeOptions) -> None:
        minimum = parse_size(opts.min_size)
        matcher = Matcher(opts.include, opts.exclude)
        by_size: dict[int, list[str]] = defaultdict(list)
        seen: set[object] = set()
        for name in iter_files(ctx.selection, matcher=matcher, on_error=ctx.walk_error):
            try:
                st = os.stat(name)
            except OSError as exc:
                ctx.walk_error(name, exc)
                continue
            # Identify files by volume + file id where available, so a file reached
            # twice (overlapping selection, hard link, link) is one file, not two
            # "duplicates" of which one would be deleted.
            identity: object = (st.st_dev, st.st_ino) if st.st_ino else os.path.normcase(name)
            if identity in seen:
                continue
            seen.add(identity)
            if st.st_size >= minimum:
                by_size[st.st_size].append(name)

        groups = [paths for paths in by_size.values() if len(paths) > 1]
        groups = self._refine(ctx, groups, _head_hash)
        groups = self._refine(ctx, groups, _full_hash)

        wasted = 0
        result = []
        for group in sorted(groups, key=lambda g: sorted(g)[0]):
            stats = {p: os.stat(p) for p in group}
            if opts.keep == "shortest-path":
                ordered = sorted(group, key=lambda p: (len(p), p))
            else:
                ordered = sorted(
                    group, key=lambda p: (stats[p].st_mtime, p), reverse=opts.keep == "newest"
                )
            keeper, extras = ordered[0], ordered[1:]
            size = stats[keeper].st_size
            wasted += size * len(extras)
            result.append({"keep": keeper, "duplicates": extras, "size": size})
            ctx.report.info("keep", keeper, human_size(size))
            for extra in extras:
                self._handle(ctx, opts.action, Path(keeper), Path(extra))
        ctx.report.data["groups"] = result
        ctx.report.data["wasted_bytes"] = wasted
        ctx.report.info("total", f"{len(result)} group(s)", f"{human_size(wasted)} in duplicates")

    @staticmethod
    def _handle(ctx: Context, action: str, keeper: Path, extra: Path) -> None:
        if action == "report":
            ctx.report.info("duplicate", extra)
        elif action in ("delete", "recycle"):
            ctx.fs.delete(extra, recycle=action == "recycle")
        else:

            def link() -> None:
                temp = temp_sibling(extra)
                os.link(keeper, temp)
                try:
                    try:
                        os.replace(temp, extra)
                    except PermissionError:
                        os.chmod(extra, stat.S_IWRITE | stat.S_IREAD)  # read-only duplicate
                        os.replace(temp, extra)
                finally:
                    # Still there only if the replace failed; never leave a stray link.
                    with contextlib.suppress(OSError):
                        os.unlink(temp)

            ctx.fs.apply("hardlink", extra, link, f"-> {keeper}")
