"""Symbolic links, hard links and junctions."""

import dataclasses
import os
from functools import partial
from pathlib import Path

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.util import check_name
from menuforge.errors import OptionError


@dataclasses.dataclass(slots=True)
class SymlinkOptions:
    kind: str = opt(
        "symlink",
        choices=("symlink", "hardlink", "junction"),
        help="symlink (files/folders), hardlink (files, same volume), junction (folders)",
    )
    to: Path | None = opt(None, help="Folder to create the links in (default: next to the item)")
    relative: bool = opt(False, help="Make symlinks relative to their location")
    pattern: str = opt("{name} - Link", help="Link name when created next to the item")


class Symlink(Command):
    name = "symlink"
    title = "Create link"
    description = "Create a symbolic link, hard link or junction to each selected item."
    group = "Folders"
    Options = SymlinkOptions

    def run(self, ctx: Context, opts: SymlinkOptions) -> None:
        try:
            check_name(opts.pattern.format(name="x"), "symlink")
        except (KeyError, IndexError, ValueError, AttributeError) as exc:
            raise OptionError(f"symlink: bad pattern {opts.pattern!r}: {exc!r}") from None
        folder = ctx.resolve(opts.to) if opts.to else None
        for item in ctx.selection:
            is_dir = item.is_dir()
            if opts.kind == "hardlink" and is_dir:
                ctx.report.error("hardlink", item, "hard links cannot point to folders")
                continue
            if opts.kind == "junction" and not is_dir:
                ctx.report.error("junction", item, "junctions can only point to folders")
                continue
            if folder:
                link = folder / item.name
            else:
                stem, ext = (item.name, "") if is_dir else (item.stem, item.suffix)
                link = item.with_name(opts.pattern.format(name=stem) + ext)
            target = ctx.fs.reserve(link, "rename")
            if target is None:
                continue
            ctx.fs.apply(
                opts.kind,
                target,
                partial(self._link, opts, item, target, is_dir),
                f"-> {item}",
            )

    @staticmethod
    def _link(opts: SymlinkOptions, item: Path, link: Path, is_dir: bool) -> None:
        link.parent.mkdir(parents=True, exist_ok=True)
        if opts.kind == "hardlink":
            os.link(item, link)
        elif opts.kind == "junction":
            import _winapi

            _winapi.CreateJunction(str(item), str(link))  # type: ignore[attr-defined,unused-ignore]
        else:
            source = os.path.relpath(item, link.parent) if opts.relative else str(item)
            try:
                os.symlink(source, link, target_is_directory=is_dir)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 1314:
                    raise OSError(
                        "creating symlinks needs Developer Mode or administrator rights; "
                        "use --kind junction (folders) or --kind hardlink (files)"
                    ) from None
                raise
