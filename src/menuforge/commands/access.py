"""Who may open files and folders, and which programs may use the network."""

import contextlib
import dataclasses
import os
import sys
from collections.abc import Iterator
from functools import partial
from pathlib import Path

from menuforge.commands.launch import python_program, start, start_line
from menuforge.commands.system import system_program, windows_folder
from menuforge.core import cmdline, ownership, paths, winapi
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


def refuse_system_folders(command: str, items: list[Path]) -> None:
    """Changing who may open these can leave Windows, or the user, locked out."""
    for path in items:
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
    restore: bool = opt(False, help="Give items back: the owner and access rules from before")
    account: str = opt("", help="SID of the new owner (default: you)")
    recursive: bool = opt(True, help="Also everything inside folders")
    records: Path | None = opt(
        None, help="Folder with what --restore needs (default: in MenuForge's state folder)"
    )


class TakeOwnership(Command):
    name = "take-ownership"
    title = "Take ownership"
    description = (
        "Get ownership of and full access to items (asks for elevation); --restore undoes."
    )
    group = "Access"
    destructive = True
    Options = TakeOwnershipOptions

    @staticmethod
    def _inside(ctx: Context, folder: Path) -> Iterator[Path]:
        """Everything in a folder, without following links."""
        try:
            found = _children(folder)
        except PermissionError as exc:
            if ctx.dry_run:  # only an administrator can look inside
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
        folder = ctx.resolve(opts.records) if opts.records else paths.state_dir() / "ownership"
        records = ownership.Records(folder)
        account = opts.account or winapi.user_sid()
        known = records.under(items) if opts.restore else []
        if opts.restore and not known:
            for item in items:
                ctx.report.skip("restore", item, "no earlier owner is recorded")
            return
        question = (
            f"Give {len(known)} item(s) their earlier owner and access rules back?"
            if opts.restore
            else f"Take ownership of {len(items)} item(s) and all that is in them?"
        )
        if not ctx.confirm(question):
            return
        if not ctx.dry_run:
            if not winapi.is_admin():
                words = ["--account", account, "--records", str(folder)]
                words.append("--recursive" if opts.recursive else "--no-recursive")
                self._elevate(ctx, items, [*words, *(["--restore"] if opts.restore else [])])
                return
            winapi.enable_file_privileges()
        try:
            if opts.restore:
                self._restore(ctx, records, known)
            else:
                self._take(ctx, records, items, account, opts.recursive)
        finally:
            records.close()
        if opts.restore and not ctx.dry_run:
            with contextlib.suppress(OSError):  # the items are back; the next time will do
                records.tidy()

    def _take(
        self,
        ctx: Context,
        records: ownership.Records,
        items: list[Path],
        account: str,
        recursive: bool,
    ) -> None:
        def change(path: Path) -> None:
            before = winapi.get_security(str(path))
            after = ownership.granted(before, account, folder=path.is_dir())
            if after != before:
                records.add(path, before)  # first: no record, no change
                sddl, protected = ownership.writable(after)
                winapi.set_security(str(path), sddl, protected=protected)

        for item in items:
            if item.is_symlink() or is_link_dir(item):
                ctx.report.skip("take", item, "a link")
                continue
            ctx.fs.apply("take", item, partial(change, item))
            if recursive and item.is_dir():
                for path in self._inside(ctx, item):
                    ctx.fs.apply("take", path, partial(change, path))

    @staticmethod
    def _restore(ctx: Context, records: ownership.Records, known: list[tuple[Path, str]]) -> None:
        def give_back(path: Path, before: str) -> None:
            sddl, protected = ownership.writable(before)
            winapi.set_security(str(path), sddl, protected=protected)
            records.given_back(path)

        for path, before in known:
            if os.path.lexists(path):
                ctx.fs.apply("restore", path, partial(give_back, path, before))
            else:
                ctx.report.skip("restore", path, "no longer exists")

    def _elevate(self, ctx: Context, items: list[Path], options: list[str]) -> None:
        """Do the same in an administrator window, which stays open to show the result.

        The records folder is passed on: the administrator can be another account.
        """
        words = [*own_program(), self.name, "--yes", *options, *map(str, items)]
        ctx.fs.apply(
            "start",
            f"{len(items)} item(s)",
            lambda: start_line(cmdline.join(words), keep=True, admin=True, flags=_NEW_CONSOLE),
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
