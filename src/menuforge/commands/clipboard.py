"""Clipboard commands: copy paths/names/content, append and save clipboard."""

import dataclasses
import datetime as dt
import os
from pathlib import Path

from menuforge.core import winapi
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.util import check_name, discard, read_text, temp_sibling
from menuforge.errors import CommandError, OptionError

FORMATS = ("path", "name", "stem", "parent", "unc", "url", "posix", "relative")


def format_path(path: Path, kind: str, base: Path) -> str:
    if kind == "name":
        return path.name
    if kind == "stem":
        return path.name if path.is_dir() else path.stem
    if kind == "parent":
        return str(path.parent)
    if kind == "unc":
        return winapi.unc_path(str(path))
    if kind == "url":
        return path.as_uri()
    if kind == "posix":
        return path.as_posix()
    if kind == "relative":
        try:
            return os.path.relpath(path, base)
        except ValueError:  # different drive: there is no relative form
            return str(path)
    return str(path)


@dataclasses.dataclass(slots=True)
class CopyPathOptions:
    format: str = opt("path", choices=FORMATS, help="What to copy for each item")
    separator: str = opt("\\n", help="Text between items (\\n, \\t and \\r\\n are understood)")
    quote: bool = opt(False, help='Wrap each item in "double quotes"')
    template: str = opt("", help="Custom line, e.g. '<a href=\"{url}\">{name}</a>'")


class CopyPath(Command):
    name = "copy-path"
    title = "Copy path"
    description = "Copy paths, names, UNC paths or file:// URLs of the selection."
    group = "Clipboard"
    accepts = Accepts(background=True)
    Options = CopyPathOptions

    def run(self, ctx: Context, opts: CopyPathOptions) -> None:
        separator = opts.separator.replace("\\r", "\r").replace("\\n", "\n").replace("\\t", "\t")
        lines = []
        for path in ctx.selection:
            if opts.template:
                try:
                    text = opts.template.format(
                        **{kind: format_path(path, kind, ctx.cwd) for kind in FORMATS},
                        ext=path.suffix,
                    )
                except (KeyError, IndexError, ValueError, AttributeError) as exc:
                    raise OptionError(f"copy-path: bad template: {exc!r}") from None
            else:
                text = format_path(path, opts.format, ctx.cwd)
            lines.append(f'"{text}"' if opts.quote else text)
        text = separator.join(lines)
        ctx.clipboard.set_text(text)
        ctx.report.data["text"] = text
        ctx.report.add("copy", f"{len(lines)} item(s)", "to clipboard")


@dataclasses.dataclass(slots=True)
class CopyContentOptions:
    encoding: str = opt("auto", help="Text encoding of the files")
    recursive: bool = opt(False, help="For folders, list sub-folders too")


class CopyContent(Command):
    name = "copy-content"
    title = "Copy content"
    description = "Copy the text of a file, or the list of names inside a folder."
    group = "Clipboard"
    Options = CopyContentOptions

    def run(self, ctx: Context, opts: CopyContentOptions) -> None:
        parts = []
        for path in ctx.selection:
            if path.is_dir():
                pattern = "**/*" if opts.recursive else "*"
                names = sorted(str(p.relative_to(path)) for p in path.glob(pattern))
                parts.append("\n".join(names))
                continue
            content = read_text(path, opts.encoding)
            if content is None:
                ctx.report.error("copy", path, "not a text file")
                continue
            parts.append(content[0])
        if parts:
            ctx.clipboard.set_text("\n".join(parts))
            ctx.report.add("copy", f"{len(parts)} item(s)", "content to clipboard")


@dataclasses.dataclass(slots=True)
class ClipAppendOptions:
    encoding: str = opt("auto", help="Encoding of the target file ('auto' keeps its own)")
    newline: bool = opt(True, help="Start on a new line if the file does not end with one")


class ClipAppend(Command):
    name = "clip-append"
    title = "Append clipboard"
    description = "Append the clipboard text to the end of the selected text files."
    group = "Clipboard"
    accepts = Accepts(dirs=False)
    Options = ClipAppendOptions

    def run(self, ctx: Context, opts: ClipAppendOptions) -> None:
        text = ctx.clipboard.get_text()
        if not text:
            raise CommandError("clip-append: the clipboard holds no text")
        for path in ctx.selection:
            existing = read_text(path, opts.encoding)
            if existing is None:
                ctx.report.error("append", path, "not a text file")
                continue
            content, encoding = existing
            addition = text
            if opts.newline and content and not content.endswith(("\n", "\r")):
                addition = ("\r\n" if "\r\n" in content else "\n") + addition
            # utf-8-sig / utf-16 would write a second BOM when appending.
            append_encoding = {"utf-8-sig": "utf-8"}.get(encoding, encoding)
            if encoding in ("utf-16", "utf-32"):
                big = (
                    path.read_bytes()[:2] == b"\xfe\xff" or path.read_bytes()[:4] == b"\0\0\xfe\xff"
                )
                append_encoding = f"{encoding}-{'be' if big else 'le'}"

            def append(
                path: Path = path, addition: str = addition, encoding: str = append_encoding
            ) -> None:
                # Encoded here so text this file's encoding cannot hold fails this file only.
                data = addition.encode(encoding)
                with open(path, "ab") as fh:
                    fh.write(data)

            ctx.fs.apply("append", path, append, f"{len(text)} character(s)")


@dataclasses.dataclass(slots=True)
class ClipSaveOptions:
    name: str = opt("", prompt=True, help="File name (default: clipboard-<timestamp>.txt/.png)")
    encoding: str = opt("utf-8", help="Encoding for text")


_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}


class ClipSave(Command):
    name = "clip-save"
    title = "Save clipboard here"
    description = "Create a file from the clipboard's text or image in the selected folder."
    group = "Clipboard"
    accepts = Accepts(files=False, background=True, max=1)
    Options = ClipSaveOptions

    @staticmethod
    def _image() -> object | None:
        try:
            from PIL import ImageGrab

            grabbed = ImageGrab.grabclipboard()
        except (ImportError, OSError, NotImplementedError):
            return None
        return grabbed if hasattr(grabbed, "save") else None

    def run(self, ctx: Context, opts: ClipSaveOptions) -> None:
        folder = ctx.selection[0]
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        text = ctx.clipboard.get_text()
        image = None if text else self._image()  # reading the clipboard changes nothing
        if not text and image is None:
            raise CommandError("clip-save: the clipboard holds no text or image")
        extension = ".txt" if text else ".png"
        name = opts.name.strip() or f"clipboard-{stamp}{extension}"
        check_name(name, "clip-save")
        if not Path(name).suffix:
            name += extension
        if text:
            try:
                data = text.encode(opts.encoding)
            except LookupError:
                raise OptionError(f"clip-save: unknown encoding {opts.encoding!r}") from None
            except UnicodeEncodeError:
                raise CommandError(
                    f"clip-save: the clipboard text cannot be written as {opts.encoding}; "
                    "use --encoding utf-8"
                ) from None
        elif Path(name).suffix.lower() not in _IMAGE_SUFFIXES:
            raise OptionError(
                f"clip-save: the clipboard holds an image; use one of "
                f"{', '.join(sorted(_IMAGE_SUFFIXES))} instead of {Path(name).suffix}"
            )
        target = ctx.fs.reserve(folder / name, "rename")
        if target is None:
            return
        if text:
            ctx.fs.write_bytes(target, data, action="save")
        else:
            from PIL import Image

            def save_image() -> None:
                temp = temp_sibling(target)
                try:
                    # The temporary name does not say which kind of image to write.
                    kind = Image.registered_extensions()[target.suffix.lower()]
                    image.save(temp, format=kind)  # type: ignore[attr-defined]
                    ctx.fs.place(temp, target)
                except (ValueError, KeyError) as exc:
                    raise OSError(f"cannot write this image: {exc}") from None
                finally:
                    discard(temp)

            ctx.fs.apply("save", target, save_image)
