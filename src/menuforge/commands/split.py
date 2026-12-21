"""Split a file into numbered parts and join them back."""

import dataclasses
import hashlib
import json
import math
import os
import re
from functools import partial
from pathlib import Path

from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.util import parse_size, temp_sibling
from menuforge.errors import CommandError, OptionError

_PART = re.compile(r"^(?P<base>.+)\.(?P<num>\d{3,})$")
_CHUNK = 4 << 20
_MAX_PARTS = 99_999
MANIFEST_SUFFIX = ".mfsplit.json"


@dataclasses.dataclass(slots=True)
class SplitOptions:
    size: str = opt("", prompt=True, help="Size of each part, e.g. 700MB (or use --parts)")
    parts: int = opt(0, help="Split into this many parts instead")
    out: Path | None = opt(None, help="Folder for the parts (default: next to the file)")
    overwrite: bool = opt(False, help="Replace parts of the same file left by an earlier split")
    delete_original: bool = opt(False, help="Delete the file after a successful split")


def existing_parts(folder: Path, name: str) -> list[Path]:
    """Part files of ``name`` already present in ``folder`` (any count, any width)."""
    try:
        return sorted(
            p
            for p in folder.glob(glob_escape(name) + ".*")
            if (m := _PART.match(p.name)) and m.group("base") == name
        )
    except OSError:
        return []


class Split(Command):
    name = "split"
    title = "Split file..."
    description = "Split a file into parts (name.ext.001, .002, ...) with an integrity manifest."
    group = "Content"
    accepts = Accepts(dirs=False)
    Options = SplitOptions

    def run(self, ctx: Context, opts: SplitOptions) -> None:
        if bool(opts.size) == bool(opts.parts):
            raise OptionError("split: give either --size or --parts")
        if opts.parts < 0 or opts.parts == 1:
            raise OptionError("split: --parts must be at least 2")
        part_size = parse_size(opts.size) if opts.size else 0
        if opts.size and part_size < 1:
            raise OptionError("split: part size must be at least 1 byte")
        for file in ctx.selection:
            try:
                total = file.stat().st_size
            except OSError as exc:
                ctx.report.error("split", file, exc.strerror or str(exc))
                continue
            if total == 0:
                ctx.report.skip("split", file, "file is empty")
                continue
            if opts.parts:
                if total < opts.parts:
                    ctx.report.skip("split", file, f"only {total} byte(s): too small for that")
                    continue
                # Exactly N parts: the first (total % N) parts are one byte longer.
                small, extra = divmod(total, opts.parts)
                sizes = [small + 1] * extra + [small] * (opts.parts - extra)
            else:
                count = math.ceil(total / part_size)
                if count < 2:
                    ctx.report.skip("split", file, "smaller than one part")
                    continue
                if count > _MAX_PARTS:
                    ctx.report.error("split", file, f"would create {count} parts; use larger parts")
                    continue
                sizes = [part_size] * count
            out = ctx.resolve(opts.out) if opts.out else file.parent
            stale = existing_parts(out, file.name)
            if stale and not opts.overwrite:
                ctx.report.error(
                    "split",
                    file,
                    f"{len(stale)} part file(s) of this name already exist in {out}; "
                    "remove them or pass --overwrite",
                )
                continue
            width = max(3, len(str(len(sizes))))
            ok = ctx.fs.apply(
                "split",
                file,
                partial(self._split, ctx, file, out, sizes, width, stale),
                f"{len(sizes)} parts in {out}"
                + (f", replacing {len(stale)} old part(s)" if stale else ""),
            )
            if ok and opts.delete_original:
                ctx.fs.delete(file)

    @staticmethod
    def _split(
        ctx: Context, file: Path, out: Path, sizes: list[int], width: int, stale: list[Path]
    ) -> None:
        out.mkdir(parents=True, exist_ok=True)
        # Old parts go first: a leftover .004 next to a new 3-part set would make the
        # set unjoinable.
        for old in stale:
            old.unlink()
        digest = hashlib.sha256()
        names = []
        with open(file, "rb") as src:
            for number, size in enumerate(sizes, 1):
                part = out / f"{file.name}.{number:0{width}d}"
                names.append(part.name)
                with open(part, "xb") as dst:  # never replaces: old parts are gone by now
                    remaining = size
                    while remaining > 0:
                        ctx.check_cancel()
                        chunk = src.read(min(_CHUNK, remaining))
                        if not chunk:
                            break
                        digest.update(chunk)
                        dst.write(chunk)
                        remaining -= len(chunk)
        manifest = {
            "name": file.name,
            "size": file.stat().st_size,
            "sha256": digest.hexdigest(),
            "parts": names,
        }
        (out / (file.name + MANIFEST_SUFFIX)).write_text(json.dumps(manifest, indent=2), "utf-8")


@dataclasses.dataclass(slots=True)
class JoinOptions:
    out: Path | None = opt(None, help="Output file (default: original name next to the parts)")
    delete_parts: bool = opt(
        False, help="Delete the parts after a join verified against the manifest"
    )
    conflict: str = opt("rename", choices=("rename", "overwrite", "skip", "error"))


def read_manifest(path: Path) -> dict[str, object] | None:
    """The split manifest, or None if there is none. A damaged one is an OSError."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
    except ValueError as exc:
        raise OSError(f"{path.name} is damaged: {exc}") from None
    if not isinstance(data, dict):
        raise OSError(f"{path.name} is not a split manifest")
    return data


class Join(Command):
    name = "join"
    title = "Join file parts"
    description = "Rebuild a file from its parts; select any one part or the manifest."
    group = "Content"
    accepts = Accepts(dirs=False)
    Options = JoinOptions

    @staticmethod
    def find_parts(selected: Path) -> tuple[Path, list[Path]]:
        """Return (default output path, ordered parts) for a part or manifest file."""
        if selected.name.endswith(MANIFEST_SUFFIX):
            base = selected.with_name(selected.name[: -len(MANIFEST_SUFFIX)])
        elif match := _PART.match(selected.name):
            base = selected.with_name(match.group("base"))
        else:
            raise CommandError(f"join: {selected.name} is not a part file (name.ext.001)")
        manifest = read_manifest(base.with_name(base.name + MANIFEST_SUFFIX))
        listed = manifest.get("parts") if manifest else None
        if isinstance(listed, list) and listed:
            # The manifest says exactly which files belong; ignore strays around them.
            parts = [base.with_name(os.path.basename(str(name))) for name in listed]
            missing = [p.name for p in parts if not p.is_file()]
            if missing:
                raise CommandError(f"join: missing part(s) of {base.name}: {', '.join(missing)}")
            return base, parts
        parts = sorted(existing_parts(base.parent, base.name), key=lambda p: int(p.suffix[1:]))
        numbers = [int(p.suffix[1:]) for p in parts]
        if not parts or numbers != list(range(1, len(parts) + 1)):
            raise CommandError(f"join: parts of {base.name} are missing or not consecutive")
        return base, parts

    def run(self, ctx: Context, opts: JoinOptions) -> None:
        done: set[str] = set()
        for selected in ctx.selection:
            try:
                base, parts = self.find_parts(selected)
            except (CommandError, OSError) as exc:
                ctx.report.error("join", selected, str(exc))
                continue
            if os.path.normcase(base) in done:
                continue
            done.add(os.path.normcase(base))
            target = ctx.fs.reserve(ctx.resolve(opts.out) if opts.out else base, opts.conflict)
            if target is None:
                continue
            manifest = base.with_name(base.name + MANIFEST_SUFFIX)
            verified = manifest.is_file()
            ok = ctx.fs.apply(
                "join",
                target,
                partial(self._join, ctx, parts, target, manifest),
                f"from {len(parts)} parts" + ("" if verified else " (no manifest: unverified)"),
            )
            if ok and opts.delete_parts:
                if not verified:
                    ctx.report.skip("delete", base, "parts kept: no manifest to verify against")
                    continue
                for part in parts:
                    ctx.fs.delete(part)
                ctx.fs.delete(manifest)

    @staticmethod
    def _join(ctx: Context, parts: list[Path], target: Path, manifest: Path) -> None:
        digest = hashlib.sha256()
        expected = (read_manifest(manifest) or {}).get("sha256")
        temp = temp_sibling(target)
        try:
            with open(temp, "wb") as dst:
                for part in parts:
                    with open(part, "rb") as src:
                        while chunk := src.read(_CHUNK):
                            ctx.check_cancel()
                            digest.update(chunk)
                            dst.write(chunk)
            if expected and expected != digest.hexdigest():
                raise OSError("joined file does not match the manifest checksum")
            ctx.fs.place(temp, target)
        finally:
            temp.unlink(missing_ok=True)


def glob_escape(name: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", name)
