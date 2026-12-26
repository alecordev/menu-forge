"""scripts/check.py: a check that fails must never look as if it passed."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

FILE = Path(__file__).parents[1] / "scripts" / "check.py"


@pytest.fixture
def check(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_script", FILE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "check_script", module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", ["check.py", "--workers", "2"])
    return module


def exits(check: ModuleType, code: int, also_ok: tuple[int, ...] = ()) -> object:
    argv = [sys.executable, "-c", f"import sys; print('said this'); sys.exit({code})"]
    return check.run(f"exits {code}", argv, {}, also_ok)


def test_exit_codes(check: ModuleType) -> None:
    assert [exits(check, code).ok for code in (0, 1, 5)] == [True, False, False]  # type: ignore[attr-defined]
    assert exits(check, 5, (5,)).ok  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("codes", "covered", "result"), [((0, 0), 0, 0), ((0, 1), 0, 1), ((0,), 2, 1)]
)
def test_one_failure_is_enough(
    check: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    codes: tuple[int, ...],
    covered: int,
    result: int,
) -> None:
    monkeypatch.setattr(
        check, "jobs", lambda _folder: [lambda code=code: exits(check, code) for code in codes]
    )
    monkeypatch.setattr(check, "covered", lambda _folder: exits(check, covered))
    assert check.main() == result
    out = capsys.readouterr().out
    assert ("FAILED" in out) == ("said this" in out) == bool(result)


def test_every_test_file_is_run(
    check: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(check, "run", lambda name, *_args: seen.append(name))
    for job in check.jobs(tmp_path):
        job()
    files = {path.name for path in Path(__file__).parent.glob("test_*.py")}
    assert files | {"format", "lint", "types", "smoke test"} == set(seen)
    assert set(check.SLOW) <= files and check.OPT_IN in files
