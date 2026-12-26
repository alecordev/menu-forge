"""Every check a change has to pass, side by side:  uv run python scripts/check.py

Format, lint, types, all tests with their coverage, and the smoke test of the stand-alone build,
run here against the source. Each test file is a pytest run of its own, so a new file needs no
entry anywhere. Exit code 0 only if everything passed.

  --build    also build the stand-alone program, which then gets the same smoke test
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging" / "windows"
NO_TESTS = 5  # pytest's exit code when everything in a file was deselected
SLOW = ("test_entry_tools.py", "test_concurrency.py", "test_windows_ui.py")
OPT_IN = "test_system.py"  # touches the real desktop, so it only ever runs by hand


class Result(NamedTuple):
    name: str
    ok: bool
    seconds: float
    output: str


def run(name: str, argv: list[str], env: dict[str, str], also_ok: tuple[int, ...] = ()) -> Result:
    start = time.monotonic()
    done = subprocess.run(
        argv, cwd=ROOT, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
        check=False,
    )  # fmt: skip
    ok = done.returncode in (0, *also_ok)
    return Result(name, ok, time.monotonic() - start, done.stdout.strip())


def jobs(coverage: Path) -> list[Callable[[], Result]]:
    def python(name: str, *args: str) -> Callable[[], Result]:
        return lambda: run(name, [sys.executable, *args], {})

    def tests(file: Path) -> Callable[[], Result]:
        argv = [sys.executable, "-m", "pytest", str(file), "--tb=short", "-p", "no:cacheprovider"]
        argv += ["--cov", "--cov-report=", "--cov-fail-under=0"]
        # Runs that share a coverage file would write over each other.
        env = {"COVERAGE_FILE": str(coverage / f"{file.stem}.coverage")}
        also_ok = (NO_TESTS,) if file.name == OPT_IN else ()
        return lambda: run(file.name, argv, env, also_ok)

    # The longest first, so that none of them is left for the end; after them, the largest.
    files = sorted(
        (ROOT / "tests").glob("test_*.py"), key=lambda f: (f.name not in SLOW, -f.stat().st_size)
    )
    return [
        python("smoke test", str(PACKAGING / "smoke.py"), "--source", "--extras"),
        python("format", "-m", "ruff", "format", "--check", "."),
        python("lint", "-m", "ruff", "check", "."),
        python("types", "-m", "mypy"),
        *map(tests, files),
    ]


def covered(folder: Path) -> Result:
    """All runs together; pyproject.toml has the least that is enough."""
    env = {"COVERAGE_FILE": str(folder / "all")}
    parts = [str(path) for path in folder.iterdir()]
    coverage = [sys.executable, "-m", "coverage"]
    combined = run("coverage", [*coverage, "combine", *parts], env)
    # -i: one test makes a package in its temporary folder, which is gone by now.
    return run("coverage", [*coverage, "report", "-i"], env) if combined.ok else combined


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--build", action="store_true", help="Also build the stand-alone program")
    parser.add_argument(
        "--workers", type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)),
        help="Checks at the same time (default: half the processors, at most 8)",
    )  # fmt: skip
    args = parser.parse_args()

    start, results = time.monotonic(), []

    def show(result: Result) -> None:
        results.append(result)
        print(f"{'ok    ' if result.ok else 'FAILED'} {result.seconds:5.1f} s  {result.name}")

    with tempfile.TemporaryDirectory(prefix="menuforge-check-") as folder:
        with ThreadPoolExecutor(max(1, args.workers)) as pool:
            for future in as_completed([pool.submit(job) for job in jobs(Path(folder))]):
                show(future.result())
        show(covered(Path(folder)))
    if args.build:
        script = str(PACKAGING / "build.ps1")
        shell = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]
        show(run("stand-alone build", shell, {}))

    failed = [result for result in results if not result.ok]
    for result in failed:
        print(f"\n--- {result.name}\n{result.output}")
    what = f"{len(failed)} of {len(results)} FAILED" if failed else f"all {len(results)} passed"
    print(f"\n{what} in {time.monotonic() - start:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
