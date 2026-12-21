"""Compress to .zip / .gz / .tar.gz and extract archives (standard library only).

Every archive is written to a temp file next to its destination and moved into place
only when complete, so a failed or cancelled run never leaves a half-written archive
that looks finished. An archive is all-or-nothing: if any item cannot be read the
archive is not produced, because ``--delete-original`` trusts it to be complete.
"""

import dataclasses
import gzip
import lzma
import os
import shutil
import tarfile
import zipfile
import zlib
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import IO, Any

from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import (
    check_name,
    common_parent,
    is_within,
    relative_to,
    replace_file,
    temp_sibling,
)
from menuforge.core.walk import scan
from menuforge.errors import OptionError

_CHUNK = 4 << 20
_WRITE_CONFLICTS = ("rename", "overwrite", "skip", "error")
_TAR_SUFFIXES = (".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar")
_SINGLE_SUFFIXES = (".gz", ".bz2", ".xz")
# What a damaged or unsupported archive raises, besides OSError.
_BAD_ARCHIVE = (
    zipfile.BadZipFile,
    tarfile.TarError,
    lzma.LZMAError,
    zlib.error,
    EOFError,
    RuntimeError,  # encrypted zip member
    NotImplementedError,  # unsupported zip compression method
)


def _base_name(item: Path) -> str:
    """Archive base name for an item: 'report' for report.txt, the full name for a folder."""
    return item.name if item.is_dir() else (item.stem or item.name)


def _check_level(command: str, level: int, lowest: int) -> None:
    if not lowest <= level <= 9:
        raise OptionError(f"{command}: --level must be between {lowest} and 9")


def _check_sources(command: str, items: list[Path], out: Path | None) -> None:
    for item in items:
        if not item.name:
            raise OptionError(f"{command}: cannot archive a whole drive ({item})")
        if out is not None and item.is_dir() and is_within(out, item):
            raise OptionError(f"{command}: the output folder {out} is inside {item}")


class _Unreadable:
    """Collects walk errors so an incomplete archive is rejected, not kept."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def __call__(self, path: str, exc: OSError) -> None:
        self.paths.append(f"{path} ({exc.strerror or exc})")

    def check(self) -> None:
        if self.paths:
            more = f" and {len(self.paths) - 1} more" if len(self.paths) > 1 else ""
            raise OSError(f"could not read {self.paths[0]}{more}; archive not created")


def _named(path: str, fn: Callable[[], object]) -> None:
    """Run ``fn``; make an OSError say which item inside the selection it was about."""
    try:
        fn()
    except OSError as exc:
        raise OSError(f"{path}: {exc.strerror or exc}") from None


def write_zip(ctx: Context, target: Path, items: list[Path], level: int) -> None:
    unreadable = _Unreadable()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = temp_sibling(target)
    method = zipfile.ZIP_DEFLATED if level else zipfile.ZIP_STORED
    try:
        with zipfile.ZipFile(
            temp, "w", method, compresslevel=level or None, strict_timestamps=False
        ) as archive:
            for item in items:
                _named(str(item), partial(archive.write, item, item.name))
                if not item.is_dir():
                    continue
                # Folders get their own entries so that empty ones survive.
                for entry in scan(item, dirs=True, on_error=unreadable):
                    ctx.check_cancel()
                    arcname = relative_to(entry.path, item.parent)
                    _named(entry.path, partial(archive.write, entry.path, arcname))
            unreadable.check()
        replace_file(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def write_gzip(ctx: Context, source: Path, target: Path, level: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = temp_sibling(target)
    try:
        with (
            open(source, "rb") as src,
            open(temp, "wb") as raw,
            gzip.GzipFile(
                filename=source.name,
                mode="wb",
                compresslevel=level,
                fileobj=raw,
                mtime=int(source.stat().st_mtime),
            ) as packed,
        ):
            while chunk := src.read(_CHUNK):
                ctx.check_cancel()
                packed.write(chunk)
        replace_file(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def write_tar_gz(ctx: Context, folder: Path, target: Path, level: int) -> None:
    unreadable = _Unreadable()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = temp_sibling(target)
    try:
        with tarfile.open(temp, "w:gz", compresslevel=level) as archive:
            _named(str(folder), partial(archive.add, folder, folder.name, recursive=False))
            for entry in scan(folder, dirs=True, on_error=unreadable):
                ctx.check_cancel()
                arcname = relative_to(entry.path, folder.parent)
                _named(entry.path, partial(archive.add, entry.path, arcname, recursive=False))
            unreadable.check()
        replace_file(temp, target)
    finally:
        temp.unlink(missing_ok=True)


# ------------------------------------------------------------------------ zip


@dataclasses.dataclass(slots=True)
class ZipOptions:
    name: str = opt("", help="Archive name (default: the item's name, or its folder's for several)")
    out: Path | None = opt(None, help="Folder for the archive (default: next to the selection)")
    each: bool = opt(False, help="Make one archive per selected item")
    level: int = opt(6, help="Compression level: 0 stores, 9 is smallest")
    conflict: str = opt("rename", choices=_WRITE_CONFLICTS, help="If the archive already exists")
    delete_original: bool = opt(False, help="Delete the items after the archive is written")


class Zip(Command):
    name = "zip"
    title = "Compress to .zip"
    description = "Put the selected files and folders into a zip archive (or one per item)."
    group = "Archive"
    Options = ZipOptions

    def run(self, ctx: Context, opts: ZipOptions) -> None:
        _check_level("zip", opts.level, 0)
        if opts.name and opts.each:
            raise OptionError("zip: --name cannot be combined with --each")
        items = ctx.top_level()
        out = ctx.resolve(opts.out) if opts.out else None
        _check_sources("zip", items, out)

        groups: list[tuple[Path, list[Path]]]
        if opts.each:
            groups = [((out or item.parent) / f"{_base_name(item)}.zip", [item]) for item in items]
        else:
            names = [os.path.normcase(item.name) for item in items]
            if clash := next((n for n in names if names.count(n) > 1), None):
                raise OptionError(
                    f"zip: two selected items are both named {clash!r}; use --each or "
                    "archive their parent folder"
                )
            folder = out or common_parent(items)
            if opts.name:
                base = check_name(opts.name, "zip")
                base = base[:-4] if base.lower().endswith(".zip") else base
            elif len(items) == 1:
                base = _base_name(items[0])
            else:
                base = folder.name or "archive"
            groups = [(folder / f"{base}.zip", items)]

        selected = {os.path.normcase(item) for item in items}
        for wanted, members in groups:
            target = ctx.fs.reserve(wanted, opts.conflict)
            if target is None:
                continue
            if os.path.normcase(target) in selected:
                ctx.report.error("zip", target, "the archive would replace an item going into it")
                continue
            ok = ctx.fs.apply(
                "zip",
                target,
                partial(write_zip, ctx, target, members, opts.level),
                f"{len(members)} item(s)",
            )
            if ok and opts.delete_original:
                for member in members:
                    ctx.fs.delete(member)


# ----------------------------------------------------------------------- gzip


@dataclasses.dataclass(slots=True)
class GzipOptions:
    out: Path | None = opt(None, help="Folder for the result (default: next to each item)")
    level: int = opt(6, help="Compression level: 1 is fastest, 9 is smallest")
    conflict: str = opt("rename", choices=_WRITE_CONFLICTS, help="If the result already exists")
    delete_original: bool = opt(False, help="Delete each item after it is compressed")


class Gzip(Command):
    name = "gzip"
    title = "Compress to .gz"
    description = "Gzip each file to name.gz, and each folder to name.tar.gz."
    group = "Archive"
    Options = GzipOptions

    def run(self, ctx: Context, opts: GzipOptions) -> None:
        _check_level("gzip", opts.level, 1)
        items = ctx.top_level()
        out = ctx.resolve(opts.out) if opts.out else None
        _check_sources("gzip", items, out)

        # Names are reserved in selection order first, so the outcome does not depend
        # on which worker finishes first.
        jobs: list[tuple[Path, Path, bool]] = []
        for item in items:
            is_dir = item.is_dir()
            if not is_dir and item.suffix.lower() in (".gz", ".tgz"):
                ctx.report.skip("gzip", item, "already gzip-compressed")
                continue
            suffix = ".tar.gz" if is_dir else ".gz"
            target = ctx.fs.reserve((out or item.parent) / (item.name + suffix), opts.conflict)
            if target is not None:
                jobs.append((item, target, is_dir))

        def work(job: tuple[Path, Path, bool]) -> None:
            item, target, is_dir = job
            writer = write_tar_gz if is_dir else write_gzip
            ok = ctx.fs.apply(
                "gzip", item, partial(writer, ctx, item, target, opts.level), f"-> {target}"
            )
            if ok and opts.delete_original:
                ctx.fs.delete(item)

        for _ in pmap(work, jobs, workers=ctx.workers, cancel=ctx.cancel):
            pass


# -------------------------------------------------------------------- extract


def classify(path: Path) -> tuple[str, str] | None:
    """(kind, output name) for an archive: kind is 'zip', 'tar' or a single-file suffix."""
    lower = path.name.lower()
    if lower.endswith(".zip"):
        return "zip", path.name[:-4] or "archive"
    for suffix in _TAR_SUFFIXES:
        if lower.endswith(suffix):
            return "tar", path.name[: -len(suffix)] or "archive"
    for suffix in _SINGLE_SUFFIXES:
        if lower.endswith(suffix):
            return suffix, path.name[: -len(suffix)] or "extracted"
    # Zip and tar files under other names (.jar, .docx, .whl, ...) are found by content.
    if zipfile.is_zipfile(path):
        return "zip", path.stem or "archive"
    if tarfile.is_tarfile(path):
        return "tar", path.stem or "archive"
    return None


def _open_single(kind: str, path: Path) -> IO[bytes]:
    if kind == ".gz":
        return gzip.GzipFile(path, "rb")  # type: ignore[return-value]
    if kind == ".bz2":
        import bz2

        return bz2.open(path, "rb")
    return lzma.open(path, "rb")


def extract_tree(ctx: Context, archive: Path, dest: Path, kind: str, name: str) -> None:
    """Unpack into a temp folder, then rename it to ``dest`` (which must not exist).

    ``name`` is the archive's own base name; ``dest`` may be a renamed variant of it.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = temp_sibling(dest)
    try:
        try:
            if kind == "zip":
                # ZipFile.extract drops drive letters, leading slashes and '..' from
                # member names and never creates links, so nothing lands outside temp.
                with zipfile.ZipFile(archive) as packed:
                    for info in packed.infolist():
                        ctx.check_cancel()
                        packed.extract(info, temp)
            else:
                # The 'data' filter refuses absolute paths, '..', links that point
                # outside the folder, and device files.
                with tarfile.open(archive) as tar:
                    for member in tar:
                        ctx.check_cancel()
                        tar.extract(member, temp, filter="data")
        except _BAD_ARCHIVE as exc:
            raise OSError(f"cannot extract: {exc}") from None
        temp.mkdir(exist_ok=True)  # an empty archive still gives its folder
        # An archive holding just one folder named like itself would otherwise
        # unpack to name\name\...
        inner = temp / name
        only = os.listdir(temp)
        if (
            len(only) == 1
            and os.path.normcase(only[0]) == os.path.normcase(name)
            and inner.is_dir()
            and not inner.is_symlink()
        ):
            os.rename(inner, dest)
        else:
            os.rename(temp, dest)
    finally:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)


def extract_single(ctx: Context, archive: Path, dest: Path, kind: str, name: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = temp_sibling(dest)
    try:
        try:
            with _open_single(kind, archive) as src, open(temp, "wb") as dst:
                while chunk := src.read(_CHUNK):
                    ctx.check_cancel()
                    dst.write(chunk)
        except _BAD_ARCHIVE as exc:
            raise OSError(f"cannot extract: {exc}") from None
        os.rename(temp, dest)  # never replaces: the name was reserved as free
    finally:
        temp.unlink(missing_ok=True)


@dataclasses.dataclass(slots=True)
class ExtractOptions:
    out: Path | None = opt(None, help="Folder to extract into (default: next to the archive)")
    conflict: str = opt(
        "rename",
        choices=("rename", "skip", "error"),
        help="If a folder or file of the archive's name already exists",
    )
    delete_archive: bool = opt(False, help="Delete the archive after it is extracted")


class Extract(Command):
    name = "extract"
    title = "Extract archive"
    description = (
        "Extract .zip and .tar(.gz/.bz2/.xz) into a folder named after the archive, "
        "and .gz/.bz2/.xz into the file they hold."
    )
    group = "Archive"
    accepts = Accepts(dirs=False)
    Options = ExtractOptions

    def run(self, ctx: Context, opts: ExtractOptions) -> None:
        out = ctx.resolve(opts.out) if opts.out else None
        for archive in ctx.selection:
            try:
                found = classify(archive)
            except OSError as exc:
                ctx.report.error("extract", archive, exc.strerror or str(exc))
                continue
            if found is None:
                ctx.report.error("extract", archive, "not a zip, tar, gz, bz2 or xz archive")
                continue
            kind, name = found
            dest = ctx.fs.reserve((out or archive.parent) / name, opts.conflict)
            if dest is None:
                continue
            unpack: Callable[..., Any] = extract_tree if kind in ("zip", "tar") else extract_single
            ok = ctx.fs.apply(
                "extract", archive, partial(unpack, ctx, archive, dest, kind, name), f"-> {dest}"
            )
            if ok and opts.delete_archive:
                ctx.fs.delete(archive)
