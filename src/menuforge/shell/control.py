"""What the settings window reads and saves. No window code here, so all of it is testable.

Saving is one change: the files, the menu, the keyboard shortcuts and the Send To entries
all end up as asked for, or all stay as they were.
"""

import contextlib
import dataclasses
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from menuforge.config import edit, model, saved
from menuforge.core import lock, paths, winapi
from menuforge.core.options import schema
from menuforge.core.registry import registry
from menuforge.errors import CommandError, ConfigError, MenuForgeError
from menuforge.shell import backup, custom, hotkeys, menu, sendto, shortcuts
from menuforge.shell.registry import RegistryBackend


@dataclasses.dataclass(slots=True)
class State:
    """How things are: the configuration, the two files behind it, and what is in Windows."""

    path: Path
    config: model.Config
    text: bytes | None
    switches: bytes | None
    menu: bool
    hotkeys: bool
    sendto: bool


@dataclasses.dataclass(slots=True)
class Wanted:
    settings: Mapping[str, Any]
    shown: Mapping[str, bool]  # ref, as in model.refs -> switched on
    hotkeys: Mapping[str, str]  # entry id -> keys
    menu: bool
    install_hotkeys: bool
    sendto: bool
    draft: str | None = None  # the file's text with changed entries, see shell/custom.py


def draft_text(state: State) -> str:
    """The text that changes start from: the file, or the default one if there is none."""
    return (state.text or model.default_text().encode()).decode("utf-8")


def read(path: Path | None, backend: RegistryBackend) -> State:
    config = model.load(path)
    path = path or paths.config_path()
    return State(
        path=path,
        config=config,
        text=saved.read(path),
        switches=saved.read(model.state_path(path)),
        menu=bool(menu.owned_keys(backend)),
        hotkeys=bool(shortcuts.own(hotkeys.folder())),
        sendto=bool(sendto.own_shortcuts()),
    )


def _new_text(state: State, wanted: Wanted) -> bytes | None:
    """The TOML file with the changes in it, or what it was when there are none."""
    source = draft_text(state) if wanted.draft is None else wanted.draft
    data = tomllib.loads(source)
    # The file's own spelling of a key counts: "menu-title" and "UUID" are allowed too.
    names = {key.replace("-", "_"): key for key in data.get("settings", {})}
    ids = {key.lower(): key for key in data.get("hotkeys", {})}
    changed = {
        names.get(name, name): value
        for name, value in wanted.settings.items()
        if value != getattr(state.config.settings, name)
    }
    before = state.config.hotkeys
    keys: dict[str, str | None] = {
        ids.get(ref.lower(), ref): text
        for ref, text in wanted.hotkeys.items()
        if before.get(ref) != text
    }
    keys |= {
        ids[ref.lower()]: None for ref in before if ref not in wanted.hotkeys and ref.lower() in ids
    }
    if not changed and not keys:
        return state.text if source == draft_text(state) else source.encode("utf-8")
    return edit.edit(source, {"settings": changed, "hotkeys": keys}).encode("utf-8")


def _new_config(path: Path, text: bytes | None, wanted: Wanted) -> tuple[model.Config, set[str]]:
    """The configuration as it will be, fully checked, and the refs that are switched off."""
    if text is None:
        config = model.parse(tomllib.loads(model.default_text()))
    else:
        config = model.parse(tomllib.loads(text.decode("utf-8")), path)
    off = set()
    for ref, entry, _shown in model.refs(config):
        on = wanted.shown.get(ref, True)
        if on and not entry.enabled:
            raise ConfigError(
                f"'{ref}' is switched off in the file itself (enabled = false); change it there"
            )
        if not on and entry.enabled:
            off.add(ref.lower())
    if problems := model.validate_commands(config):
        raise ConfigError("\n".join(problems))
    model.switch_off(config, off)
    return config, off


def previous(state: State) -> saved.Copy | None:
    """How things were before the last save: the newest copy that differs from now."""
    for copy in saved.copies(state.path):
        if (copy.text, copy.switches) != (state.text, state.switches):
            return copy
        if copy.installed is not None and copy.installed != _installed(state):
            return copy
    return None


def _installed(state: State) -> dict[str, bool]:
    return {"menu": state.menu, "hotkeys": state.hotkeys, "sendto": state.sendto}


def undo(state: State, backend: RegistryBackend) -> list[str]:
    """Go back to ``previous``: the settings, and what is in Windows. Doing it again returns."""
    copy = previous(state)
    if copy is None:
        raise CommandError("There is no earlier save to go back to.")
    config = model.from_bytes(copy.text, copy.switches, state.path)
    if problems := model.validate_commands(config):
        raise ConfigError("\n".join(problems))
    then = _installed(state) | dict(copy.installed or {})
    wanted = Wanted({}, {}, {}, then["menu"], then["hotkeys"], then["sendto"])
    return _apply(state, copy.text, copy.switches, config, wanted, backend)


def save(state: State, wanted: Wanted, backend: RegistryBackend) -> list[str]:
    """Make everything as ``wanted``. Returns what was done, for the user to read."""
    try:
        text = _new_text(state, wanted)
        config, off = _new_config(state.path, text, wanted)
    except UnicodeDecodeError:
        raise ConfigError(f"{state.path}: is not UTF-8 text") from None
    switches = model.state_bytes(off) if off else None
    if state.switches is not None and off == model.read_disabled(state.path):
        switches = state.switches
    return _apply(state, text, switches, config, wanted, backend)


_MOST = 16  # entries in a submenu, as in the menus that come with MenuForge


def save_preset(
    path: Path | None,
    entry: model.MenuEntry,
    name: str,
    answers: Mapping[str, Any],
    backend: RegistryBackend,
) -> str:
    """Add what was filled in for ``entry`` as an entry of its own, next to it. Returns what
    to tell the user."""
    with lock.settings():  # before reading: the new entry depends on what is there
        state = read(path, backend)
        options = custom.answered(entry.command, answers)
        item = custom.Item(name, entry.command, options, entry.icon, entry.when)
        # "preview = false" is not taken over: with other options the command may do more.
        item.preview = entry.preview or None
        places = list(custom.places(state.config))
        here = next((p for p, e in places if e.command and e.id.lower() == entry.id.lower()), None)
        parent: custom.Place = here[:-1] if here else ("menu",)
        if here and len(parent) > 1:
            beside = [e for p, e in places if p[:-1] == parent and not e.separator]
            if len(beside) >= _MOST:
                here, parent = parent, parent[:-1]  # behind the submenu
        draft = custom.add(draft_text(state), parent, item, after=here)
        wanted = Wanted(
            settings={},
            shown={ref: known.enabled for ref, known, _on in model.refs(state.config)},
            hotkeys=dict(state.config.hotkeys),
            menu=state.menu,
            install_hotkeys=state.hotkeys,
            sendto=state.sendto,
            draft=draft,
        )
        notes = save(state, wanted, backend)
    said = f"'{name.strip()}' is saved as a menu entry."
    if any(spec.secret for spec in schema(registry.get(entry.command).Options)):
        said += " The password is not saved: it is asked for each time."
    if "Explorer menu updated." not in notes and "Send To updated." not in notes:
        said += "\n\nThe menu in Explorer was not changed. To update it: menuforge shell install"
    return said


def _apply(
    state: State,
    text: bytes | None,
    switches: bytes | None,
    config: model.Config,
    wanted: Wanted,
    backend: RegistryBackend,
) -> list[str]:
    """All of it, or nothing."""
    # Whatever can be wrong is found here, before the first change.
    if wanted.menu:
        menu.build_plan(config)
    notes = []
    if wanted.install_hotkeys:
        notes = hotkeys.notes(hotkeys.shortcut_specs(config, hotkeys.folder()))
    if wanted.sendto:
        sendto.shortcut_specs(config, sendto.sendto_dir())
    switches_path = model.state_path(state.path)
    done: list[str] = []
    undo: list[Callable[[], object]] = []
    with lock.settings():
        if (saved.read(state.path), saved.read(switches_path)) != (state.text, state.switches):
            raise CommandError(
                "The settings were changed somewhere else in the meantime, so nothing was "
                "saved. Close this window and open it again."
            )
        try:
            files = (text, switches) != (state.text, state.switches)
            asked = {
                "menu": wanted.menu, "hotkeys": wanted.install_hotkeys, "sendto": wanted.sendto,
            }  # fmt: skip
            if files or asked != _installed(state):
                saved.keep(state.path, _installed(state))
            if files:
                undo.append(lambda: saved.replace(state.path, state.text))
                saved.replace(state.path, text)
                undo.append(lambda: saved.replace(switches_path, state.switches))
                saved.replace(switches_path, switches)
                done.append("Settings saved.")
            _apply_menu(config, wanted.menu, backend, done, undo)
            _apply_shortcuts(config, wanted, done, undo)
        except BaseException as exc:
            problems = []
            for step in reversed(undo):
                try:
                    step()
                except (MenuForgeError, OSError) as failed:
                    problems.append(str(failed))
            with contextlib.suppress(OSError):
                winapi.notify_shell_changed()
            if problems:
                raise CommandError(
                    f"Saving failed ({exc}) and could not be fully undone: {'; '.join(problems)}. "
                    f"Copies are in {backup.backups_dir()}"
                ) from exc
            if isinstance(exc, MenuForgeError | OSError):
                raise CommandError(f"Nothing was changed: {exc}") from exc
            raise
    return done + notes


def _apply_menu(
    config: model.Config,
    on: bool,
    backend: RegistryBackend,
    done: list[str],
    undo: list[Callable[[], object]],
) -> None:
    before = backup.listing()[:1]
    if on:
        menu.install(config, backend)
    else:
        menu.uninstall(backend)
    made = backup.listing()[:1]
    if made == before:
        return  # it was right already
    undo.append(lambda: backup.restore(backend, made[0].stem))
    winapi.notify_shell_changed()
    done.append("Explorer menu updated." if on else "Explorer menu removed.")


def _apply_shortcuts(
    config: model.Config, wanted: Wanted, done: list[str], undo: list[Callable[[], object]]
) -> None:
    keys_folder, sendto_folder = hotkeys.folder(), sendto.sendto_dir()
    keys, links = shortcuts.snapshot(keys_folder), shortcuts.snapshot(sendto_folder)
    listed = saved.read(sendto.manifest())

    def sendto_back() -> None:
        shortcuts.put_back(sendto.PLACE, sendto_folder, links)
        saved.replace(sendto.manifest(), listed)

    undo.append(lambda: shortcuts.put_back(hotkeys.PLACE, keys_folder, keys))
    if wanted.install_hotkeys:
        hotkeys.sync(config, keys_folder)
    elif keys:
        hotkeys.remove(keys_folder)
    if shortcuts.snapshot(keys_folder) != keys:
        done.append(
            "Keyboard shortcuts updated."
            if wanted.install_hotkeys
            else "Keyboard shortcuts removed."
        )
    undo.append(sendto_back)
    if wanted.sendto and (config.sendto or links):
        sendto.sync(config, sendto_folder)
    elif links:
        sendto.remove(list(links))
    if shortcuts.snapshot(sendto_folder) != links:
        done.append("Send To updated." if wanted.sendto else "Send To shortcuts removed.")
