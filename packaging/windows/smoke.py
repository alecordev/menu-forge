"""Check a built menuforge.exe: run real commands on files in a temp folder.

Usage:  python smoke.py path\\to\\menuforge.exe|--source [--extras]

--extras also checks image conversion and encryption (builds without -Lean).

--source instead of a program runs MenuForge from the source, with the Python that runs this.
That is quick, and finds out before a build whether this script still fits the program.

Everything happens inside a temporary folder that is also MENUFORGE_HOME, so the
build under test never sees the real configuration or user files. `shell plan` only
prints. `doctor` and `uninstall --dry-run` read the real per-user registry and Send To folder, which
prove the registry code works in the built program; nothing is written or removed.
"""

import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def tiny_png() -> bytes:
    """A 2x2 red PNG, written by hand so this script needs nothing but Python."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + b"\xff\x00\x00" * 2 for _ in range(2))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def main() -> int:
    source = sys.argv[1] == "--source"
    exe = Path(sys.executable if source else sys.argv[1]).resolve()
    program = [sys.executable, "-P", "-m", "menuforge"] if source else [str(exe)]
    extras = "--extras" in sys.argv[2:]
    with tempfile.TemporaryDirectory(prefix="menuforge-smoke-") as tmp:
        home, work = Path(tmp) / "home", Path(tmp) / "work"
        home.mkdir()
        (work / "folder").mkdir(parents=True)
        (work / "a.txt").write_bytes(b"alpha\n")
        (work / "folder" / "b.txt").write_bytes(b"beta\n")
        (work / "data.json").write_bytes(b'[{"id": 1, "who": {"name": "One"}}]')
        env = {**os.environ, "MENUFORGE_HOME": str(home)}

        def run(*args: str) -> str:
            done = subprocess.run(
                [*program, *args], cwd=work, env=env, capture_output=True, text=True, timeout=120
            )
            if done.returncode != 0:
                raise SystemExit(
                    f"FAILED {args}: exit {done.returncode}\n{done.stdout}{done.stderr}"
                )
            return done.stdout

        assert "MenuForge" in run("--version")
        if not source and (exe.parent / "_internal").is_dir():
            # A folder build: the licences must be with it.
            texts = exe.parent / "_internal" / "licenses"
            wanted = {"MenuForge", "Python"} | (
                {"pillow", "cryptography", "cffi"} if extras else set()
            )
            held = {p.parent.name for p in texts.rglob("*") if p.is_file() and p.stat().st_size}
            assert wanted <= held, f"licences missing: {wanted - held}"
        listed = {c["name"] for c in json.loads(run("commands", "--json"))}
        assert {"rename", "zip", "extract", "json-to-csv", "checksum", "sync"} <= listed, listed
        with ThreadPoolExecutor(8) as pool:  # every command module imports and builds its options
            helps = pool.map(lambda name: run(name, "--help"), sorted(listed))
            assert all("usage:" in text for text in helps)
        assert "OK:" in run("config", "validate")  # the bundled default.toml is readable
        assert "copy-path" in run("config", "list")
        assert "take-ownership" in run("config", "default", "--full")
        plan = run("shell", "plan")
        assert ("pythonw.exe" if source else "menuforgew.exe") in plan and "--entry" in plan, (
            "the menu must start the windowless program"
        )

        run("zip", "a.txt", "folder", "--name", "bundle")
        run("extract", "bundle.zip", "--out", "out")
        assert (work / "out" / "bundle" / "folder" / "b.txt").read_bytes() == b"beta\n"
        run("gzip", "a.txt")
        run("split", "a.txt", "--parts", "2")
        run("join", "a.txt.001", "--out", "joined.txt")
        assert (work / "joined.txt").read_bytes() == b"alpha\n"
        run("json-to-csv", "data.json")
        run("csv-to-json", "data.csv", "--nested")
        assert json.loads((work / "data (2).json").read_text("utf-8")) == [
            {"id": 1, "who": {"name": "One"}}
        ]
        sums = json.loads(run("checksum", "a.txt", "--algorithm", "sha256", "--json"))
        assert sums["summary"], sums
        run("rename", "a.txt", "--rules", "prefix:x_", "--dry-run")
        run("find-replace", "folder", "--find", "beta", "--dry-run")
        run("sync", "folder", "--to", "copy")
        assert (work / "copy" / "b.txt").read_bytes() == b"beta\n"
        run("config", "disable", "zip")  # takes the settings lock
        assert "OFF  zip" in run("config", "list")
        assert "UUID" in run("hotkeys", "list")  # only lists; the keys are not set up
        for name in ("uuid", "secret", "token-hex", "password", "timestamp", "settings"):
            run(name, "--dry-run")  # without it, the real clipboard would be replaced
        assert "MenuForge.Quick" in plan, "the second menu"
        run("undo", "--list")
        # Reads the real registry and Send To folder, so what it finds depends on this PC:
        # what counts is that every check ran.
        doctor = subprocess.run(
            [*program, "doctor", "--json", str(work)],
            cwd=work, env=env, capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        assert doctor.returncode in (0, 1), doctor.stderr
        found = json.loads(doctor.stdout)
        assert {"config", "menu", "hotkeys", "backups", "leftovers"} <= {
            f["area"] for f in found
        }, found
        assert not any("could not be checked" in f["text"] for f in found), found
        (work / "folder" / "junk.tmp").write_bytes(b"x")
        refused = subprocess.run(
            [*program, "delete-pattern", "folder", "--patterns", "*.tmp"],
            cwd=work, env=env, capture_output=True, text=True, timeout=120,
            stdin=subprocess.DEVNULL,
        )  # fmt: skip
        assert refused.returncode == 2 and (work / "folder" / "junk.tmp").exists(), refused
        planned = run("uninstall", "--dry-run")
        assert "Would remove" in planned or "Nothing to remove" in planned, planned
        run("config", "init", "--full")  # in the temporary folder, like everything here
        assert "OK:" in run("config", "validate")
        assert "take-ownership" in run("shell", "plan"), "the full menu"
        if extras:
            (work / "pic.png").write_bytes(tiny_png())
            run("convert-image", "pic.png", "--format", "jpg")
            assert (work / "pic.jpg").read_bytes()[:2] == b"\xff\xd8", "not a JPEG"
            run("encrypt", "a.txt", "--password", "smoke-test", "--yes")
            run("decrypt", "a.txt.mfenc", "--password", "smoke-test")
            assert (work / "a (2).txt").read_bytes() == b"alpha\n"  # a.txt is never replaced
        assert not (home / "state" / "backups").exists(), (
            "the smoke test must not touch the registry"
        )
    print(f"smoke test passed: {'the source' if source else exe}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
