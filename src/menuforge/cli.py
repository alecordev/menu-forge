"""Command-line interface.

``menuforge <command> [options] [paths...]`` runs a file command; the words in
MANAGEMENT are reserved for managing MenuForge itself. Only the module of the
command being run is imported.
"""

import argparse
import glob
import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from menuforge import APP_NAME, __version__
from menuforge.errors import Cancelled, CommandError, ConfigError, MenuForgeError, OptionError

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_CANCELLED = 0, 1, 2, 130


def _print(text: str = "", *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    try:
        print(text, file=stream)
    except UnicodeEncodeError:
        encoding = stream.encoding or "ascii"
        print(text.encode(encoding, "replace").decode(encoding), file=stream)


def _warn_stale(config: Any) -> None:
    from menuforge.config.model import stale_refs

    if stale := stale_refs(config):
        _print(
            f"warning: switched off, but no longer in the configuration: {', '.join(stale)}. If "
            "that is a submenu you renamed, it shows again: switch it off under its new name, "
            "and give it an 'id' so that this cannot happen",
            err=True,
        )


def _load(path: Path | None) -> Any:
    from menuforge.config.model import load

    return load(path)


# ------------------------------------------------------------ file commands


def _command_parser(cls: Any) -> argparse.ArgumentParser:
    from menuforge.core.options import schema

    parser = argparse.ArgumentParser(
        prog=f"menuforge {cls.name}",
        description=cls.description,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths", nargs="*", help="Files and folders to work on ('-' reads paths from stdin)"
    )
    general = parser.add_argument_group("general options")
    general.add_argument("-n", "--dry-run", action="store_true", help="Show what would happen")
    general.add_argument("-y", "--yes", action="store_true", help="Do not ask for confirmation")
    general.add_argument("--json", action="store_true", help="Print the result as JSON")
    general.add_argument("-q", "--quiet", action="store_true", help="Only print problems")
    if getattr(cls, "printable", False):
        general.add_argument(
            "--print",
            action="store_true",
            dest="to_terminal",
            help="Print the value, and only that, instead of copying it",
        )
    general.add_argument("--workers", type=int, default=0, help="Worker threads (0 = automatic)")
    general.add_argument("--config", type=Path, default=None, help="Configuration file to use")

    group = parser.add_argument_group(f"{cls.name} options")
    for spec in schema(cls.Options):
        help_text = spec.help
        if not spec.required and spec.default not in (None, "", [], False):
            help_text += f" (default: {spec.default})"
        if spec.required:
            help_text += " (required)"
        help_text = help_text.replace("%", "%%")  # argparse formats help with the % operator
        kwargs: dict[str, Any] = {"dest": f"opt_{spec.name}", "default": None, "help": help_text}
        if spec.type is bool and not spec.multiple:
            group.add_argument(spec.flag, action=argparse.BooleanOptionalAction, **kwargs)
        elif spec.multiple:
            group.add_argument(spec.flag, action="append", metavar="VALUE", **kwargs)
        else:
            if spec.choices:
                kwargs["choices"] = [str(c) for c in spec.choices]
            else:
                kwargs["metavar"] = spec.type.__name__.upper().replace("WINDOWSPATH", "PATH")
            group.add_argument(spec.flag, **kwargs)
    return parser


def _expand_paths(raw: list[str]) -> list[Path]:
    """Expand wildcards ourselves: Windows shells pass them through untouched."""
    result: list[Path] = []
    for item in raw:
        if any(ch in item for ch in "*?[") and not os.path.lexists(item):
            matches = sorted(glob.glob(item, recursive=True))
            if not matches:
                raise OptionError(f"no files match {item!r}")
            result.extend(Path(m) for m in matches)
        else:
            result.append(Path(item))
    return result


def run_command(name: str, argv: list[str]) -> int:
    from menuforge.core.clipboard import MemoryClipboard
    from menuforge.core.context import Context, make_journal
    from menuforge.core.options import build, schema
    from menuforge.core.registry import registry
    from menuforge.ui.prompt import default_prompter

    # Plugins are configured in the config file, so peek at --config before resolving.
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("--config", type=Path, default=None)
    config = _load(probe.parse_known_args(argv)[0].config)
    registry.load_plugins(config.settings.plugin_paths)
    cls = registry.get(name)

    args = _command_parser(cls).parse_args(argv)
    to_terminal = getattr(args, "to_terminal", False)
    if to_terminal and (args.json or args.dry_run):
        raise OptionError(f"{name}: --print cannot be combined with --json or --dry-run")
    raw_paths: list[str] = args.paths
    if "-" in raw_paths:
        # Explicit only: reading stdin implicitly would hang under a parent that keeps it open.
        piped = [line.strip() for line in sys.stdin if line.strip()]
        at = raw_paths.index("-")
        raw_paths = [*raw_paths[:at], *piped, *(p for p in raw_paths[at + 1 :] if p != "-")]
    prompter = default_prompter()

    specs = schema(cls.Options)
    raw = {s.name: value for s in specs if (value := getattr(args, f"opt_{s.name}")) is not None}
    missing = [s for s in specs if s.required and s.name not in raw]
    if missing and prompter.interactive:
        answers = prompter.form(cls.title, missing, {})
        raw.update(answers or {})
    opts = build(cls.Options, raw)

    ctx = Context(
        selection=_expand_paths(raw_paths),
        dry_run=args.dry_run,
        assume_yes=args.yes,
        workers=args.workers,
        settings=config.settings,
        prompter=prompter,
        journal=make_journal(config.settings, cls.name, args.dry_run),
        config_path=args.config,
        cancel=threading.Event(),
    )
    if to_terminal:
        ctx.clipboard = MemoryClipboard()
    try:
        cls().execute(ctx, opts)
    except KeyboardInterrupt:
        ctx.cancel.set()
        raise Cancelled from None
    finally:
        report = ctx.report
        if args.json:
            _print(json.dumps(report.to_dict(), indent=2, default=str))
        elif args.quiet or to_terminal:
            for entry in report.entries:
                if entry.status == "error":
                    _print(f"! {entry.action} {entry.path}  {entry.detail}", err=True)
        elif report.entries:
            _print(report.render())
    if to_terminal and not report.failed:
        _print(ctx.clipboard.get_text())
    if report.unconfirmed and not prompter.interactive:
        # A script must not take "nobody could be asked" for "done".
        _print(f"error: {name}: not confirmed, so not done. Add --yes to go ahead", err=True)
        return EXIT_USAGE
    if report.failed:
        return EXIT_FAILED
    return EXIT_CANCELLED if report.unconfirmed else EXIT_OK


# ---------------------------------------------------------------- management


def cmd_commands(argv: list[str]) -> int:
    from menuforge.core.options import schema
    from menuforge.core.registry import registry

    parser = argparse.ArgumentParser(prog="menuforge commands", description="List all commands.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    registry.load_plugins(_load(args.config).settings.plugin_paths)
    classes = registry.all()
    if args.json:
        payload = [
            {
                "name": c.name,
                "title": c.title,
                "group": c.group,
                "description": c.description,
                "destructive": c.destructive,
                "builtin": registry.is_builtin(c.name),
                "options": [
                    {
                        "name": s.name,
                        "type": s.type.__name__,
                        "multiple": s.multiple,
                        "required": s.required,
                        "default": s.default,
                        "choices": s.choices,
                        "help": s.help,
                    }
                    for s in schema(c.Options)
                ],
            }
            for c in classes
        ]
        _print(json.dumps(payload, indent=2, default=str))
        return EXIT_OK
    groups: dict[str, list[Any]] = {}
    for cls in classes:
        groups.setdefault(cls.group, []).append(cls)
    for group in sorted(groups):
        _print(f"\n{group}")
        for cls in groups[group]:
            tag = "" if registry.is_builtin(cls.name) else " [plugin]"
            _print(f"  {cls.name:<18} {cls.description}{tag}")
    _print("\nRun 'menuforge <command> --help' for a command's options.")
    return EXIT_OK


def cmd_help(argv: list[str]) -> int:
    if not argv:
        _print(OVERVIEW)
        return EXIT_OK
    return main([argv[0], "--help"])


def cmd_shell(argv: list[str]) -> int:
    from menuforge.core import winapi
    from menuforge.shell import menu

    parser = argparse.ArgumentParser(
        prog="menuforge shell", description="Manage the Explorer context menu (per user, no admin)."
    )
    parser.add_argument(
        "action", choices=("install", "uninstall", "status", "plan", "backups", "restore", "try")
    )
    parser.add_argument("name", nargs="?", help="restore: a backup from 'shell backups'")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.name and args.action != "restore":
        raise OptionError(f"shell {args.action}: takes no arguments")

    if args.action == "backups":
        from menuforge.shell import backup

        found = backup.listing()
        _print(f"{len(found)} backup(s) in {backup.backups_dir()} (newest first)")
        for path in found:
            try:
                saved = backup.load(path)
                detail = f"{saved.created}  before: {saved.reason}"
            except MenuForgeError:
                detail = "unreadable"
            _print(f"  {path.stem:<60} {detail}")
        _print("Each has a .reg file beside it that restores the same state from Explorer.")
        return EXIT_OK

    if args.action == "plan":
        for key in menu.build_plan(_load(args.config)):
            _print(key.path)
            for name, value in key.values.items():
                _print(f"    {name or '(default)'} = {value}")
        return EXIT_OK

    from menuforge.shell import backup
    from menuforge.shell.registry import WinRegistry

    backend = WinRegistry()
    newest = backup.listing()[:1]
    if args.action == "install":
        config = _load(args.config)
        from menuforge.config.model import validate_commands

        if problems := validate_commands(config):
            raise ConfigError("configuration has problems:\n  " + "\n  ".join(problems))
        count = menu.install(config, backend)
        winapi.notify_shell_changed()
        _warn_stale(config)
        _print(f"Context menu installed ({count} registry keys).")
        _print("On Windows 11 it appears under 'Show more options' (Shift+F10).")
        if config.hotkeys:
            _print("Keyboard shortcuts are separate: 'menuforge hotkeys sync' sets them up.")
    elif args.action == "try":
        return _try_menu(backend, _load(args.config))
    elif args.action == "uninstall":
        count = menu.uninstall(backend)
        winapi.notify_shell_changed()
        _print(f"Context menu removed ({count} top-level keys).")
    elif args.action == "restore":
        restored, before = backup.restore(backend, args.name)
        winapi.notify_shell_changed()
        _print(f"Restored the state from {restored.created} (before: {restored.reason}).")
        _print(
            f"What it replaced is in {before.name}; 'menuforge shell restore' again undoes this."
        )
        return EXIT_OK
    else:
        keys = menu.owned_keys(backend)
        _print("Installed:" if keys else "Not installed.")
        for owned in keys:
            _print(f"  {owned}")
        try:
            same = menu.in_sync(backend, menu.build_plan(_load(args.config)))
        except MenuForgeError as exc:
            _print(f"Cannot compare with the configuration: {exc}")
        else:
            if same:
                _print("The menu matches the configuration.")
            elif keys:
                _print("The menu differs from the configuration: run 'menuforge shell install'.")
        _print(f"Backups: {len(backup.listing())} in {backup.backups_dir()}")
        return EXIT_OK
    if (latest := backup.listing()[:1]) and latest != newest:
        _print(f"Previous state backed up: {latest[0]}")
        _print("Undo with 'menuforge shell restore'.")
    return EXIT_OK


def _wait_for_enter() -> None:
    input()


def _try_menu(backend: Any, config: Any) -> int:
    """Install the menu, wait, then put the registry back exactly as it was."""
    from menuforge.config.model import validate_commands
    from menuforge.core import lock, winapi
    from menuforge.shell import backup, menu

    if not sys.stdin or not sys.stdin.isatty():
        # Without a terminal nobody could end the trial, and the menu would stay.
        raise OptionError("shell try: needs an interactive terminal (it waits for Enter)")
    if problems := validate_commands(config):
        raise ConfigError("configuration has problems:\n  " + "\n  ".join(problems))
    trial = menu.build_plan(config)
    with lock.settings():  # so that "made" is the backup of this install and no other
        before = backup.listing()[:1]
        menu.install(config, backend)
        made = backup.listing()[:1]
    if made == before:
        _print("This menu is already installed, so there is nothing to try and nothing to undo.")
        return EXIT_OK
    try:  # from here on the menu is installed, so every way out must remove it
        winapi.notify_shell_changed()
        _print("The menu is live in Explorer now (Windows 11: 'Show more options', Shift+F10).")
        _print("Press Enter here to remove it and put everything back as it was.")
        _print(f"If this window is closed first, run: menuforge shell restore {made[0].stem}")
        _wait_for_enter()
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        with lock.settings():
            ours = menu.in_sync(backend, trial)
            if ours:
                backup.restore(backend, made[0].stem)
        if ours:
            winapi.notify_shell_changed()
            _print("Trial over: the context menu is back to what it was before.")
        else:
            _print("The menu was changed by something else during the trial, so it was left alone.")
            _print(f"To go back to before the trial: menuforge shell restore {made[0].stem}")
    return EXIT_OK


def cmd_sendto(argv: list[str]) -> int:
    from menuforge.shell import sendto

    parser = argparse.ArgumentParser(
        prog="menuforge sendto", description="Create 'Send to' shortcuts for [[sendto]] entries."
    )
    parser.add_argument("action", choices=("sync", "list"))
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    config = _load(args.config)
    if args.action == "list":
        for spec in sendto.shortcut_specs(config, sendto.sendto_dir()):
            _print(spec["path"])
        return EXIT_OK
    written, removed = sendto.sync(config)
    _print(f"Send To: {written} shortcut(s) written, {removed} removed.")
    return EXIT_OK


def cmd_hotkeys(argv: list[str]) -> int:
    from menuforge.shell import hotkeys

    parser = argparse.ArgumentParser(
        prog="menuforge hotkeys",
        description="Keyboard shortcuts from the [hotkeys] part of the configuration. Windows "
        "watches the keys, through shortcuts in the Start menu; nothing runs in the background.",
    )
    parser.add_argument("action", choices=("sync", "list", "remove"))
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.action == "remove":  # must work without a readable configuration
        _print(f"Keyboard shortcuts: {hotkeys.remove()} removed.")
        return EXIT_OK
    config = _load(args.config)
    specs = hotkeys.shortcut_specs(config, hotkeys.folder())
    if args.action == "list":
        for spec in specs:
            _print(f"{spec['hotkey']:<18} {Path(spec['path']).stem}")
        return EXIT_OK
    notes = hotkeys.notes(specs)
    written, removed = hotkeys.sync(config)
    _print(f"Keyboard shortcuts: {written} set up, {removed} removed.")
    for note in notes:
        _print(f"note: {note}", err=True)
    return EXIT_OK


def cmd_apps(argv: list[str]) -> int:
    from menuforge.shell import apps, backup
    from menuforge.shell.registry import WinRegistry

    parser = argparse.ArgumentParser(
        prog="menuforge apps",
        description="List, disable or enable context-menu commands of other programs. "
        "Changes are per-user and reversible; restart Explorer to see them.",
    )
    parser.add_argument("action", choices=("list", "disable", "enable"))
    parser.add_argument("ref", nargs="?", help="Reference from 'apps list', e.g. */verb/edit")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    backend = WinRegistry()
    if args.action == "list":
        commands = apps.list_commands(backend)
        if args.json:
            import dataclasses

            _print(
                json.dumps([{**dataclasses.asdict(c), "ref": c.ref} for c in commands], indent=2)
            )
            return EXIT_OK
        scope = None
        for command in commands:
            if command.scope != scope:
                scope = command.scope
                _print(f"\n{apps.CLASSES[scope]}  [{scope}]")
            state = "on " if command.enabled else "OFF"
            _print(f"  {state} {command.ref:<60} {command.label}")
        return EXIT_OK
    if not args.ref:
        raise OptionError(f"apps {args.action}: give a reference from 'menuforge apps list'")
    newest = backup.listing()[:1]
    command = apps.set_enabled(backend, args.ref, args.action == "enable")
    _print(f"{'Enabled' if command.enabled else 'Disabled'}: {command.label} ({command.ref})")
    if backup.listing()[:1] == newest:
        _print("It already was, so nothing was changed.")
        return EXIT_OK
    _print("The previous value is backed up; 'menuforge shell restore' puts it back.")
    _print("Restart Explorer (or sign out and in) for the change to show.")
    return EXIT_OK


def _update_config(path: Path, refs: list[str], everything: bool) -> None:
    """List what the full menu has and this file does not, or add some of it."""
    from menuforge.config import saved
    from menuforge.core import lock
    from menuforge.shell import custom, presets

    with lock.settings():
        data = saved.read(path)
        if data is None:
            raise ConfigError(
                f"{path} does not exist, so the default menu is used. Make a file first with "
                "'menuforge config init', or with everything in it: 'menuforge config init --full'"
            )
        try:
            draft = data.decode("utf-8")
            custom.parse(draft, path)
        except ValueError as exc:  # not UTF-8, or not TOML
            raise ConfigError(f"{path}: {exc}") from None
        found = presets.missing(draft, path)
        if not found:
            _print("Your file has every entry of the full menu.")
            return
        if not refs and not everything:
            for ref, title in found:
                _print(f"{ref:<32} {title}")
            _print("\nAdd some with 'menuforge config update <reference>...', or all with --all.")
            _print("A reference that starts with @ stands for all that is listed below it.")
            return
        result = presets.with_full_menu(draft, path, None if everything else refs)
        custom.parse(result, path)
        kept = saved.keep(path)
        saved.replace(path, result.encode("utf-8"))
    added = len(found) - len(presets.missing(result, path))
    _print(f"Added to {path}. The file as it was: {kept}" if added else "Nothing was added.")
    _print("'menuforge config restore' undoes this; 'menuforge shell install' updates Explorer.")


def cmd_config(argv: list[str]) -> int:
    from menuforge.config import model
    from menuforge.core import lock, paths

    parser = argparse.ArgumentParser(prog="menuforge config", description="Manage the config file.")
    parser.add_argument(
        "action",
        choices=(
            "path", "init", "validate", "show", "edit", "default", "list", "enable", "disable",
            "restore", "update",
        ),
    )  # fmt: skip
    parser.add_argument(
        "refs", nargs="*",
        help="enable/disable: references from 'config list'. update: what to add to your file",
    )  # fmt: skip
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--force", action="store_true", help="init: overwrite an existing file")
    parser.add_argument(
        "--full",
        action="store_true",
        help="init, default: every command and examples, not the short menu",
    )
    parser.add_argument("--all", action="store_true", help="update: add everything it lists")
    args = parser.parse_args(argv)
    if args.all and (args.action != "update" or args.refs):
        raise OptionError("config: --all is only for update, and without references")
    if args.full and args.action not in ("init", "default"):
        raise OptionError(f"config {args.action}: --full is only for init and default")
    path = args.config or paths.config_path()
    if args.refs and args.action not in ("enable", "disable", "update"):
        raise OptionError(f"config {args.action}: takes no arguments")

    if args.action in ("enable", "disable"):
        if not args.refs:
            raise OptionError(
                f"config {args.action}: give one or more references from 'menuforge config list'"
            )
        _warn_stale(model.load(args.config))  # the change forgets them, so say it now
        changed = model.set_enabled(args.config, args.refs, args.action == "enable")
        _print(f"{'Enabled' if args.action == 'enable' else 'Disabled'}: {', '.join(changed)}")
        if args.action == "enable":
            off = {ref for ref, _entry, on in model.refs(model.load(args.config)) if not on}
            if hidden := [ref for ref in changed if ref in off]:
                _print(f"Still hidden, because a submenu around it is off: {', '.join(hidden)}")
        _print(
            "Run 'menuforge shell install' (and 'sendto sync', 'hotkeys sync') to update Explorer."
        )
    elif args.action == "list":
        config = model.load(args.config)
        _warn_stale(config)
        for ref, entry, shown in model.refs(config):
            title = f"{entry.title} >" if entry.is_submenu else (entry.title or entry.command)
            _print(f"{'on ' if shown else 'OFF'}  {ref:<32} {title}")
    elif args.action == "restore":
        from menuforge.config import saved

        used, made = saved.restore(path)
        _print(f"Settings are back to {used.name}; what they replaced is in {made.name}.")
        _print("'menuforge config restore' again undoes this.")
        _print("Run 'menuforge shell install' (and 'hotkeys sync', 'sendto sync') to apply them.")
    elif args.action == "update":
        _update_config(path, args.refs, args.all)
    elif args.action == "path":
        _print(str(path))
    elif args.action == "default":
        _print(model.default_text(full=args.full))
    elif args.action == "init":
        with lock.settings():
            if path.exists() and not args.force:
                raise ConfigError(f"{path} already exists (use --force to overwrite)")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                import datetime as dt
                import shutil

                from menuforge.core.util import unique_path

                # Twice within a second must not replace the first copy with the second.
                kept = unique_path(
                    path.with_name(f"{path.name}.{dt.datetime.now():%Y%m%d-%H%M%S}.bak")
                )
                shutil.copy2(path, kept)
                _print(f"Previous file kept as {kept}")
            temp = path.with_name(path.name + ".partial")
            temp.write_text(model.default_text(full=args.full), "utf-8")
            os.replace(temp, path)
            _print(f"Wrote {path}")
    elif args.action == "edit":
        if not path.exists():
            raise ConfigError(f"{path} does not exist; run 'menuforge config init' first")
        os.startfile(path)  # type: ignore[attr-defined,unused-ignore]  # noqa: S606
    else:
        config = model.load(args.config)
        if args.action == "validate":
            if problems := model.validate_commands(config):
                raise ConfigError("configuration has problems:\n  " + "\n  ".join(problems))
            _warn_stale(config)
            source = config.source or "built-in default"
            _print(f"OK: {sum(1 for _ in config.entries())} entries ({source})")
        else:

            def show(entries: list[Any], depth: int) -> None:
                for entry in entries:
                    pad = "  " * depth
                    if entry.separator:
                        _print(f"{pad}--------")
                    elif entry.is_submenu:
                        _print(f"{pad}{entry.title} >")
                        show(entry.items, depth + 1)
                    else:
                        presets = f"  {entry.options}" if entry.options else ""
                        _print(f"{pad}{entry.title or entry.command}  [{entry.id}]{presets}")

            show(config.menu, 0)
            if config.quick:
                _print(f"\n{config.settings.quick_title}:")
                show(config.quick, 1)
            if config.hotkeys:
                _print("\nKeyboard shortcuts:")
                for ref, keys in config.hotkeys.items():
                    _print(f"  {keys}  [{ref}]")
            if config.sendto:
                _print("\nSend To:")
                show(config.sendto, 1)
    return EXIT_OK


def cmd_undo(argv: list[str]) -> int:
    from menuforge.core import journal, paths

    parser = argparse.ArgumentParser(
        prog="menuforge undo", description="Revert the last batch of moves/renames."
    )
    parser.add_argument("-n", "--dry-run", action="store_true")
    parser.add_argument("--list", action="store_true", help="List the batches that can be undone")
    args = parser.parse_args(argv)
    directory = paths.state_dir() / "journal"
    if args.list:
        for batch in journal.batches(directory):
            _print(batch.stem + ("  (interrupted run)" if journal.interrupted(batch) else ""))
        return EXIT_OK
    label, done, problems = journal.undo_last(directory, dry_run=args.dry_run)
    if not label:
        _print("Nothing to undo.")
        return EXIT_OK
    verb = "Would revert" if args.dry_run else "Reverted"
    _print(f"{verb} {len(done)} operation(s) of '{label}'.")
    for line in done:
        _print(f"  {line}")
    for problem in problems:
        _print(f"! {problem}", err=True)
    return EXIT_FAILED if problems else EXIT_OK


def cmd_uninstall(argv: list[str]) -> int:
    from menuforge.core import lock, paths, winapi
    from menuforge.shell import backup, hotkeys, removal, sendto
    from menuforge.shell.registry import WinRegistry
    from menuforge.ui.prompt import default_prompter

    parser = argparse.ArgumentParser(
        prog="menuforge uninstall",
        description="Remove everything MenuForge added to Windows: the context menu, its Send To "
        "and keyboard shortcuts, and the off-switches it set on other programs' menu commands. "
        "Switches set by anything else, your settings and the backups are kept.",
    )
    parser.add_argument("-n", "--dry-run", action="store_true", help="Show what would be removed")
    parser.add_argument("-y", "--yes", action="store_true", help="Do not ask for confirmation")
    args = parser.parse_args(argv)

    backend = WinRegistry()
    plan = removal.build_plan(backend)
    if not plan:
        _print("Nothing to remove: no menu, shortcuts or off-switches of MenuForge's.")
    else:
        _print("Would remove:" if args.dry_run else "To remove:")
        for line in plan.describe():
            _print(f"  {line}")
        if args.dry_run:
            return EXIT_OK
        if not args.yes:
            prompter = default_prompter()
            if not prompter.interactive:
                raise OptionError("uninstall: pass --yes to confirm when not in a terminal")
            if not prompter.confirm("Remove all of this?"):
                raise Cancelled
        with lock.settings():
            if removal.build_plan(backend) != plan:
                raise CommandError(
                    "uninstall: something changed since the list above was made; nothing was "
                    "removed. Run it again"
                )
            # Each part is all-or-nothing; a problem with one must not keep the other.
            failed = False
            if plan.menu_keys or plan.switches:
                try:
                    removal.remove_registry(backend, plan)
                    winapi.notify_shell_changed()
                    _print("Removed from the registry. Undo with 'menuforge shell restore'.")
                except MenuForgeError as exc:
                    failed = True
                    _print(f"error: {exc}", err=True)
            for label, found, remove in (
                ("Send To", plan.shortcuts, lambda: sendto.remove(plan.shortcuts)),
                ("Keyboard shortcuts", plan.hotkeys, hotkeys.remove),
            ):
                if not found:
                    continue
                try:
                    remove()
                    _print(f"{label}: {len(found)} removed, copies in {backup.backups_dir()}")
                except MenuForgeError as exc:
                    failed = True
                    _print(f"error: {exc}", err=True)
        if failed:
            return EXIT_FAILED
        if plan.switches:
            _print("Restart Explorer (or sign out and in) to see re-enabled commands.")
    _print("Kept, delete them yourself if you want no trace:")
    _print(f"  settings                     {paths.config_dir()}")
    _print(f"  backups, undo journal, log   {paths.state_dir()}")
    _print("  the program itself           'uv tool uninstall menuforge', or delete its folder")
    return EXIT_OK


def cmd_doctor(argv: list[str]) -> int:
    import dataclasses

    from menuforge.shell import doctor
    from menuforge.shell.registry import WinRegistry

    parser = argparse.ArgumentParser(
        prog="menuforge doctor",
        description="Check the configuration, the menu, shortcuts, program paths, backups and "
        "leftovers of interrupted runs, and say how to fix what is wrong. Changes nothing. "
        "Exit code 1 if there is a problem.",
    )
    parser.add_argument(
        "folders", nargs="*", type=Path, help="Also search these folders for leftover files"
    )
    parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    for folder in args.folders:
        if not folder.is_dir():
            raise OptionError(f"doctor: not a folder: {folder}")
    found = doctor.examine(args.config, WinRegistry, [f.absolute() for f in args.folders])
    problems = sum(finding.status == "problem" for finding in found)
    if args.json:
        _print(json.dumps([dataclasses.asdict(finding) for finding in found], indent=2))
    else:
        for finding in found:
            mark = {"ok": "ok     ", "note": "note   ", "problem": "PROBLEM"}[finding.status]
            _print(f"{mark}  {finding.area:<13} {finding.text}")
            if finding.fix:
                _print(
                    f"{'':24}fix: {finding.fix}"
                    if finding.status == "problem"
                    else f"{'':24}{finding.fix}"
                )
        _print(f"\n{problems} problem(s) found." if problems else "\nNo problems found.")
    return EXIT_FAILED if problems else EXIT_OK


MANAGEMENT: dict[str, Callable[[list[str]], int]] = {
    "commands": cmd_commands,
    "help": cmd_help,
    "shell": cmd_shell,
    "sendto": cmd_sendto,
    "hotkeys": cmd_hotkeys,
    "apps": cmd_apps,
    "config": cmd_config,
    "undo": cmd_undo,
    "doctor": cmd_doctor,
    "uninstall": cmd_uninstall,
}

OVERVIEW = f"""{APP_NAME} {__version__}: file tools for the terminal and the Explorer context menu.

Usage:
  menuforge <command> [options] [paths...]    run a file command
  menuforge commands                          list all file commands
  menuforge help <command>                    show a command's options

  menuforge shell install|uninstall|status|plan   manage the Explorer context menu
  menuforge shell backups | restore [name]    every menu change is backed up; undo it
  menuforge shell try                         show the menu until you press Enter, then undo
  menuforge sendto sync|list                  manage 'Send to' shortcuts
  menuforge hotkeys sync|list|remove          manage keyboard shortcuts
  menuforge settings                          change all of this in a window
  menuforge apps list|disable|enable [ref]    manage other programs' menu commands
  menuforge config path|init|edit|validate|show|default
  menuforge config list|enable|disable [ref...]   switch menu entries on and off
  menuforge config update [ref...] [--all]    add entries of the full menu that your file lacks
  menuforge config restore                    undo the last change made in the window
  menuforge undo [--dry-run] [--list]         revert the last rename/move batch
  menuforge doctor [folders...]               find problems and how to fix them
  menuforge uninstall [--dry-run] [--yes]     take back every change made to Windows

Options for every file command:
  -n, --dry-run   show what would happen       -y, --yes     skip confirmations
  --json          machine-readable result      -q, --quiet   only print problems
  --workers N     worker threads               --config PATH alternate config file
"""


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        _print(OVERVIEW)
        return EXIT_OK
    if argv[0] in ("-V", "--version"):
        _print(f"{APP_NAME} {__version__}")
        return EXIT_OK
    name, rest = argv[0], argv[1:]
    try:
        if name in MANAGEMENT:
            return MANAGEMENT[name](rest)
        return run_command(name, rest)
    except Cancelled:
        _print("Cancelled.", err=True)
        return EXIT_CANCELLED
    except (OptionError, ConfigError) as exc:
        _print(f"error: {exc}", err=True)
        return EXIT_USAGE
    except MenuForgeError as exc:
        _print(f"error: {exc}", err=True)
        return EXIT_FAILED
    except KeyboardInterrupt:
        _print("Cancelled.", err=True)
        return EXIT_CANCELLED


if __name__ == "__main__":
    sys.exit(main())
