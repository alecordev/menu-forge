"""Manage shortcuts in the user's Send To folder.

Explorer passes every selected item to a Send To target in a single process, so
these entries need no selection aggregation. ``sync`` removes only shortcuts recorded in
the manifest that are also recognisably MenuForge's.
"""

import json
import os
from pathlib import Path

from menuforge.config.model import Config
from menuforge.core import lock, paths
from menuforge.errors import CommandError
from menuforge.shell import shortcuts

PLACE = shortcuts.Place("sendto", "Send To")


def sendto_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise CommandError("Send To is only available on Windows")
    return Path(appdata) / "Microsoft" / "Windows" / "SendTo"


def manifest() -> Path:
    return paths.state_dir() / "sendto.json"


def shortcut_specs(config: Config, folder: Path) -> list[dict[str, str]]:
    rows = ((entry, entry.title, "") for entry in config.sendto if entry.enabled)
    return shortcuts.specs(config, folder, "sendto", rows)


def _previous() -> list[str]:
    try:
        listed = json.loads(manifest().read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in listed if isinstance(p, str)] if isinstance(listed, list) else []


def _write_manifest(wanted: set[str]) -> None:
    path = manifest()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".partial")
    temp.write_text(json.dumps(sorted(wanted)), "utf-8")
    os.replace(temp, path)


@lock.settings()
def sync(config: Config, folder: Path | None = None) -> tuple[int, int]:
    """Create/update shortcuts for config.sendto. Returns (wanted, removed).

    Only shortcuts MenuForge created are replaced or removed, and each of those is
    copied to the backups folder first. If anything fails the folder is put back as it was.
    """
    folder = folder or sendto_dir()
    specs = shortcut_specs(config, folder)
    shortcuts.check_foreign(PLACE, specs)
    wanted = {spec["path"] for spec in specs}
    keep = {os.path.normcase(p) for p in wanted}
    # The manifest alone is not proof: it may be damaged, or the user may since have put a
    # shortcut of their own under that name. Only what is in this folder and ours goes.
    stale = [
        old
        for old in _previous()
        if os.path.normcase(old) not in keep
        and os.path.normcase(Path(old).parent) == os.path.normcase(folder)
        and Path(old).suffix.lower() == ".lnk"
        and shortcuts.is_ours(old)
    ]
    shortcuts.change(PLACE, folder, specs, stale, lambda: _write_manifest(wanted))
    return len(specs), len(stale)


def own_shortcuts(folder: Path | None = None) -> list[str]:
    return shortcuts.own(folder or sendto_dir())


@lock.settings()
def remove(stale: list[str]) -> None:
    """Remove shortcuts from ``own_shortcuts``; copied first, put back on failure."""
    folder = Path(stale[0]).parent if stale else Path()
    shortcuts.change(PLACE, folder, [], stale, lambda: _write_manifest(set()))
