"""Copies of the settings files, made before the program changes them, and the way back."""

import contextlib
import os
import shutil
from pathlib import Path

from menuforge.config import model
from menuforge.core import lock
from menuforge.errors import CommandError

_FILES = ("menuforge.toml", "state.json")  # names inside a copy, whatever the originals are called


def _originals(config: Path) -> tuple[Path, Path]:
    return config, model.state_path(config)


def replace(path: Path, data: bytes | None) -> None:
    """Give a file this content in one step; None removes it."""
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".partial")
    temp.write_bytes(data)
    os.replace(temp, path)


def read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _copies() -> list[Path]:
    from menuforge.shell import backup

    found = backup.backups_dir().glob("*-settings")
    return sorted((p for p in found if backup.is_stamped(p) and p.is_dir()), reverse=True)


def keep(config: Path) -> Path:
    """Copy the files as they are now. A file that does not exist is absent from the copy."""
    from menuforge.shell import backup

    folder = backup.backups_dir() / f"{backup.stamp()}-settings"
    try:
        folder.mkdir(parents=True)
        for original, name in zip(_originals(config), _FILES, strict=True):
            if original.is_file():
                shutil.copy2(original, folder / name)
    except OSError as exc:
        raise CommandError(
            f"settings: nothing was changed, because the backup could not be made ({exc})"
        ) from None
    for old in _copies()[backup.KEEP :]:
        with contextlib.suppress(OSError):  # a folder that holds anything else stays
            for name in _FILES:
                (old / name).unlink(missing_ok=True)
            old.rmdir()
    return folder


@lock.settings()
def restore(config: Path) -> tuple[Path, Path]:
    """Go back to the newest copy. What it replaces is copied too, so this can be undone.

    Returns the copy that was used and the one that was made.
    """
    copies = _copies()
    if not copies:
        raise CommandError("there is no earlier copy of the settings to go back to")
    wanted = [read(copies[0] / name) for name in _FILES]
    made = keep(config)
    before = [read(path) for path in _originals(config)]
    try:
        for path, data in zip(_originals(config), wanted, strict=True):
            replace(path, data)
    except OSError as exc:
        for path, data in zip(_originals(config), before, strict=True):
            with contextlib.suppress(OSError):
                replace(path, data)
        raise CommandError(f"config restore failed ({exc}); the files are kept in {made}") from None
    return copies[0], made
