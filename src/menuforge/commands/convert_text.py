"""clip-convert: change the text on the clipboard in place."""

import base64
import binascii
import dataclasses
import hashlib
import json
import re
from collections.abc import Callable
from typing import NoReturn
from urllib.parse import quote, unquote

from menuforge.commands.generate import Quick
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.errors import CommandError

_JSON_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{}:,]|[^\s\[\]{}:,"]+', re.DOTALL)


def _not_json(name: str) -> NoReturn:
    raise ValueError(f"{name} is not allowed in JSON")


def _json_tokens(text: str) -> list[str]:
    """Checked, but kept as written: going through Python values would change numbers
    such as 1.10 and drop repeated keys."""
    text = text.removeprefix("\ufeff")
    json.loads(text, parse_int=str, parse_float=str, parse_constant=_not_json)
    return _JSON_TOKEN.findall(text)


def json_format(text: str) -> str:
    out: list[str] = []
    depth, parts = 0, _json_tokens(text)
    for at, part in enumerate(parts):
        if part in ("{", "["):
            if parts[at + 1] in ("}", "]"):
                out.append(part)
                continue
            depth += 1
            out.append(part + "\n" + "  " * depth)
        elif part in ("}", "]"):
            if parts[at - 1] not in ("{", "["):
                depth -= 1
                out.append("\n" + "  " * depth)
            out.append(part)
        elif part == ",":
            out.append(",\n" + "  " * depth)
        else:
            out.append(": " if part == ":" else part)
    return "".join(out)


def json_minify(text: str) -> str:
    return "".join(_json_tokens(text))


def base64_decode(text: str) -> str:
    """Either alphabet, with or without padding and line breaks."""
    compact = "".join(text.split()).replace("-", "+").replace("_", "/").rstrip("=")
    data = base64.b64decode(compact + "=" * (-len(compact) % 4), validate=True)
    return data.decode("utf-8")


CONVERSIONS: dict[str, tuple[Callable[[str], str], str]] = {
    # name: (function, what the clipboard has to hold)
    "json-format": (json_format, "valid JSON"),
    "json-minify": (json_minify, "valid JSON"),
    "base64-encode": (lambda text: base64.b64encode(text.encode()).decode(), "valid text"),
    "base64-decode": (base64_decode, "Base64 of a text"),
    "url-encode": (lambda text: quote(text, safe=""), "valid text"),
    "url-decode": (lambda text: unquote(text, errors="strict"), "URL-encoded text"),
    "plain": (lambda text: text, "text"),
    "sha256": (lambda text: hashlib.sha256(text.encode()).hexdigest(), "valid text"),
}


@dataclasses.dataclass(slots=True)
class ConvertTextOptions:
    to: str = opt(
        "plain",
        choices=tuple(CONVERSIONS),
        help="What to make of the copied text; plain only removes the formatting",
    )


class ConvertText(Quick):
    name = "clip-convert"
    title = "Convert copied text"
    description = "Replace the text on the clipboard: JSON, Base64, URL encoding, SHA-256, plain."
    Options = ConvertTextOptions

    def run(self, ctx: Context, opts: ConvertTextOptions) -> None:
        text = ctx.clipboard.get_text()
        if not text:
            raise CommandError("clip-convert: the clipboard holds no text")
        convert, needs = CONVERSIONS[opts.to]
        try:
            value = convert(text)
        except json.JSONDecodeError as exc:
            where = f"{exc.msg}, line {exc.lineno} column {exc.colno}"
            raise CommandError(
                f"The copied text is not {needs} ({where}). The clipboard was not changed."
            ) from None
        except (ValueError, binascii.Error, RecursionError):
            # Not the reason itself: it can quote the text, which may be a secret.
            raise CommandError(
                f"The copied text is not {needs}. The clipboard was not changed."
            ) from None
        # What is made from a secret is one too.
        self.deliver(
            ctx,
            value,
            f"{opts.to}: {len(text)} -> {len(value)} characters",
            private=ctx.clipboard.is_private(),
        )
