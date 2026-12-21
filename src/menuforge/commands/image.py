"""Convert and resize images (requires Pillow)."""

import dataclasses
import os
from pathlib import Path
from typing import Any

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.util import replace_file, temp_sibling
from menuforge.core.walk import Matcher, iter_files
from menuforge.errors import CommandError, OptionError

FORMATS = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "webp": "WEBP", "bmp": "BMP",
           "gif": "GIF", "tiff": "TIFF", "ico": "ICO"}  # fmt: skip
INPUTS = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp", "*.gif", "*.tif", "*.tiff", "*.ico")


def _pillow() -> Any:
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise CommandError(
            "image conversion needs Pillow: uv tool install 'menuforge[images]'"
        ) from None
    return Image, ImageOps


@dataclasses.dataclass(slots=True)
class ConvertImageOptions:
    format: str = opt("", choices=("", *FORMATS), prompt=True, help="Target format (empty: keep)")
    width: int = opt(0, prompt=True, help="Maximum width in pixels (0: unchanged)")
    height: int = opt(0, prompt=True, help="Maximum height in pixels (0: unchanged)")
    scale: float = opt(0.0, help="Scale in percent instead of width/height")
    stretch: bool = opt(False, help="Ignore the aspect ratio and use width x height exactly")
    quality: int = opt(90, help="JPEG/WebP quality, 1-100")
    strip: bool = opt(False, help="Drop EXIF and other metadata")
    out: Path | None = opt(None, help="Output folder (default: next to each image)")
    suffix: str = opt("", help="Text appended to the output name, e.g. _small")
    conflict: str = opt("rename", choices=("rename", "overwrite", "skip", "error"))
    recursive: bool = opt(False, help="Include images in sub-folders of selected folders")


class ConvertImage(Command):
    name = "convert-image"
    title = "Convert / resize images..."
    description = "Convert images between formats and/or resize them."
    group = "Content"
    Options = ConvertImageOptions

    def run(self, ctx: Context, opts: ConvertImageOptions) -> None:
        if not (opts.format or opts.width or opts.height or opts.scale):
            raise OptionError("convert-image: give a format and/or a size")
        if not 1 <= opts.quality <= 100:
            raise OptionError("convert-image: quality must be between 1 and 100")
        image_mod, image_ops = _pillow()

        def convert(src: Path, dst: Path, fmt: str) -> None:
            with image_mod.open(src) as img:
                if getattr(img, "n_frames", 1) > 1:
                    # Saving would keep only the first frame of an animation.
                    raise OSError("animated or multi-page image: not supported, left unchanged")
                img = image_ops.exif_transpose(img)
                if opts.scale:
                    size = (
                        max(1, round(img.width * opts.scale / 100)),
                        max(1, round(img.height * opts.scale / 100)),
                    )
                    img = img.resize(size, image_mod.Resampling.LANCZOS)
                elif opts.width or opts.height:
                    if opts.stretch:
                        size = (opts.width or img.width, opts.height or img.height)
                        img = img.resize(size, image_mod.Resampling.LANCZOS)
                    else:
                        bounds = (opts.width or img.width, opts.height or img.height)
                        img.thumbnail(bounds, image_mod.Resampling.LANCZOS)
                if fmt in ("JPEG", "BMP") and img.mode not in ("RGB", "L"):
                    # No alpha channel in these formats: flatten onto white.
                    rgba = img.convert("RGBA")
                    flat = image_mod.new("RGB", rgba.size, "white")
                    flat.paste(rgba, mask=rgba.getchannel("A"))
                    img = flat
                params: dict[str, Any] = {}
                if fmt in ("JPEG", "WEBP"):
                    params["quality"] = opts.quality
                if not opts.strip and "exif" in img.info and fmt in ("JPEG", "WEBP", "PNG", "TIFF"):
                    params["exif"] = img.info["exif"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                img.save(dst, fmt, **params)

        def one(name: str) -> None:
            src = Path(name)
            ext = opts.format or src.suffix.lower().lstrip(".")
            fmt = FORMATS.get(ext if ext != "tif" else "tiff")
            if fmt is None:
                ctx.report.skip("skip", src, "not a supported image")
                return
            folder = ctx.resolve(opts.out) if opts.out else src.parent
            # The image itself is in the way when only its size changes: like any other
            # conflict, it is replaced only with --conflict overwrite.
            reserved = ctx.fs.reserve(folder / f"{src.stem}{opts.suffix}.{ext}", opts.conflict)
            if reserved is None:
                return
            dst = reserved
            in_place = os.path.normcase(dst) == os.path.normcase(src)

            def work() -> None:
                try:
                    if in_place:
                        temp = temp_sibling(src)
                        try:
                            convert(src, temp, fmt)
                            replace_file(temp, src)
                        finally:
                            temp.unlink(missing_ok=True)
                    else:
                        convert(src, dst, fmt)
                except (ValueError, SyntaxError, image_mod.DecompressionBombError) as exc:
                    raise OSError(str(exc)) from exc  # Pillow's decode errors

            ctx.fs.apply("convert", src, work, f"-> {dst.name}")

        matcher = Matcher(INPUTS)
        files = iter_files(
            ctx.selection, recursive=opts.recursive, matcher=matcher, on_error=ctx.walk_error
        )
        for _ in pmap(one, files, workers=ctx.workers, cancel=ctx.cancel):
            pass
