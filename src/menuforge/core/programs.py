"""Find programs without ever looking in the current folder.

Windows looks in the current folder before PATH, and Explorer starts us in the folder the
user clicked. A ``powershell.exe`` planted in Downloads must not run instead of the real
one, least of all elevated.
"""

import os
import sys
from pathlib import Path

from menuforge.core import winapi

# Programs that are part of Windows are taken from Windows itself, whatever PATH says.
_SYSTEM = {
    "powershell.exe": r"WindowsPowerShell\v1.0\powershell.exe",
    "cmd.exe": "cmd.exe",
    "regsvr32.exe": "regsvr32.exe",
}


def find(name: str) -> str | None:
    """Full path of a program, or None. A name that already has a folder is kept as it is."""
    if os.path.dirname(name):
        return name
    windows = sys.platform == "win32"
    if windows:
        for known, relative in _SYSTEM.items():
            if name.lower() in (known, known.removesuffix(".exe")):
                return os.path.join(winapi.system_folder(), relative)
    suffixes = [""]
    if windows:
        extensions = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
        with_suffix = Path(name).suffix.lower() in {e.lower() for e in extensions if e}
        suffixes = ["", *extensions] if with_suffix else [e for e in extensions if e]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder):  # empty, "." and the like mean the current folder
            continue
        for suffix in suffixes:
            candidate = os.path.join(folder, name + suffix)
            # lexists: Store apps such as wt.exe are links that cannot be opened as files.
            if os.path.lexists(candidate) and not os.path.isdir(candidate):
                return candidate
    return None


def require(name: str) -> str:
    """Like ``find``, but raises OSError when there is no such program."""
    found = find(name)
    if found is None:
        raise FileNotFoundError(2, f"cannot start {name}: not found on PATH")
    return found
