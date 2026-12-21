"""Compose an e-mail with the selection attached.

Builds a draft message (.eml with ``X-Unsent: 1``) and opens it in the default
mail program, which avoids MAPI and works without any mail-specific API. Mail
clients that do not open .eml drafts (web mail) can import the file instead.
"""

import dataclasses
import mimetypes
import os
import tempfile
import zipfile
from email.message import EmailMessage
from pathlib import Path

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.util import human_size, parse_size, relative_to
from menuforge.core.walk import scan
from menuforge.errors import CommandError


def zip_folder(folder: Path) -> bytes:
    with tempfile.SpooledTemporaryFile(max_size=32 << 20) as buffer:
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for entry in scan(folder, dirs=True):
                # Folders are implied by their files; only empty ones need an entry.
                if entry.is_dir(follow_symlinks=False) and os.listdir(entry.path):
                    continue
                archive.write(entry.path, relative_to(entry.path, folder.parent))
        buffer.seek(0)
        return buffer.read()


def build_message(
    paths: list[Path], to: list[str], cc: list[str], subject: str, body: str
) -> EmailMessage:
    message = EmailMessage()
    message["X-Unsent"] = "1"
    if to:
        message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject or ", ".join(p.name for p in paths[:3])
    message.set_content(body)
    for path in paths:
        if path.is_dir():
            data, name, mime = zip_folder(path), path.name + ".zip", "application/zip"
        else:
            data, name = path.read_bytes(), path.name
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        maintype, _, subtype = mime.partition("/")
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return message


@dataclasses.dataclass(slots=True)
class MailOptions:
    to: list[str] = opt(factory=list, help="Recipients")
    cc: list[str] = opt(factory=list, help="Copy recipients")
    subject: str = opt("", help="Subject (default: the file names)")
    body: str = opt("", help="Message text")
    max_size: str = opt("25MB", help="Refuse when attachments exceed this")
    out: Path | None = opt(None, help="Write the draft here instead of opening it")


class Mail(Command):
    name = "mail"
    title = "Send by e-mail"
    description = "Open a new e-mail draft with the selection attached (folders are zipped)."
    group = "Launch"
    Options = MailOptions

    def run(self, ctx: Context, opts: MailOptions) -> None:
        limit = parse_size(opts.max_size)
        total = 0
        try:
            for path in ctx.selection:
                if path.is_dir():
                    total += sum(e.stat().st_size for e in scan(path, on_error=ctx.walk_error))
                else:
                    total += path.stat().st_size
        except OSError as exc:
            raise CommandError(f"mail: cannot read the attachments: {exc}") from None
        if total > limit:
            raise CommandError(
                f"mail: attachments total {human_size(total)}, over the {opts.max_size} limit"
            )

        out = ctx.fs.reserve(ctx.resolve(opts.out), "rename") if opts.out else None

        def compose() -> None:
            message = build_message(ctx.selection, opts.to, opts.cc, opts.subject, opts.body)
            if out:
                out.parent.mkdir(parents=True, exist_ok=True)
                with open(out, "xb") as fh:  # never replaces
                    fh.write(bytes(message))
                return
            fd, name = tempfile.mkstemp(prefix="menuforge-", suffix=".eml")
            with os.fdopen(fd, "wb") as fh:
                fh.write(bytes(message))
            os.startfile(name)  # type: ignore[attr-defined,unused-ignore]  # noqa: S606

        ctx.fs.apply("mail", f"{len(ctx.selection)} item(s)", compose, human_size(total))
