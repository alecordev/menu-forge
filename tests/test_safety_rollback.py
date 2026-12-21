"""Safety review: rollback, enable/disable, and removal keep working when things go wrong."""

import copy
import json
import os
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core import journal, paths, winapi
from menuforge.errors import CommandError, ConfigError
from menuforge.shell import apps, backup, launcher, menu, sendto
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from tests.fakes import FakeUI

LAUNCHER = ["pythonw.exe", "-m", "menuforge.shell.launcher"]
FILES = menu.TARGETS["files"]
OTHER = f"{FILES}\\OtherApp"
CLSID = "{11111111-2222-3333-4444-555555555555}"
SWITCHED_OFF = {"LegacyDisable": "", "DisabledByMenuForge": ""}
USER_VERB = f"{apps.USER_CLASSES}\\*\\shell\\edit"


def config_from(text: str) -> model.Config:
    return model.parse(tomllib.loads(text))


SMALL = config_from("[[menu]]\ncommand = 'copy-path'\n")
BIGGER = config_from("[[menu]]\ncommand = 'copy-path'\n[[menu]]\ncommand = 'rename'\n")


def state(backend: MemoryRegistry) -> dict[str, Any]:
    """Every key that holds values (empty parent keys are deliberately left behind)."""
    return copy.deepcopy({key: entry for key, entry in backend._keys.items() if entry[1]})


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
    backend = MemoryRegistry()
    backend.set_value(OTHER, "MUIVerb", "Someone else's entry")
    backend.set_value("HKCR\\*\\shell\\edit", "", "Edit")
    backend.set_value("HKCR\\*\\shellex\\ContextMenuHandlers\\Zipper", "", CLSID)
    monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
    monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
    return backend


class TestRollback:
    def test_ctrl_c_in_the_middle_of_an_install(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)

        class Interrupted(MemoryRegistry):
            writes = 0

            def set_value(self, key: str, name: str, value: Any) -> None:
                Interrupted.writes += 1
                if Interrupted.writes == 5:
                    raise KeyboardInterrupt
                super().set_value(key, name, value)

        reg.__class__ = Interrupted
        with pytest.raises(KeyboardInterrupt):
            menu.install(BIGGER, reg, LAUNCHER)
        assert state(reg) == before

    def test_killed_half_way_is_recoverable_from_the_backup(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)
        keys = menu.owned_keys(reg)
        # A killed process runs no rollback: only the backup and a half-done change remain.
        backup.save(backup.capture(reg, "shell install", keys))
        reg.delete_tree(keys[0])
        reg.set_value(f"{keys[1]}\\shell\\99_half", "MUIVerb", "half")
        backup.restore(reg)
        assert state(reg) == before

    def test_failed_uninstall_puts_the_menu_back(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)

        class Stubborn(MemoryRegistry):
            deletes = 0

            def delete_tree(self, key: str) -> None:
                Stubborn.deletes += 1
                if Stubborn.deletes == 2:
                    raise PermissionError(5, "Access is denied")
                super().delete_tree(key)

        reg.__class__ = Stubborn
        with pytest.raises(CommandError, match="rolled back, nothing changed"):
            menu.uninstall(reg)
        assert state(reg) == before

    def test_failed_restore_is_itself_rolled_back(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        menu.install(BIGGER, reg, LAUNCHER)
        before = state(reg)

        class Once(MemoryRegistry):
            writes = 0

            def set_raw(self, key: str, name: str, kind: int, data: Any) -> None:
                Once.writes += 1
                if Once.writes == 3:
                    raise PermissionError(5, "Access is denied")
                super().set_raw(key, name, kind, data)

        reg.__class__ = Once
        with pytest.raises(CommandError, match="rolled back, nothing changed"):
            backup.restore(reg)
        assert state(reg) == before

    def test_one_stuck_key_does_not_stop_the_rest_of_a_rollback(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        keys = menu.owned_keys(reg)
        wanted = {key: reg.export(key) for key in keys[1:]}

        class Stuck(MemoryRegistry):
            deletes = 0

            def set_value(self, key: str, name: str, value: Any) -> None:
                raise PermissionError(5, "write refused")

            def delete_tree(self, key: str) -> None:
                Stuck.deletes += 1
                if key == keys[0] and Stuck.deletes > len(keys):
                    raise PermissionError(5, "stuck")
                super().delete_tree(key)

        reg.__class__ = Stuck
        with pytest.raises(CommandError, match=r"rollback failed too .*stuck.*import .*\.reg"):
            menu.install(BIGGER, reg, LAUNCHER)
        assert {key: reg.export(key) for key in keys[1:]} == wanted


class TestBackupStore:
    def test_order_survives_the_clock_going_back(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stamps = iter(
            ["20261025-025900-000000", "20261025-020000-000000", "20261025-020100-000000"]
        )
        monkeypatch.setattr(backup, "stamp", lambda: next(stamps))
        monkeypatch.setattr(backup, "KEEP", 2)
        menu.install(SMALL, reg, LAUNCHER)
        first = state(reg)
        menu.install(BIGGER, reg, LAUNCHER)
        assert backup.load(backup.listing()[0]).trees != {}, "the backup just made is kept"
        backup.restore(reg)
        assert state(reg) == first, "newest = before the latest change, whatever the clock said"

    def test_unremovable_old_backup_does_not_block_changes(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        monkeypatch.setattr(backup, "KEEP", 1)
        real = Path.unlink

        def in_use(self: Path, missing_ok: bool = False) -> None:
            if self.parent == backup.backups_dir():
                raise PermissionError(13, "in use")
            real(self, missing_ok)

        monkeypatch.setattr(Path, "unlink", in_use)
        assert menu.uninstall(reg) == 3 and menu.owned_keys(reg) == []

    def test_text_that_is_not_valid_unicode(self, reg: MemoryRegistry) -> None:
        top = f"{FILES}\\MenuForge"
        reg.set_value(top, "Icon", "a\ud800b")
        reg.set_raw(top, "Many", 7, ["\udc00"])
        before = reg.export(top)
        assert menu.uninstall(reg) == 1
        backup.restore(reg)
        assert reg.export(top) == before

    def test_odd_hive_spelling_is_refused_cleanly(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)
        path = backup.listing()[0]
        path.write_text(path.read_text("utf-8").replace("HKCU", "hkcu"), "utf-8")
        with pytest.raises(CommandError, match="does not own"):
            backup.restore(reg)
        assert state(reg) == before


class TestAppsSwitch:
    def test_disable_twice_can_still_be_restored(self, reg: MemoryRegistry) -> None:
        before = state(reg)
        for _ in range(2):
            apps.set_enabled(reg, "*/verb/edit", False)
        assert len(backup.listing()) == 1, "the second call changed nothing"
        backup.restore(reg)
        assert state(reg) == before

    def test_existing_block_is_not_overwritten(self, reg: MemoryRegistry) -> None:
        reg.set_value(apps.BLOCKED, CLSID, "blocked by another tool")
        assert not apps.set_enabled(reg, "*/handler/Zipper", False).enabled
        assert reg.values(apps.BLOCKED) == {CLSID: "blocked by another tool"}
        assert backup.listing() == []

    def test_enable_leaves_no_empty_verb_key(self, reg: MemoryRegistry) -> None:
        apps.set_enabled(reg, "*/verb/edit", False)
        apps.set_enabled(reg, "*/verb/edit", True)
        assert not reg.exists(USER_VERB)
        backup.restore(reg)
        assert reg.values(USER_VERB) == SWITCHED_OFF, "enable can be undone too"

    @pytest.mark.parametrize("extra", ["value", "subkey"])
    def test_enable_keeps_a_verb_key_with_other_content(
        self, reg: MemoryRegistry, extra: str
    ) -> None:
        if extra == "value":
            reg.set_value(USER_VERB, "Icon", "mine.ico")
        else:
            reg.create_key(f"{USER_VERB}\\command")
        before = reg.export(USER_VERB)
        apps.set_enabled(reg, "*/verb/edit", False)
        apps.set_enabled(reg, "*/verb/edit", True)
        assert reg.export(USER_VERB) == before

    def test_value_name_case_does_not_matter(self, reg: MemoryRegistry) -> None:
        reg.set_value("HKCR\\*\\shell\\edit", "legacydisable", "")
        reg.set_value(USER_VERB, "LEGACYDISABLE", "")
        verb = next(c for c in apps.list_commands(reg) if c.kind == "verb")
        assert not verb.enabled
        with pytest.raises(CommandError, match="administrator"):
            apps.set_enabled(reg, verb.ref, True)
        assert not reg.exists(USER_VERB), "the per-user half was still switched off"

    def test_machine_wide_handler_block_is_reported(self, reg: MemoryRegistry) -> None:
        reg.set_value(apps.BLOCKED_MACHINE, CLSID, "")
        handler = next(c for c in apps.list_commands(reg) if c.kind == "handler")
        assert not handler.enabled
        before = state(reg)
        with pytest.raises(CommandError, match="administrator"):
            apps.set_enabled(reg, handler.ref, True)
        assert state(reg) == before and backup.listing() == []

    def test_cli_does_not_offer_to_undo_a_change_it_did_not_make(
        self, reg: MemoryRegistry, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["apps", "disable", "*/verb/edit"]) == 0
        assert "shell restore" in capsys.readouterr().out
        assert cli.main(["apps", "disable", "*/handler/Zipper"]) == 0
        capsys.readouterr()
        assert cli.main(["apps", "disable", "*/handler/Zipper"]) == 0
        out = capsys.readouterr().out
        assert "nothing was changed" in out and "shell restore" not in out


class TestConfigSwitch:
    @pytest.fixture
    def config(self) -> Path:
        path = paths.config_path()
        path.write_text(
            "[[menu]]\ntitle = 'Tools'\nitems = [{ command = 'rename' }]\n"
            "[[menu]]\ncommand = 'copy-path'\n[[menu]]\ncommand = 'touch'\nenabled = false\n",
            "utf-8",
        )
        return path

    @pytest.mark.parametrize(
        ("ref", "entry"), [("copy-path", "copy-path"), ("@tools", "rename"), ("", "touch")]
    )
    def test_click_on_a_switched_off_entry_runs_nothing(
        self, config: Path, tree: Path, monkeypatch: pytest.MonkeyPatch, ref: str, entry: str
    ) -> None:
        ran: list[str] = []
        ui = FakeUI()
        monkeypatch.setattr(launcher, "run_entry", lambda cfg, e, sel, ui: ran.append(e.id))
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        click = ["--entry", entry, str(tree / "a.txt")]
        if ref:
            assert launcher.main(click) == 0 and ran == [entry], "runs while it is on"
            model.set_enabled(None, [ref], False)
            ran.clear()
        assert launcher.main(click) == 1
        assert ran == [] and "switched off" in ui.messages[0][1]
        if ref:
            model.set_enabled(None, [ref], True)
            assert launcher.main(click) == 0 and ran == [entry], "and again once back on"

    def test_ambiguous_submenu_reference_is_refused(self) -> None:
        # Titles without a-z or digits all shorten to the bare "@".
        paths.config_path().write_text(
            "[[menu]]\ntitle = '工具'\nitems = [{ command = 'rename' }]\n"
            "[[menu]]\ntitle = '图片'\nitems = [{ command = 'shred' }]\n",
            "utf-8",
        )
        with pytest.raises(ConfigError, match="2 submenus"):
            model.set_enabled(None, ["@"], False)
        assert not model.state_path(None).exists()
        model.state_path(None).write_text('{"disabled": ["@"]}', "utf-8")
        model.set_enabled(None, ["@"], True)  # an older state file can still be cleared
        assert model.read_disabled(None) == set()

    def test_failed_write_keeps_the_previous_state(
        self, config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model.set_enabled(None, ["copy-path"], False)

        def denied(*_args: Any) -> None:
            raise PermissionError(13, "denied")

        monkeypatch.setattr(model.os, "replace", denied)
        with pytest.raises(ConfigError, match="nothing was changed"):
            model.set_enabled(None, ["rename"], False)
        assert model.read_disabled(None) == {"copy-path"}

    def test_enable_says_when_a_submenu_still_hides_the_entry(
        self, config: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["config", "disable", "rename", "@tools"]) == 0
        assert cli.main(["config", "enable", "rename"]) == 0
        assert "Still hidden" in capsys.readouterr().out
        assert cli.main(["config", "enable", "@tools"]) == 0
        assert "Still hidden" not in capsys.readouterr().out

    def test_disable_install_enable_install_round_trip(
        self, reg: MemoryRegistry, config: Path
    ) -> None:
        assert cli.main(["shell", "install"]) == 0
        full = state(reg)
        assert cli.main(["config", "disable", "@tools"]) == 0
        assert cli.main(["shell", "install"]) == 0
        assert state(reg) != full
        assert cli.main(["config", "enable", "@tools"]) == 0
        assert cli.main(["shell", "install"]) == 0
        assert state(reg) == full

    def test_init_force_twice_keeps_the_users_file(self) -> None:
        path = paths.config_path()
        path.write_text("# my careful edits\n", "utf-8")
        for _ in range(3):
            assert cli.main(["config", "init", "--force"]) == 0
        kept = [p.read_text("utf-8") for p in path.parent.glob("*.bak")]
        assert len(kept) == 3 and "# my careful edits\n" in kept


class TestRemoval:
    @pytest.mark.parametrize("broken", ["config", "state"])
    def test_uninstall_and_restore_work_with_a_broken_configuration(
        self, reg: MemoryRegistry, broken: str
    ) -> None:
        clean = state(reg)
        assert cli.main(["shell", "install"]) == 0
        installed = state(reg)
        target = paths.config_path() if broken == "config" else model.state_path(None)
        target.write_text("{ not valid", "utf-8")
        assert cli.main(["shell", "install"]) == 2 and state(reg) == installed
        assert cli.main(["shell", "uninstall"]) == 0 and state(reg) == clean
        assert cli.main(["shell", "restore"]) == 0 and state(reg) == installed

    def test_full_life_cycle_leaves_only_what_was_there(self, reg: MemoryRegistry) -> None:
        clean = state(reg)
        assert cli.main(["shell", "install"]) == 0
        for action in ("disable", "enable"):
            for ref in ("*/verb/edit", "*/handler/Zipper"):
                assert cli.main(["apps", action, ref]) == 0
        assert cli.main(["shell", "uninstall"]) == 0
        assert state(reg) == clean

    def test_trial_is_removed_even_if_announcing_it_fails(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clean = state(reg)
        calls: list[int] = []

        def notify(path: str | None = None) -> None:
            calls.append(1)
            if len(calls) == 1:
                raise KeyboardInterrupt

        monkeypatch.setattr(winapi, "notify_shell_changed", notify)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
        assert cli.main(["shell", "try"]) == 0
        assert state(reg) == clean


class TestSendTo:
    ONE = config_from("[[sendto]]\nname = 'One'\ncommand = 'zip'\n")
    TWO = config_from("[[sendto]]\nname = 'Two'\ncommand = 'zip'\n")
    BOTH = config_from(
        "[[sendto]]\nname = 'One'\ncommand = 'zip'\n[[sendto]]\nname = 'Two'\ncommand = 'zip'\n"
    )

    @pytest.fixture
    def folder(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        self.exit_code = 0
        self.runs = 0

        def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            self.runs += 1
            for spec in json.loads(kwargs["env"]["MENUFORGE_SENDTO"]):
                data = f"{self.runs} {spec['description']}".encode("utf-16-le")
                Path(spec["path"]).write_bytes(data)
            return subprocess.CompletedProcess(argv, self.exit_code, "", "boom")

        monkeypatch.setattr(sendto.subprocess, "run", fake_run)
        target = tmp_path / "SendTo"
        target.mkdir()
        return target

    @staticmethod
    def content(folder: Path) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in folder.iterdir()}

    @pytest.mark.parametrize("config", [TWO, BOTH])
    def test_failure_puts_the_folder_back(self, folder: Path, config: model.Config) -> None:
        sendto.sync(self.ONE, folder)
        before = self.content(folder)
        self.exit_code = 1
        with pytest.raises(CommandError, match=r"rolled back.*boom"):
            sendto.sync(config, folder)
        assert self.content(folder) == before
        self.exit_code = 0
        assert sendto.sync(self.TWO, folder) == (1, 1), "the manifest still knows the old one"
        assert set(self.content(folder)) == {"Two.lnk"}

    def test_failed_manifest_write_is_rolled_back(
        self, folder: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sendto.sync(self.ONE, folder)
        before = self.content(folder)

        def full_disk(wanted: set[str]) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(sendto, "_write_manifest", full_disk)
        with pytest.raises(CommandError, match="rolled back"):
            sendto.sync(self.TWO, folder)
        assert self.content(folder) == before

    def test_users_shortcut_under_our_old_name_is_kept(self, folder: Path) -> None:
        sendto.sync(self.ONE, folder)
        (folder / "One.lnk").write_bytes(b"the user's own")
        with pytest.raises(CommandError, match="not created by MenuForge"):
            sendto.sync(self.ONE, folder)
        assert sendto.sync(self.TWO, folder) == (1, 0)
        assert (folder / "One.lnk").read_bytes() == b"the user's own"

    def test_manifest_cannot_name_files_elsewhere(self, folder: Path, tmp_path: Path) -> None:
        outside = tmp_path / "Elsewhere.lnk"
        outside.write_bytes("MenuForge: zip".encode("utf-16-le"))
        manifest = paths.state_dir() / "sendto.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps([str(outside)]), "utf-8")
        assert sendto.sync(self.ONE, folder) == (1, 0)
        assert outside.exists()

    @pytest.mark.parametrize("second", ["a?b", "a/b"])
    def test_two_entries_with_one_file_name_are_refused(self, folder: Path, second: str) -> None:
        config = config_from(
            "[[sendto]]\nid = 'x'\nname = 'a/b'\ncommand = 'zip'\n"
            f"[[sendto]]\nid = 'y'\nname = '{second}'\ncommand = 'zip'\n"
        )
        with pytest.raises(CommandError, match="would both be saved as"):
            sendto.sync(config, folder)
        assert self.content(folder) == {}


def test_undo_waits_for_a_missing_drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, moved = tmp_path / "a.txt", tmp_path / "b.txt"
    moved.write_bytes(b"x")
    log = journal.Journal(tmp_path / "journal", "move")
    log.record("mkdir", str(tmp_path / "made"))
    log.record("move", str(source), str(moved))
    log.close()
    real = os.path.exists
    anchor = Path(tmp_path).anchor
    with monkeypatch.context() as unplugged:
        unplugged.setattr(journal.os.path, "exists", lambda p: str(p) != anchor and real(p))
        _label, done, problems = journal.undo_last(tmp_path / "journal")
    assert done == [] and len(problems) == 2 and "drive not available" in problems[0]
    assert moved.exists() and not source.exists()
    _label, done, problems = journal.undo_last(tmp_path / "journal")
    assert source.read_bytes() == b"x" and problems == []
    assert journal.batches(tmp_path / "journal") == []
