"""Compute and verify checksums."""

import dataclasses
import hashlib
import re
import zlib
from pathlib import Path

from menuforge.core.command import Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.walk import Matcher, iter_files
from menuforge.errors import OptionError

ALGORITHMS = ("sha256", "sha1", "md5", "sha512", "sha3_256", "blake2b", "crc32")
_LINE = re.compile(r"^(?P<hash>[0-9a-fA-F]{8,})\s+[* ]?(?P<name>.+?)\s*$")
_BUFFER = 1 << 20


def hash_file(path: str | Path, algorithm: str) -> str:
    with open(path, "rb", buffering=0) as fh:
        if algorithm == "crc32":
            crc = 0
            while chunk := fh.read(_BUFFER):
                crc = zlib.crc32(chunk, crc)
            return f"{crc:08x}"
        return hashlib.file_digest(fh, algorithm).hexdigest()


_BSD_LINE = re.compile(
    r"^(?P<algo>[A-Za-z0-9_-]+)\s*\((?P<name>.+)\)\s*=\s*(?P<hash>[0-9a-fA-F]{8,})\s*$"
)
_DIGEST_CHARS = {8: "crc32", 32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}


def digest_chars(algorithm: str) -> int:
    return 8 if algorithm == "crc32" else hashlib.new(algorithm).digest_size * 2


def algorithm_for(path: Path, default: str, digest: str = "") -> str:
    """Algorithm of a checksum list: its extension, else what fits the digest length."""
    ext = path.suffix.lower().lstrip(".")
    if ext in ALGORITHMS:
        return ext
    if digest and len(digest) != digest_chars(default):
        return _DIGEST_CHARS.get(len(digest), default)
    return default


@dataclasses.dataclass(slots=True)
class ChecksumOptions:
    algorithm: str = opt("sha256", choices=ALGORITHMS, help="Hash algorithm")
    verify: str = opt("", help="Expected hash to compare a single file against")
    check: bool = opt(False, help="Treat selected files as checksum lists and verify them")
    write: bool = opt(False, help="Write <file>.<algorithm> next to each file")
    manifest: Path | None = opt(None, help="Write all hashes to this one file instead")
    clipboard: bool = opt(False, help="Copy the result to the clipboard")
    recursive: bool = opt(True, help="Include files in sub-folders of selected folders")
    include: list[str] = opt(factory=list)
    exclude: list[str] = opt(factory=list)


class Checksum(Command):
    name = "checksum"
    title = "Checksum..."
    description = "Calculate checksums, or verify files against a hash or a checksum list."
    group = "Content"
    informational = True
    Options = ChecksumOptions

    def run(self, ctx: Context, opts: ChecksumOptions) -> None:
        if opts.check:
            self._check(ctx, opts)
            return
        manifest = ctx.resolve(opts.manifest) if opts.manifest else None
        # Never hash our own output: a second run would otherwise list the manifest
        # inside itself (with a stale hash) or write name.sha256.sha256.
        own: list[str] = []
        if manifest is not None:
            own.append(manifest.name)
        elif opts.write:
            own.append(f"*.{opts.algorithm}")
        matcher = Matcher(opts.include, [*opts.exclude, *own])
        files = iter_files(
            ctx.selection, recursive=opts.recursive, matcher=matcher, on_error=ctx.walk_error
        )

        def one(name: str) -> tuple[str, str | None]:
            try:
                return name, hash_file(name, opts.algorithm)
            except OSError as exc:
                ctx.report.error("hash", name, exc.strerror or str(exc))
                return name, None

        results = dict(pmap(one, files, workers=ctx.workers, cancel=ctx.cancel))
        hashes = {name: digest for name, digest in sorted(results.items()) if digest}
        ctx.report.data["algorithm"] = opts.algorithm
        ctx.report.data["hashes"] = hashes

        if opts.verify:
            if len(hashes) != 1:
                raise OptionError("checksum: --verify compares exactly one file")
            (name, digest), expected = next(iter(hashes.items())), opts.verify.strip().lower()
            if digest == expected:
                ctx.report.add("verify", name, f"{opts.algorithm} matches")
            else:
                ctx.report.error("verify", name, f"MISMATCH: got {digest}, expected {expected}")
            return

        for name, digest in hashes.items():
            ctx.report.info(opts.algorithm, name, digest)
        if manifest is not None:
            base = manifest.parent
            lines = []
            for name, digest in hashes.items():
                path = Path(name)
                rel = path.relative_to(base) if path.is_relative_to(base) else path
                lines.append(f"{digest} *{rel.as_posix()}\n")
            ctx.fs.write_bytes(manifest, "".join(lines).encode("utf-8"))
        elif opts.write:
            for name, digest in hashes.items():
                path = Path(name)
                sidecar = path.with_name(f"{path.name}.{opts.algorithm}")
                ctx.fs.write_bytes(sidecar, f"{digest} *{path.name}\n".encode())
        if opts.clipboard and hashes:
            if len(hashes) == 1:
                text = next(iter(hashes.values()))
            else:
                text = "\n".join(f"{d} *{n}" for n, d in hashes.items())
            ctx.clipboard.set_text(text)

    @staticmethod
    def _check(ctx: Context, opts: ChecksumOptions) -> None:
        jobs: list[tuple[Path, str, str]] = []
        for listing in ctx.selection:
            if listing.is_dir():
                raise OptionError("checksum: --check expects checksum list files, not folders")
            try:
                lines = listing.read_text("utf-8-sig", errors="replace").splitlines()
            except OSError as exc:
                ctx.report.error("read", listing, exc.strerror or str(exc))
                continue
            for line in lines:
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                digest = ""
                if bsd := _BSD_LINE.match(line.strip()):  # "SHA256 (name) = hash"
                    named = bsd.group("algo").lower().replace("-", "_")
                    if named.replace("_", "") in ("sha3256",):
                        named = "sha3_256"
                    algorithm = named if named in ALGORITHMS else ""
                    name, digest = bsd.group("name"), bsd.group("hash").lower()
                elif match := _LINE.match(line):
                    name, digest = match.group("name"), match.group("hash").lower()
                    algorithm = algorithm_for(listing, opts.algorithm, digest)
                else:
                    algorithm = ""
                if not algorithm or not digest:
                    ctx.report.error("parse", listing, f"unrecognised line: {line[:60]}")
                    continue
                jobs.append((listing.parent / name, digest, algorithm))

        def one(job: tuple[Path, str, str]) -> None:
            path, expected, algorithm = job
            try:
                actual = hash_file(path, algorithm)
            except OSError as exc:
                ctx.report.error("verify", path, exc.strerror or str(exc))
                return
            if actual == expected:
                ctx.report.add("verify", path, "OK")
            else:
                ctx.report.error("verify", path, f"MISMATCH: got {actual}")

        for _ in pmap(one, jobs, workers=ctx.workers, cancel=ctx.cancel):
            pass
