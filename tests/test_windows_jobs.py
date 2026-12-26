"""Commands for Windows itself, access to files, drive icons and the This PC menu.

Nothing here reaches the real PC. conftest makes every such call in winapi fail, and every
program start of these commands too; each test puts a recorder in the place of the one it is
about. Folders that must be refused are stand-ins below tmp_path, never the real ones.
"""

import os
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from menuforge.commands import access, system
from menuforge.config import model
from menuforge.core import winapi
from menuforge.core.options import schema
from menuforge.errors import CommandError, ConfigError, OptionError
from menuforge.shell import backup, explorer, launcher, menu, removal
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import Runner
from tests.fakes import FakeUI
from tests.test_settings_window import on_hidden_desktop

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
LAUNCHER = ["pythonw.exe", "-m", "menuforge.shell.launcher"]
COMPUTER = menu.TARGETS["computer"]
Record = Callable[..., list[Any]]


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> Record:
    """record(module, name, result) replaces a function and returns the list of its calls."""
    calls: list[Any] = []

    def replace(where: Any, name: str, result: Any = None) -> list[Any]:
        def fake(*args: Any, **kwargs: Any) -> Any:
            calls.append((name, *args, *([kwargs] if kwargs else [])))
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(where, name, fake)
        return calls

    return replace


def config_from(text: str) -> model.Config:
    return model.parse(tomllib.loads(text))


# -------------------------------------------------------- tools and power


@pytest.mark.parametrize("tool", system.TOOLS)
def test_tools_are_opened_by_full_path(run: Runner, record: Record, tool: str) -> None:
    calls = record(winapi, "shell_open")
    assert run("windows-tool", [], dry_run=True, tool=tool).report.counts == {"planned": 1}
    assert calls == []
    assert not run("windows-tool", [], tool=tool).report.failed
    ((_name, target, args, _cwd),) = calls
    assert target == "ms-screenclip:" or os.path.isfile(target)
    assert not any("{system}" in text or "{windows}" in text for text in (target, *args))
    assert all(os.path.isfile(arg) for arg in args if arg.endswith(".msc"))


def test_tool_that_does_not_open_is_reported(run: Runner, record: Record) -> None:
    record(winapi, "shell_open", OSError("could not open"))
    assert run("windows-tool", [], tool="services").report.failed


POWER = {
    "lock": ("lock_workstation",),
    "switch-user": ("disconnect_session",),
    "sleep": ("suspend",),
    "hibernate": ("_run", "shutdown.exe", "/h"),
    "sign-out": ("_run", "shutdown.exe", "/l"),
    "restart": ("_run", "shutdown.exe", "/r", "/t", "0"),
    "shut-down": ("_run", "shutdown.exe", "/s", "/t", "0"),
    "force-shut-down": ("_run", "shutdown.exe", "/s", "/f", "/t", "0"),
}


class TestPower:
    @pytest.fixture
    def calls(self, record: Record) -> list[Any]:
        for name in ("lock_workstation", "disconnect_session", "suspend"):
            record(winapi, name)
        return record(system, "_run")

    @pytest.mark.parametrize(("action", "call"), POWER.items())
    def test_actions(
        self, run: Runner, calls: list[Any], action: str, call: tuple[str, ...]
    ) -> None:
        assert run("power", [], dry_run=True, action=action).report.counts == {"planned": 1}
        assert calls == []
        run("power", [], action=action)
        assert calls == [call]

    def test_menu_and_choices(self, run: Runner, calls: list[Any]) -> None:
        run("power", [], action="menu")
        assert "ShutdownWindows" in calls[0][-1]
        (spec,) = schema(system.PowerOptions)
        assert set(spec.choices or ()) == {*POWER, "menu"}

    @pytest.mark.parametrize("action", ["sign-out", "restart", "shut-down", "force-shut-down"])
    def test_what_ends_programs_asks_first(
        self, run: Runner, calls: list[Any], action: str
    ) -> None:
        report = run("power", [], yes=False, action=action).report
        assert calls == [] and report.unconfirmed


def test_exit_code_is_reported(record: Record) -> None:
    calls = record(system, "start", 5)
    with pytest.raises(OSError, match="exit code 5"):
        system._run("example.exe", "/x")
    assert calls[0][1][0].lower().endswith(r"system32\example.exe")


# --------------------------------------------------------------- Explorer


class TestRestartExplorer:
    @pytest.fixture
    def desktop(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
        """A pretend Explorer that notes what is done to it."""
        state: dict[str, Any] = {"up": True, "obeys": True, "calls": []}

        def leave() -> None:
            state["calls"].append("quit")
            state["up"] = not state["obeys"]

        def kill(name: str, *args: str) -> None:
            state["calls"].append(name)
            state["up"] = False

        def start(argv: list[str]) -> int:
            state["calls"].append(Path(argv[0]).name.lower())
            state["up"] = True
            return 0

        monkeypatch.setattr(winapi, "quit_explorer", leave)
        monkeypatch.setattr(winapi, "taskbar_exists", lambda: state["up"])
        monkeypatch.setattr(system, "_run", kill)
        monkeypatch.setattr(system, "start", start)
        monkeypatch.setattr(system, "_WAIT", (0.0, 0.0))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        return state

    def test_restart(self, run: Runner, desktop: dict[str, Any]) -> None:
        run("restart-explorer", [], dry_run=True)
        assert run("restart-explorer", [], yes=False).report.unconfirmed
        assert desktop["calls"] == []
        assert not run("restart-explorer", []).report.failed
        assert desktop["calls"] == ["quit", "explorer.exe"]

    def test_one_that_does_not_listen(self, run: Runner, desktop: dict[str, Any]) -> None:
        desktop["obeys"] = False
        run("restart-explorer", [])
        assert desktop["calls"] == ["quit", "taskkill.exe", "explorer.exe"]

    def test_icon_cache(self, run: Runner, desktop: dict[str, Any], tmp_path: Path) -> None:
        folder = tmp_path / "Microsoft" / "Windows" / "Explorer"
        folder.mkdir(parents=True)
        for path in (tmp_path / "IconCache.db", folder / "iconcache_32.db", folder / "thumb.db"):
            path.write_bytes(b"x")
        run("restart-explorer", [], dry_run=True, rebuild_icons=True)
        assert len(system.icon_caches()) == 2
        run("restart-explorer", [], rebuild_icons=True)
        assert system.icon_caches() == [] and (folder / "thumb.db").exists()
        assert desktop["calls"][-1] == "explorer.exe"

    def test_without_the_variable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LOCALAPPDATA", "")
        assert system.icon_caches() == []


class TestExplorerView:
    @pytest.mark.parametrize(
        ("what", "value", "shown", "hidden"),
        [("hidden-files", "Hidden", 1, 2), ("extensions", "HideFileExt", 0, 1)],
    )
    def test_toggle_and_restore(
        self, run: Runner, record: Record, what: str, value: str, shown: int, hidden: int
    ) -> None:
        calls = record(winapi, "refresh_explorer")
        reg = explorer.registry()
        assert run("explorer-view", [], dry_run=True, what=what).report.entries[0].action == "show"
        assert reg.values(explorer.ADVANCED) == {} and calls == [] and backup.listing() == []
        run("explorer-view", [], what=what)
        assert reg.values(explorer.ADVANCED) == {value: shown} and len(calls) == 1
        run("explorer-view", [], what=what)
        assert reg.values(explorer.ADVANCED) == {value: hidden}
        run("explorer-view", [], what=what, set="hide")
        assert len(backup.listing()) == 2, "already so: nothing to change or back up"
        backup.restore(reg)
        assert reg.values(explorer.ADVANCED) == {value: shown}

    def test_no_backup_no_change(self, run: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
        def full(snapshot: backup.Snapshot) -> Path:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(backup, "save", full)
        assert run("explorer-view", [], what="extensions").report.failed
        assert explorer.registry().values(explorer.ADVANCED) == {}


def test_select_all_and_free_memory(run: Runner, record: Record) -> None:
    record(winapi, "select_all_in_explorer")
    calls = record(winapi, "trim_memory", 7)
    for name in ("select-all", "free-memory"):
        assert run(name, [], dry_run=True).report.counts == {"planned": 1}
    assert calls == []
    run("select-all", [])
    assert run("free-memory", []).report.data["processes"] == 7
    assert len(calls) == 2


# --------------------------------------------------------------- clean up


class TestCleanTemp:
    @pytest.fixture
    def temp(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        folder = tmp_path / "Temp"
        (folder / "old" / "deep").mkdir(parents=True)
        (folder / "busy").mkdir()
        (folder / "old" / "deep" / "a.bin").write_bytes(b"12345")
        (folder / "old.txt").write_bytes(b"123")
        (folder / "busy" / "free.txt").write_bytes(b"1")
        (folder / "busy" / "open.txt").write_bytes(b"1")
        monkeypatch.setenv("TEMP", str(folder))
        monkeypatch.setattr(system, "_now", lambda: os.stat(folder).st_mtime + 48 * 3600)
        assert system.CleanTemp.folder() == Path(os.path.realpath(folder))
        return folder

    def test_old_goes_and_what_is_in_use_stays(self, run: Runner, temp: Path) -> None:
        with open(temp / "busy" / "open.txt", "rb"):
            before = sorted(temp.rglob("*"))
            planned = run("clean-temp", [], dry_run=True).report
            assert sorted(temp.rglob("*")) == before and planned.counts["planned"] == 2
            report = run("clean-temp", []).report
        assert [path.name for path in temp.iterdir()] == ["busy"]
        assert len(list((temp / "busy").iterdir())) == 2, "as a whole or not at all"
        assert report.data == {"bytes": 8, "kept": 1} == planned.data and not report.failed

    def test_new_stays(self, run: Runner, temp: Path) -> None:
        # A recent creation time counts, whatever the modified time says.
        os.utime(temp / "old.txt", (0, 0))
        assert run("clean-temp", [], hours=72).report.data == {"bytes": 0, "kept": 3}
        assert (temp / "old.txt").exists()

    def test_link_is_removed_and_not_followed(
        self, run: Runner, temp: Path, tmp_path: Path
    ) -> None:
        import _winapi

        target = tmp_path / "mine"
        target.mkdir()
        (target / "keep.txt").write_bytes(b"x")
        _winapi.CreateJunction(str(target), str(temp / "link"))
        run("clean-temp", [])
        assert not (temp / "link").exists() and (target / "keep.txt").exists()

    def test_asks(self, run: Runner, temp: Path) -> None:
        assert run("clean-temp", [], yes=False).report.unconfirmed
        assert (temp / "old.txt").exists()

    @pytest.mark.parametrize("kind", ["empty", "relative", "other", "home"])
    def test_refuses_a_wrong_variable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
    ) -> None:
        home = tmp_path / "temp" / "me"
        home.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", lambda: home)
        value = {"empty": "", "relative": "temp", "other": tmp_path, "home": home.parent}[kind]
        monkeypatch.setenv("TEMP", str(value))
        with pytest.raises(OptionError, match="clean-temp"):
            system.CleanTemp.folder()

    def test_hours(self, run: Runner, temp: Path) -> None:
        with pytest.raises(OptionError, match="at least 1"):
            run("clean-temp", [], hours=0)


def test_empty_recycle_bin(run: Runner, record: Record, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = record(winapi, "empty_recycle_bin")
    monkeypatch.setattr(winapi, "recycle_bin_content", lambda: (0, 0))
    assert run("empty-recycle-bin", []).report.counts == {"info": 1}
    monkeypatch.setattr(winapi, "recycle_bin_content", lambda: (3, 2048))
    assert "3 item(s)" in run("empty-recycle-bin", [], dry_run=True).report.entries[0].detail
    assert run("empty-recycle-bin", [], yes=False).report.unconfirmed and calls == []
    run("empty-recycle-bin", [])
    assert len(calls) == 1


def test_fix_printing(run: Runner, record: Record) -> None:
    calls = record(system, "start_line", 0)
    run("fix-printing", [], dry_run=True)
    assert run("fix-printing", [], yes=False).report.unconfirmed and calls == []
    run("fix-printing", [])
    line, options = calls[0][1:]
    assert options["admin"] and "stop spooler" in line and "start spooler" in line
    assert r"\spool\PRINTERS\*" in line and line.split(" & ")[1].startswith("del /Q /F ")


# ------------------------------------------------------- keyboard and IP


def test_block_input(run: Runner, record: Record) -> None:
    calls = record(winapi, "block_input")
    run("block-input", [], dry_run=True)
    assert run("block-input", [], yes=False).report.unconfirmed and calls == []
    run("block-input", [], mouse=True, seconds=5)
    assert calls[0][1] == 5 and calls[0][2]["mouse"] is True
    for seconds in (4, 3601):
        with pytest.raises(OptionError, match="between"):
            run("block-input", [], seconds=seconds)


class TestCopyIp:
    def test_local(self, run: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(system.CopyIp, "_local", staticmethod(lambda: "192.0.2.7"))
        run.clipboard.text = "mine"
        run("copy-ip", [], dry_run=True)
        assert run.clipboard.text == "mine"
        assert run("copy-ip", []).report.data["text"] == run.clipboard.text == "192.0.2.7"

    @pytest.mark.parametrize(
        ("code", "out", "problem"),
        [(0, "203.0.113.9\n", ""), (0, "<html>", "did not answer"), (6, "", "no host")],
    )
    def test_public(
        self, run: Runner, monkeypatch: pytest.MonkeyPatch, code: int, out: str, problem: str
    ) -> None:
        def curl(argv: list[str], **_options: Any) -> "subprocess.CompletedProcess[str]":
            assert os.path.isabs(argv[0]) and argv[-1].startswith("https://")
            return subprocess.CompletedProcess(argv, code, out, "no host")

        monkeypatch.setattr(system.subprocess, "run", curl)
        report = run("copy-ip", [], public=True).report
        assert report.failed == bool(problem) and problem in report.entries[0].detail
        assert run.clipboard.text == ("" if problem else "203.0.113.9")

    def test_only_https(self, run: Runner) -> None:
        with pytest.raises(OptionError, match="https"):
            run("copy-ip", [], public=True, url="http://example.com")


# ----------------------------------------------------------------- access


class TestTakeOwnership:
    def test_as_administrator(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        taken: list[Path] = []

        def take(path: str, sid: str) -> None:
            assert sid == "S-1-5-21-1"
            if path.endswith("b.TXT"):
                raise PermissionError(5, "Access is denied")
            taken.append(Path(path))

        monkeypatch.setattr(winapi, "is_admin", lambda: True)
        monkeypatch.setattr(winapi, "take_ownership", take)
        planned = run("take-ownership", [tree], dry_run=True, account="S-1-5-21-1").report
        assert taken == [] and planned.counts == {"planned": 9}
        report = run("take-ownership", [tree], account="S-1-5-21-1").report
        assert report.counts == {"ok": 8, "error": 1}
        assert taken[0] == tree and tree / "sub" / "deep" / "e.bin" in taken
        taken.clear()
        run("take-ownership", [tree], account="S-1-5-21-1", recursive=False)
        assert taken == [tree]

    def test_links_are_not_followed(
        self, run: Runner, tree: Path, tmp_path: Path, record: Record,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        import _winapi

        other = tmp_path / "other"
        other.mkdir()
        _winapi.CreateJunction(str(other), str(tree / "empty" / "link"))
        monkeypatch.setattr(winapi, "is_admin", lambda: True)
        calls = record(winapi, "take_ownership")
        run("take-ownership", [tree / "empty"])
        assert [Path(call[1]).name for call in calls] == ["empty"]
        for command in ("take-ownership", "block-access"):
            report = run(command, [tree / "empty" / "link"]).report
            assert report.counts == {"skipped": 1}

    def test_elevates_once(
        self, run: Runner, tree: Path, record: Record, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(winapi, "is_admin", lambda: False)
        calls = record(access, "start_line", 0)
        odd = tree / "a & %x%.txt"
        odd.write_bytes(b"x")
        assert run("take-ownership", [odd], yes=False).report.unconfirmed and calls == []
        run("take-ownership", [odd, tree / "sub"])
        ((_name, line, options),) = calls
        assert options["admin"] and options["keep"] and " --yes --account S-1-5-" in line
        assert '^%"x"^%' in line, "a file name stays data"

    def test_folder_that_cannot_be_listed(
        self, run: Runner, tree: Path, record: Record, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def closed(folder: Path) -> list[Path]:
            raise PermissionError(13, "Access is denied")

        monkeypatch.setattr(winapi, "is_admin", lambda: True)
        record(winapi, "take_ownership")
        monkeypatch.setattr(access, "_children", closed)
        planned = run("take-ownership", [tree], dry_run=True).report
        assert "cannot be listed yet" in planned.entries[-1].detail and not planned.failed
        assert run("take-ownership", [tree]).report.failed

    def test_frozen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", r"C:\x\menuforgew.exe")
        assert access.own_program() == [r"C:\x\menuforge.exe"]


class TestBlockAccess:
    def test_rules(self, run: Runner, tree: Path, record: Record) -> None:
        calls = record(access, "start", 0)
        run("block-access", [tree / "a.txt"], dry_run=True)
        assert calls == []
        run("block-access", [tree / "a.txt", tree / "sub"])
        run("block-access", [tree / "sub"], unblock=True)
        assert [call[1][2:4] for call in calls] == [
            ["/deny", "*S-1-1-0:(F)"],
            ["/deny", "*S-1-1-0:(OI)(CI)(F)"],
            ["/remove:d", "*S-1-1-0"],
        ]

    def test_failure_does_not_stop_the_rest(self, run: Runner, tree: Path, record: Record) -> None:
        record(access, "start", 5)
        report = run("block-access", [tree / "a.txt", tree / "b.TXT"]).report
        assert report.counts == {"error": 2} and "owner" in report.entries[0].detail


class TestRefusedFolders:
    """Only stand-ins: a broken check must not be able to change the real folders."""

    @pytest.fixture
    def pc(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        for name in (r"Windows\Fonts", r"Users\me\docs", "data"):
            (tmp_path / name).mkdir(parents=True)
        monkeypatch.setattr(access, "windows_folder", lambda: str(tmp_path / "Windows"))
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "Users" / "me")
        return tmp_path

    @pytest.mark.parametrize("name", ["Windows", r"Windows\Fonts", "Users", r"Users\me", "."])
    def test_refused(self, pc: Path, name: str) -> None:
        with pytest.raises(CommandError, match="refusing"):
            access.refuse_system_folders("x", [pc / "data", pc / name])

    def test_whole_drive(self, pc: Path) -> None:
        with pytest.raises(CommandError, match="whole drive"):
            access.refuse_system_folders("x", [Path(pc.anchor)])

    def test_others_are_fine(self, pc: Path) -> None:
        access.refuse_system_folders("x", [pc / "data", pc / "Users" / "me" / "docs"])

    @pytest.mark.parametrize("command", ["block-access", "take-ownership"])
    @pytest.mark.parametrize("dry_run", [True, False])
    def test_commands_check(self, run: Runner, pc: Path, command: str, dry_run: bool) -> None:
        with pytest.raises(CommandError, match="refusing"):
            run(command, [pc / "Windows"], dry_run=dry_run)


def test_firewall(run: Runner, tmp_path: Path, record: Record) -> None:
    calls = record(access, "start_line", 0)
    program = tmp_path / "a b.exe"
    program.write_bytes(b"MZ")
    run("firewall-block", [program], dry_run=True)
    assert calls == []
    run("firewall-block", [program])
    run("firewall-block", [program], unblock=True)
    block, unblock = calls[0][1], calls[1][1]
    assert block.count("add rule") == 2 and "dir=in" in block and "dir=out" in block
    assert f'"name=MenuForge block {program}"' in unblock and "add rule" not in unblock
    assert all(call[2]["admin"] for call in calls)
    (tmp_path / "a.txt").write_bytes(b"x")
    with pytest.raises(CommandError, match="unsupported file type"):
        run("firewall-block", [tmp_path / "a.txt"])


# ------------------------------------------------------------ drive icons


ICON_KEY = f"{explorer.DRIVES}\\Q\\DefaultIcon"


class TestDriveIcon:
    def test_set_reset_and_restore(self) -> None:
        reg = MemoryRegistry()
        explorer.set_drive_icon(reg, "q", "a.ico,0")
        assert reg.values(ICON_KEY) == {"": "a.ico,0", explorer.MARKER: 1}
        explorer.set_drive_icon(reg, "q", None)
        assert not reg.exists(ICON_KEY)
        explorer.set_drive_icon(reg, "q", None)
        assert len(backup.listing()) == 2, "nothing left to reset, so no backup"
        backup.restore(reg)
        assert reg.values(ICON_KEY)[""] == "a.ico,0"

    def test_one_of_another_program_is_left_alone(self) -> None:
        reg = MemoryRegistry()
        reg.set_value(ICON_KEY, "", "theirs.ico")
        for icon in ("a.ico,0", None):
            with pytest.raises(OSError, match="something else"):
                explorer.set_drive_icon(reg, "Q", icon)
        assert not removal.build_plan(reg) and reg.values(ICON_KEY) == {"": "theirs.ico"}

    def test_uninstall_removes_it(self) -> None:
        reg = MemoryRegistry()
        explorer.set_drive_icon(reg, "Q", "a.ico,0")
        plan = removal.build_plan(reg)
        assert any("drive icon" in line for line in plan.describe())
        removal.remove_registry(reg, plan)
        assert not reg.exists(ICON_KEY) and not removal.build_plan(reg)
        backup.restore(reg)
        assert reg.exists(ICON_KEY)

    def test_command(self, run: Runner, tmp_path: Path, record: Record) -> None:
        """For a drive the command writes only to the (pretend) registry."""
        calls = record(winapi, "notify_shell_changed")
        root = Path(tmp_path.anchor)
        key = f"{explorer.DRIVES}\\{root.drive[0].upper()}\\DefaultIcon"
        run("change-icon", [root], dry_run=True, icon="x.ico")
        assert explorer.registry().values(key) == {} and calls == []
        assert not run("change-icon", [root], icon="x.ico").report.failed
        assert explorer.registry().values(key)[""] == "x.ico,0"
        explorer.registry().delete_value(key, explorer.MARKER)
        assert run("change-icon", [root], reset=True).report.failed

    @pytest.mark.parametrize(
        ("key", "name", "allowed"),
        [
            (ICON_KEY, "", True),
            (ICON_KEY, "Other", False),
            (ICON_KEY + "\\More", "", False),
            (f"{explorer.DRIVES}\\QQ\\DefaultIcon", "", False),
            (explorer.ADVANCED, "Hidden", True),
            (explorer.ADVANCED, "Start_TrackDocs", False),
        ],
    )
    def test_what_a_backup_may_name(self, key: str, name: str, allowed: bool) -> None:
        assert explorer.may_restore(key, name) == allowed
        snapshot = backup.Snapshot("x", "now", {}, [backup.ValueRef(key, name, False, None)])
        if allowed:
            backup.apply(MemoryRegistry(), snapshot)
        else:
            with pytest.raises(CommandError, match="does not manage"):
                backup.apply(MemoryRegistry(), snapshot)


# --------------------------------------------------------------- This PC


ON_THIS_PC = """
[[{section}]]
command = "{command}"
when = {{ files = false, dirs = false, computer = true }}
"""


class TestThisPC:
    @pytest.mark.parametrize("submenu", [True, False])
    @pytest.mark.parametrize("section", ["menu", "quick"])
    def test_plan_is_always_a_submenu(self, submenu: bool, section: str) -> None:
        config = config_from(ON_THIS_PC.format(section=section, command="uuid"))
        config.settings.submenu = submenu
        plan = {key.path: key.values for key in menu.build_plan(config, LAUNCHER)}
        assert all(path.startswith(COMPUTER) for path in plan)
        top = next(iter(plan))
        assert plan[top]["SubCommands"] == "" and "MultiSelectModel" not in plan[top]
        (line,) = (values[""] for path, values in plan.items() if path.endswith("\\command"))
        assert str(line).endswith("--entry uuid --target computer")

    def test_not_there_by_default(self) -> None:
        plan = menu.build_plan(model.load(), LAUNCHER)
        assert not any(key.path.startswith(COMPUTER) for key in plan)

    def test_install_and_restore(self) -> None:
        reg = MemoryRegistry()
        config = config_from(ON_THIS_PC.format(section="quick", command="uuid"))
        menu.install(config, reg, LAUNCHER)
        assert menu.owned_keys(reg) == [f"{COMPUTER}\\{menu.QUICK}"]
        assert menu.uninstall(reg) == 1 and menu.owned_keys(reg) == []
        backup.restore(reg)
        assert menu.in_sync(reg, menu.build_plan(config, LAUNCHER))

    def test_only_for_commands_without_files(self) -> None:
        config = config_from(ON_THIS_PC.format(section="menu", command="rename"))
        assert "This PC" in model.validate_commands(config)[0]
        with pytest.raises(ConfigError, match="never be shown"):
            config_from("[[menu]]\ncommand='uuid'\nwhen={files=false,dirs=false}")

    def test_click(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        path = tmp_path / "c.toml"
        path.write_text(ON_THIS_PC.format(section="quick", command="uuid"), "utf-8")
        seen: list[list[str]] = []
        monkeypatch.setattr(launcher, "make_ui", FakeUI)
        monkeypatch.setattr(launcher, "run_entry", lambda _c, _e, paths, _ui: seen.append(paths))
        argv = ["--entry", "uuid", "--target", "computer", "--config", str(path)]
        assert launcher.main(argv) == 0 and seen == [[]]


def test_no_submenu_is_longer_than_explorer_shows() -> None:
    config = model.load()
    for top in (*config.menu, *config.quick):
        for entry in top.walk():
            assert len([item for item in entry.items if not item.separator]) <= 16, entry.title


def test_calls_that_only_read(tmp_path: Path) -> None:
    assert winapi.user_sid().startswith("S-1-5-") and winapi.session_id() >= 0
    assert all(number >= 0 for number in winapi.recycle_bin_content())
    assert isinstance(winapi.taskbar_exists(), bool)
    path = tmp_path / "f.txt"
    path.write_bytes(b"x")
    assert not winapi.is_in_use(str(path))
    with open(path, "rb"):
        assert winapi.is_in_use(str(path))


def test_blocking_ends_by_itself() -> None:
    """The real hooks, on a desktop that is never shown: they only see input of their own."""
    out = on_hidden_desktop("""
        import time
        from menuforge.core import winapi
        for mouse in (False, True):
            start = time.monotonic()
            winapi.block_input(0.3, mouse=mouse, stop=lambda: False)
            assert time.monotonic() - start < 5
        winapi.block_input(60, mouse=False, stop=lambda: True)
        print("ended")
    """)
    assert "ended" in out


class TestCallsToWindows:
    """What is passed to Windows, with nothing of Windows behind it."""

    @pytest.fixture
    def dll(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """{function: result}. A function that is not in it fails, so none is reached unseen."""
        results: dict[str, Any] = {"calls": []}

        class Library:
            def __getattr__(self, name: str) -> Any:
                def call(*args: Any) -> Any:
                    results["calls"].append((name, *args))
                    return results[name]

                return call

        monkeypatch.undo()  # the real functions of winapi, on a library that is not real
        monkeypatch.setattr(winapi, "_dll", lambda name: Library())
        return results

    def test_open(self, dll: dict[str, Any]) -> None:
        dll["ShellExecuteW"] = 42
        winapi.shell_open("C:\\x.exe", ["a b"], "C:\\")
        assert dll["calls"][0][2:5] == ("open", "C:\\x.exe", '"a b"')
        dll["ShellExecuteW"] = 5
        with pytest.raises(OSError, match="could not open"):
            winapi.shell_open("C:\\x.exe", [])

    @pytest.mark.parametrize(
        ("name", "call"),
        [
            ("LockWorkStation", winapi.lock_workstation),
            ("WTSDisconnectSession", winapi.disconnect_session),
            ("SetSuspendState", winapi.suspend),
        ],
    )
    def test_power(self, dll: dict[str, Any], name: str, call: Callable[[], None]) -> None:
        dll[name] = 1
        call()
        dll[name] = 0
        with pytest.raises(OSError):
            call()

    def test_recycle_bin(self, dll: dict[str, Any]) -> None:
        dll["SHEmptyRecycleBinW"] = 0
        winapi.empty_recycle_bin()
        dll["SHEmptyRecycleBinW"] = dll["SHQueryRecycleBinW"] = -2147418113
        for call in (winapi.empty_recycle_bin, winapi.recycle_bin_content):
            with pytest.raises(OSError, match="Recycle Bin"):
                call()

    def test_explorer(self, dll: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
        dll.update(FindWindowW=7, PostMessageW=1, SHChangeNotify=None)
        winapi.quit_explorer()
        assert dll["calls"][-1] == ("PostMessageW", 7, 0x5B4, 0, 0)
        dll["FindWindowExW"] = None
        winapi.refresh_explorer()
        assert dll["calls"][-1][0] == "SHChangeNotify"

    def test_select_all_only_in_explorer(self, dll: dict[str, Any]) -> None:
        dll.update(GetForegroundWindow=1, GetClassNameW=0, SendInput=4)
        with pytest.raises(OSError, match="no Explorer window"):
            winapi.select_all_in_explorer()
        assert not any(call[0] == "SendInput" for call in dll["calls"])
