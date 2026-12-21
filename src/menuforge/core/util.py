"""Small pure helpers shared by commands."""

import codecs
import contextlib
import errno
import os
import re
import shutil
import stat
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from menuforge.core import winapi
from menuforge.errors import OptionError

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)(i?b?)\s*$", re.IGNORECASE)
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}

_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def parse_size(text: str) -> int:
    """Parse '10MB', '1.5g', '4096' into bytes (binary multiples)."""
    match = _SIZE_RE.match(text)
    if not match:
        raise OptionError(f"invalid size {text!r} (examples: 4096, 700KB, 1.5GB)")
    return int(float(match.group(1)) * _UNITS[match.group(2).lower()])


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


def detect_encoding(data: bytes, fallback: str = "cp1252") -> str | None:
    """Guess a text encoding. Returns None when the data looks binary."""
    for bom, name in _BOMS:
        if data.startswith(bom):
            return name
    if b"\0" in data[:8192]:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return fallback
    return "utf-8"


def read_text(path: str | os.PathLike[str], encoding: str = "auto") -> tuple[str, str] | None:
    """Read a text file without newline translation.

    Returns (text, encoding) or None when the file is binary / undecodable.
    """
    data = Path(path).read_bytes()
    chosen = detect_encoding(data) if encoding == "auto" else encoding
    if chosen is None:
        return None
    try:
        return data.decode(chosen), chosen
    except (UnicodeDecodeError, LookupError):
        return None


def common_parent(paths: list[Path]) -> Path:
    """Deepest directory that contains every path's parent."""
    if not paths:
        return Path.cwd()
    parents = [str(p.parent) for p in paths]
    try:
        return Path(os.path.commonpath(parents))
    except ValueError:  # different drives
        return paths[0].parent


def unique_path(path: Path, taken: set[str] | None = None) -> Path:
    """Return ``path`` or the first free 'name (2).ext' variant."""

    def used(candidate: Path) -> bool:
        return os.path.lexists(candidate) or (
            taken is not None and os.path.normcase(candidate) in taken
        )

    if not used(path):
        return path
    stem, suffix = path.stem, path.suffix
    counter = 2
    while True:
        candidate = path.with_name(f"{stem} ({counter}){suffix}")
        if not used(candidate):
            return candidate
        counter += 1


_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def check_name(name: str, what: str) -> str:
    """Validate a single file or folder name supplied by the user."""
    if not name or name in (".", "..") or _BAD_NAME.search(name) or name != name.strip():
        raise OptionError(
            f"{what}: {name!r} is not a valid name (no path separators, '..' or any of "
            '< > : " | ? *)'
        )
    return name


_TEMP_NAME = re.compile(r"\.[0-9a-f]{10}\.mftmp")


def temp_sibling(path: Path) -> Path:
    """A unique temp path next to ``path`` (same volume, so renaming it is atomic).

    The name is short and does not contain the original: that may be at the length limit.
    """
    return path.with_name(f".{uuid.uuid4().hex[:10]}.mftmp")


def is_temp_name(name: str) -> bool:
    """True for what ``temp_sibling`` makes; one that stays behind is from a killed run."""
    return _TEMP_NAME.fullmatch(name) is not None


def force_remove(func: Callable[..., Any], path: str, _exc: BaseException) -> None:
    """rmtree error hook: clear the read-only bit and retry once."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def discard(temp: Path) -> None:
    """Remove a temp file or folder if it is still there, even when it is read-only."""

    with contextlib.suppress(OSError):
        if temp.is_dir() and not temp.is_symlink():
            shutil.rmtree(temp, onexc=force_remove)
            return
        try:
            temp.unlink(missing_ok=True)
        except PermissionError:
            os.chmod(temp, stat.S_IWRITE)
            temp.unlink()


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """True when ``path`` is ``root`` or lies inside it, after resolving '..' and links."""
    real_path = os.path.normcase(os.path.realpath(path))
    real_root = os.path.normcase(os.path.realpath(root))
    return real_path == real_root or real_path.startswith(real_root.rstrip("\\/") + os.sep)


def relative_to(path: str, root: str | os.PathLike[str]) -> str:
    """``path`` relative to ``root`` by slicing (root may be a drive root like C:\\)."""
    return path[len(os.fspath(root).rstrip("\\/")) + 1 :]


def _flush(path: Path) -> None:
    """Make sure the data is on the disk before it takes the place of an older file."""
    mode = path.stat().st_mode
    if not mode & stat.S_IWRITE:
        os.chmod(path, mode | stat.S_IWRITE)
    try:
        with open(path, "r+b") as fh:
            os.fsync(fh.fileno())
    finally:
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode)


def replace_file(temp: Path, target: Path, *, keep_mode: bool = True) -> None:
    """Move a finished temp file over ``target``, keeping the target's permissions.

    ``keep_mode=False`` lets the new file keep its own read-only bit (a copy).
    """
    try:
        mode: int | None = target.stat().st_mode
    except OSError:
        mode = None
    if mode is not None:
        _flush(temp)
        if winapi.IS_WINDOWS:
            winapi.copy_permissions(str(target), str(temp))
    os.replace(temp, target)
    if mode is not None and keep_mode:
        os.chmod(target, mode)


def rename_new(source: Path, target: Path) -> None:
    """Rename, never replacing: fails if anything has that name by now."""
    if os.path.lexists(target) and os.path.normcase(source) != os.path.normcase(target):
        raise FileExistsError(17, "something with that name exists now; it was not replaced")
    os.rename(source, target)  # on Windows this refuses an existing target by itself


def copy_file(
    source: Path, target: Path, *, replace: bool, check: Callable[[], None] | None = None
) -> None:
    """Copy so that ``target`` is always either the old file or the complete new one.

    ``check`` runs when the copy is ready, just before it takes its place, and raises to
    leave the target as it is.
    """
    temp = temp_sibling(target)
    try:
        shutil.copy2(source, temp)
        if check is not None:
            check()
        if replace:
            replace_file(temp, target, keep_mode=False)
        else:
            rename_new(temp, target)
    finally:
        discard(temp)


def is_cross_volume(exc: OSError) -> bool:
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def copy_tree(src: Path, dst: Path) -> None:
    """Copy a folder under a temp name first, so ``dst`` is never a half-made copy."""
    temp = temp_sibling(dst)
    try:
        shutil.copytree(src, temp, symlinks=True)
        rename_new(temp, dst)
    finally:
        discard(temp)


def move_across(src: Path, dst: Path, *, replace: bool = False) -> None:
    """Move to another volume: a complete copy first, then the original goes."""
    if src.is_symlink():
        shutil.move(src, dst)  # recreates the link; os.symlink never replaces anything
    elif src.is_dir():
        copy_tree(src, dst)
        shutil.rmtree(src, onexc=force_remove)
    else:
        copy_file(src, dst, replace=replace)
        try:
            src.unlink()
        except PermissionError:
            os.chmod(src, stat.S_IWRITE)
            src.unlink()


Stamp = tuple[int, int]


def stamp_of(path: str | os.PathLike[str]) -> Stamp:
    """Size and modification time: enough to notice that a file was edited."""
    info = os.stat(path)
    return info.st_size, info.st_mtime_ns


def check_unchanged(path: str | os.PathLike[str], before: Stamp) -> None:
    if stamp_of(path) != before:
        raise OSError(f"{os.path.basename(path)} was changed by another program meanwhile")
