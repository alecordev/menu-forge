"""Copies of the settings files, made before the program changes them, and the way back."""

import contextlib
import dataclasses
import json
import os
import shutil
from collections.abc import Iterator, Mapping
from pathlib import Path

from menuforge.config import model
from menuforge.core import lock
from menuforge.errors import CommandError

_FILES = ("menuforge.toml", "state.json")  # names inside a copy, whatever the originals are called
_ABOUT = "about.json"  # {"config": path, "installed": {"menu": bool, ...} or null}


@dataclasses.dataclass(frozen=True, slots=True)
class Copy:
    folder: Path
    text: bytes | None
    switches: bytes | None
    installed: Mapping[str, bool] | None  # what was in Windows; None: not known


def _originals(config: Path) -> tuple[Path, Path]:
    return config, model.state_path(config)


def replace(path: Path, data: bytes | None) -> None:
    """Give a file this content in one step; None removes it."""
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".partial")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _copies() -> list[Path]:
    from menuforge.shell import backup

    found = backup.backups_dir().glob("*-settings")
    return sorted((p for p in found if backup.is_stamped(p) and p.is_dir()), reverse=True)


def copies(config: Path) -> Iterator[Copy]:
    """The copies of these settings, newest first."""
    for folder in _copies():
        try:
            about = json.loads((folder / _ABOUT).read_bytes())
            source, installed = about["config"], about["installed"]
            if os.path.normcase(source) != os.path.normcase(config.absolute()):
                continue  # of another file, given with --config
            if installed is not None:
                installed = {str(name): value is True for name, value in installed.items()}
        except FileNotFoundError:  # made by an earlier version
            installed = None
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            continue
        text, switches = (read(folder / name) for name in _FILES)
        yield Copy(folder, text, switches, installed)


def keep(config: Path, installed: Mapping[str, bool] | None = None) -> Path:
    """Copy the files as they are now. A file that does not exist is absent from the copy."""
    from menuforge.shell import backup

    folder = backup.backups_dir() / f"{backup.next_stamp(_copies())}-settings"
    try:
        folder.mkdir(parents=True)
        for original, name in zip(_originals(config), _FILES, strict=True):
            if original.is_file():
                shutil.copy2(original, folder / name)
        about = {"config": str(config.absolute()), "installed": installed and dict(installed)}
        (folder / _ABOUT).write_text(json.dumps(about), "utf-8")
    except OSError as exc:
        raise CommandError(
            f"settings: nothing was changed, because the backup could not be made ({exc})"
        ) from None
    for old in _copies()[backup.KEEP :]:
        with contextlib.suppress(OSError):  # a folder that holds anything else stays
            for name in (*_FILES, _ABOUT):
                (old / name).unlink(missing_ok=True)
            old.rmdir()
    return folder


@lock.settings()
def restore(config: Path) -> tuple[Path, Path]:
    """Go back to the newest copy that differs. What it replaces
    is copied too, so this can be undone.

    Returns the copy that was used and the one that was made.
    """
    before = [read(path) for path in _originals(config)]
    copy = next((c for c in copies(config) if [c.text, c.switches] != before), None)
    if copy is None:
        raise CommandError("there is no earlier copy of the settings to go back to")
    wanted = [copy.text, copy.switches]
    made = keep(config)
    try:
        for path, data in zip(_originals(config), wanted, strict=True):
            replace(path, data)
    except OSError as exc:
        for path, data in zip(_originals(config), before, strict=True):
            with contextlib.suppress(OSError):
                replace(path, data)
        raise CommandError(f"config restore failed ({exc}); the files are kept in {made}") from None
    return copy.folder, made
