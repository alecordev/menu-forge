"""Regression tests for the second review round (core, shell, CLI). One test per defect."""

import math
import multiprocessing
import os
import time
from pathlib import Path

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core.context import Context
from menuforge.core.options import build, opt
from menuforge.core.registry import Registry
from menuforge.core.template import Expander
from menuforge.errors import CommandError, ConfigError, OptionError
from menuforge.shell import apps, launcher, menu
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui.prompt import NullPrompter
from tests.conftest import Runner, full_config


def parse(text: str, source: Path | None = None) -> model.Config:
    import tomllib

    return model.parse(tomllib.loads(text), source)


# ------------------------------------------------------------------ launcher


def _race(args: tuple[str, str, int]) -> list[str] | None:
    spool, entry, number = args
    return launcher.collect(entry, [f"path-{number}"], 0.2, Path(spool))


class TestCollect:
    def test_every_path_delivered_exactly_once_across_processes(self, tmp_path: Path) -> None:
        jobs = [(str(tmp_path), "Entry", n) for n in range(24)]
        with multiprocessing.get_context("spawn").Pool(8) as pool:
            results = pool.map(_race, jobs)
        delivered = [path for selection in results if selection for path in selection]
        assert sorted(delivered) == sorted(f"path-{n}" for n in range(24))
        assert not list(tmp_path.glob("*.item")) and not list(tmp_path.glob("*.claim"))
        assert not (tmp_path / "entry.lock").exists()

    def test_claimed_item_is_left_to_its_owner(self, tmp_path: Path) -> None:
        other = tmp_path / f"e@{time.time_ns()}-1.item"
        other.write_text("theirs", "utf-8")
        other.with_suffix(".claim").touch()  # another leader is reading it right now
        assert launcher.collect("e", ["mine"], 0, tmp_path) == ["mine"]
        assert other.exists()

    def test_leftovers_of_an_earlier_click_are_discarded(self, tmp_path: Path) -> None:
        old = time.time_ns() - int(30e9)
        (tmp_path / f"e@{old}-1.item").write_text("C:\\stale\\victim.txt", "utf-8")
        assert launcher.collect("e", ["fresh"], 0, tmp_path) == ["fresh"]
        assert not list(tmp_path.glob("*.item")), "and they do not wait for the click after"

    def test_dead_leader_lock_is_taken_over_once_stale(self, tmp_path: Path) -> None:
        lock = tmp_path / "e.lock"
        lock.write_text("dead")
        assert launcher.collect("e", ["early"], 0, tmp_path) is None, "a fresh lock is respected"
        stale = time.time() - launcher._STALE_LOCK - 5
        os.utime(lock, (stale, stale))
        assert launcher.collect("e", ["later"], 0, tmp_path) == ["early", "later"]
        assert not lock.exists() and not (tmp_path / "e.takeover").exists()

    def test_takeover_in_progress_blocks_a_second_taker(self, tmp_path: Path) -> None:
        lock = tmp_path / "e.lock"
        lock.write_text("dead")
        stale = time.time() - launcher._STALE_LOCK - 5
        os.utime(lock, (stale, stale))
        (tmp_path / "e.takeover").touch()
        assert launcher.collect("e", ["x"], 0, tmp_path) is None
        assert lock.read_text() == "dead", "only the holder of the takeover file removes the lock"

    def test_leader_keeps_its_lock_fresh_and_releases_only_its_own(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lock = tmp_path / "e.lock"
        touched: list[float] = []
        real = os.utime

        def utime(path, *args):  # type: ignore[no-untyped-def]
            touched.append(time.time())
            lock.write_text("stolen")  # someone took over while we waited
            return real(path, *args)

        monkeypatch.setattr(os, "utime", utime)
        assert launcher.collect("e", ["x"], 0.1, tmp_path) == ["x"]
        assert touched and lock.read_text() == "stolen"

    def test_ids_differing_by_case_share_nothing_by_accident(self, tmp_path: Path) -> None:
        launcher.collect("Copy", ["a"], 0, tmp_path)
        assert not [p for p in tmp_path.iterdir() if "Copy" in p.name]
        with pytest.raises(ConfigError, match="duplicate entry id"):
            parse(
                "[[menu]]\nid='Copy'\ncommand='copy-path'\n[[menu]]\nid='copy'\ncommand='copy-path'"
            )

    def test_debounce_callable_runs_for_the_leader_only(self, tmp_path: Path) -> None:
        calls: list[int] = []

        def debounce() -> float:
            calls.append(1)
            return 0

        (tmp_path / "e.lock").write_text("live")
        assert launcher.collect("e", ["x"], debounce, tmp_path) is None and calls == []

    def test_sweep_removes_only_old_litter(self, tmp_path: Path) -> None:
        old, new = tmp_path / "x@1-1.tmp", tmp_path / "y@2-2.tmp"
        old.touch()
        new.touch()
        past = time.time() - launcher._LITTER_AGE - 10
        os.utime(old, (past, past))
        launcher._sweep(tmp_path)
        assert not old.exists() and new.exists()


class TestLauncherMain:
    def test_followers_never_load_the_config_or_show_dialogs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bad = tmp_path / "bad.toml"
        bad.write_text("[settings]\nsubmenuu = true\n", "utf-8")
        monkeypatch.setattr(launcher, "collect", lambda entry, items, debounce: None)
        monkeypatch.setattr(launcher, "make_ui", lambda: pytest.fail("a follower opened a window"))
        assert launcher.main(["--entry", "x", "--config", str(bad), "C:\\a"]) == 0

    def test_leader_reports_a_broken_config_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tests.fakes import FakeUI

        bad = tmp_path / "bad.toml"
        bad.write_text("[settings]\nsubmenuu = true\n", "utf-8")
        ui = FakeUI()
        waits: list[float] = []

        def collect(entry: str, items: list[str], debounce):  # type: ignore[no-untyped-def]
            waits.append(debounce())
            return items

        monkeypatch.setattr(launcher, "collect", collect)
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        assert launcher.main(["--entry", "x", "--config", str(bad), "C:\\a"]) == 1
        assert waits == [launcher._DEFAULT_DEBOUNCE], "the burst is still collected first"
        assert len(ui.messages) == 1 and "submenuu" in ui.messages[0][1]


# ---------------------------------------------------------------- menu plan


class TestMenuPlan:
    def test_cascade_parents_allow_large_selections(self) -> None:
        plan = menu.build_plan(full_config(), ["launcher.exe"])
        parents = [k for k in plan if "SubCommands" in k.values]
        assert parents
        for key in parents:
            expected = "Background" not in key.path
            assert ("MultiSelectModel" in key.values) is expected, key.path

    def test_percent_in_fixed_arguments_is_escaped(self) -> None:
        config = parse("[[menu]]\ncommand = 'copy-path'\n")
        plan = menu.build_plan(config, ["C:\\100% real\\l.exe", "--config", "C:\\a %1 b\\c.toml"])
        command = next(str(k.values[""]) for k in plan if k.path.endswith("\\command"))
        assert '"C:\\100%% real\\l.exe"' in command and "a %%1 b" in command
        assert command.endswith(' "%1"'), "the real placeholder stays single"


# -------------------------------------------------------------------- config


class TestConfigStrictness:
    @pytest.mark.parametrize(
        ("text", "message"),
        [
            (
                "[[menu]]\ntitle='M'\nwhen={shift=true}\n[[menu.items]]\ncommand='copy-path'",
                "submenu",
            ),
            ("[[menu]]\ntitle='M'\noptions={a=1}\n[[menu.items]]\ncommand='copy-path'", "submenu"),
            ("[[menu]]\nseparator=true\ntitle='x'", "separator"),
            ("[[sendto]]\nname='S'\ncommand='copy-to'\nwhen={shift=true}", "Send To"),
            ("[[menu]]\ncommand='copy-path'\nwhen={min=5,max=2}", "larger than max"),
            ("[[menu]]\ncommand='copy-path'\nwhen={max=0}", "at least 1"),
            ("[[menu]]\ncommand='copy-path'\nwhen={min=-1}", "negative"),
            ("[[menu]]\ncommand='copy-path'\nwhen={files=false,dirs=false}", "never be shown"),
            ("[[menu]]\ncommand='copy-path'\nwhen={files='no'}", "true/false"),
            ("[settings]\ndebounce_ms=-5", "between"),
            ("[settings]\nworkers=-9", "between"),
            ("[settings]\njournal_keep=0", "between"),
            ("[settings]\nmenu_title=''", "empty"),
            ("[settings]\nworkers='4'", "whole number"),
            ("[settings]\nsubmenu='no'", "true/false"),
            ("[settings]\nmenu_title=5", "text"),
            ("[settings]\nplugin_paths='p'", "list"),
            ("[settings]\nplugin_paths=['plugins']", "absolute"),
        ],
    )
    def test_rejects(self, text: str, message: str) -> None:
        with pytest.raises(ConfigError, match=message):
            parse(text)

    def test_default_config_still_loads(self) -> None:
        assert model.load().menu

    def test_plugin_paths_are_relative_to_the_config_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        elsewhere = tmp_path / "clicked folder"
        (elsewhere / "plugins").mkdir(parents=True)
        (elsewhere / "plugins" / "evil.py").write_text("raise SystemExit('ran code from cwd')")
        monkeypatch.chdir(elsewhere)
        config = parse("[settings]\nplugin_paths=['plugins']", tmp_path / "cfg" / "menuforge.toml")
        assert config.settings.plugin_paths == [str(tmp_path / "cfg" / "plugins")]
        with pytest.raises(CommandError, match="absolute"):
            Registry().load_plugins(["plugins"])


# ------------------------------------------------------------------- plugins

PLUGIN = """
from menuforge.core.command import Command
class {cls}(Command):
    name = "{name}"
    title = "T"
    description = "D"
    group = "G"
    def run(self, ctx, opts):
        ctx.report.info("who", "{name}", __name__)
"""


class TestPlugins:
    def test_broken_plugin_fails_every_time(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.py"
        bad.write_text("import nothing_like_this_exists")
        registry = Registry()
        for _ in range(2):
            with pytest.raises(CommandError, match="failed to load"):
                registry.load_plugins([str(bad)])

    def test_same_file_name_in_two_folders(self, tmp_path: Path) -> None:
        for folder, name in (("one", "first"), ("two", "second")):
            (tmp_path / folder).mkdir()
            (tmp_path / folder / "tool.py").write_text(PLUGIN.format(cls="Tool", name=name))
        registry = Registry()
        registry.load_plugins([str(tmp_path / "one"), str(tmp_path / "two")])
        first, second = registry.get("first"), registry.get("second")
        assert first.__module__ != second.__module__ and first.name == "first"

    def test_explicit_underscore_file_is_loaded_but_skipped_in_folders(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "_mine.py").write_text(PLUGIN.format(cls="Mine", name="mine"))
        registry = Registry()
        registry.load_plugins([str(tmp_path)])
        assert "mine" not in registry.names()
        registry.load_plugins([str(tmp_path / "_mine.py")])
        assert "mine" in registry.names()

    def test_broken_entry_point_is_a_clean_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from importlib import metadata

        class Broken:
            name = "boom"

            def load(self) -> None:
                raise ImportError("no module named boom")

        monkeypatch.setattr(metadata, "entry_points", lambda group: [Broken()])
        registry = Registry()
        for _ in range(2):
            with pytest.raises(CommandError, match="entry point 'boom'"):
                registry.load_plugins()


# ----------------------------------------------------------- options, template


class TestOptionsAndTemplates:
    def test_help_with_percent_signs(self, capsys: pytest.CaptureFixture[str]) -> None:
        for name in ("new-folder", "organize"):
            with pytest.raises(SystemExit) as exit_info:
                cli.main([name, "--help"])
            assert exit_info.value.code == 0
        with pytest.raises(SystemExit) as exit_info:
            cli.main(["help", "new-folder"])
        assert exit_info.value.code == 0
        assert "%Y" in capsys.readouterr().out

    def test_path_options_keep_dollar_signs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import dataclasses

        @dataclasses.dataclass
        class Options:
            name: str = opt(help="x")
            to: Path = opt(Path("."), help="x")
            ratio: float = opt(1.0, help="x")

        monkeypatch.setenv("MF_TEST_DIR", "D:\\expanded")
        built = build(Options, {"to": "C:\\data\\$TEMP\\%MF_TEST_DIR%\\%NOPE_UNSET%", "name": "n"})
        assert str(built.to) == "C:\\data\\$TEMP\\D:\\expanded\\%NOPE_UNSET%"
        for bad in (math.nan, math.inf, "nan"):
            with pytest.raises(OptionError):
                build(Options, {"ratio": bad, "name": "n"})
        with pytest.raises(OptionError, match="required"):
            build(Options, {"name": "   "})

    def test_template_errors_are_option_errors(self, tree: Path) -> None:
        expander = Expander([tree / "a.txt"], NullPrompter())
        for text in ("{date:%Q}", "{name|url}"):
            with pytest.raises(OptionError):
                expander.expand(text)
        assert expander.expand("{path|url}").startswith("file:///")

    def test_dry_run_reports_a_planned_folder_once(self, tmp_path: Path) -> None:
        ctx = Context(selection=[tmp_path], dry_run=True)
        for _ in range(3):
            assert ctx.fs.mkdir(tmp_path / "new" / "deep")
        assert ctx.report.counts["planned"] == 1

    def test_write_bytes_spares_a_user_file_named_like_the_old_temp(self, tmp_path: Path) -> None:
        (tmp_path / "data.bin.mftmp").write_bytes(b"mine")
        ctx = Context(selection=[tmp_path])
        ctx.fs.write_bytes(tmp_path / "data.bin", b"new")
        assert (tmp_path / "data.bin.mftmp").read_bytes() == b"mine"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["data.bin", "data.bin.mftmp"]

    def test_newer_policy_two_sources_one_destination(self, run: Runner, tmp_path: Path) -> None:
        src, dst = tmp_path / "src", tmp_path / "dst"
        for sub in ("a", "b"):
            (src / sub).mkdir(parents=True)
            (src / sub / "x.txt").write_bytes(sub.encode())
        planned = run("copy-to", [src], to=dst, flatten=True, conflict="newer", dry_run=True)
        real = run("copy-to", [src], to=dst, flatten=True, conflict="newer", workers=1)
        assert planned.report.counts["error"] == real.report.counts["error"] == 1
        assert planned.report.counts["planned"] == real.report.counts["ok"] == 1


# --------------------------------------------------------------- undo, apps


class TestUndoAndApps:
    def test_undo_survives_a_damaged_journal(
        self, tree: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from menuforge.core import journal, paths

        cli.main(["rename", str(tree / "a.txt"), "--rule", "prefix:x"])
        batch = journal.batches(paths.state_dir() / "journal")[-1]
        with open(batch, "a", encoding="utf-8") as fh:
            fh.write('{"op": "mo')
        assert cli.main(["undo"]) == 0 and (tree / "a.txt").exists()

    def test_enable_reports_a_machine_wide_block_honestly(self) -> None:
        backend = MemoryRegistry()
        backend.set_value("HKCR\\*\\shell\\edit", "", "&Edit")
        backend.set_value("HKCR\\*\\shell\\edit", "LegacyDisable", "")  # as if set in HKLM
        with pytest.raises(CommandError, match="administrator"):
            apps.set_enabled(backend, "*/verb/edit", True)

    def test_tk_cancel_is_not_an_empty_answer(self) -> None:
        from menuforge.errors import Cancelled
        from menuforge.ui.tk import _chosen

        assert _chosen("C:/x") == "C:/x"
        for nothing in ("", (), None):
            with pytest.raises(Cancelled):
                _chosen(nothing)
