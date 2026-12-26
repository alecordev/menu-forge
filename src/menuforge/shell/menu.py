r"""Build and apply the Explorer context-menu registration.

The menu is made of *static verbs* under HKCU\Software\Classes: no COM server,
no DLL loaded into Explorer, no administrator rights. ``build_plan`` is a pure
function from Config to a list of registry keys, which keeps it fully testable;
``install`` applies a plan and ``uninstall`` removes only keys MenuForge owns.

Static verbs appear in the classic context menu. On Windows 11 that is the
"Show more options" menu (Shift+F10); entries in the new compact menu require a
packaged COM extension, which this project deliberately does not ship.
"""

import dataclasses
import subprocess
import sys
from pathlib import Path

from menuforge.config.model import Config, MenuEntry, When
from menuforge.core import lock
from menuforge.core.registry import registry
from menuforge.errors import CommandError
from menuforge.shell import backup
from menuforge.shell.registry import RegistryBackend, Tree, Value

OWNER = "MenuForge"
QUICK = f"{OWNER}.Quick"  # key of the second menu; sorts right after the first
FROZEN_LAUNCHER = "menuforgew.exe"
TARGETS: dict[str, str] = {
    "files": r"HKCU\Software\Classes\*\shell",
    "dirs": r"HKCU\Software\Classes\Directory\shell",
    "background": r"HKCU\Software\Classes\Directory\Background\shell",
    "drives": r"HKCU\Software\Classes\Drive\shell",
    "computer": r"HKCU\Software\Classes\CLSID\{20D04FE0-3AEA-1069-A2D8-08002B30309D}\shell",
}
_NO_FILES = ("background", "computer")  # nothing is selected there
_SEPARATOR_BEFORE = 0x20


@dataclasses.dataclass(frozen=True, slots=True)
class Key:
    path: str
    values: dict[str, Value]


def launcher_argv(config_path: Path | None = None) -> list[str]:
    """Command prefix that starts the launcher without a console window."""
    python = Path(sys.executable)
    if getattr(sys, "frozen", False):
        # Stand-alone build: the windowless launcher is its own program next to the
        # console one (a single .exe cannot be both).
        windowless = python.with_name(FROZEN_LAUNCHER)
        if not windowless.is_file():
            raise CommandError(
                f"{FROZEN_LAUNCHER} must be in the same folder as {python.name} to use the "
                "context menu or Send To"
            )
        argv = [str(windowless)]
    else:
        windowless = python.with_name("pythonw.exe")
        argv = [
            str(windowless if windowless.is_file() else python),
            # Without -P, "-m" imports from the current folder first, and Explorer starts
            # us in the clicked one: a "menuforge" folder planted there would run.
            "-P",
            "-m",
            "menuforge.shell.launcher",
        ]
    if config_path is not None:
        argv += ["--config", str(config_path.resolve())]
    return argv


def effective_when(entry: MenuEntry) -> When:
    """The entry's own conditions, or ones derived from what its command accepts."""
    if entry.when is not None:
        return entry.when
    accepts = registry.get(entry.command).accepts
    return When(
        files=accepts.files,
        dirs=accepts.dirs,
        background=accepts.background,
        drives=False,
        extensions=list(accepts.extensions),
        min=accepts.min,
        max=accepts.max,
    )


def _visible(entry: MenuEntry, target: str) -> bool:
    return bool(getattr(effective_when(entry), target))


def _applies_to(extensions: list[str]) -> str:
    clauses = [f'System.FileName:"*.{ext.lstrip("*.")}"' for ext in extensions]
    return " OR ".join(clauses)


def _fixed(argv: list[str]) -> str:
    """The constant part of a verb command line; Explorer expands %-sequences in it."""
    return subprocess.list2cmdline(argv).replace("%", "%%")


def _emit(
    entries: list[MenuEntry],
    parent: str,
    target: str,
    launcher: list[str],
    plan: list[Key],
    name_prefix: str = "",
) -> int:
    """Append keys for ``entries`` under ``parent``. Returns how many were emitted."""
    index = 0
    separator = False
    for entry in entries:
        if not entry.enabled:
            continue
        if entry.separator:
            separator = True
            continue
        key = f"{parent}\\{name_prefix}{index + 1:02d}_{entry.id or 'menu'}"
        values: dict[str, Value] = {}
        children: list[Key] = []
        if entry.is_submenu:
            if not _emit(entry.items, f"{key}\\shell", target, launcher, children):
                continue
            values["MUIVerb"] = entry.title
            values["SubCommands"] = ""
            if target not in _NO_FILES:
                values["MultiSelectModel"] = "Player"
        else:
            if not _visible(entry, target):
                continue
            when = effective_when(entry)
            values["MUIVerb"] = entry.title or registry.get(entry.command).title
            if when.shift:
                values["Extended"] = ""
            if target == "files" and when.extensions:
                values["AppliesTo"] = _applies_to(when.extensions)
            if target not in _NO_FILES:
                values["MultiSelectModel"] = "Single" if when.max == 1 else "Player"
            placeholder = "%V" if target == "background" else "%1"
            argv = [*launcher, "--entry", entry.id, "--target", target]
            line = _fixed(argv)
            if target != "computer":  # This PC is no folder, so there is no path to pass
                line += f' "{placeholder}"'
            children.append(Key(f"{key}\\command", {"": line}))
        if entry.icon:
            values["Icon"] = entry.icon
        if separator and index:
            values["CommandFlags"] = _SEPARATOR_BEFORE
        separator = False
        index += 1
        plan.append(Key(key, values))
        plan.extend(children)
    return index


def build_plan(config: Config, launcher: list[str] | None = None) -> list[Key]:
    """Registry keys that realise both menus of ``config``. Pure: touches nothing."""
    registry.load_plugins(config.settings.plugin_paths)
    launcher = launcher or launcher_argv(config.source)
    plan: list[Key] = []

    def cascade(entries: list[MenuEntry], top: str, title: str, target: str) -> None:
        children: list[Key] = []
        if not _emit(entries, f"{top}\\shell", target, launcher, children):
            return
        values: dict[str, Value] = {"MUIVerb": title, "SubCommands": ""}
        if target not in _NO_FILES:
            # Without it Explorer assumes "Document" and hides the whole menu
            # when more than 15 items are selected.
            values["MultiSelectModel"] = "Player"
        if config.settings.icon:
            values["Icon"] = config.settings.icon
        plan.append(Key(top, values))
        plan.extend(children)

    for target, root in TARGETS.items():
        # Opening This PC can start a command that sits directly in its menu: a bug of
        # Explorer in Windows 10. So there it is always a submenu.
        if config.settings.submenu or target == "computer":
            cascade(config.menu, f"{root}\\{OWNER}", config.settings.menu_title, target)
        else:
            _emit(config.menu, root, target, launcher, plan, name_prefix=f"{OWNER}.")
        cascade(config.quick, f"{root}\\{QUICK}", config.settings.quick_title, target)
    return plan


def is_owned(name: str) -> bool:
    """Registry key names compare case-insensitively."""
    lowered = name.lower()
    return lowered == OWNER.lower() or lowered.startswith(f"{OWNER.lower()}.")


def owned_keys(backend: RegistryBackend) -> list[str]:
    """Top-level keys under the target roots that belong to MenuForge."""
    return [
        f"{root}\\{name}"
        for root in TARGETS.values()
        for name in backend.subkeys(root)
        if is_owned(name)
    ]


def _top_keys(plan: list[Key]) -> list[str]:
    """The owned top-level keys a plan writes under (they may not exist yet)."""
    tops: dict[str, str] = {}
    for key in plan:
        for root in TARGETS.values():
            if key.path.lower().startswith(root.lower() + "\\"):
                top = f"{root}\\{key.path[len(root) + 1 :].split(chr(92), 1)[0]}"
                tops.setdefault(top.lower(), top)
    return list(tops.values())


def _flatten(key: str, tree: Tree, into: dict[str, dict[str, Value]]) -> None:
    if tree["values"]:
        into[key.lower()] = {name.lower(): data for name, (_kind, data) in tree["values"].items()}
    for name, child in tree["subkeys"].items():
        _flatten(f"{key}\\{name}", child, into)


def in_sync(backend: RegistryBackend, plan: list[Key]) -> bool:
    """True when the registry holds exactly the plan under MenuForge's keys."""
    actual: dict[str, dict[str, Value]] = {}
    for key in owned_keys(backend):
        if (tree := backend.export(key)) is not None:
            _flatten(key, tree, actual)
    wanted = {
        key.path.lower(): {name.lower(): value for name, value in (key.values or {"": ""}).items()}
        for key in plan
    }
    return actual == wanted


@lock.settings()
def uninstall(backend: RegistryBackend) -> int:
    """Remove MenuForge's keys (backed up first; see shell.backup)."""
    keys = owned_keys(backend)
    if not keys:
        return 0
    with backup.guarded(backend, "shell uninstall", tree_keys=keys):
        for key in keys:
            backend.delete_tree(key)
    return len(keys)


@lock.settings()
def install(config: Config, backend: RegistryBackend, launcher: list[str] | None = None) -> int:
    """Replace any previous registration with the one for ``config``.

    The whole plan is built (and so validated) before anything is touched; the
    previous registration is backed up, and put back if writing the new one
    fails or does not read back as written.
    """
    plan = build_plan(config, launcher)
    if in_sync(backend, plan):
        return len(plan)  # nothing to change, so nothing to back up either
    existing = owned_keys(backend)
    taken = {key.lower() for key in existing}
    keys = existing + [top for top in _top_keys(plan) if top.lower() not in taken]
    with backup.guarded(backend, "shell install", tree_keys=keys):
        for key in existing:
            backend.delete_tree(key)
        for planned in plan:
            if not planned.values:
                backend.set_value(planned.path, "", "")
            for name, value in planned.values.items():
                backend.set_value(planned.path, name, value)
        if not in_sync(backend, plan):
            raise OSError("the registry does not hold what was just written")
    return len(plan)
