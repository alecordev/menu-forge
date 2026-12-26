"""Who may open files and folders, and which programs may use the network."""

import dataclasses
import os
import sys
from collections.abc import Iterator
from pathlib import Path

from menuforge.commands.launch import python_program, start, start_line
from menuforge.commands.system import system_program, windows_folder
from menuforge.core import cmdline, winapi
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context, is_link_dir
from menuforge.core.options import opt
from menuforge.core.util import is_within
from menuforge.errors import CommandError

_NO_WINDOW, _NEW_CONSOLE = 0x08000000, 0x10
_EVERYONE = "*S-1-1-0"  # by number: the name differs per language


def own_program() -> list[str]:
    """What starts the command-line program from another process."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("menuforge.exe"))]
    return [python_program(), "-P", "-m", "menuforge"]


def refuse_system_folders(command: str, paths: list[Path]) -> None:
    """Changing who may open these can leave Windows, or the user, locked out."""
    for path in paths:
        if path.parent == path:
            raise CommandError(f"{command}: refusing to change a whole drive: {path}")
        if is_within(path, windows_folder()):
            raise CommandError(f"{command}: refusing to change a part of Windows: {path}")
        for precious in (windows_folder(), str(Path.home())):
            if is_within(precious, path):
                raise CommandError(f"{command}: refusing, because {precious} is in it: {path}")


def _children(folder: Path) -> list[Path]:
    with os.scandir(folder) as entries:
        return sorted(Path(entry.path) for entry in entries)


@dataclasses.dataclass(slots=True)
class TakeOwnershipOptions:
    account: str = opt("", help="SID of the new owner (default: you)")
    recursive: bool = opt(True, help="Also everything inside folders")


class TakeOwnership(Command):
    name = "take-ownership"
    title = "Take ownership"
    description = "Become the owner of items and get full access to them (asks for elevation)."
    group = "Access"
    destructive = True
    Options = TakeOwnershipOptions

    @staticmethod
    def _inside(ctx: Context, folder: Path) -> Iterator[Path]:
        """Everything in a folder. A sub-folder is listed only after it was handed out,
        because until then we may not be allowed to look into it."""
        try:
            found = _children(folder)
        except PermissionError as exc:
            if ctx.dry_run:
                ctx.report.info("take", folder, "and what is in it, which cannot be listed yet")
            else:
                ctx.walk_error(str(folder), exc)
            return
        except OSError as exc:
            ctx.walk_error(str(folder), exc)
            return
        for item in found:
            if item.is_symlink() or is_link_dir(item):
                continue  # what it points to is somewhere else
            yield item
            if item.is_dir():
                yield from TakeOwnership._inside(ctx, item)

    def run(self, ctx: Context, opts: TakeOwnershipOptions) -> None:
        items = ctx.top_level()
        refuse_system_folders(self.name, items)
        account = opts.account or winapi.user_sid()
        if not ctx.confirm(f"Take ownership of {len(items)} item(s) and all that is in them?"):
            return
        if not ctx.dry_run and not winapi.is_admin():
            self._elevate(ctx, items, account, opts.recursive)
            return

        def take(path: Path) -> None:
            ctx.fs.apply("take", path, lambda: winapi.take_ownership(str(path), account))

        for item in items:
            if item.is_symlink() or is_link_dir(item):
                ctx.report.skip("take", item, "a link")
                continue
            take(item)
            if opts.recursive and item.is_dir():
                for path in self._inside(ctx, item):
                    take(path)

    def _elevate(self, ctx: Context, items: list[Path], account: str, recursive: bool) -> None:
        """Do the same in an administrator window, which stays open to show the result."""
        depth = "--recursive" if recursive else "--no-recursive"
        words = [*own_program(), self.name, "--yes", "--account", account, depth]
        ctx.fs.apply(
            "start",
            f"{len(items)} item(s)",
            lambda: start_line(
                cmdline.join([*words, *map(str, items)]), keep=True, admin=True, flags=_NEW_CONSOLE
            ),
            "in an administrator window, which shows the result",
        )


@dataclasses.dataclass(slots=True)
class BlockAccessOptions:
    unblock: bool = opt(False, help="Allow access again")


class BlockAccess(Command):
    name = "block-access"
    title = "Block access"
    description = "Stop everybody, you included, from opening items; --unblock allows it again."
    group = "Access"
    Options = BlockAccessOptions

    def run(self, ctx: Context, opts: BlockAccessOptions) -> None:
        items = ctx.top_level()
        refuse_system_folders(self.name, items)
        for item in items:
            if item.is_symlink() or is_link_dir(item):
                ctx.report.skip("access", item, "a link")
                continue
            if opts.unblock:
                change = ["/remove:d", _EVERYONE]
            else:
                inherit = "(OI)(CI)" if item.is_dir() else ""
                change = ["/deny", f"{_EVERYONE}:{inherit}(F)"]
            argv = [system_program("icacls.exe"), str(item), *change, "/Q"]

            def set_rules(argv: list[str] = argv) -> None:
                if code := start(argv, wait=True, flags=_NO_WINDOW):
                    raise OSError(
                        f"icacls failed with exit code {code}: only the owner of an item or an "
                        "administrator can do this"
                    )

            ctx.fs.apply("unblock" if opts.unblock else "block", item, set_rules)


@dataclasses.dataclass(slots=True)
class FirewallOptions:
    unblock: bool = opt(False, help="Remove the rules made by this command")


class Firewall(Command):
    name = "firewall-block"
    title = "Block in firewall"
    description = "Keep programs off the network with Windows Firewall (asks for elevation)."
    group = "Access"
    accepts = Accepts(dirs=False, extensions=(".exe",))
    Options = FirewallOptions

    @staticmethod
    def line(program: Path, unblock: bool) -> str:
        netsh = [system_program("netsh.exe"), "advfirewall", "firewall"]
        name = f"name=MenuForge block {program}"
        remove = cmdline.join([*netsh, "delete", "rule", name])
        if unblock:
            return remove
        add = [
            cmdline.join(
                [*netsh, "add", "rule", name, f"dir={way}", "action=block", f"program={program}"]
            )
            for way in ("out", "in")
        ]
        return " & ".join([f"{remove} >nul", *add])  # so that doing it twice makes no doubles

    def run(self, ctx: Context, opts: FirewallOptions) -> None:
        # One line, so that Windows asks for permission only once.
        action = "unblock" if opts.unblock else "block"
        line = " & ".join(self.line(program, opts.unblock) for program in ctx.selection)
        what = ctx.selection[0] if len(ctx.selection) == 1 else f"{len(ctx.selection)} programs"
        ctx.fs.apply(
            action,
            what,
            lambda: start_line(line, keep=True, admin=True, flags=_NEW_CONSOLE),
            "in an administrator window, which shows the result",
        )
