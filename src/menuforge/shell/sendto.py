"""Manage shortcuts in the user's Send To folder.

Explorer passes every selected item to a Send To target in a single process, so
these entries need no selection aggregation. Only shortcuts recorded in our
manifest are ever removed.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from menuforge.config.model import Config
from menuforge.core import lock, paths, programs
from menuforge.errors import CommandError
from menuforge.shell import backup
from menuforge.shell.menu import launcher_argv

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$items = $env:MENUFORGE_SENDTO | ConvertFrom-Json
$shell = New-Object -ComObject WScript.Shell
foreach ($item in @($items)) {
    $link = $shell.CreateShortcut($item.path)
    $link.TargetPath = $item.target
    $link.Arguments = $item.arguments
    $link.Description = $item.description
    if ($item.icon) { $link.IconLocation = $item.icon }
    $link.Save()
}
"""


def sendto_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise CommandError("Send To is only available on Windows")
    return Path(appdata) / "Microsoft" / "Windows" / "SendTo"


def _manifest() -> Path:
    return paths.state_dir() / "sendto.json"


def shortcut_specs(config: Config, folder: Path) -> list[dict[str, str]]:
    launcher = launcher_argv(config.source)
    specs = []
    taken: dict[str, str] = {}
    for entry in config.sendto:
        if not entry.enabled:
            continue
        name = re.sub(r'[<>:"/\\|?*]', "_", entry.title).strip()
        key = os.path.normcase(name)
        if key in taken:
            raise CommandError(
                f"sendto: '{taken[key]}' and '{entry.title}' would both be saved as '{name}.lnk'; "
                "rename one of the [[sendto]] entries"
            )
        taken[key] = entry.title
        argv = [*launcher[1:], "--entry", entry.id, "--target", "sendto"]
        specs.append(
            {
                "path": str(folder / f"{name}.lnk"),
                "target": launcher[0],
                "arguments": subprocess.list2cmdline(argv),
                "description": f"MenuForge: {entry.command}",
                "icon": entry.icon,
            }
        )
    return specs


def _previous() -> list[str]:
    try:
        listed = json.loads(_manifest().read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in listed if isinstance(p, str)] if isinstance(listed, list) else []


def _is_ours(path: str) -> bool:
    """A shortcut MenuForge wrote carries its name in the description (UTF-16 in a .lnk)."""
    try:
        return "MenuForge: ".encode("utf-16-le") in Path(path).read_bytes()
    except OSError:
        return False


def is_current(spec: dict[str, str]) -> bool:
    """Whether the shortcut on disk starts what ``spec`` says, judged by its bytes."""
    try:
        data = Path(spec["path"]).read_bytes()
    except OSError:
        return False
    # The arguments are stored as UTF-16, the program in the code page, UTF-16 or both.
    target = spec["target"].lower()
    return spec["arguments"].encode("utf-16-le", "surrogatepass") in data and (
        target.encode("utf-16-le", "surrogatepass") in data.lower()
        or target.encode("mbcs" if os.name == "nt" else "utf-8", "replace") in data.lower()
    )


def _write_shortcuts(specs: list[dict[str, str]]) -> None:
    if not specs:
        return
    result = subprocess.run(
        [programs.require("powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        env={**os.environ, "MENUFORGE_SENDTO": json.dumps(specs)},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise CommandError(f"could not create Send To shortcuts: {result.stderr.strip()}")


def _write_manifest(wanted: set[str]) -> None:
    manifest = _manifest()
    manifest.parent.mkdir(parents=True, exist_ok=True)
    temp = manifest.with_name(manifest.name + ".partial")
    temp.write_text(json.dumps(sorted(wanted)), "utf-8")
    os.replace(temp, manifest)


def _roll_back(copies: dict[str, Path], created: list[str]) -> list[str]:
    """Put copied shortcuts back and remove new ones. Returns what could not be undone."""
    problems = []
    for path in created:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as exc:
            problems.append(f"{path}: {exc}")
    for path, copy in copies.items():
        try:
            shutil.copy2(copy, path)
        except OSError as exc:
            problems.append(f"{path}: {exc} (copy kept in {copy.parent})")
    return problems


@lock.settings()
def sync(config: Config, folder: Path | None = None) -> tuple[int, int]:
    """Create/update shortcuts for config.sendto. Returns (written, removed).

    Only shortcuts MenuForge created are replaced or removed, and each of those is
    copied to the backups folder first. If anything fails the folder is put back as it was.
    """
    folder = folder or sendto_dir()
    specs = shortcut_specs(config, folder)
    wanted = {spec["path"] for spec in specs}
    foreign = [
        Path(path).name for path in sorted(wanted) if os.path.lexists(path) and not _is_ours(path)
    ]
    if foreign:
        raise CommandError(
            f"Send To already has {', '.join(foreign)}, not created by MenuForge; nothing was "
            "changed. Rename the [[sendto]] entry or remove that shortcut yourself"
        )
    keep = {os.path.normcase(p) for p in wanted}
    # The manifest alone is not proof: it may be damaged, or the user may since have put a
    # shortcut of their own under that name. Only what is in this folder and ours goes.
    stale = [
        old
        for old in _previous()
        if os.path.normcase(old) not in keep
        and os.path.normcase(Path(old).parent) == os.path.normcase(folder)
        and Path(old).suffix.lower() == ".lnk"
        and _is_ours(old)
    ]
    _change(specs, stale)
    return len(specs), len(stale)


def own_shortcuts(folder: Path | None = None) -> list[str]:
    """Every shortcut MenuForge created, found by looking at the files: this also works
    when the configuration or the manifest is gone or damaged."""
    folder = folder or sendto_dir()
    return [str(path) for path in sorted(folder.glob("*.lnk")) if _is_ours(str(path))]


@lock.settings()
def remove(shortcuts: list[str]) -> None:
    """Remove shortcuts from ``own_shortcuts``; copied first, put back on failure."""
    _change([], shortcuts)


def _prune_copies() -> None:
    """Keep as many of the folders made by ``_change`` as there are registry backups."""
    made = [p for p in backup.backups_dir().glob("*-sendto") if backup.is_stamped(p) and p.is_dir()]
    for old in sorted(made, reverse=True)[backup.KEEP :]:
        # Only what was put there: a folder that holds anything else stays.
        with contextlib.suppress(OSError):
            for shortcut in old.glob("*.lnk"):
                shortcut.unlink()
            old.rmdir()


def _change(specs: list[dict[str, str]], stale: list[str]) -> None:
    """Write ``specs`` and remove ``stale``, all or nothing."""
    wanted = {spec["path"] for spec in specs}
    touched = stale + [path for path in sorted(wanted) if Path(path).is_file()]
    created = [path for path in sorted(wanted) if not os.path.lexists(path)]
    copies: dict[str, Path] = {}
    if touched:
        safe = backup.backups_dir() / f"{backup.stamp()}-sendto"
        try:
            safe.mkdir(parents=True)
            for path in touched:
                copies[path] = Path(shutil.copy2(path, safe / Path(path).name))
        except OSError as exc:
            raise CommandError(
                f"sendto: nothing was changed, because the backup could not be made ({exc})"
            ) from None
        _prune_copies()
    try:
        _write_shortcuts(specs)
        for old in stale:
            Path(old).unlink()
        _write_manifest(wanted)
    except BaseException as exc:
        problems = _roll_back(copies, created)
        if problems:
            raise CommandError(
                f"sendto failed ({exc}) and could not be fully undone: {'; '.join(problems)}"
            ) from exc
        if isinstance(exc, OSError | CommandError):
            raise CommandError(f"sendto failed and was rolled back: {exc}") from exc
        raise
