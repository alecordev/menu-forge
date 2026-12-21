"""Command registry with lazy loading.

Built-ins are listed as ``name -> "module:Class"`` strings and imported on first
use, so running one command from the context menu imports one command module.
Plugins come from the ``menuforge.commands`` entry-point group and from
``settings.plugin_paths``.
"""

import difflib
import hashlib
import importlib
import importlib.util
import os
import sys
from collections.abc import Iterable
from importlib import metadata
from pathlib import Path

from menuforge.core.command import Command
from menuforge.errors import CommandError

ENTRY_POINT_GROUP = "menuforge.commands"


class Registry:
    def __init__(self, lazy: dict[str, str] | None = None) -> None:
        if lazy is None:
            from menuforge.commands import BUILTINS

            lazy = BUILTINS
        self._lazy = dict(lazy)
        self._loaded: dict[str, type[Command]] = {}
        self._entry_points_loaded = False
        self._plugin_files: set[Path] = set()

    def register(self, cls: type[Command], *, replace: bool = False) -> type[Command]:
        """Register a command class. Usable as a decorator in plugins."""
        for attr in ("name", "title"):
            if not isinstance(getattr(cls, attr, None), str):
                raise TypeError(f"{cls.__name__} must define a string '{attr}'")
        if not replace and (cls.name in self._lazy or cls.name in self._loaded):
            existing = self._loaded.get(cls.name)
            if existing is not cls:
                raise CommandError(f"a command named '{cls.name}' is already registered")
        self._loaded[cls.name] = cls
        return cls

    def _import(self, name: str) -> type[Command]:
        module_name, _, attr = self._lazy[name].partition(":")
        cls: type[Command] = getattr(importlib.import_module(module_name), attr)
        self._loaded[name] = cls
        return cls

    def get(self, name: str) -> type[Command]:
        if name in self._loaded:
            return self._loaded[name]
        if name in self._lazy:
            return self._import(name)
        self.load_plugins()
        if name in self._loaded:
            return self._loaded[name]
        hint = difflib.get_close_matches(name, self.names(), n=3)
        suffix = f" Did you mean: {', '.join(hint)}?" if hint else ""
        raise CommandError(f"unknown command '{name}'.{suffix}")

    def names(self) -> list[str]:
        self.load_plugins()
        return sorted({*self._lazy, *self._loaded})

    def all(self) -> list[type[Command]]:
        return [self.get(name) for name in self.names()]

    def is_builtin(self, name: str) -> bool:
        return name in self._lazy

    def load_plugins(self, paths: Iterable[str] = ()) -> None:
        """Load entry-point plugins (once) and any plugin files not yet loaded.

        A plugin that fails is reported as a CommandError every time, never
        silently skipped on a later call.
        """
        if not self._entry_points_loaded:
            for ep in metadata.entry_points(group=ENTRY_POINT_GROUP):
                try:
                    loaded = ep.load()
                except Exception as exc:
                    raise CommandError(
                        f"plugin entry point '{ep.name}' failed to load: {exc!r}"
                    ) from exc
                self._adopt(loaded, f"entry point '{ep.name}'")
            self._entry_points_loaded = True
        for raw in paths:
            path = Path(raw).expanduser()
            if not path.is_absolute():
                # The config loader makes these absolute; a relative path here would
                # mean running code from the current folder.
                raise CommandError(f"plugin path must be absolute: {raw}")
            if path.is_dir():
                files = [f for f in sorted(path.glob("*.py")) if not f.name.startswith("_")]
            else:
                files = [path]
            for file in files:
                resolved = file.resolve()
                if resolved in self._plugin_files:
                    continue
                if not file.is_file():
                    raise CommandError(f"plugin not found: {file}")
                self._load_file(file)
                self._plugin_files.add(resolved)

    def _load_file(self, file: Path) -> None:
        # The full path is part of the module name: two plugins may share a file name.
        digest = hashlib.sha1(  # noqa: S324 - a name, not a security measure
            os.path.normcase(file.resolve()).encode("utf-8", "surrogatepass")
        ).hexdigest()[:10]
        module_name = f"menuforge_plugin_{file.stem}_{digest}"
        spec = importlib.util.spec_from_file_location(module_name, file)
        if spec is None or spec.loader is None:
            raise CommandError(f"cannot load plugin: {file}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            self._adopt(module, str(file))
        except CommandError:
            del sys.modules[module_name]
            raise
        except Exception as exc:
            del sys.modules[module_name]
            raise CommandError(f"plugin {file} failed to load: {exc!r}") from exc

    def _adopt(self, obj: object, origin: str) -> None:
        """Register a Command subclass, or every one defined in a plugin module."""
        if isinstance(obj, type):
            if not issubclass(obj, Command):
                raise CommandError(f"{origin}: {obj!r} is not a Command subclass")
            self.register(obj)
            return
        module_name = getattr(obj, "__name__", None)
        for value in vars(obj).values():
            if (
                isinstance(value, type)
                and issubclass(value, Command)
                and value.__module__ == module_name
                and isinstance(getattr(value, "name", None), str)
            ):
                self.register(value)


registry = Registry()
