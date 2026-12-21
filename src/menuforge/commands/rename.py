"""Batch renamer driven by an ordered chain of rules.

A rule is ``name<sep>arg<sep>arg...`` where the separator is whatever character
follows the rule name, sed-style: ``replace:old:new``, ``regex/(\\d+)/n\\1``,
``replace|a:b|c``. Rules without arguments are just the name (``trim``). ``template``
takes everything after its separator verbatim.
"""

import dataclasses
import datetime as dt
import os
import re
import unicodedata
import uuid
from collections.abc import Callable
from pathlib import Path

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.walk import Matcher, scan
from menuforge.errors import OptionError

RULE_HELP = (
    "replace:old:new | regex:pattern:repl[:i] | case:lower|upper|title|sentence | "
    "prefix:text | suffix:text | insert:pos:text | remove:start:count | strip[:chars] | trim | "
    "number[:start:step:pad:sep:prefix|suffix] | date[:format:prefix|suffix:mtime|ctime] | "
    "template:{stem}_{n:03}{ext} | ext:new | ascii | sanitize"
)
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RULE = re.compile(r"^([a-z]+)(?:([^a-z0-9\s])(.*))?$", re.DOTALL)


@dataclasses.dataclass(slots=True)
class Name:
    """The name being transformed, plus what rules may want to know about it."""

    stem: str
    ext: str
    index: int
    path: Path
    scope: str

    @property
    def text(self) -> str:
        if self.scope == "name":
            return self.stem + self.ext
        return self.ext.lstrip(".") if self.scope == "ext" else self.stem

    @text.setter
    def text(self, value: str) -> None:
        if self.scope == "name":
            self.stem, self.ext = (value, "") if self.path.is_dir() else os.path.splitext(value)
        elif self.scope == "ext":
            self.ext = f".{value}" if value else ""
        else:
            self.stem = value

    @property
    def full(self) -> str:
        return self.stem + self.ext


Rule = Callable[[Name], None]


def _text_rule(fn: Callable[[str], str]) -> Rule:
    def rule(name: Name) -> None:
        name.text = fn(name.text)

    return rule


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:].lower()


_CASES: dict[str, Callable[[str], str]] = {
    "lower": str.lower,
    "upper": str.upper,
    "title": str.title,
    "sentence": _sentence,
    "swap": str.swapcase,
}


def _int(value: str, rule: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise OptionError(f"rename rule '{rule}': {value!r} is not a number") from None


def parse_rule(text: str) -> Rule:
    """Compile one rule string into a callable. Raises OptionError when malformed."""
    match = _RULE.match(text.lstrip())
    if not match:
        raise OptionError(f"cannot parse rename rule {text!r}. Rules: {RULE_HELP}")
    kind = match.group(1)
    args = match.group(3).split(match.group(2)) if match.group(2) else []

    def arg(index: int, default: str | None = None) -> str:
        if index < len(args) and (args[index] or default is None):
            return args[index]
        if default is None:
            raise OptionError(f"rename rule '{kind}' needs at least {index + 1} argument(s)")
        return default

    if kind == "replace":
        old, new = arg(0), arg(1, "")
        if not old:
            raise OptionError("rename rule 'replace': nothing to search for")
        return _text_rule(lambda s: s.replace(old, new))
    if kind == "regex":
        flags = re.IGNORECASE if "i" in arg(2, "") else 0
        try:
            pattern = re.compile(arg(0), flags)
        except re.error as exc:
            raise OptionError(f"rename rule 'regex': {exc}") from None
        repl = arg(1, "")
        try:
            pattern.sub(repl, "")  # rejects bad group references before any file is touched
        except (re.error, IndexError) as exc:
            raise OptionError(f"rename rule 'regex': bad replacement {repl!r}: {exc}") from None
        return _text_rule(lambda s: pattern.sub(repl, s))
    if kind == "case":
        if arg(0) not in _CASES:
            raise OptionError(f"rename rule 'case': choose one of {', '.join(_CASES)}")
        return _text_rule(_CASES[arg(0)])
    if kind == "prefix":
        prefix = arg(0)
        return _text_rule(lambda s: prefix + s)
    if kind == "suffix":
        suffix = arg(0)
        return _text_rule(lambda s: s + suffix)
    if kind == "insert":
        pos, inserted = _int(arg(0), kind), arg(1)

        def insert(s: str) -> str:
            at = pos if pos >= 0 else max(len(s) + pos + 1, 0)
            return s[:at] + inserted + s[at:]

        return _text_rule(insert)
    if kind == "remove":
        start, count = _int(arg(0), kind), _int(arg(1, "1"), kind)

        def remove(s: str) -> str:
            begin = start if start >= 0 else max(len(s) + start, 0)
            return s[:begin] + s[begin + count :]

        return _text_rule(remove)
    if kind == "strip":
        chars = arg(0, "") or None
        return _text_rule(lambda s: s.strip(chars))
    if kind == "trim":
        return _text_rule(lambda s: " ".join(s.split()))
    if kind == "ascii":
        return _text_rule(
            lambda s: unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
        )
    if kind == "sanitize":
        return _text_rule(lambda s: _INVALID.sub("_", s).rstrip(". "))
    if kind == "number":
        start, step, pad = (_int(arg(i, d), kind) for i, d in ((0, "1"), (1, "1"), (2, "2")))
        sep, where = arg(3, "_"), arg(4, "suffix")

        def number(name: Name) -> None:
            digits = str(start + name.index * step).zfill(pad)
            name.text = digits + sep + name.text if where == "prefix" else name.text + sep + digits

        return number
    if kind == "date":
        fmt, where, source = arg(0, "%Y-%m-%d_"), arg(1, "prefix"), arg(2, "mtime")

        def date(name: Name) -> None:
            st = name.path.stat()
            # st_birthtime is the creation time on Windows from Python 3.12.
            stamp = getattr(st, "st_birthtime", st.st_ctime) if source == "ctime" else st.st_mtime
            text = dt.datetime.fromtimestamp(stamp).strftime(fmt)
            name.text = text + name.text if where == "prefix" else name.text + text

        return date
    if kind == "template":
        # The whole remainder is the template, so format specs like {n:03} survive
        # whatever separator was used.
        template = match.group(3) or arg(0)

        def apply_template(name: Name) -> None:
            try:
                result = template.format(
                    stem=name.stem,
                    ext=name.ext,
                    name=name.full,
                    n=name.index + 1,
                    parent=name.path.parent.name,
                    mtime=dt.datetime.fromtimestamp(name.path.stat().st_mtime),
                )
            except (KeyError, IndexError, ValueError, AttributeError, TypeError) as exc:
                raise OptionError(f"rename template {template!r}: {exc!r}") from None
            if "{ext}" in template or "{name}" in template:
                name.stem, name.ext = (
                    (result, "") if name.path.is_dir() else os.path.splitext(result)
                )
            else:
                name.stem = result

        return apply_template
    if kind == "ext":
        new_ext = arg(0, "")

        def set_ext(name: Name) -> None:
            if not name.path.is_dir():
                name.ext = f".{new_ext.lstrip('.')}" if new_ext else ""

        return set_ext
    raise OptionError(f"unknown rename rule '{kind}'. Rules: {RULE_HELP}")


def new_name(path: Path, index: int, rules: list[Rule], scope: str) -> str:
    stem, ext = (path.name, "") if path.is_dir() else os.path.splitext(path.name)
    name = Name(stem, ext, index, path, scope)
    for rule in rules:
        rule(name)
    return name.full


@dataclasses.dataclass(slots=True)
class RenameOptions:
    rules: list[str] = opt(factory=list, prompt=True, help=f"Rules, applied in order: {RULE_HELP}")
    scope: str = opt(
        "stem", choices=("stem", "name", "ext"), help="Part of the name text rules act on"
    )
    target: str = opt("both", choices=("both", "files", "dirs"), help="What to rename")
    recursive: bool = opt(False, help="Also rename inside selected folders")
    include: list[str] = opt(factory=list, help="Only names matching these globs")
    exclude: list[str] = opt(factory=list, help="Skip names matching these globs")
    conflict: str = opt(
        "error", choices=("error", "skip", "rename"), help="When the new name already exists"
    )


class Rename(Command):
    name = "rename"
    title = "Advanced rename..."
    description = "Rename the selection with an ordered chain of rules."
    group = "Organize"
    destructive = True
    Options = RenameOptions

    def run(self, ctx: Context, opts: RenameOptions) -> None:
        if not opts.rules:
            raise OptionError(f"rename: give at least one rule. Rules: {RULE_HELP}")
        rules = [parse_rule(r) for r in opts.rules]
        matcher = Matcher(opts.include, opts.exclude)
        want_files, want_dirs = opts.target != "dirs", opts.target != "files"

        items: list[Path] = []
        for path in ctx.selection:
            is_dir = path.is_dir()
            if (want_dirs if is_dir else want_files) and matcher(path.name):
                items.append(path)
            if is_dir and opts.recursive:
                items.extend(
                    Path(e.path)
                    for e in scan(
                        path,
                        matcher=matcher,
                        files=want_files,
                        dirs=want_dirs,
                        on_error=ctx.walk_error,
                    )
                )

        items = list({os.path.normcase(p): p for p in items}.values())
        plan: list[tuple[Path, Path]] = []
        for index, path in enumerate(items):
            name = new_name(path, index, rules, opts.scope)
            if not name or name in (".", "..") or _INVALID.search(name):
                ctx.report.error("rename", path, f"invalid new name {name!r}")
            elif name != path.name:
                plan.append((path, path.with_name(name)))

        self._apply(ctx, plan, opts.conflict)

    @staticmethod
    def _apply(ctx: Context, plan: list[tuple[Path, Path]], conflict: str) -> None:
        final = Rename._resolve(ctx, plan, conflict)
        sources = {os.path.normcase(src) for src, _ in final}

        # Deepest level first, so renaming a folder never invalidates a pending child
        # path. Within a level, names that are both a source and a target (swaps,
        # shifts) are parked under a temp name until their target has been vacated.
        levels: dict[int, list[tuple[Path, Path]]] = {}
        for src, dst in final:
            levels.setdefault(len(src.parts), []).append((src, dst))
        for depth in sorted(levels, reverse=True):
            parked: list[tuple[Path, Path, Path]] = []
            for src, dst in levels[depth]:
                key = os.path.normcase(dst)
                if key not in sources or key == os.path.normcase(src):
                    ctx.fs.move(src, dst, action="rename")
                    continue
                temp = src.with_name(f".mf-{uuid.uuid4().hex[:12]}.tmp")
                if not ctx.dry_run:
                    try:
                        os.rename(src, temp)
                    except OSError as exc:
                        ctx.report.error("rename", src, exc.strerror or str(exc))
                        continue
                    if ctx.journal:
                        ctx.journal.record("move", str(src), str(temp))
                parked.append((src, temp, dst))
            for src, temp, dst in parked:

                def finish(temp: Path = temp, dst: Path = dst) -> None:
                    if os.path.lexists(dst):
                        # os.rename would fail anyway on Windows; elsewhere it would overwrite.
                        raise FileExistsError(f"{dst.name} is still in the way")
                    os.rename(temp, dst)
                    if ctx.journal:
                        ctx.journal.record("move", str(temp), str(dst))

                if ctx.fs.apply("rename", src, finish, f"-> {dst}"):
                    continue
                # The occupant of the target did not move after all (locked, failed):
                # put this item back under its own name rather than leave a temp name.
                try:
                    os.rename(temp, src)
                except OSError:
                    ctx.report.error("rename", src, f"left under temporary name {temp.name}")
                else:
                    if ctx.journal:
                        ctx.journal.record("move", str(temp), str(src))

    @staticmethod
    def _resolve(
        ctx: Context, plan: list[tuple[Path, Path]], conflict: str
    ) -> list[tuple[Path, Path]]:
        """Settle name conflicts; returns the renames that will actually be attempted.

        A target occupied by another item counts as free only if that item is itself
        renamed away *in the final plan*. Dropping an entry (skip/error) can therefore
        invalidate entries that relied on it, so repeat until nothing more is dropped.
        """
        survivors = plan
        while True:
            vacated = {os.path.normcase(src) for src, _ in survivors}
            targets: set[str] = set()
            final: list[tuple[Path, Path]] = []
            dropped: list[tuple[Path, Path]] = []
            for src, dst in survivors:
                key = os.path.normcase(dst)
                case_only = key == os.path.normcase(src)
                taken = key in targets or (
                    not case_only and os.path.lexists(dst) and key not in vacated
                )
                if taken and conflict in ("skip", "error"):
                    dropped.append((src, dst))
                    continue
                if taken:
                    counter = 2
                    while True:
                        candidate = dst.with_name(f"{dst.stem} ({counter}){dst.suffix}")
                        key = os.path.normcase(candidate)
                        if key not in targets and (
                            not os.path.lexists(candidate) or key in vacated
                        ):
                            dst = candidate
                            break
                        counter += 1
                targets.add(key)
                final.append((src, dst))
            for src, dst in dropped:
                if conflict == "skip":
                    ctx.report.skip("rename", src, f"{dst.name} already exists")
                else:
                    ctx.report.error("rename", src, f"{dst.name} already exists")
            if not dropped:
                return final
            survivors = final
