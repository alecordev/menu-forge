"""Small pure helpers shared by commands."""

import codecs
import os
import re
import uuid
from pathlib import Path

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


def temp_sibling(path: Path) -> Path:
    """A unique temp path next to ``path`` (same volume, so os.replace is atomic)."""
    return path.with_name(f".{path.name}.{uuid.uuid4().hex[:10]}.mftmp")


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """True when ``path`` is ``root`` or lies inside it, after resolving '..' and links."""
    real_path = os.path.normcase(os.path.realpath(path))
    real_root = os.path.normcase(os.path.realpath(root))
    return real_path == real_root or real_path.startswith(real_root.rstrip("\\/") + os.sep)


def relative_to(path: str, root: str | os.PathLike[str]) -> str:
    """``path`` relative to ``root`` by slicing (root may be a drive root like C:\\)."""
    return path[len(os.fspath(root).rstrip("\\/")) + 1 :]


def replace_file(temp: Path, target: Path) -> None:
    """Move a finished temp file over ``target``, keeping the target's permission bits."""
    try:
        mode: int | None = target.stat().st_mode
    except OSError:
        mode = None
    os.replace(temp, target)
    if mode is not None:
        os.chmod(target, mode)
