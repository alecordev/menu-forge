"""Timestamps and attributes."""

import dataclasses
import datetime as dt
import os
import re
from collections.abc import Iterator
from functools import partial
from pathlib import Path

from menuforge.core import winapi
from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.walk import Matcher, scan
from menuforge.errors import OptionError

_SHIFT = re.compile(r"^([+-])(\d+(?:\.\d+)?)([smhdw])$")
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def targets(ctx: Context, recursive: bool, matcher: Matcher) -> Iterator[Path]:
    """Selected items, plus everything beneath selected folders when recursive."""
    # A file selected together with its folder must be handled once: a relative
    # change such as --shift would otherwise be applied twice.
    seen: set[str] = set()

    def fresh(path: str) -> bool:
        key = os.path.normcase(path)
        if key in seen:
            return False
        seen.add(key)
        return True

    for item in ctx.selection:
        if matcher(item.name) and fresh(str(item)):
            yield item
        if recursive and item.is_dir():
            for entry in scan(item, matcher=matcher, dirs=True, on_error=ctx.walk_error):
                if fresh(entry.path):
                    yield Path(entry.path)


def parse_time(text: str) -> float:
    if text.strip().lower() == "now":
        return dt.datetime.now().timestamp()
    try:
        return dt.datetime.fromisoformat(text.strip()).timestamp()
    except (ValueError, OSError, OverflowError):  # OSError: a date Windows cannot represent
        raise OptionError(
            f"invalid time {text!r}: use 'now' or ISO format such as 2026-03-01 or "
            "2026-03-01T14:30:00"
        ) from None


def parse_shift(text: str) -> float:
    match = _SHIFT.match(text.strip())
    if not match:
        raise OptionError(f"invalid shift {text!r}: use forms like +2h, -30m, +1d, -1w")
    seconds = float(match.group(2)) * _SECONDS[match.group(3)]
    return seconds if match.group(1) == "+" else -seconds


@dataclasses.dataclass(slots=True)
class TouchOptions:
    time: str = opt("now", prompt=True, help="'now' or an ISO date/time (2026-03-01T14:30)")
    shift: str = opt("", help="Shift the current times instead: +2h, -30m, +1d")
    reference: Path | None = opt(None, help="Copy the times of this file instead")
    modified: bool = opt(True, prompt=True, help="Change the modified time")
    accessed: bool = opt(False, prompt=True, help="Change the last-access time")
    created: bool = opt(False, prompt=True, help="Change the creation time (Windows)")
    recursive: bool = opt(False, prompt=True, help="Apply to the contents of folders")
    include: list[str] = opt(factory=list)
    exclude: list[str] = opt(factory=list)


class Touch(Command):
    name = "touch"
    title = "Change time..."
    description = "Set or shift the modified, accessed and creation times."
    group = "Metadata"
    Options = TouchOptions

    def run(self, ctx: Context, opts: TouchOptions) -> None:
        if not (opts.modified or opts.accessed or opts.created):
            raise OptionError("touch: nothing to change")
        shift = parse_shift(opts.shift) if opts.shift else None
        try:
            reference = ctx.resolve(opts.reference).stat() if opts.reference else None
        except OSError as exc:
            raise OptionError(f"touch: cannot read the reference file: {exc}") from None
        fixed = None if shift is not None or reference else parse_time(opts.time)

        def change(path: Path) -> None:
            st = path.stat()
            created = getattr(st, "st_birthtime", st.st_ctime)
            if reference is not None:
                new_m, new_a = reference.st_mtime, reference.st_atime
                new_c = getattr(reference, "st_birthtime", reference.st_ctime)
            elif shift is not None:
                new_m, new_a, new_c = st.st_mtime + shift, st.st_atime + shift, created + shift
            else:
                assert fixed is not None
                new_m = new_a = new_c = fixed
            os.utime(
                path,
                (new_a if opts.accessed else st.st_atime, new_m if opts.modified else st.st_mtime),
            )
            if opts.created:
                winapi.set_creation_time(str(path), new_c)

        matcher = Matcher(opts.include, opts.exclude)
        for path in targets(ctx, opts.recursive, matcher):
            ctx.fs.apply("touch", path, partial(change, path))


_FLAGS = {
    "readonly": winapi.FILE_ATTRIBUTE_READONLY,
    "hidden": winapi.FILE_ATTRIBUTE_HIDDEN,
    "system": winapi.FILE_ATTRIBUTE_SYSTEM,
    "archive": winapi.FILE_ATTRIBUTE_ARCHIVE,
}


@dataclasses.dataclass(slots=True)
class AttribOptions:
    readonly: bool | None = opt(None, help="Set or clear read-only")
    hidden: bool | None = opt(None, help="Set or clear hidden")
    system: bool | None = opt(None, help="Set or clear system")
    archive: bool | None = opt(None, help="Set or clear archive")
    recursive: bool = opt(False, help="Apply to the contents of folders")
    include: list[str] = opt(factory=list)
    exclude: list[str] = opt(factory=list)


class Attrib(Command):
    name = "attrib"
    title = "Attributes"
    description = "Set or clear the read-only, hidden, system and archive attributes."
    group = "Metadata"
    Options = AttribOptions

    def run(self, ctx: Context, opts: AttribOptions) -> None:
        changes = {name: getattr(opts, name) for name in _FLAGS if getattr(opts, name) is not None}
        if not changes:
            raise OptionError("attrib: nothing to change (e.g. --readonly or --no-hidden)")
        set_mask = sum(_FLAGS[n] for n, value in changes.items() if value)
        clear_mask = sum(_FLAGS[n] for n, value in changes.items() if not value)
        detail = " ".join(("+" if v else "-") + n for n, v in changes.items())

        def change(path: Path) -> None:
            current = winapi.get_attributes(str(path))
            wanted = (current | set_mask) & ~clear_mask
            if wanted != current:
                winapi.set_attributes(str(path), wanted)

        matcher = Matcher(opts.include, opts.exclude)
        for path in targets(ctx, opts.recursive, matcher):
            ctx.fs.apply("attrib", path, partial(change, path), detail)
