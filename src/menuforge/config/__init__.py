"""Configuration: settings, menu tree and Send To entries, loaded from TOML."""

from menuforge.config.model import Config, MenuEntry, Settings, When, load, parse

__all__ = ["Config", "MenuEntry", "Settings", "When", "load", "parse"]
