"""Undo of interrupted runs, unconfirmed deletes, the Recycle Bin, submenu ids, clean-up, doctor."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core import journal, paths, winapi
from menuforge.errors import CommandError, ConfigError, OptionError
from menuforge.shell import apps, backup, doctor, launcher, menu, sendto, shortcuts
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui import prompt
from tests.conftest import Runner, names

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def store() -> Path:
    return paths.state_dir() / "journal"


def snapshot(*folders: Path) -> dict[str, bytes | None]:
    return {str(p): p.read_bytes() if p.is_file() else None for f in folders for p in f.rglob("*")}


# --------------------------------------------------------------------- undo


class TestInterruptedRun:
    def killed(self, folder: Path, after: int, rule: str) -> None:
        """Rename everything in ``folder``, but die without warning after some moves."""
        code = """
            import os, sys
            from menuforge.cli import main
            from menuforge.core.journal import Journal
            real, left = Journal.record, int(sys.argv[1])
            def record(self, *args):
                global left
                real(self, *args)
                left -= 1
                if not left:
                    os._exit(9)
            Journal.record = record
            main(["rename", sys.argv[2] + "/*", "--rule", sys.argv[3]])
        """
        argv = [sys.executable, "-c", textwrap.dedent(code), str(after), str(folder), rule]
        assert subprocess.run(argv).returncode == 9

    def test_can_be_undone(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        folder = tmp_path / "files"
        folder.mkdir()
        for number in range(60):
            (folder / f"{number:02}.txt").write_bytes(str(number).encode())
        before = snapshot(folder)
        self.killed(folder, 25, "prefix:new_")
        assert sum(name.startswith("new_") for name in names(folder)) == 25

        interrupted = snapshot(folder, store())
        assert cli.main(["undo", "--list"]) == 0
        assert "rename  (interrupted run)" in capsys.readouterr().out
        assert cli.main(["undo", "--dry-run"]) == 0
        assert snapshot(folder, store()) == interrupted, "looking changes nothing"
        assert cli.main(["undo"]) == 0
        assert snapshot(folder) == before and journal.batches(store()) == []

    def test_files_parked_under_a_temporary_name_come_back(self, tmp_path: Path) -> None:
        folder = tmp_path / "files"
        folder.mkdir()
        for name in ("f1", "f2", "f3"):  # f1 -> f2 -> f3 -> f4: some must be parked
            (folder / name).write_bytes(name.encode())
        before = snapshot(folder)
        self.killed(folder, 2, r"regex/f(\d)/x\1")
        assert snapshot(folder) != before
        assert cli.main(["undo"]) == 0 and snapshot(folder) == before

    def test_a_run_still_going_is_left_alone(self, tmp_path: Path) -> None:
        (tmp_path / "b").write_bytes(b"x")
        (tmp_path / "d").write_bytes(b"y")
        older = journal.Journal(store(), "older")
        older.record("move", str(tmp_path / "a"), str(tmp_path / "b"))
        older.close()
        running = journal.Journal(store(), "running")
        running.record("move", str(tmp_path / "c"), str(tmp_path / "d"))
        assert len(journal.batches(store())) == 1
        assert journal.undo_last(store())[0] == "older"
        assert journal.undo_last(store()) == ("", [], []) and (tmp_path / "d").exists()
        assert running.close() == journal.batches(store())[0]
        assert journal.undo_last(store())[0] == "running" and (tmp_path / "c").exists()

    def test_last_means_finished_last(self) -> None:
        first, second = (journal.Journal(store(), name) for name in ("first", "second"))
        first.record("move", "a", "b")
        second.record("move", "c", "d")
        second.close()
        first.close()
        assert [p.stem.split("-", 1)[1] for p in journal.batches(store())] == ["second", "first"]

    def test_a_full_disk_does_not_fail_the_rename_but_is_reported(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def full(self: journal.Journal) -> Any:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(journal.Journal, "_open", full)
        ctx = run("rename", [tree / "a.txt", tree / "c.log"], rules=["prefix:x"])
        assert (tree / "xa.txt").exists() and (tree / "xc.log").exists()
        assert ctx.report.counts["ok"] == 2 and ctx.report.counts["error"] == 1
        assert "No space left" in ctx.report.entries[-1].detail


# -------------------------------------------------------------- confirmation


class TestUnconfirmed:
    DELETE = ("delete-pattern", "--patterns", "*.txt")

    @pytest.mark.parametrize("extra", [[], ["--quiet"], ["--json"]])
    def test_script_without_yes_fails(
        self, tree: Path, capsys: pytest.CaptureFixture[str], extra: list[str]
    ) -> None:
        before = snapshot(tree)
        assert cli.main([*self.DELETE, *extra, str(tree)]) == 2
        out, err = capsys.readouterr()
        assert "--yes" in err and snapshot(tree) == before
        if extra == ["--json"]:
            assert json.loads(out)["summary"] == {"skipped": 1}

    def test_yes_dry_run_and_nothing_to_do_succeed(self, tree: Path) -> None:
        assert cli.main([*self.DELETE, "--dry-run", str(tree)]) == 0
        assert cli.main(["delete-pattern", "--patterns", "*.none", str(tree)]) == 0
        assert cli.main([*self.DELETE, "--yes", str(tree)]) == 0
        assert not (tree / "a.txt").exists()

    def test_answering_no_counts_as_cancelled(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class No(prompt.NullPrompter):
            interactive = True

        monkeypatch.setattr(prompt, "default_prompter", No)
        assert cli.main([*self.DELETE, str(tree)]) == 130 and (tree / "a.txt").exists()


# --------------------------------------------------------------- recycle bin


@windows
class TestRecycleBin:
    def test_delete_pattern_uses_it_by_default(
        self, run: Runner, tree: Path, recycle_bin: Path
    ) -> None:
        run("delete-pattern", [tree], patterns=["*.txt"])
        assert names(recycle_bin) == ["a.txt", "b.TXT", "d.txt"] and not (tree / "a.txt").exists()
        run("delete-pattern", [tree], patterns=["*.log"], recycle=False)
        assert len(names(recycle_bin)) == 3 and not (tree / "c.log").exists()

    @pytest.fixture
    def pair(self, tmp_path: Path) -> tuple[Path, Path]:
        source, target = tmp_path / "src", tmp_path / "dst"
        (target / "old").mkdir(parents=True)
        source.mkdir()
        (source / "a").write_bytes(b"a")
        (target / "old" / "extra").write_bytes(b"extra")
        return source, target

    def test_mirror_can_use_it(
        self, run: Runner, pair: tuple[Path, Path], recycle_bin: Path
    ) -> None:
        source, target = pair
        planned = run("sync", [source], to=target, mode="mirror", recycle=True, dry_run=True)
        assert any("Recycle Bin" in entry.detail for entry in planned.report.entries)
        assert names(recycle_bin) == []
        run("sync", [source], to=target, mode="mirror", recycle=True)
        assert names(target) == ["a"] and (recycle_bin / "extra").read_bytes() == b"extra"

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_refused_up_front_on_a_drive_without_one(
        self,
        run: Runner,
        tree: Path,
        pair: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        dry_run: bool,
    ) -> None:
        source, target = pair
        (tree / "copy.txt").write_bytes(b"alpha\n")
        before = snapshot(tree, source, target)
        monkeypatch.setattr(winapi, "has_recycle_bin", lambda path: False)
        for name, selection, options in (
            ("delete-pattern", tree, {"patterns": ["*.txt"]}),
            ("delete-permanent", tree, {"recycle": True}),
            ("delete-empty", tree, {"recycle": True}),
            ("dedupe", tree, {"action": "recycle"}),
            ("sync", source, {"to": target, "mode": "mirror", "recycle": True}),
        ):
            with pytest.raises(OptionError, match="--no-recycle"):
                run(name, [selection], dry_run=dry_run, **options)
        assert snapshot(tree, source, target) == before

    def test_drive_types(self, tmp_path: Path) -> None:
        assert winapi.has_recycle_bin(str(tmp_path))
        assert not winapi.has_recycle_bin("\\\\localhost.invalid\\share\\folder")


# --------------------------------------------------------------- submenu ids


class TestSubmenuIds:
    MENU = """
[[menu]]
{id}title = "{title}"
  [[menu.items]]
  command = "rename"
  [[menu.items]]
  title = "More"
  items = [{{ command = "touch" }}]
"""

    def write(self, title: str, submenu_id: str = "") -> None:
        line = f'id = "{submenu_id}"\n' if submenu_id else ""
        paths.config_path().write_text(self.MENU.format(title=title, id=line), "utf-8")

    def off(self) -> set[str]:
        return {ref for ref, _entry, shown in model.refs(model.load()) if not shown}

    def test_renaming_a_submenu_with_an_id_keeps_it_off(self) -> None:
        self.write("Tools", "mine")
        model.set_enabled(None, ["@mine"], False)
        self.write("Werkzeug", "mine")
        assert self.off() == {"@mine", "rename", "@mine/more", "touch"}

    def test_giving_it_an_id_keeps_what_was_switched_off_before(self) -> None:
        self.write("Tools")
        model.set_enabled(None, ["@tools", "@tools/more"], False)
        self.write("Tools", "mine")
        assert {"@mine", "@mine/more"} <= self.off()
        model.set_enabled(None, ["@mine"], True)
        assert self.off() == {"@mine/more", "touch"}
        assert model.read_disabled(None) == {"@mine/more"}, "saved under the new name"

    def test_renaming_one_without_an_id_is_reported(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shell_registry, "WinRegistry", MemoryRegistry)
        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        self.write("Tools")
        model.set_enabled(None, ["@tools"], False)
        self.write("Werkzeug")
        for command in (["config", "list"], ["config", "validate"], ["shell", "install"]):
            assert cli.main(command) == 0
            assert "@tools" in capsys.readouterr().err
        assert cli.main(["config", "disable", "@werkzeug"]) == 0
        assert "@tools" in capsys.readouterr().err
        assert cli.main(["config", "list"]) == 0 and capsys.readouterr().err == ""

    @pytest.mark.parametrize("bad", ["a b", "a\\\\b"])
    def test_invalid_id(self, bad: str) -> None:
        self.write("Tools", bad)
        with pytest.raises(ConfigError, match="submenu id"):
            model.load()

    def test_duplicate_id(self) -> None:
        self.write("Tools", "x")
        path = paths.config_path()
        more = "[[menu]]\nid = 'X'\ntitle = 'B'\nitems = [{ command = 'zip' }]\n"
        path.write_text(path.read_text("utf-8") + more, "utf-8")
        with pytest.raises(ConfigError, match="duplicate submenu id"):
            model.load()

    def test_every_default_submenu_has_one_equal_to_its_old_reference(self) -> None:
        for _ref, entry, _shown in model.refs(model.load()):
            if entry.is_submenu:
                assert entry.id == model.slug(entry.title)


# ----------------------------------------------------------------- clean-up


def test_old_send_to_copies_are_pruned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup, "KEEP", 3)
    folder = backup.backups_dir()
    made = [folder / f"2026010{n}-120000-000000-sendto" for n in range(1, 6)]
    for path in made:
        path.mkdir(parents=True)
        (path / "x.lnk").write_bytes(b"x")
    (made[0] / "keep.txt").write_bytes(b"not ours")
    (folder / "mine-sendto").mkdir()
    shortcut = tmp_path / "a.lnk"
    shortcut.write_bytes("MenuForge: zip".encode("utf-16-le"))
    sendto.remove([str(shortcut)])
    left = names(folder)
    assert made[0].name in left and (made[0] / "keep.txt").exists(), "holds something else"
    assert made[1].name not in left and made[2].name not in left
    assert made[3].name in left and made[4].name in left and "mine-sendto" in left
    assert len(left) == 5 and not shortcut.exists()


def test_launcher_log_does_not_grow_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "_MAX_LOG", 10)
    log = tmp_path / "launcher.log"
    launcher._trim_log(log)  # none yet
    log.write_bytes(b"short")
    launcher._trim_log(log)
    assert names(tmp_path) == ["launcher.log"]
    for text in (b"first long log", b"second long log"):
        log.write_bytes(text)
        launcher._trim_log(log)
    assert names(tmp_path) == ["launcher.log.1"]
    assert (tmp_path / "launcher.log.1").read_bytes() == b"second long log"


# ------------------------------------------------------------------- doctor


class TestDoctor:
    @pytest.fixture
    def reg(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MemoryRegistry:
        backend = MemoryRegistry()
        monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        sendto.sendto_dir().mkdir(parents=True)
        return backend

    def problems(self, reg: MemoryRegistry, *folders: Path) -> list[doctor.Finding]:
        found = doctor.examine(None, lambda: reg, list(folders))
        assert all(f.fix for f in found if f.status == "problem"), "each one says what to do"
        return [f for f in found if f.status == "problem"]

    def shortcut(self, spec: dict[str, str]) -> None:
        winapi.write_shortcut(spec["path"], shortcuts._wanted(spec))

    def test_healthy_setup_and_nothing_is_changed(
        self, reg: MemoryRegistry, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        paths.config_path().write_text(
            "[[menu]]\ncommand = 'rename'\n[[sendto]]\nname = 'Zip'\ncommand = 'zip'\n", "utf-8"
        )
        config = model.load()
        menu.install(config, reg)
        for spec in sendto.shortcut_specs(config, sendto.sendto_dir()):
            self.shortcut(spec)
        before = snapshot(tmp_path, paths.config_dir()), repr(reg._keys)
        assert cli.main(["doctor", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert "No problems found." in out and "PROBLEM" not in out
        assert (
            "matches the configuration" in out
            and "1 shortcut(s) match" in out
            and "none created" not in out
        )
        assert (snapshot(tmp_path, paths.config_dir()), repr(reg._keys)) == before

    def test_nothing_set_up_is_fine_and_creates_no_folders(self, reg: MemoryRegistry) -> None:
        assert self.problems(reg) == [] and not paths.state_dir().exists()

    def test_broken_config_does_not_hide_a_broken_menu(
        self, reg: MemoryRegistry, capsys: pytest.CaptureFixture[str]
    ) -> None:
        menu.install(model.load(), reg, ["C:\\gone\\menuforgew.exe"])
        paths.config_path().write_text("[[menu]\n", "utf-8")
        assert cli.main(["doctor", "--json"]) == 1
        found = json.loads(capsys.readouterr().out)
        assert {f["area"] for f in found if f["status"] == "problem"} == {"config", "menu"}
        assert any("program that is gone: C:\\gone" in f["text"] for f in found)

    def test_menu_problems(self, reg: MemoryRegistry, tmp_path: Path) -> None:
        python = tmp_path / "with space" / "100%" / "pythonw.exe"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        config = model.load()
        good = [str(python), "-P", "-m", "menuforge.shell.launcher"]
        menu.install(config, reg, good)
        assert self.problems(reg) == [], "another copy's menu is not wrong for that"
        menu.install(config, reg, [good[0], *good[2:]])
        (old,) = self.problems(reg)
        assert "older version" in old.text and "shell install" in old.fix
        menu.install(config, reg, [*good, "--config", str(tmp_path / "gone.toml")])
        assert ["gone.toml" in p.text for p in self.problems(reg)] == [True]
        menu.install(config, reg, good)
        model.set_enabled(None, ["rename"], False)
        assert ["differs" in p.text for p in self.problems(reg)] == [True]

    def test_menu_is_compared_with_the_config_it_uses(
        self, reg: MemoryRegistry, tmp_path: Path
    ) -> None:
        other = tmp_path / "other.toml"
        other.write_text("[[menu]]\ncommand = 'zip'\n", "utf-8")
        menu.install(model.load(other), reg)
        assert self.problems(reg) == []

    def test_config_problems(self, reg: MemoryRegistry) -> None:
        paths.config_path().write_text(
            "[settings]\nterminal = 'pwsh'\n"
            "[[menu]]\ncommand = 'nonsense'\n"
            "[[menu]]\nid = 'a'\ncommand = 'exec'\noptions = { program = 'no-such-program-x' }\n"
            "[[menu]]\nid = 'b'\ncommand = 'exec'\noptions = { program = '{env:X}/y' }\n",
            "utf-8",
        )
        model.state_path(None).write_text('{"disabled": ["@gone"]}', "utf-8")
        os.environ["PATH"], path = "", os.environ["PATH"]
        try:
            texts = " | ".join(p.text for p in self.problems(reg))
        finally:
            os.environ["PATH"] = path
        assert "nonsense" in texts and "@gone" in texts and "{env" not in texts
        assert "entry 'a': no-such-program-x" in texts and "settings.terminal: pwsh" in texts

    def test_send_to(self, reg: MemoryRegistry) -> None:
        paths.config_path().write_text(
            "".join(f"[[sendto]]\nname = '{n}'\ncommand = 'zip'\n" for n in "ABC"), "utf-8"
        )
        folder = sendto.sendto_dir()
        assert self.problems(reg) == [], "not created yet is only a note"
        a, b, _c = sendto.shortcut_specs(model.load(), folder)
        self.shortcut(a)
        self.shortcut({**b, "target": "D:\\elsewhere\\menuforgew.exe"})
        self.shortcut({**a, "path": str(folder / "Old.lnk")})
        (folder / "Mail.lnk").write_bytes(b"somebody else's")
        (found,) = self.problems(reg)
        for part in ("B (out of date)", "C (missing)", "Old (not wanted)"):
            assert part in found.text
        assert "A (" not in found.text and "Mail" not in found.text

    def test_backups_undo_and_switches(self, reg: MemoryRegistry, tmp_path: Path) -> None:
        reg.set_value("HKCR\\*\\shell\\edit", "", "Edit")
        apps.set_enabled(reg, "*/verb/edit", False)
        (backup.backups_dir() / "20260101-000000-000000-x.json").write_text("{", "utf-8")
        (paths.state_dir() / "sendto.json.partial").write_bytes(b"")
        store().mkdir()
        (store() / "5-rename.live").write_text('{"op": "move", "src": "a", "dst": "b"}\n', "utf-8")
        found = doctor.examine(None, lambda: reg, [])
        assert [f.text for f in found if f.status == "problem"] == [
            "cannot be read: 20260101-000000-000000-x.json"
        ]
        notes = " | ".join(f.text for f in found if f.status == "note")
        assert "1 menu command(s) of other programs" in notes
        assert "'rename' run was interrupted" in notes and "sendto.json.partial" in notes

    def test_leftovers_in_given_folders(self, reg: MemoryRegistry, tmp_path: Path) -> None:
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / ".0123456789.mftmp").write_bytes(b"")
        (tmp_path / "sub" / ".mf-0123456789ab.tmp").write_bytes(b"the user's file")
        assert self.problems(reg) == [], "only folders that were named are searched"
        (parked,) = self.problems(reg, tmp_path)
        assert ".mf-0123456789ab.tmp" in parked.text and "undo" in parked.fix
        found = doctor.examine(None, lambda: reg, [tmp_path])
        assert any("unfinished copy" in f.text and f.status == "note" for f in found)

    def test_a_check_that_fails_does_not_stop_the_others(self, tmp_path: Path) -> None:
        def broken() -> MemoryRegistry:
            raise CommandError("no registry here")

        found = doctor.examine(None, broken, [tmp_path])
        assert any("could not be checked: no registry" in f.text for f in found)
        assert found[-1].area == "leftovers"

    def test_usage(self, reg: MemoryRegistry, tmp_path: Path) -> None:
        assert cli.main(["doctor", str(tmp_path / "missing")]) == 2
