"""The Explorer launcher: option dialogs, preview flow, error handling."""

import subprocess
import sys
import textwrap
import time
import tomllib
from pathlib import Path

import pytest

from menuforge.config import model
from menuforge.core import paths
from menuforge.errors import Cancelled, OptionError
from menuforge.shell import launcher
from tests.conftest import names
from tests.fakes import FakeUI


def config_from(text: str) -> model.Config:
    return model.parse(tomllib.loads(textwrap.dedent(text)))


def entry_config(command: str, extra: str = "") -> tuple[model.Config, model.MenuEntry]:
    config = config_from(f"[[menu]]\nid = 'e'\ncommand = '{command}'\n{extra}")
    entry = config.find("e")
    assert entry is not None
    return config, entry


class TestCleanPaths:
    def test_restores_drive_root_and_drops_empties(self) -> None:
        assert launcher.clean_paths(['C:"', "D:\\x y\\f.txt", ""]) == ["C:\\", "D:\\x y\\f.txt"]
        assert launcher.clean_paths(['D:\\some folder"']) == ["D:\\some folder\\"]
        assert launcher.clean_paths([]) == []


class TestRunEntry:
    def test_preset_entry_runs_without_dialogs(self, tree: Path) -> None:
        config, entry = entry_config("new-folder", "options = { names = ['made'] }")
        ui = FakeUI()
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert (tree / "made").is_dir()
        assert ui.form_calls == [] and ui.reports == [] and ui.messages == []
        assert len(ui.worker_threads) == 1

    def test_prompted_options_are_asked_and_used(self, tree: Path) -> None:
        config, entry = entry_config("new-folder")
        ui = FakeUI(forms=[{"names": "one;two"}])
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert (tree / "one").is_dir() and (tree / "two").is_dir()
        title, asked, initial = ui.form_calls[0]
        assert title == "New folder(s)" and asked == ["names"] and initial == {}

    def test_cancelling_the_form_does_nothing(self, tree: Path) -> None:
        config, entry = entry_config("new-folder")
        before = names(tree)
        ui = FakeUI(forms=[None])
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert names(tree) == before and ui.worker_threads == []

    def test_invalid_answer_reasks_with_previous_values(self, tree: Path) -> None:
        config, entry = entry_config("touch")
        ui = FakeUI(
            forms=[
                {"time": "not a time", "modified": True},
                {"time": "2020-01-02", "modified": True},
            ]
        )
        launcher.run_entry(config, entry, [str(tree / "a.txt")], ui)
        # The bad value is only detected inside the command; the form must come back
        # pre-filled with what was typed instead of the action just ending.
        assert len(ui.form_calls) == 2 and ui.form_calls[1][2]["time"] == "not a time"
        assert "invalid time" in ui.messages[0][1] and ui.messages[0][2]
        assert time.localtime((tree / "a.txt").stat().st_mtime)[:3] == (2020, 1, 2)

    def test_option_error_in_form_is_shown_and_form_repeats(self, tree: Path) -> None:
        config, entry = entry_config("organize")
        ui = FakeUI(forms=[{"by": "colour"}, {"by": "ext"}], apply=True)
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert len(ui.form_calls) == 2 and ui.form_calls[1][2] == {"by": "colour"}
        assert ui.messages[0][2] is True and "colour" in ui.messages[0][1]
        assert (tree / "TXT" / "a.txt").exists()

    def test_bad_preset_without_form_raises(self, tree: Path) -> None:
        config, entry = entry_config("copy-path", "options = { format = 'telepathy' }")
        with pytest.raises(OptionError):
            launcher.run_entry(config, entry, [str(tree)], FakeUI())

    def test_ask_forces_a_preset_option_into_the_form(self, tree: Path) -> None:
        config, entry = entry_config(
            "new-folder", "options = { names = ['preset'], open_after = false }\nask = ['names']"
        )
        ui = FakeUI(forms=[{"names": "changed"}])
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert ui.form_calls[0][1] == ["names"] and ui.form_calls[0][2]["names"] == ["preset"]
        assert (tree / "changed").is_dir() and not (tree / "preset").exists()

    def test_destructive_preview_declined(self, tree: Path) -> None:
        config, entry = entry_config("delete-pattern", "options = { patterns = ['*.txt'] }")
        before = sorted(p.name for p in tree.rglob("*"))
        ui = FakeUI(apply=False)
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert sorted(p.name for p in tree.rglob("*")) == before
        (title, report, ask_apply) = ui.reports[0]
        assert title.startswith("Preview:") and ask_apply and report.counts["planned"] == 3
        assert len(ui.worker_threads) == 1, "only the dry run ran"

    def test_destructive_preview_approved_runs_once_without_second_confirmation(
        self, tree: Path
    ) -> None:
        config, entry = entry_config("delete-permanent")
        ui = FakeUI(apply=True, confirm=False)  # a second question would be answered "no"
        launcher.run_entry(config, entry, [str(tree / "a.txt")], ui)
        assert not (tree / "a.txt").exists()
        assert ui.confirms == [], "approving the preview is the confirmation"
        assert len(ui.reports) == 1 and len(ui.worker_threads) == 2

    def test_preview_with_nothing_to_do(self, tree: Path) -> None:
        config, entry = entry_config("delete-pattern", "options = { patterns = ['*.nothing'] }")
        ui = FakeUI()
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert ui.messages == [("Delete files by pattern", "Nothing to do.", False)]
        assert ui.reports == []

    def test_preview_false_skips_preview_but_still_confirms(self, tree: Path) -> None:
        config, entry = entry_config("delete-permanent", "preview = false")
        ui = FakeUI(confirm=False)
        launcher.run_entry(config, entry, [str(tree / "a.txt")], ui)
        assert (tree / "a.txt").exists() and len(ui.confirms) == 1 and ui.reports == []
        ui = FakeUI(confirm=True)
        launcher.run_entry(config, entry, [str(tree / "a.txt")], ui)
        assert not (tree / "a.txt").exists()

    def test_preview_true_forces_preview_for_harmless_command(self, tree: Path) -> None:
        config, entry = entry_config("new-folder", "options = { names = ['x'] }\npreview = true")
        ui = FakeUI(apply=False)
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert not (tree / "x").exists() and ui.reports[0][2] is True

    def test_setting_disables_previews(self, tree: Path) -> None:
        config, entry = entry_config("delete-pattern", "options = { patterns = ['*.log'] }")
        config.settings.preview_destructive = False
        ui = FakeUI()
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert not (tree / "c.log").exists() and ui.reports == []

    def test_informational_and_failed_runs_show_the_report(self, tree: Path) -> None:
        config, entry = entry_config("folder-size")
        ui = FakeUI()
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert [(t, ask) for t, _r, ask in ui.reports] == [("Size of folders", False)]

        config, entry = entry_config(
            "rename", "options = { rules = ['suffix:?'] }\npreview = false"
        )
        ui = FakeUI()
        launcher.run_entry(config, entry, [str(tree / "a.txt")], ui)
        assert ui.reports[0][1].failed

    def test_show_summary_setting(self, tree: Path) -> None:
        config, entry = entry_config("new-folder", "options = { names = ['s'] }")
        config.settings.show_summary = True
        ui = FakeUI()
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert len(ui.reports) == 1

    def test_cancel_during_run_is_silent(self, tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        config, entry = entry_config("new-folder", "options = { names = ['x'] }")
        ui = FakeUI()

        def cancelled(*_args: object, **_kwargs: object) -> None:
            raise Cancelled

        monkeypatch.setattr(ui, "run_with_progress", cancelled)
        launcher.run_entry(config, entry, [str(tree)], ui)
        assert ui.messages == [] and ui.reports == []

    def test_undo_journal_written_only_by_real_run(self, tree: Path) -> None:
        config, entry = entry_config("rename", "options = { rules = ['prefix:z'] }")
        launcher.run_entry(config, entry, [str(tree / "a.txt")], FakeUI(apply=False))
        journal_dir = paths.state_dir() / "journal"
        assert not journal_dir.exists() or not list(journal_dir.iterdir())
        launcher.run_entry(config, entry, [str(tree / "a.txt")], FakeUI(apply=True))
        assert (tree / "za.txt").exists() and len(list(journal_dir.iterdir())) == 1

    def test_plugin_entry(self, tree: Path, tmp_path: Path) -> None:
        plugin = tmp_path / "marker_plugin.py"
        plugin.write_text(
            "from menuforge.core.command import Command\n"
            "class Marker(Command):\n"
            "    name = 'marker-test'\n    title = 'Marker'\n"
            "    def run(self, ctx, opts):\n"
            "        ctx.fs.write_bytes(ctx.selection[0] / 'marked', b'1')\n",
            "utf-8",
        )
        config, entry = entry_config("marker-test")
        config.settings.plugin_paths = [str(plugin)]
        launcher.run_entry(config, entry, [str(tree)], FakeUI())
        assert (tree / "marked").read_bytes() == b"1"


class TestMain:
    @pytest.fixture
    def ui(self, monkeypatch: pytest.MonkeyPatch) -> FakeUI:
        ui = FakeUI()
        monkeypatch.setattr(launcher, "make_ui", lambda: ui)
        return ui

    @pytest.fixture
    def config_file(self, tmp_path: Path) -> Path:
        path = tmp_path / "c.toml"
        path.write_text(
            "[settings]\ndebounce_ms = 0\n"
            "[[menu]]\nid = 'mk'\ncommand = 'new-folder'\noptions = { names = ['made'] }\n"
            "[[sendto]]\nname = 'Mk'\ncommand = 'new-folder'\noptions = { names = ['sent'] }\n",
            "utf-8",
        )
        return path

    def test_runs_entry(self, ui: FakeUI, config_file: Path, tree: Path) -> None:
        code = launcher.main(
            ["--config", str(config_file), "--entry", "mk", "--target", "background", str(tree)]
        )
        assert code == 0 and (tree / "made").is_dir() and ui.closed
        assert not (paths.state_dir() / "spool").exists(), "nothing to merge for one folder"

    def test_sendto_target_skips_aggregation(
        self, ui: FakeUI, config_file: Path, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "collect", lambda *a, **k: pytest.fail("must not aggregate"))
        base = ["--config", str(config_file), "--entry", "sendto-mk", "--target", "sendto"]
        assert launcher.main([*base, str(tree)]) == 0 and (tree / "sent").is_dir()

    def test_follower_exits_quietly(
        self, config_file: Path, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "make_ui", lambda: pytest.fail("a follower shows no UI"))
        monkeypatch.setattr(launcher, "collect", lambda *a, **k: None)
        assert launcher.main(["--config", str(config_file), "--entry", "mk", str(tree)]) == 0
        assert not (tree / "made").exists()

    def test_no_paths_is_a_no_op(self, config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(launcher, "make_ui", lambda: pytest.fail("nothing to show"))
        assert launcher.main(["--config", str(config_file), "--entry", "mk"]) == 0

    def test_stale_entry_id(self, ui: FakeUI, config_file: Path, tree: Path) -> None:
        code = launcher.main(["--config", str(config_file), "--entry", "gone", str(tree)])
        assert code == 1 and ui.closed
        ((title, text, error),) = ui.messages
        assert title == "Error" and error and "shell install" in text

    def test_bad_selection_is_a_clean_error(
        self, ui: FakeUI, config_file: Path, tree: Path
    ) -> None:
        code = launcher.main(["--config", str(config_file), "--entry", "mk", str(tree / "a.txt")])
        assert code == 1 and "folders, not files" in ui.messages[0][1]

    def test_config_error_is_a_clean_error(self, ui: FakeUI, tmp_path: Path, tree: Path) -> None:
        bad = tmp_path / "bad.toml"
        bad.write_text("[[menu]]\ncommand = 'rename'\nwat = 1\n", "utf-8")
        code = launcher.main(["--config", str(bad), "--entry", "rename", str(tree)])
        assert code == 1 and ui.messages[0][0] == "Error" and "unknown key" in ui.messages[0][1]

    def test_unexpected_exception_is_logged_and_shown(
        self, ui: FakeUI, config_file: Path, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def explode(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("kaboom")

        monkeypatch.setattr(launcher, "run_entry", explode)
        code = launcher.main(["--config", str(config_file), "--entry", "mk", str(tree)])
        assert (
            code == 1 and ui.messages[0][0] == "Unexpected error" and "kaboom" in ui.messages[0][1]
        )
        log_text = (paths.state_dir() / "launcher.log").read_text("utf-8")
        assert "RuntimeError: kaboom" in log_text and "Traceback" in log_text

    def test_broken_gui_does_not_mask_the_failure(
        self, config_file: Path, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def no_display() -> FakeUI:
            raise RuntimeError("no display")

        monkeypatch.setattr(launcher, "make_ui", no_display)
        assert launcher.main(["--config", str(config_file), "--entry", "mk", str(tree)]) == 1
        log_text = (paths.state_dir() / "launcher.log").read_text("utf-8")
        assert "no display" in log_text

    def test_drive_root_argument_is_repaired(
        self, ui: FakeUI, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[list[str]] = []
        monkeypatch.setattr(launcher, "run_entry", lambda c, e, sel, u: seen.append(sel))
        launcher.main(["--config", str(config_file), "--entry", "mk", 'Q:"'])
        assert seen == [["Q:\\"]]


class TestStartUp:
    def test_follower_loads_little(self) -> None:
        """Explorer starts one process per selected item, so each import counts."""
        code = (
            "import sys; import menuforge.shell.launcher as l; l._Arguments(['--entry', 'x']);"
            "print([m for m in ('argparse', 'logging', 'tkinter', 'menuforge.config.model')"
            " if m in sys.modules])"
        )
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert done.stdout.strip() == "[]", done.stderr

    def test_arguments(self) -> None:
        args = launcher._Arguments(["--config", "c.toml", "--entry", "e", "C:\\a b", "-x"])
        assert (args.entry, args.target, args.config) == ("e", "files", Path("c.toml"))
        assert args.paths == ["C:\\a b", "-x"]

    @pytest.mark.parametrize("argv", [[], ["--entry"], ["--entry", "e", "--other"]])
    def test_wrong_arguments(self, argv: list[str]) -> None:
        assert launcher.main(argv) == 2
