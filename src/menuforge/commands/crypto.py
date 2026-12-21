"""Password-based file encryption (AES-256-GCM, scrypt key derivation).

File format (all integers big-endian)::

    magic "MFENC1" | salt (16) | nonce prefix (7) | chunk size (4) | chunks...

Each chunk is AES-GCM(plaintext[<= chunk size]) with nonce = prefix | counter (4)
| last-flag (1). Binding the counter and the last-chunk flag into the nonce
makes reordering, dropping or truncating chunks an authentication failure.
"""

import dataclasses
import os
import struct
from pathlib import Path
from typing import Any

from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.util import temp_sibling
from menuforge.errors import CommandError, OptionError

MAGIC = b"MFENC1"
SUFFIX = ".mfenc"
_CHUNK = 1 << 20
_TAG = 16
_SCRYPT_N = 1 << 15


def _aesgcm(password: str, salt: bytes) -> Any:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError:
        raise CommandError(
            "encryption needs the 'cryptography' package: uv tool install 'menuforge[crypto]'"
        ) from None
    key = Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=8, p=1).derive(password.encode("utf-8"))
    return AESGCM(key)


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    return prefix + struct.pack(">IB", counter, 1 if last else 0)


def encrypt_file(src: Path, dst: Path, password: str) -> None:
    salt, prefix = os.urandom(16), os.urandom(7)
    cipher = _aesgcm(password, salt)
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(MAGIC + salt + prefix + struct.pack(">I", _CHUNK))
        counter = 0
        chunk = fin.read(_CHUNK)
        while True:
            following = fin.read(_CHUNK)
            last = not following
            fout.write(cipher.encrypt(_nonce(prefix, counter, last), chunk, None))
            if last:
                break
            chunk, counter = following, counter + 1


def decrypt_file(src: Path, dst: Path, password: str) -> None:
    from cryptography.exceptions import InvalidTag

    with open(src, "rb") as fin:
        header = fin.read(len(MAGIC) + 16 + 7 + 4)
        if len(header) != len(MAGIC) + 27 or not header.startswith(MAGIC):
            raise OSError("not a MenuForge encrypted file")
        salt, prefix = header[6:22], header[22:29]
        (size,) = struct.unpack(">I", header[29:33])
        if not 0 < size <= 64 << 20:
            raise OSError("corrupt header")
        cipher = _aesgcm(password, salt)
        with open(dst, "wb") as fout:
            counter = 0
            block = fin.read(size + _TAG)
            while True:
                following = fin.read(size + _TAG)
                last = not following
                try:
                    fout.write(cipher.decrypt(_nonce(prefix, counter, last), block, None))
                except InvalidTag:
                    raise OSError("wrong password, or the file is corrupt") from None
                if last:
                    break
                block, counter = following, counter + 1


@dataclasses.dataclass(slots=True)
class CryptoOptions:
    password: str = opt("", secret=True, help="Password (asked for when omitted)")
    password_env: str = opt("", help="Read the password from this environment variable")
    delete_original: bool = opt(False, help="Delete the input file after success")
    conflict: str = opt("rename", choices=("rename", "overwrite", "skip", "error"))


class _Crypto(Command):
    group = "Content"
    accepts = Accepts(dirs=False)
    Options = CryptoOptions
    confirm_password = False

    def target(self, path: Path) -> Path:
        raise NotImplementedError

    def transform(self, src: Path, dst: Path, password: str) -> None:
        raise NotImplementedError

    def _password(self, ctx: Context, opts: CryptoOptions) -> str:
        if opts.password_env:
            password = os.environ.get(opts.password_env, "")
            if not password:
                raise OptionError(f"{self.name}: environment variable {opts.password_env} is empty")
            return password
        password = opts.password or ctx.prompter.input("Password", secret=True)
        if not password:
            raise OptionError(f"{self.name}: a password is required")
        typed = self.confirm_password and not opts.password and ctx.prompter.interactive
        if typed and ctx.prompter.input("Repeat password", secret=True) != password:
            raise OptionError(f"{self.name}: passwords do not match")
        return password

    def run(self, ctx: Context, opts: CryptoOptions) -> None:
        password = "" if ctx.dry_run else self._password(ctx, opts)
        for src in ctx.selection:
            dst = ctx.fs.reserve(self.target(src), opts.conflict)
            if dst is None:
                continue

            def work(src: Path = src, dst: Path = dst) -> None:
                temp = temp_sibling(dst)
                try:
                    self.transform(src, temp, password)
                    ctx.fs.place(temp, dst)
                finally:
                    temp.unlink(missing_ok=True)

            if ctx.fs.apply(self.name, src, work, f"-> {dst.name}") and opts.delete_original:
                ctx.fs.delete(src)


class Encrypt(_Crypto):
    name = "encrypt"
    title = "Encrypt..."
    description = "Encrypt files with a password (AES-256-GCM)."
    confirm_password = True

    def target(self, path: Path) -> Path:
        return path.with_name(path.name + SUFFIX)

    def transform(self, src: Path, dst: Path, password: str) -> None:
        encrypt_file(src, dst, password)


class Decrypt(_Crypto):
    name = "decrypt"
    title = "Decrypt..."
    description = "Decrypt files produced by the encrypt command."
    accepts = Accepts(dirs=False, extensions=(SUFFIX,))

    def target(self, path: Path) -> Path:
        return path.with_name(path.name[: -len(SUFFIX)])

    def transform(self, src: Path, dst: Path, password: str) -> None:
        decrypt_file(src, dst, password)
