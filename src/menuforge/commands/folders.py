"""Folder commands: create, measure, change icon."""

import dataclasses
import datetime as dt
import os
import re
from functools import partial
from pathlib import Path

from menuforge.core import winapi
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import human_size, read_text
from menuforge.errors import CommandError, OptionError

_INVALID = re.compile(r'[<>:"|?*\x00-\x1f]')  # ':' too: names here are relative


@dataclasses.dataclass(slots=True)
class NewFolderOptions:
    names: list[str] = opt(
        factory=list,
        prompt=True,
        help="Folder names; 'a/b' nests, {date:%Y-%m-%d} inserts today's date",
    )
    open_after: bool = opt(False, help="Open the first new folder")


class NewFolder(Command):
    name = "new-folder"
    title = "New folder(s)..."
    description = "Create one or more (nested) folders in the selected folder."
    group = "Folders"
    accepts = Accepts(files=False, background=True, max=1)
    Options = NewFolderOptions

    def run(self, ctx: Context, opts: NewFolderOptions) -> None:
        if not opts.names:
            raise OptionError("new-folder: give at least one name")
        now = dt.datetime.now()
        # Validate every name before creating anything.
        wanted: list[Path] = []
        for raw in opts.names:
            try:
                name = re.sub(
                    r"\{date(?::([^}]*))?\}",
                    lambda m: now.strftime(m.group(1) or "%Y-%m-%d"),
                    raw,
                )
            except ValueError:
                raise OptionError(f"new-folder: invalid date format in {raw!r}") from None
            relative = Path(name.strip())
            if (
                not name.strip()
                or relative.is_absolute()
                or relative.drive
                or ".." in relative.parts
                or _INVALID.search(name)
            ):
                raise OptionError(f"new-folder: invalid folder name {raw!r}")
            wanted.append(ctx.selection[0] / relative)
        created = []
        for target in wanted:
            if target.exists():
                ctx.report.skip("mkdir", target, "already exists")
            elif ctx.fs.mkdir(target):
                created.append(target)
        if opts.open_after and created and not ctx.dry_run:
            os.startfile(created[0])  # type: ignore[attr-defined,unused-ignore]  # noqa: S606


def tree_size(root: str) -> tuple[int, int, int]:
    """(bytes, files, folders) under root; unreadable folders are skipped."""
    size = files = folders = 0
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            folders += 1
                            stack.append(entry.path)
                        else:
                            files += 1
                            size += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return size, files, folders


@dataclasses.dataclass(slots=True)
class FolderSizeOptions:
    children: bool = opt(False, help="Break down by immediate sub-folder")
    sort: str = opt("size", choices=("size", "name"), help="Order of the result")


class FolderSize(Command):
    name = "folder-size"
    title = "Size of folders"
    description = "Measure the size of the selected folders."
    group = "Folders"
    accepts = Accepts(files=False, background=True)
    informational = True
    Options = FolderSizeOptions

    def run(self, ctx: Context, opts: FolderSizeOptions) -> None:
        roots: list[Path] = []
        loose: list[tuple[Path, tuple[int, int, int]]] = []
        for folder in ctx.selection:
            if not opts.children:
                roots.append(folder)
                continue
            size = count = 0
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        if entry.is_dir(follow_symlinks=False):
                            if not entry.is_symlink() and not entry.is_junction():
                                roots.append(Path(entry.path))
                        else:
                            count += 1
                            size += entry.stat(follow_symlinks=False).st_size
            except OSError as exc:
                ctx.walk_error(str(folder), exc)
            if count:
                # Files directly in the folder belong to no sub-folder; without this
                # row the breakdown would not add up to the folder's size.
                loose.append((folder / "(files here)", (size, count, 0)))

        def measure(path: Path) -> tuple[Path, tuple[int, int, int]]:
            return path, tree_size(str(path))

        results = list(pmap(measure, roots, workers=ctx.workers, cancel=ctx.cancel)) + loose
        if opts.sort == "size":
            results.sort(key=lambda r: r[1][0], reverse=True)
        else:
            results.sort(key=lambda r: str(r[0]).lower())
        ctx.report.data["sizes"] = [
            {"path": str(p), "bytes": s, "files": f, "folders": d} for p, (s, f, d) in results
        ]
        for path, (size, files, folders) in results:
            ctx.report.info("size", path, f"{human_size(size)}  ({files} files, {folders} folders)")
        if len(results) > 1:
            total = sum(r[1][0] for r in results)
            ctx.report.info("total", f"{len(results)} item(s)", human_size(total))


@dataclasses.dataclass(slots=True)
class ChangeIconOptions:
    icon: str = opt("", prompt=True, help="Icon: 'file.ico' or 'library.dll,index'")
    reset: bool = opt(False, help="Restore the default folder icon")


class ChangeIcon(Command):
    name = "change-icon"
    title = "Change folder icon..."
    description = "Give the selected folders or drives a custom icon."
    group = "Folders"
    accepts = Accepts(files=False)
    Options = ChangeIconOptions

    def run(self, ctx: Context, opts: ChangeIconOptions) -> None:
        if not opts.reset and not opts.icon:
            raise OptionError("change-icon: give an icon, or --reset")
        # "library.dll,3" already names an icon index; a comma elsewhere is part of the path.
        _head, comma, index = opts.icon.rpartition(",")
        has_index = bool(comma) and index.strip().lstrip("-").isdigit()
        resource = opts.icon if has_index else f"{opts.icon},0"

        def change(folder: Path) -> None:
            ini = folder / "desktop.ini"
            if ini.exists():
                winapi.set_attributes(str(ini), 0x80)  # FILE_ATTRIBUTE_NORMAL, so it is writable
            existing = read_text(ini) if ini.exists() else None
            if existing is None and ini.exists() and ini.stat().st_size:
                # Rewriting it would drop settings we could not read (localised name, tip).
                raise OSError("its desktop.ini is not readable text; left unchanged")
            lines = existing[0].splitlines() if existing else []
            kept = [
                ln
                for ln in lines
                if not ln.lower().startswith(("iconresource=", "iconfile=", "iconindex="))
            ]
            if not opts.reset:
                if not any(ln.strip().lower() == "[.shellclassinfo]" for ln in kept):
                    kept.insert(0, "[.ShellClassInfo]")
                at = next(
                    i for i, ln in enumerate(kept) if ln.strip().lower() == "[.shellclassinfo]"
                )
                kept.insert(at + 1, f"IconResource={resource}")
            if [ln for ln in kept if ln.strip() and ln.strip().lower() != "[.shellclassinfo]"]:
                ini.write_text("\r\n".join(kept) + "\r\n", "utf-16", newline="")
                winapi.set_attributes(
                    str(ini), winapi.FILE_ATTRIBUTE_HIDDEN | winapi.FILE_ATTRIBUTE_SYSTEM
                )
                # Explorer only reads desktop.ini from folders flagged read-only or system.
                attributes = winapi.get_attributes(str(folder))
                winapi.set_attributes(str(folder), attributes | winapi.FILE_ATTRIBUTE_READONLY)
            else:
                ini.unlink(missing_ok=True)
            winapi.notify_shell_changed(str(folder))

        for folder in ctx.selection:
            detail = "reset" if opts.reset else resource
            if folder.parent == folder and re.fullmatch(r"[A-Za-z]:", folder.drive):
                wanted = None if opts.reset else resource
                ctx.fs.apply("icon", folder, partial(self._drive, folder, wanted), detail)
            else:
                ctx.fs.apply("icon", folder, partial(change, folder), detail)

    @staticmethod
    def _drive(root: Path, icon: str | None) -> None:
        """A drive has no desktop.ini; Windows keeps its icon in the registry."""
        from menuforge.shell import explorer

        try:
            explorer.set_drive_icon(explorer.registry(), root.drive[0], icon)
        except CommandError as exc:
            raise OSError(str(exc)) from None
        winapi.notify_shell_changed()
