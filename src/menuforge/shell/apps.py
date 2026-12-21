r"""List, disable and re-enable context-menu commands added by other programs.

Everything is done per-user and reversibly:

* static verbs get a ``LegacyDisable`` value in HKCU\Software\Classes, which
  Explorer merges over the machine-wide key, and a second value, MARKER, that
  Explorer ignores: it is how ``menuforge uninstall`` tells our switches from others;
* shell-extension handlers are added to the per-user ``Shell Extensions\Blocked``
  list by CLSID.

Nothing under HKLM is modified. ``enable`` removes the off-switch again, and the
per-user verb key with it when nothing else is in it: left behind, an empty key would
become a dead menu entry once the other program is uninstalled. Explorer picks
changes up after it restarts.
"""

import dataclasses

from menuforge.core import lock
from menuforge.errors import CommandError
from menuforge.shell import backup
from menuforge.shell.menu import is_owned
from menuforge.shell.registry import RegistryBackend

CLASSES: dict[str, str] = {
    "*": "All files",
    "AllFilesystemObjects": "Files and folders",
    "Directory": "Folders",
    r"Directory\Background": "Folder background",
    "Folder": "Folders and special folders",
    "Drive": "Drives",
    "lnkfile": "Shortcuts",
}
BLOCKED = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Shell Extensions\Blocked"
BLOCKED_MACHINE = r"HKLM\Software\Microsoft\Windows\CurrentVersion\Shell Extensions\Blocked"
SWITCH, MARKER = "LegacyDisable", "DisabledByMenuForge"
_BLOCK_TEXT = "Disabled by MenuForge: "
USER_CLASSES = r"HKCU\Software\Classes"


@dataclasses.dataclass(frozen=True, slots=True)
class AppCommand:
    scope: str  # registry class, e.g. "*" or "Directory"
    kind: str  # "verb" or "handler"
    name: str  # verb key name, or handler key name
    label: str
    clsid: str
    enabled: bool

    @property
    def ref(self) -> str:
        return f"{self.scope}/{self.kind}/{self.name}"


def _has_value(backend: RegistryBackend, key: str, name: str) -> bool:
    """Value names compare case-insensitively."""
    return name.lower() in {existing.lower() for existing in backend.values(key)}


def list_commands(backend: RegistryBackend) -> list[AppCommand]:
    blocked = {name.lower() for key in (BLOCKED, BLOCKED_MACHINE) for name in backend.values(key)}
    found: list[AppCommand] = []
    for scope in CLASSES:
        shell = f"HKCR\\{scope}\\shell"
        for verb in backend.subkeys(shell):
            if is_owned(verb):
                continue
            values = backend.values(f"{shell}\\{verb}")
            label = str(values.get("MUIVerb") or values.get("") or verb)
            enabled = not _has_value(backend, f"{shell}\\{verb}", SWITCH)
            found.append(AppCommand(scope, "verb", verb, label, "", enabled))
        handlers = f"HKCR\\{scope}\\shellex\\ContextMenuHandlers"
        for handler in backend.subkeys(handlers):
            default = str(backend.values(f"{handlers}\\{handler}").get("", ""))
            # The CLSID is either the key's default value or the key name itself.
            clsid = default if default.startswith("{") else handler
            if not clsid.startswith("{"):
                continue
            label = handler if not handler.startswith("{") else default or handler
            found.append(
                AppCommand(scope, "handler", handler, label, clsid, clsid.lower() not in blocked)
            )
    return found


def _find(backend: RegistryBackend, ref: str) -> AppCommand:
    matches = [c for c in list_commands(backend) if c.ref.lower() == ref.lower()]
    if not matches:
        raise CommandError(f"no such command: {ref} (see 'menuforge apps list')")
    return matches[0]


def _find_enabled(backend: RegistryBackend, command: AppCommand) -> bool:
    """Whether it is on now. A verb that existed only as our empty key is gone, not off."""
    return all(c.enabled for c in list_commands(backend) if c.ref == command.ref)


def own_switches(backend: RegistryBackend) -> list[tuple[str, str]]:
    """(key, value name) of every off-switch MenuForge wrote.

    Read from the per-user keys themselves, so it also finds switches for programs
    that have been uninstalled since. Switches set by anything else are not included.
    """
    found = [
        (BLOCKED, name)
        for name, data in backend.values(BLOCKED).items()
        if name.startswith("{") and str(data).startswith(_BLOCK_TEXT)
    ]
    for scope in CLASSES:
        shell = f"{USER_CLASSES}\\{scope}\\shell"
        for verb in backend.subkeys(shell):
            key = f"{shell}\\{verb}"
            if _has_value(backend, key, MARKER):
                found += [(key, SWITCH), (key, MARKER)]
    return found


def remove_switches(backend: RegistryBackend, refs: list[tuple[str, str]]) -> None:
    """Delete off-switches, and verb keys that held nothing else. Call inside guarded()."""
    for key, name in refs:
        backend.delete_value(key, name)
    for key in dict.fromkeys(key for key, _name in refs if key != BLOCKED):
        backup.delete_if_empty(backend, key)


@lock.settings()
def set_enabled(backend: RegistryBackend, ref: str, enabled: bool) -> AppCommand:
    command = _find(backend, ref)
    if command.kind == "verb":
        key = f"{USER_CLASSES}\\{command.scope}\\shell\\{command.name}"
        values = {SWITCH: "", MARKER: ""}
    else:
        key, values = BLOCKED, {command.clsid: f"{_BLOCK_TEXT}{command.label}"}
    # Only these values are ever touched; what they were is backed up first. When it is
    # already as asked nothing is written: a backup of the unchanged state would become
    # the newest one, and 'shell restore' would then restore nothing.
    present = _has_value(backend, key, next(iter(values)))
    needed = present if enabled else command.enabled and not present
    if needed:
        reason = f"apps {'enable' if enabled else 'disable'} {command.ref}"
        with backup.guarded(backend, reason, value_refs=[(key, name) for name in values]):
            if enabled:
                remove_switches(backend, [(key, name) for name in values])
            else:
                for name, text in values.items():
                    backend.set_value(key, name, text)
    if enabled and not _find_enabled(backend, command):
        # The per-user switch is off now, so what remains is set machine-wide (HKLM),
        # which is not ours to change. Do not claim success.
        raise CommandError(
            f"apps: {command.label} is disabled for all users; enabling it needs an administrator"
        )
    return dataclasses.replace(command, enabled=enabled)
