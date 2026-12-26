"""Commands that make a value and put it on the clipboard. They need no selection."""

import dataclasses
import datetime as dt
import secrets
import string
import uuid
from abc import abstractmethod
from typing import Any, ClassVar

from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import NoOptions, opt
from menuforge.errors import OptionError

# Without quotes, backslash, brackets and the like, which often need escaping.
_SYMBOLS = "!#$%&*+-=?@_"


class Quick(Command):
    """Base of the small actions that need no selection and leave text on the clipboard."""

    group = "Quick"
    accepts = Accepts(files=False, dirs=False, background=True, min=0)

    def check_selection(self, ctx: Context) -> None:
        """What was clicked does not matter, so an entry may be shown anywhere."""

    def deliver(self, ctx: Context, value: str, shown: str, *, private: bool) -> bool:
        """Put ``value`` on the clipboard; ``shown`` is what the report may say about it."""
        token = ""

        def put() -> None:
            nonlocal token
            if private:
                token = ctx.clipboard.set_secret(value)
            else:
                ctx.clipboard.set_text(value)

        if not ctx.fs.apply("copy", shown, put, "to clipboard"):
            return False
        if private and (seconds := ctx.settings.clear_secrets_after):
            ctx.fs.apply(
                "clear",
                self.title,
                lambda: ctx.clipboard.forget(token, seconds),
                f"from the clipboard in {seconds} s",
            )
        return True


class Generate(Quick):
    """Base: subclasses say what to make; this delivers it."""

    #: Never shown, reported or logged, and kept out of the clipboard history.
    private: ClassVar[bool] = False
    #: The command line may write it to the terminal instead (--print).
    printable: ClassVar[bool] = False

    @abstractmethod
    def make(self, opts: Any) -> str: ...

    def validate(self, opts: Any) -> None:
        """Raise OptionError for values that make no sense."""

    def run(self, ctx: Context, opts: Any) -> None:
        self.validate(opts)
        value = self.make(opts)
        hide = self.private or ctx.dry_run  # a dry run's value is not the one a real run makes
        done = self.deliver(ctx, value, self.title if hide else value, private=self.private)
        if done and not hide:
            ctx.report.data["text"] = value


class Uuid(Generate):
    name = "uuid"
    title = "UUID"
    description = "Copy a new random UUID (version 4)."
    printable = True
    Options = NoOptions

    def make(self, opts: NoOptions) -> str:
        return str(uuid.uuid4())


class Timestamp(Generate):
    name = "timestamp"
    title = "Timestamp"
    description = "Copy the current time in UTC, e.g. 2026-12-22T11:22:35Z."
    printable = True
    Options = NoOptions

    def make(self, opts: NoOptions) -> str:
        return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclasses.dataclass(slots=True)
class SecretOptions:
    bytes: int = opt(32, help="Random bytes, 16 to 1024 (32 = 256 bits)")
    format: str = opt("hex", choices=("hex", "url"), help="hex digits, or URL-safe Base64")


class Secret(Generate):
    name = "secret"
    title = "Secret"
    description = "Copy a random secret for tokens and keys; it is not shown."
    private = True
    Options = SecretOptions

    def validate(self, opts: SecretOptions) -> None:
        if not 16 <= opts.bytes <= 1024:
            raise OptionError("secret: bytes must be between 16 and 1024")

    def make(self, opts: SecretOptions) -> str:
        if opts.format == "url":
            return secrets.token_urlsafe(opts.bytes)
        return secrets.token_hex(opts.bytes)


@dataclasses.dataclass(slots=True)
class TokenHexOptions:
    bytes: int | None = opt(
        None, help="Random bytes, 1 to 1024; each makes 2 characters (default: the setting)"
    )


class TokenHex(Generate):
    """Python's ``secrets.token_hex(n)``. Unlike ``secret`` it may be short, for a suffix or an id,
    but nobody knows what it is used for, so it is handled as a secret all the same."""

    name = "token-hex"
    title = "Token (hex)"
    description = "Copy random hex digits, 8 bytes unless set otherwise; they are not shown."
    private = True
    printable = True
    Options = TokenHexOptions

    def run(self, ctx: Context, opts: TokenHexOptions) -> None:
        if opts.bytes is None:
            opts = TokenHexOptions(ctx.settings.token_bytes)
        super().run(ctx, opts)

    def validate(self, opts: TokenHexOptions) -> None:
        if opts.bytes is None or not 1 <= opts.bytes <= 1024:
            raise OptionError("token-hex: bytes must be between 1 and 1024")

    def make(self, opts: TokenHexOptions) -> str:
        return secrets.token_hex(opts.bytes)


@dataclasses.dataclass(slots=True)
class PasswordOptions:
    length: int = opt(20, help="Number of characters, 12 to 256")
    symbols: bool = opt(True, help=f"Also use symbols ({_SYMBOLS})")


class Password(Generate):
    name = "password"
    title = "Password"
    description = "Copy a random password; it is not shown."
    private = True
    Options = PasswordOptions

    def validate(self, opts: PasswordOptions) -> None:
        if not 12 <= opts.length <= 256:
            raise OptionError("password: length must be between 12 and 256")

    def make(self, opts: PasswordOptions) -> str:
        kinds = [string.ascii_lowercase, string.ascii_uppercase, string.digits]
        if opts.symbols:
            kinds.append(_SYMBOLS)
        alphabet = "".join(kinds)
        while True:
            # Draw again rather than patch in what is missing: that would make some
            # passwords likelier than others.
            value = "".join(secrets.choice(alphabet) for _ in range(opts.length))
            if all(any(c in kind for c in value) for kind in kinds):
                return value
