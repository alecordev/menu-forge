"""Windows shortcuts MenuForge makes: in the Send To folder, and for keyboard shortcuts.

A shortcut is MenuForge's when its description says so. Nothing else is ever replaced or
removed, and every change is copied first and all-or-nothing.
"""

import contextlib
import dataclasses
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from menuforge.config.model import Config, MenuEntry
from menuforge.core import hotkey, winapi
from menuforge.errors import CommandError
from menuforge.shell import backup
from menuforge.shell.menu import launcher_argv

_MARK = "MenuForge: "


def _nothing() -> None:
    pass


@dataclasses.dataclass(frozen=True, slots=True)
class Place:
    kind: str  # names the command that manages it and its backups
    label: str
    own_folder: bool = False  # the folder itself is made and removed by MenuForge


def specs(
    config: Config, folder: Path, target: str, entries: Iterable[tuple[MenuEntry, str, str]]
) -> list[dict[str, str]]:
    """What to write for ``(entry, title, keyboard shortcut)`` rows."""
    launcher = launcher_argv(config.source)
    result = []
    taken: dict[str, str] = {}
    for entry, title, keys in entries:
        name = re.sub(r'[<>:"/\\|?*]', "_", title).strip().rstrip(". ")
        key = os.path.normcase(name)
        if key in taken:
            raise CommandError(
                f"{target}: '{taken[key]}' and '{title}' would both be saved as '{name}.lnk'; "
                "give one of the entries another name"
            )
        taken[key] = title
        argv = [*launcher[1:], "--entry", entry.id, "--target", target]
        result.append(
            {
                "path": str(folder / f"{name}.lnk"),
                "target": launcher[0],
                "arguments": subprocess.list2cmdline(argv),
                "description": f"{_MARK}{entry.command}",
                "icon": entry.icon,
                "hotkey": keys,
            }
        )
    return result


def is_ours(path: str) -> bool:
    """A shortcut MenuForge wrote carries its name in the description (UTF-16 in a .lnk)."""
    try:
        return _MARK.encode("utf-16-le") in Path(path).read_bytes()
    except OSError:
        return False


def own(folder: Path) -> list[str]:
    """Every shortcut MenuForge created, found by looking at the files: this also works
    when the configuration or the manifest is gone or damaged."""
    return [str(path) for path in sorted(folder.glob("*.lnk")) if is_ours(str(path))]


def _wanted(spec: dict[str, str]) -> winapi.Shortcut:
    file, comma, index = spec["icon"].rpartition(",")  # "file.dll,3"
    indexed = bool(comma) and index.strip().lstrip("-").isdigit()
    return winapi.Shortcut(
        target=spec["target"],
        arguments=spec["arguments"],
        description=spec["description"],
        icon=file if indexed else spec["icon"],
        icon_index=int(index) if indexed else 0,
        # With files selected, Explorer sets the folder; a key press comes from nowhere.
        folder="%USERPROFILE%" if spec["hotkey"] else "",
        hotkey=hotkey.code(spec["hotkey"]) if spec["hotkey"] else 0,
    )


def is_current(spec: dict[str, str]) -> bool:
    """Whether the shortcut on disk is exactly what ``spec`` says."""
    try:
        found = winapi.read_shortcut(spec["path"])
        wanted = _wanted(spec)
        if dataclasses.replace(found, target=wanted.target) != wanted:
            return False
        # Windows may have stored another spelling of the path, such as the long form.
        return os.path.normcase(found.target) == os.path.normcase(wanted.target) or (
            os.path.samefile(found.target, wanted.target)
        )
    except OSError:
        return False


def keys_of(path: str) -> int:
    """The keyboard shortcut stored in a .lnk file, as in core.hotkey; 0 for none."""
    try:
        return winapi.read_shortcut(path).hotkey
    except OSError:
        return 0


def _remove(path: str) -> None:
    if os.path.lexists(path):
        Path(path).unlink()
        winapi.notify_shortcut(path, created=False)


def _roll_back(copies: dict[str, Path], created: list[str]) -> list[str]:
    """Put copied shortcuts back and remove new ones. Returns what could not be undone."""
    problems = []
    for path in created:
        try:
            _remove(path)
        except OSError as exc:
            problems.append(f"{path}: {exc}")
    for path, copy in copies.items():
        try:
            Path(path).parent.mkdir(exist_ok=True)
            shutil.copy2(copy, path)
            winapi.notify_shortcut(path, created=True)
        except OSError as exc:
            problems.append(f"{path}: {exc} (copy kept in {copy.parent})")
    return problems


def _prune_copies(kind: str) -> None:
    """Keep as many of the folders made by ``change`` as there are registry backups."""
    found = backup.backups_dir().glob(f"*-{kind}")
    made = [p for p in found if backup.is_stamped(p) and p.is_dir()]
    for old in sorted(made, reverse=True)[backup.KEEP :]:
        # Only what was put there: a folder that holds anything else stays.
        with contextlib.suppress(OSError):
            for shortcut in old.glob("*.lnk"):
                shortcut.unlink()
            old.rmdir()


def _drop_folder(folder: Path) -> None:
    """Remove MenuForge's own folder if it is empty. Explorer may still be looking at it."""
    for _ in range(5):
        try:
            folder.rmdir()
            return
        except FileNotFoundError:
            return
        except OSError:
            if any(folder.iterdir()):
                return
            time.sleep(0.05)


def check_foreign(place: Place, wanted: list[dict[str, str]]) -> None:
    paths = sorted(spec["path"] for spec in wanted)
    foreign = [Path(path).name for path in paths if os.path.lexists(path) and not is_ours(path)]
    if foreign:
        raise CommandError(
            f"{place.label} already has {', '.join(foreign)}, not created by MenuForge; nothing "
            "was changed. Rename the entry in the configuration, or remove that shortcut yourself"
        )


def change(
    place: Place,
    folder: Path,
    wanted: list[dict[str, str]],
    stale: list[str],
    finish: Callable[[], None] = _nothing,
) -> None:
    """Write ``wanted`` and remove ``stale``, all or nothing. ``finish`` is part of it."""
    # One that is right already is left alone: Windows would register its keys again.
    todo = [spec for spec in wanted if not is_current(spec)]
    replaced = [spec["path"] for spec in todo if os.path.lexists(spec["path"])]
    created = [spec["path"] for spec in todo if not os.path.lexists(spec["path"])]
    copies: dict[str, Path] = {}
    if stale or replaced:
        safe = backup.backups_dir() / f"{backup.stamp()}-{place.kind}"
        try:
            safe.mkdir(parents=True)
            for path in (*stale, *replaced):
                copies[path] = Path(shutil.copy2(path, safe / Path(path).name))
        except OSError as exc:
            raise CommandError(
                f"{place.kind}: nothing was changed, because the backup could not be made ({exc})"
            ) from None
        _prune_copies(place.kind)
    try:
        if place.own_folder and todo:
            folder.mkdir(parents=True, exist_ok=True)
        for path in (*stale, *replaced):
            _remove(path)  # replaced ones too: Explorer then forgets the old keys
        for spec in todo:
            winapi.write_shortcut(spec["path"], _wanted(spec))
            winapi.notify_shortcut(spec["path"], created=True)
            if not is_current(spec):
                raise OSError(f"{spec['path']} does not hold what was just written")
        finish()
    except BaseException as exc:
        problems = _roll_back(copies, created)
        if place.own_folder:
            _drop_folder(folder)
        if problems:
            raise CommandError(
                f"{place.kind} failed ({exc}) and could not be fully undone: {'; '.join(problems)}"
            ) from exc
        if isinstance(exc, OSError | CommandError):
            raise CommandError(f"{place.kind} failed and was rolled back: {exc}") from exc
        raise
    if place.own_folder:
        _drop_folder(folder)


def snapshot(folder: Path) -> dict[str, bytes]:
    return {path: Path(path).read_bytes() for path in own(folder)}


def put_back(place: Place, folder: Path, before: dict[str, bytes]) -> None:
    """Make MenuForge's shortcuts in ``folder`` what ``snapshot`` found."""
    now = snapshot(folder)
    for path in now.keys() - before.keys():
        _remove(path)
    for path, data in before.items():
        if now.get(path) != data:
            folder.mkdir(exist_ok=True)
            _remove(path)
            Path(path).write_bytes(data)
            winapi.notify_shortcut(path, created=True)
    if place.own_folder:
        _drop_folder(folder)
