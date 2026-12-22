"""What the Recycle Bin of a drive accepts, found out before anything is sent there.

When Windows cannot recycle an item it opens a window and asks whether to delete it for
good. A script would wait for that answer forever, so such items are refused instead.
"""

import contextlib
import os
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from menuforge.core import winapi
from menuforge.core.walk import scan

if TYPE_CHECKING:
    from menuforge.shell.registry import RegistryBackend

_CURRENT = r"Software\Microsoft\Windows\CurrentVersion"
_POLICIES = rf"{_CURRENT}\Policies\Explorer"
_VOLUMES = rf"HKCU\{_CURRENT}\Explorer\BitBucket\Volume"
_MB = 1 << 20


def _registry() -> "RegistryBackend":
    from menuforge.shell.registry import WinRegistry

    return WinRegistry()


def _numbers(backend: "RegistryBackend", key: str) -> dict[str, int]:
    """The numeric values of a key; value names compare case-insensitively."""
    values = backend.values(key)
    return {name.lower(): value for name, value in values.items() if isinstance(value, int)}


def capacity(folder: Path) -> int:
    """Size in bytes of the largest item that can be recycled from ``folder``.

    0 when nothing can: no Recycle Bin on that drive, or it is switched off by the user
    or by a policy.
    """
    if not (winapi.IS_WINDOWS and winapi.has_recycle_bin(str(folder))):
        return 0
    backend = _registry()
    policies = [_numbers(backend, rf"{hive}\{_POLICIES}") for hive in ("HKCU", "HKLM")]
    if any(policy.get("norecyclefiles") for policy in policies):
        return 0
    try:
        chosen = _numbers(backend, rf"{_VOLUMES}\{winapi.volume_id(str(folder))}")
        total = shutil.disk_usage(folder).total
    except OSError:
        return 0  # cannot tell, so do not risk the question
    if chosen.get("nukeondelete"):
        return 0
    # Windows stores the size in MB once the drive's bin was used or configured. Until
    # then it uses at least 5% of the drive, so that is a safe assumption.
    limits = [chosen["maxcapacity"] * _MB if "maxcapacity" in chosen else total // 20]
    limits += [total * p["recyclebinsize"] // 100 for p in policies if "recyclebinsize" in p]
    return min(limits)


def fits(path: Path, limit: int) -> bool:
    """Whether a file, or a folder with everything in it, is no larger than ``limit``."""
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or path.is_junction():
        return info.st_size <= limit
    size = 0
    for entry in scan(path):
        with contextlib.suppress(OSError):
            size += entry.stat(follow_symlinks=False).st_size
        if size > limit:
            return False
    return True
