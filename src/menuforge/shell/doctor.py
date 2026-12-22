"""`menuforge doctor`: look for problems and say how to fix each one. Changes nothing.

Every check stands alone, because the reason to run this is that something is broken: a
damaged config must not hide a menu that starts a program that is gone.
"""

import dataclasses
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

from menuforge.config import model
from menuforge.core import cmdline, journal, paths, programs
from menuforge.core.util import is_temp_name
from menuforge.core.walk import scan
from menuforge.errors import MenuForgeError
from menuforge.shell import apps, backup, hotkeys, menu, sendto, shortcuts
from menuforge.shell.registry import RegistryBackend, Tree

_PARKED = re.compile(r"\.mf-[0-9a-f]{12}\.tmp")  # see commands/rename.py
_REINSTALL = "menuforge shell install"


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    area: str
    status: str  # "ok", "note" (nothing is broken) or "problem"
    text: str
    fix: str = ""


def examine(
    config_path: Path | None, backend: Callable[[], RegistryBackend], folders: list[Path]
) -> list[Finding]:
    """Run every check. ``folders`` are searched for files left by interrupted runs."""
    found: list[Finding] = []
    config: model.Config | None = None
    try:
        config = model.load(config_path)
    except (MenuForgeError, OSError) as exc:
        found.append(Finding("config", "problem", str(exc), "correct it: menuforge config edit"))
    checks: list[tuple[str, Callable[[], Iterator[Finding]]]] = [
        ("menu", lambda: _menu(config, config_path, backend())),
        ("send to", lambda: _sendto(config)),
        ("hotkeys", lambda: _hotkeys(config)),
        ("off-switches", lambda: _switches(backend())),
        ("backups", _backups),
        ("undo", _undo),
        ("leftovers", lambda: _leftovers(folders)),
    ]
    if config is not None:
        loaded = config
        checks[:0] = [
            ("config", lambda: _config(loaded)),
            ("programs", lambda: _programs(loaded)),
        ]
    for area, check in checks:
        try:
            found.extend(check())
        except (MenuForgeError, OSError) as exc:
            found.append(Finding(area, "problem", f"could not be checked: {exc}"))
    return found


def _config(config: model.Config) -> Iterator[Finding]:
    problems = model.validate_commands(config)
    for problem in problems:
        yield Finding("config", "problem", problem, "correct it: menuforge config edit")
    if stale := model.stale_refs(config):
        yield Finding(
            "config",
            "problem",
            f"switched off, but no longer in the configuration: {', '.join(stale)}. A submenu "
            "that was renamed shows again",
            "menuforge config disable <new name>, and give the submenu an 'id'",
        )
    if not problems:
        count = sum(1 for _ in config.entries())
        yield Finding("config", "ok", f"{count} entries ({config.source or 'built-in default'})")


def _programs(config: model.Config) -> Iterator[Finding]:
    """Programs named in the configuration. Templates are only known at click time."""
    named = [
        (f"entry '{entry.id}'", str(entry.options["program"]))
        for entry in config.entries()
        if entry.command == "exec"
        and isinstance(program := entry.options.get("program"), str)
        and program.lower() not in cmdline.INTERNAL
    ]
    if config.settings.terminal != "auto":
        named.append(("settings.terminal", config.settings.terminal))
    missing = 0
    for where, program in named:
        if "{" in program or (os.path.dirname(program) and not os.path.isabs(program)):
            continue
        located = programs.find(program)
        if located is None or not os.path.lexists(located):
            missing += 1
            yield Finding(
                "programs",
                "problem",
                f"{where}: {program} was not found",
                "install it, or put its full path in the configuration",
            )
    if named and not missing:
        yield Finding("programs", "ok", f"{len(named)} program(s) named in the configuration")


def _command_lines(tree: Tree) -> Iterator[str]:
    for name, child in tree["subkeys"].items():
        if name.lower() == "command":
            for value, (_kind, data) in child["values"].items():
                if not value and isinstance(data, str):
                    yield data
        yield from _command_lines(child)


def _launcher(line: str) -> list[str]:
    """The part of an installed menu command that starts the launcher."""
    words = [quoted or bare for quoted, bare in re.findall(r'"([^"]*)"|(\S+)', line)]
    words = [word.replace("%%", "%") for word in words]
    return words[: words.index("--entry")] if "--entry" in words else words


def _menu(
    config: model.Config | None, config_path: Path | None, backend: RegistryBackend
) -> Iterator[Finding]:
    keys = menu.owned_keys(backend)
    if not keys:
        yield Finding("menu", "note", "not installed", f"to have it: {_REINSTALL}")
        return
    trees = [tree for key in keys if (tree := backend.export(key)) is not None]
    launchers = {tuple(_launcher(line)) for tree in trees for line in _command_lines(tree)}
    healthy = bool(launchers)
    for launcher in sorted(launchers):
        problems = []
        if not launcher or not Path(launcher[0]).is_file():
            problems.append(f"starts a program that is gone: {launcher[0] if launcher else '?'}")
        if "-m" in launcher and "-P" not in launcher[: launcher.index("-m")]:
            problems.append(
                "was installed by an older version and can run Python code from a 'menuforge' "
                "folder planted in the folder you click in"
            )
        if "--config" in launcher[:-1]:
            used = Path(launcher[launcher.index("--config") + 1])
            if not used.is_file():
                problems.append(f"uses a config file that is gone: {used}")
            elif config_path is None:
                config = model.load(used)  # what the menu should match
        for problem in problems:
            healthy = False
            yield Finding("menu", "problem", f"the menu {problem}", _REINSTALL)
    if config is None:
        return
    # Compare the entries only: a menu installed by another copy is not wrong for that.
    launcher_used = list(next(iter(launchers))) if len(launchers) == 1 else None
    if not menu.in_sync(backend, menu.build_plan(config, launcher_used)):
        yield Finding("menu", "problem", "the menu differs from the configuration", _REINSTALL)
    elif healthy and launcher_used:
        yield Finding("menu", "ok", f"installed, matches the configuration ({launcher_used[0]})")


def _sendto(config: model.Config | None) -> Iterator[Finding]:
    if config is not None:
        folder = sendto.sendto_dir()
        yield from _shortcuts("send to", folder, sendto.shortcut_specs(config, folder), "sendto")


def _hotkeys(config: model.Config | None) -> Iterator[Finding]:
    if config is not None:
        folder = hotkeys.folder()
        yield from _shortcuts("hotkeys", folder, hotkeys.shortcut_specs(config, folder), "hotkeys")


def _shortcuts(
    area: str, folder: Path, specs: list[dict[str, str]], command: str
) -> Iterator[Finding]:
    own = {os.path.normcase(path): path for path in shortcuts.own(folder)}
    if not own:
        if specs:
            yield Finding(
                area,
                "note",
                f"{len(specs)} configured, none created",
                f"to have them: menuforge {command} sync",
            )
        return
    wanted = {os.path.normcase(spec["path"]): spec for spec in specs}
    wrong = [f"{Path(spec['path']).stem} (missing)" for k, spec in wanted.items() if k not in own]
    wrong += [f"{Path(path).stem} (not wanted)" for key, path in own.items() if key not in wanted]
    wrong += [
        f"{Path(path).stem} (out of date)"
        for key, path in own.items()
        if key in wanted and not shortcuts.is_current(wanted[key])
    ]
    if wrong:
        yield Finding(
            area,
            "problem",
            f"shortcuts differ from the configuration or start another copy: {', '.join(wrong)}",
            f"menuforge {command} sync",
        )
    else:
        yield Finding(area, "ok", f"{len(own)} shortcut(s) match the configuration")


def _switches(backend: RegistryBackend) -> Iterator[Finding]:
    count = sum(name != apps.MARKER for _key, name in apps.own_switches(backend))
    if count:
        yield Finding(
            "off-switches",
            "note",
            f"{count} menu command(s) of other programs switched off by MenuForge",
            "to see or change them: menuforge apps list",
        )


def _backups() -> Iterator[Finding]:
    unreadable = []
    found = backup.listing()
    for path in found:
        try:
            backup.load(path)
        except MenuForgeError:
            unreadable.append(path.name)
    if unreadable:
        yield Finding(
            "backups",
            "problem",
            f"cannot be read: {', '.join(unreadable)}",
            f"use the .reg file beside it, or delete it, in {backup.backups_dir()}",
        )
    yield Finding("backups", "ok", f"{len(found) - len(unreadable)} usable registry backup(s)")


def _undo() -> Iterator[Finding]:
    batches = journal.batches(paths.state_dir() / "journal")
    for batch in filter(journal.interrupted, batches):
        last = batch == batches[-1]
        yield Finding(
            "undo",
            "note",
            f"a '{batch.stem.split('-', 1)[-1]}' run was interrupted",
            ("to revert what it did: menuforge undo. " if last else "")
            + f"To keep it that way, delete {batch}",
        )


def _leftovers(folders: list[Path]) -> Iterator[Finding]:
    own = {paths.config_dir(), paths.state_dir(), paths.state_dir() / "journal"}
    for folder in sorted(own | {backup.backups_dir()}):
        for path in sorted(folder.glob("*.partial")):
            yield Finding(
                "leftovers", "note", f"unfinished file: {path}", "delete it if nothing is running"
            )
    for folder in folders:
        yield from _search(folder)


def _search(folder: Path) -> Iterator[Finding]:
    unreadable: list[str] = []
    clean = True
    for entry in scan(folder, dirs=True, on_error=lambda path, _exc: unreadable.append(path)):
        if _PARKED.fullmatch(entry.name):
            clean = False
            yield Finding(
                "leftovers",
                "problem",
                f"your file under a temporary name, from an interrupted rename: {entry.path}",
                "menuforge undo (--dry-run first), or rename it yourself",
            )
        elif is_temp_name(entry.name):
            clean = False
            yield Finding(
                "leftovers",
                "note",
                f"unfinished copy: {entry.path}",
                "delete it if no MenuForge command is running",
            )
    if unreadable:
        yield Finding("leftovers", "note", f"{len(unreadable)} item(s) not readable: {folder}")
    elif clean:
        yield Finding("leftovers", "ok", f"none in {folder}")
