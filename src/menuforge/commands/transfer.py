"""Copy, move, duplicate, pack/unpack, merge and organise."""

import contextlib
import dataclasses
import datetime as dt
import os
import threading
from collections.abc import Iterator
from pathlib import Path

from menuforge.core.command import Accepts, Command
from menuforge.core.context import CONFLICTS, Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import check_name, common_parent, is_within, relative_to
from menuforge.core.walk import Matcher, scan
from menuforge.errors import CommandError, OptionError


def transfer(ctx: Context, src: Path, dst: Path, conflict: str, *, move: bool) -> bool:
    """Copy or move one file, resolving a name conflict first."""
    if move and os.path.normcase(src) == os.path.normcase(dst):
        ctx.report.skip("skip", src, "already there")
        return False
    target = ctx.fs.reserve(dst, conflict, src)
    if target is None:
        return False
    return ctx.fs.move(src, target) if move else ctx.fs.copy(src, target)


def remove_empty_tree(ctx: Context, root: Path) -> None:
    """Remove ``root`` and every empty folder under it (after its content moved away)."""
    if ctx.dry_run:
        return
    for current, _dirs, _files in os.walk(root, topdown=False):
        with contextlib.suppress(OSError):
            os.rmdir(current)
            ctx.report.add("rmdir", current, "emptied by the move")


def remove_emptied(ctx: Context, folders: set[Path], root: Path) -> None:
    """Remove only the folders this run emptied, climbing no higher than ``root``.

    Folders that were already empty before the run are user data and stay.
    """
    if ctx.dry_run:
        return
    for folder in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        while is_within(folder, root):
            try:
                folder.rmdir()
            except OSError:
                break
            ctx.report.add("rmdir", folder, "emptied by the move")
            folder = folder.parent


def empty_folders(root: Path, matcher: Matcher | None, ctx: Context) -> Iterator[str]:
    """Folders under ``root`` (and root itself) that contain nothing at all.

    Copying file by file would silently drop them, so callers recreate them.
    """

    def is_empty(path: str) -> bool:
        try:
            with os.scandir(path) as it:
                return next(it, None) is None
        except OSError:
            return False

    if is_empty(str(root)):
        yield str(root)
    for entry in scan(root, matcher=matcher, files=False, dirs=True, on_error=ctx.walk_error):
        if not entry.is_symlink() and not entry.is_junction() and is_empty(entry.path):
            yield entry.path


def check_not_inside(ctx_name: str, dest: Path, source: Path) -> None:
    if source.is_dir() and is_within(dest, source):
        raise CommandError(f"{ctx_name}: destination {dest} is inside the source folder {source}")


@dataclasses.dataclass(slots=True)
class TransferOptions:
    to: Path = opt(prompt=True, help="Destination folder")
    include: list[str] = opt(factory=list, help="Only files matching these globs")
    exclude: list[str] = opt(factory=list, help="Skip files and folders matching these globs")
    conflict: str = opt("rename", choices=CONFLICTS, help="When the destination exists")
    flatten: bool = opt(False, help="Put every file directly in the destination")
    open_after: bool = opt(False, help="Open the destination folder when done")


class _Transfer(Command):
    move = False
    Options = TransferOptions

    def run(self, ctx: Context, opts: TransferOptions) -> None:
        dest = ctx.resolve(opts.to)
        matcher = Matcher(opts.include, opts.exclude)
        filtered = bool(opts.include or opts.exclude or opts.flatten)
        # Folders are kept as folders unless the user asked for only some files.
        keep_structure = not opts.include and not opts.flatten

        for item in ctx.selection:
            check_not_inside(self.name, dest, item)

        per_file_roots: list[Path] = []  # folders handled file by file
        emptied: set[Path] = set()
        lock = threading.Lock()

        def jobs() -> Iterator[tuple[Path, Path]]:
            for item in ctx.selection:
                if not item.is_dir():
                    if matcher(item.name):
                        yield item, dest / item.name
                elif os.path.normcase(dest / item.name) == os.path.normcase(item):
                    if self.move:
                        ctx.report.skip("skip", item, "already there")
                    else:
                        raise CommandError(
                            f"{self.name}: {item} is already in {dest}; use 'duplicate' to copy "
                            "a folder next to itself"
                        )
                elif self.move and not filtered and not os.path.lexists(dest / item.name):
                    yield item, dest / item.name  # whole folder: one rename
                else:
                    per_file_roots.append(item)
                    if keep_structure:
                        for folder in empty_folders(item, matcher, ctx):
                            ctx.fs.mkdir(dest / item.name / relative_to(folder + os.sep, item))
                    for entry in scan(item, matcher=matcher, on_error=ctx.walk_error):
                        rel = relative_to(entry.path, item)
                        yield (
                            Path(entry.path),
                            dest / (entry.name if opts.flatten else Path(item.name, rel)),
                        )

        def one(job: tuple[Path, Path]) -> bool:
            done = transfer(ctx, job[0], job[1], opts.conflict, move=self.move)
            if done and self.move:
                with lock:
                    emptied.add(job[0].parent)
            return done

        for _ in pmap(one, jobs(), workers=ctx.workers, cancel=ctx.cancel):
            pass
        if self.move:
            for root in per_file_roots:
                if filtered:
                    # Only part of the tree moved: remove just what this run emptied.
                    remove_emptied(ctx, {d for d in emptied if is_within(d, root)}, root)
                else:
                    # Everything moved (merged into an existing folder): the shell goes too.
                    remove_empty_tree(ctx, root)
        if opts.open_after and not ctx.dry_run and dest.is_dir():
            os.startfile(dest)  # type: ignore[attr-defined,unused-ignore]  # noqa: S606


class CopyTo(_Transfer):
    name = "copy-to"
    title = "Copy to..."
    description = "Copy the selection to another folder, optionally filtered by file type."
    group = "Copy & Move"


class MoveTo(_Transfer):
    name = "move-to"
    title = "Move to..."
    description = "Move the selection to another folder, optionally filtered by file type."
    group = "Copy & Move"
    move = True


@dataclasses.dataclass(slots=True)
class DuplicateOptions:
    pattern: str = opt("{stem} - Copy{ext}", help="Name of the copy: {stem}, {ext}, {n}")
    count: int = opt(1, help="Number of copies")


class Duplicate(Command):
    name = "duplicate"
    title = "Duplicate"
    description = "Copy each selected item next to itself."
    group = "Copy & Move"
    Options = DuplicateOptions

    def run(self, ctx: Context, opts: DuplicateOptions) -> None:
        if opts.count < 1:
            raise OptionError("duplicate: count must be at least 1")
        # Work out (and validate) every name before copying anything.
        plan: list[tuple[Path, str]] = []
        for item in ctx.selection:
            stem, ext = (item.name, "") if item.is_dir() else (item.stem, item.suffix)
            for n in range(1, opts.count + 1):
                try:
                    name = opts.pattern.format(stem=stem, ext=ext, n=n)
                except (KeyError, IndexError, ValueError, AttributeError) as exc:
                    raise OptionError(f"duplicate: bad pattern {opts.pattern!r}: {exc!r}") from None
                plan.append((item, check_name(name, "duplicate")))
        for item, name in plan:
            target = ctx.fs.reserve(item.with_name(name), "rename")
            if target is not None:
                ctx.fs.copy(item, target)


@dataclasses.dataclass(slots=True)
class PackOptions:
    name: str = opt("", prompt=True, help="New folder name (default: name of the first item)")


class Pack(Command):
    name = "pack"
    title = "Pack into folder..."
    description = "Create a sub-folder and move the selection into it."
    group = "Organize"
    Options = PackOptions

    def run(self, ctx: Context, opts: PackOptions) -> None:
        items = ctx.top_level()
        first = items[0]
        name = opts.name.strip() or (first.name if first.is_dir() else first.stem)
        check_name(name, "pack")
        parent = common_parent(items)
        folder = parent / name
        if any(os.path.normcase(folder) == os.path.normcase(p) for p in items):
            folder = ctx.fs.reserve(folder, "rename") or folder
        if not ctx.fs.mkdir(folder):
            return
        for item in items:
            transfer(ctx, item, folder / item.name, "rename", move=True)


@dataclasses.dataclass(slots=True)
class UnpackOptions:
    conflict: str = opt("rename", choices=CONFLICTS, help="When an item already exists outside")
    keep_folder: bool = opt(False, help="Do not delete the emptied folder")


class Unpack(Command):
    name = "unpack"
    title = "Unpack folder"
    description = "Move a folder's contents up to its parent and remove the folder."
    group = "Organize"
    accepts = Accepts(files=False)
    destructive = True
    Options = UnpackOptions

    def run(self, ctx: Context, opts: UnpackOptions) -> None:
        for folder in ctx.selection:
            if not folder.is_dir():
                # Selected together with its parent, which was unpacked a moment ago.
                ctx.report.skip("unpack", folder, "no longer there (moved with its parent)")
                continue
            emptied = True
            for child in sorted(folder.iterdir()):
                target = folder.parent / child.name
                if os.path.normcase(target) == os.path.normcase(folder):
                    # A child named like its folder: the name is taken until the folder is gone.
                    target = ctx.fs.reserve(target, "rename") or target
                    emptied &= ctx.fs.move(child, target)
                else:
                    emptied &= transfer(ctx, child, target, opts.conflict, move=True)
            # A dry run cannot look at the folder afterwards, so both modes decide from
            # what was (or would be) moved: anything skipped means the folder stays.
            if not opts.keep_folder and emptied:
                ctx.fs.rmdir(folder)


@dataclasses.dataclass(slots=True)
class MergeOptions:
    to: Path | None = opt(None, help="Folder to merge into (default: the first selected folder)")
    conflict: str = opt("rename", choices=CONFLICTS, help="When a file exists in both")


class MergeFolders(Command):
    name = "merge-folders"
    title = "Merge folders"
    description = "Merge the contents of the selected folders into one."
    group = "Organize"
    accepts = Accepts(files=False, min=2)
    destructive = True
    Options = MergeOptions

    def run(self, ctx: Context, opts: MergeOptions) -> None:
        dest = ctx.resolve(opts.to) if opts.to else ctx.selection[0]
        sources = [p for p in ctx.selection if os.path.normcase(p) != os.path.normcase(dest)]
        for source in sources:
            check_not_inside(self.name, dest, source)
        for source in sources:
            for folder in empty_folders(source, None, ctx):
                if os.path.normcase(folder) != os.path.normcase(source):
                    ctx.fs.mkdir(dest / relative_to(folder, source))
            for entry in scan(source, on_error=ctx.walk_error):
                target = dest / relative_to(entry.path, source)
                transfer(ctx, Path(entry.path), target, opts.conflict, move=True)
            remove_empty_tree(ctx, source)


_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Images": (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".svg", ".heic"),
    "Documents": (".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".epub"),
    "Spreadsheets": (".xls", ".xlsx", ".ods", ".csv", ".tsv"),
    "Presentations": (".ppt", ".pptx", ".odp", ".key"),
    "Audio": (".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus"),
    "Video": (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".m4v", ".flv"),
    "Archives": (".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz", ".iso"),
    "Code": (".py", ".js", ".ts", ".c", ".cpp", ".h", ".cs", ".java", ".go", ".rs", ".html",
             ".css", ".json", ".xml", ".yaml", ".yml", ".toml", ".sh", ".ps1", ".sql"),
    "Programs": (".exe", ".msi", ".bat", ".cmd", ".dll", ".apk"),
}  # fmt: skip
_BY_EXT = {ext: name for name, exts in _CATEGORIES.items() for ext in exts}
_SIZE_BUCKETS = ((1 << 20, "Small (under 1 MB)"), (100 << 20, "Medium (1-100 MB)"))


@dataclasses.dataclass(slots=True)
class OrganizeOptions:
    by: str = opt(
        "type",
        choices=("type", "ext", "date", "letter", "size"),
        prompt=True,
        help="How to group files into folders",
    )
    date_format: str = opt("%Y-%m", help="Folder name for --by date (strftime)")
    recursive: bool = opt(False, help="Also collect files from sub-folders")
    conflict: str = opt("rename", choices=CONFLICTS)


class Organize(Command):
    name = "organize"
    title = "Organize into folders..."
    description = "Sort files into sub-folders by type, extension, date, first letter or size."
    group = "Organize"
    destructive = True
    Options = OrganizeOptions

    @staticmethod
    def bucket(path: Path, opts: OrganizeOptions) -> str:
        ext = path.suffix.lower()
        if opts.by == "type":
            return _BY_EXT.get(ext, "Other")
        if opts.by == "ext":
            return ext.lstrip(".").upper() or "No extension"
        if opts.by == "letter":
            first = path.name[:1].upper()
            return first if first.isalnum() else "#"
        stat = path.stat()
        if opts.by == "date":
            return dt.datetime.fromtimestamp(stat.st_mtime).strftime(opts.date_format)
        return next(
            (n for limit, n in _SIZE_BUCKETS if stat.st_size < limit), "Large (over 100 MB)"
        )

    def run(self, ctx: Context, opts: OrganizeOptions) -> None:
        for item in ctx.selection:
            if item.is_dir():
                base = item
                files = [
                    Path(e.path)
                    for e in scan(item, recursive=opts.recursive, on_error=ctx.walk_error)
                ]
            else:
                base, files = item.parent, [item]
            for file in files:
                try:
                    folder = base / self.bucket(file, opts)
                except OSError as exc:
                    ctx.report.error("organize", file, str(exc))
                    continue
                if file.parent != folder:
                    transfer(ctx, file, folder / file.name, opts.conflict, move=True)
