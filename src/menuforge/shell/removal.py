"""Take back every change MenuForge made to Windows.

Works from what is actually in the registry, Send To and the Start menu, never from the
configuration: removal must succeed when the config is broken or already deleted.
Settings, undo journal and backups are left alone; they are the user's way back.
"""

import dataclasses
from pathlib import Path

from menuforge.shell import apps, backup, explorer, hotkeys, menu, sendto, shortcuts
from menuforge.shell.registry import RegistryBackend


@dataclasses.dataclass(frozen=True, slots=True)
class Plan:
    menu_keys: list[str]
    switches: list[tuple[str, str]]  # (key, value name), see apps.own_switches
    shortcuts: list[str]
    hotkeys: list[str]
    icons: list[tuple[str, str]] = dataclasses.field(default_factory=list)  # of drives

    def __bool__(self) -> bool:
        return bool(self.menu_keys or self.switches or self.shortcuts or self.hotkeys or self.icons)

    def describe(self) -> list[str]:
        lines = [f"context menu      {key}" for key in self.menu_keys]
        lines += [
            f"off-switch        {key}" + (f" [{name}]" if key == apps.BLOCKED else "")
            for key, name in self.switches
            if name != apps.MARKER
        ]
        lines += [f"drive icon        {key}" for key, name in self.icons if not name]
        lines += [f"Send To shortcut  {path}" for path in self.shortcuts]
        return lines + [f"keyboard shortcut {path}" for path in self.hotkeys]


def build_plan(
    backend: RegistryBackend, sendto_folder: Path | None = None, keys_folder: Path | None = None
) -> Plan:
    """What there is to remove. Touches nothing."""
    return Plan(
        menu.owned_keys(backend),
        apps.own_switches(backend),
        sendto.own_shortcuts(sendto_folder),
        shortcuts.own(keys_folder or hotkeys.folder()),
        explorer.own_icons(backend),
    )


def remove_registry(backend: RegistryBackend, plan: Plan) -> None:
    """The menu, off-switches and drive icons, as one change: one backup, one way back."""
    if not (plan.menu_keys or plan.switches or plan.icons):
        return
    with backup.guarded(backend, "uninstall", plan.menu_keys, [*plan.switches, *plan.icons]):
        for key in plan.menu_keys:
            backend.delete_tree(key)
        apps.remove_switches(backend, plan.switches)
        explorer.remove_icons(backend, plan.icons)
