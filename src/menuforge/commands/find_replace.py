"""Find (and optionally replace) text across files."""

import codecs
import dataclasses
import re
from pathlib import Path

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import (
    check_unchanged,
    copy_file,
    detect_encoding,
    parse_size,
    replace_file,
    stamp_of,
    temp_sibling,
)
from menuforge.core.walk import Matcher, iter_files
from menuforge.errors import OptionError


@dataclasses.dataclass(slots=True)
class FindReplaceOptions:
    find: str = opt(prompt=True, help="Text or regular expression to find")
    replace: str | None = opt(None, prompt=True, help="Replacement (leave empty to only search)")
    delete_matches: bool = opt(False, help="Replace every match with nothing")
    regex: bool = opt(False, prompt=True, help="Treat 'find' as a regular expression")
    ignore_case: bool = opt(False, prompt=True, help="Case-insensitive match")
    whole_word: bool = opt(False, help="Match whole words only")
    include: list[str] = opt(factory=list, help="Only files matching these globs")
    exclude: list[str] = opt(factory=list, help="Skip files and folders matching these globs")
    recursive: bool = opt(True, help="Search sub-folders of selected folders")
    encoding: str = opt("auto", help="File encoding, or 'auto' to detect (BOM, UTF-8, cp1252)")
    backup: bool = opt(
        False, help="Keep the original as <name>.bak (existing .bak files are left alone)"
    )
    max_size: str = opt("64MB", help="Skip files larger than this")


class FindReplace(Command):
    name = "find-replace"
    title = "Find and replace..."
    description = "Search text in the selected files and folders, optionally replacing it."
    group = "Content"
    destructive = True
    Options = FindReplaceOptions

    def run(self, ctx: Context, opts: FindReplaceOptions) -> None:
        if not opts.find:
            raise OptionError("find-replace: nothing to search for")
        source = opts.find if opts.regex else re.escape(opts.find)
        if opts.whole_word:
            source = rf"\b(?:{source})\b"
        flags = re.MULTILINE | (re.IGNORECASE if opts.ignore_case else 0)
        try:
            pattern = re.compile(source, flags)
        except re.error as exc:
            raise OptionError(f"find-replace: invalid regular expression: {exc}") from None
        limit = parse_size(opts.max_size)
        if opts.delete_matches and opts.replace:
            raise OptionError("find-replace: give either --replace or --delete-matches")
        replacement = "" if opts.delete_matches else opts.replace
        if replacement is not None and not opts.regex:
            replacement = replacement.replace("\\", "\\\\")
        if replacement is not None:
            try:
                pattern.sub(replacement, "")
            except (re.error, IndexError) as exc:
                raise OptionError(f"find-replace: bad replacement: {exc}") from None
        total = 0

        def one(name: str) -> int:
            path = Path(name)
            try:
                before = stamp_of(path)
                if before[0] > limit:
                    ctx.report.skip("skip", path, "larger than max size")
                    return 0
                data = path.read_bytes()
            except OSError as exc:
                ctx.report.error("read", path, exc.strerror or str(exc))
                return 0
            encoding = detect_encoding(data) if opts.encoding == "auto" else opts.encoding
            if encoding is None:
                return 0  # binary
            try:
                text = data.decode(encoding)
            except (UnicodeDecodeError, LookupError):
                ctx.report.skip("skip", path, f"not valid {encoding}")
                return 0
            # Match against "\n" line ends so that "$" and a typed line break work in
            # CRLF files; the original line ends are restored before writing.
            crlf = "\r\n" in text and text.count("\r\n") == text.count("\n") == text.count("\r")
            if crlf:
                text = text.replace("\r\n", "\n")
            if replacement is None:
                count = sum(1 for _ in pattern.finditer(text))
                if count:
                    ctx.report.info("found", path, f"{count} match(es)")
                return count
            new_text, count = pattern.subn(replacement, text)
            if not count or new_text == text:
                return 0
            if crlf:
                new_text = new_text.replace("\n", "\r\n")
            backup = None
            if opts.backup:
                # Never replace an earlier backup: it may be the only pristine copy.
                backup = ctx.fs.reserve(path.with_name(path.name + ".bak"), "rename")

            def write() -> None:
                if backup is not None:
                    copy_file(path, backup, replace=False)
                if encoding in ("utf-16", "utf-32"):
                    # These codecs pick a byte order and emit a BOM themselves; keep
                    # the file's own byte order, and its BOM only if it had one.
                    boms = (
                        (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
                        if encoding == "utf-16"
                        else (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)
                    )
                    big = data.startswith(boms[1])
                    bom = boms[1] if big else boms[0] if data.startswith(boms[0]) else b""
                    payload = bom + new_text.encode(f"{encoding}-{'be' if big else 'le'}")
                else:
                    payload = new_text.encode(encoding)
                temp = temp_sibling(path)
                try:
                    temp.write_bytes(payload)
                    check_unchanged(path, before)  # an edit made since we read it
                    replace_file(temp, path)
                finally:
                    temp.unlink(missing_ok=True)

            ctx.fs.apply("replace", path, write, f"{count} replacement(s)")
            return count

        exclude = [*opts.exclude, "*.bak"] if opts.backup else opts.exclude
        matcher = Matcher(opts.include, exclude)
        files = iter_files(
            ctx.selection, recursive=opts.recursive, matcher=matcher, on_error=ctx.walk_error
        )
        for count in pmap(one, files, workers=ctx.workers, cancel=ctx.cancel):
            total += count
        ctx.report.data["matches"] = total
