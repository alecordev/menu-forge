"""Launch commands with process creation faked, and the Tk thread-marshalling core."""

import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from menuforge.commands import launch
from menuforge.core import winapi
from menuforge.errors import OptionError
from tests.conftest import Runner
from tests.fakes import FakeUI


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Replace launch.start so nothing is really started; record the requests."""
    calls: list[dict] = []

    def fake_start(argv: list[str], **kwargs: object) -> int:
        calls.append({"argv": argv, **kwargs})
        return 0

    def fake_line(line: str, *, keep: bool = False, **kwargs: object) -> int:
        assert not line and keep
        return fake_start(["cmd.exe"], **kwargs)

    monkeypatch.setattr(launch, "start", fake_start)
    monkeypatch.setattr(launch, "start_line", fake_line)
    return calls


class TestTerminal:
    def test_folder_and_file_selection(self, run: Runner, tree: Path, started: list[dict]) -> None:
        run("terminal", [tree], shell="cmd")
        run("terminal", [tree / "a.txt"], shell="pwsh", admin=True)
        assert started[0]["cwd"] == str(tree) and started[0]["argv"] == ["cmd.exe"]
        assert started[0]["flags"] == launch._NEW_CONSOLE and started[0]["admin"] is False
        assert started[1]["cwd"] == str(tree), "a file opens its folder"
        assert started[1]["argv"][0] == "pwsh.exe" and started[1]["admin"] is True

    def test_auto_prefers_installed_shells(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(launch.programs, "find", lambda name: name if name == "pwsh" else None)
        assert launch.Terminal.argv("auto", "C:\\x")[0] == "pwsh.exe"
        monkeypatch.setattr(launch.programs, "find", lambda name: None)
        assert launch.Terminal.argv("auto", "C:\\x") == ["cmd.exe"]

    def test_uses_setting_when_option_is_empty(
        self, run: Runner, tree: Path, started: list[dict]
    ) -> None:
        run("terminal", [tree])  # Settings().terminal == "cmd"
        assert started and started[0]["argv"]


class TestRunArgs:
    @pytest.mark.parametrize(
        ("name", "expected_head"),
        [
            ("tool.exe", None),
            ("script.ps1", ["powershell.exe", "-NoExit", "-ExecutionPolicy", "Bypass", "-File"]),
            ("script.py", [sys.executable.replace("pythonw.exe", "python.exe")]),
        ],
    )
    def test_argv(
        self,
        run: Runner,
        tmp_path: Path,
        started: list[dict],
        name: str,
        expected_head: list | None,
    ) -> None:
        program = tmp_path / name
        program.touch()
        run("run-args", [program], args='--flag "two words" plain', admin=True)
        argv = started[0]["argv"]
        head = expected_head or []
        assert argv[: len(head)] == head
        assert argv[len(head) :] == [str(program), "--flag", "two words", "plain"]
        assert started[0]["cwd"] == str(tmp_path) and started[0]["admin"] is True


class TestRegsvr:
    def test_elevates_when_not_admin(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        elevated: list[tuple] = []
        monkeypatch.setattr(winapi, "is_admin", lambda: False)
        monkeypatch.setattr(
            winapi, "run_elevated", lambda prog, args, cwd=None: elevated.append((prog, args))
        )
        library = tmp_path / "x.dll"
        library.touch()
        run("regsvr", [library])
        run("regsvr", [library], unregister=True)
        system = str(Path(winapi.system_folder(), "regsvr32.exe"))  # never a bare name
        assert elevated == [
            (system, ["/s", str(library)]),
            (system, ["/s", "/u", str(library)]),
        ]

    def test_reports_failure_when_admin(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(winapi, "is_admin", lambda: True)
        monkeypatch.setattr(launch, "start", lambda argv, **kw: 5)
        library = tmp_path / "x.ocx"
        library.touch()
        ctx = run("regsvr", [library])
        assert ctx.report.failed and "exit code 5" in ctx.report.entries[0].detail


class TestStart:
    def test_elevation_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        elevated: list[tuple] = []
        monkeypatch.setattr(winapi, "is_admin", lambda: False)
        monkeypatch.setattr(
            winapi, "run_elevated", lambda prog, args, cwd=None: elevated.append((prog, args, cwd))
        )
        assert launch.start(["C:\\t\\tool.exe", "a"], cwd="C:\\w", admin=True) == 0
        assert elevated == [("C:\\t\\tool.exe", ["a"], "C:\\w")]

    def test_already_admin_starts_directly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(winapi, "is_admin", lambda: True)
        monkeypatch.setattr(winapi, "run_elevated", lambda *a: pytest.fail("already elevated"))
        assert launch.start([sys.executable, "-c", "pass"], admin=True, wait=True) == 0

    def test_exit_code_and_missing_program(self) -> None:
        assert launch.start([sys.executable, "-c", "raise SystemExit(7)"], wait=True) == 7
        assert launch.start([sys.executable, "-c", "pass"]) == 0
        with pytest.raises(OSError, match="cannot start"):
            launch.start(["definitely-not-a-program-xyz"])


class TestExecEdges:
    def test_requires_program(self, run: Runner, tree: Path) -> None:
        with pytest.raises(OptionError):
            run("exec", [tree], program="  ")

    def test_prompts_are_answered_once_and_force_serial_runs(
        self, run: Runner, tree: Path, started: list[dict]
    ) -> None:
        run.prompter = FakeUI(inputs=["typed"])
        run(
            "exec",
            [tree / "a.txt", tree / "c.log"],
            program="tool",
            args=["{input:Value}", "{name}"],
            mode="parallel",
            cwd="{parent}",
        )
        assert sorted(call["argv"][1:] for call in started) == [
            ["typed", "a.txt"],
            ["typed", "c.log"],
        ], "the question is asked once and its answer reused for every item"
        assert {call["cwd"] for call in started} == {str(tree)}

    def test_no_selection_and_priority_flags(self, run: Runner, started: list[dict]) -> None:
        run("exec", [], program="tool", args=["{date:%Y}"], priority="idle", hidden=True)
        assert started[0]["cwd"] is None and len(started[0]["argv"][1]) == 4
        assert started[0]["flags"] == 0x40 | launch._NO_WINDOW

    def test_default_args_are_all_paths(self, run: Runner, tree: Path, started: list[dict]) -> None:
        run("exec", [tree / "a.txt", tree / "c.log"], program="tool")
        assert started[0]["argv"] == ["tool", str(tree / "a.txt"), str(tree / "c.log")]
        assert started[0]["wait"] is False

    def test_listfile_removed_after_waited_run(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        script = "import sys, pathlib; print(pathlib.Path(sys.argv[1]).read_text())"
        seen: list[str] = []
        real_start = launch.start

        def spy(argv: list[str], **kwargs: object) -> int:
            seen.append(argv[-1])
            assert Path(argv[-1]).is_file()
            return real_start(argv, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(launch, "start", spy)
        args = ["-c", script, "{pathsfile}"]
        run("exec", [tree / "a.txt"], program=sys.executable, args=args, wait=True, hidden=True)
        assert seen and not Path(seen[0]).exists()


class TestMailOpen:
    def test_opens_draft_in_default_program(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import os

        opened: list[str] = []
        monkeypatch.setattr(os, "startfile", opened.append, raising=False)
        run("mail", [tree / "a.txt"], cc=["c@example.com"])
        assert len(opened) == 1 and opened[0].endswith(".eml")
        text = Path(opened[0]).read_text("utf-8", errors="replace")
        assert "Cc: c@example.com" in text and "Subject: a.txt" in text
        Path(opened[0]).unlink()


class TestTkMarshalling:
    """TkUI._call/_drain without creating any Tk window."""

    @pytest.fixture
    def ui(self):  # type: ignore[no-untyped-def]
        from menuforge.ui.tk import TkUI

        ui = object.__new__(TkUI)
        ui._thread = threading.get_ident()
        ui._requests = queue.Queue()
        return ui

    def test_same_thread_calls_run_inline(self, ui) -> None:  # type: ignore[no-untyped-def]
        assert ui._call(lambda: 42) == 42 and ui._requests.empty()

    def test_other_thread_is_served_by_drain(self, ui) -> None:  # type: ignore[no-untyped-def]
        results: dict[str, object] = {}

        def worker() -> None:
            results["value"] = ui._call(lambda: threading.get_ident())
            try:
                ui._call(lambda: 1 / 0)
            except ZeroDivisionError as exc:
                results["error"] = exc

        thread = threading.Thread(target=worker)
        thread.start()
        while thread.is_alive():
            ui._drain()
            thread.join(0.005)
        assert results["value"] == threading.get_ident(), "ran on the UI thread, not the worker"
        assert isinstance(results["error"], ZeroDivisionError)

    def test_label_helper(self) -> None:
        from menuforge.commands.find_replace import FindReplaceOptions
        from menuforge.core.options import schema
        from menuforge.ui.tk import _label

        spec = next(s for s in schema(FindReplaceOptions) if s.name == "ignore_case")
        assert _label(spec) == "Ignore case"


def test_subprocess_module_is_not_shelled() -> None:
    """Guardrail: no command builds a shell command line."""
    root = Path(launch.__file__).resolve().parents[1]
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "shell=True" in path.read_text("utf-8") or "os.system(" in path.read_text("utf-8")
    ]
    assert offenders == []
    assert subprocess.list2cmdline(["a b", "c"]) == '"a b" c'
