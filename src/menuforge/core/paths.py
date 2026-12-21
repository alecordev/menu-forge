"""Where MenuForge keeps its files.

Resolution order:
1. ``MENUFORGE_HOME``: portable mode, config and state both live there.
2. ``MENUFORGE_CONFIG_DIR`` / ``MENUFORGE_STATE_DIR``: individual overrides.
3. Platform defaults (%APPDATA% / %LOCALAPPDATA% on Windows, XDG elsewhere).
"""

import os
import sys
from pathlib import Path

CONFIG_FILE = "menuforge.toml"


def _home() -> Path | None:
    home = os.environ.get("MENUFORGE_HOME")
    return Path(home) if home else None


def config_dir() -> Path:
    if home := _home():
        return home
    if override := os.environ.get("MENUFORGE_CONFIG_DIR"):
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "menuforge"


def state_dir() -> Path:
    if home := _home():
        return home / "state"
    if override := os.environ.get("MENUFORGE_STATE_DIR"):
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "menuforge"


def config_path() -> Path:
    return config_dir() / CONFIG_FILE
