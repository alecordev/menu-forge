"""Configuration, context-menu registration, launcher aggregation and the CLI."""

import json
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core import paths
from menuforge.errors import CommandError, ConfigError
from menuforge.shell import apps, launcher, menu
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import full_config

LAUNCHER = ["pythonw.exe", "-m", "menuforge.shell.launcher"]


def config_from(text: str) -> model.Config:
    return model.parse(tomllib.loads(textwrap.dedent(text)))


class TestConfig:
    def test_full_menu_is_valid_and_covers_every_command(self) -> None:
        config = full_config()
        assert model.validate_commands(config) == []
        used = {e.command for e in config.entries()}
        from menuforge.commands import BUILTINS

        assert set(BUILTINS) == used, "every built-in should be in the menu"

    def test_user_file_and_explicit_path(self, tmp_path: Path) -> None:
        path = tmp_path / "custom.toml"
        path.write_text('[settings]\nsubmenu = false\n[[menu]]\ncommand = "rename"\n', "utf-8")
        config = model.load(path)
        assert config.source == path and not config.settings.submenu
        assert [e.id for e in config.entries()] == ["rename"]
        with pytest.raises(ConfigError, match="not found"):
            model.load(tmp_path / "missing.toml")
        paths.config_path().write_text("[[menu]]\nseparator = true\n", "utf-8")
        assert model.load().source == paths.config_path()

    def test_ids_and_lookup(self) -> None:
        config = config_from("""
            [[menu]]
            title = "Copy as"
              [[menu.items]]
              title = "File Name!"
              command = "copy-path"
              options = { format = "name" }
            [[sendto]]
            name = "Backup"
            command = "copy-to"
            options = { to = "D:/b" }
        """)
        assert [e.id for e in config.entries()] == ["file-name", "sendto-backup"]
        assert config.find("file-name").options == {"format": "name"}
        assert config.find("nope") is None

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("nonsense = 1", "unknown top-level"),
            ("[settings]\nbogus = 1", "unknown option"),
            ("[settings]\nworkers = 'many'", "expected a whole number"),
            ("[[menu]]\ntitle = 'x'", "needs 'command'"),
            ("[[menu]]\ncommand = 'rename'\ncolour = 'red'", "unknown key"),
            ("[[menu]]\ncommand = 'rename'\nenabled = 'yes'", "expected bool"),
            ("[[menu]]\ncommand = 'rename'\nitems = [{command = 'touch'}]", "not both"),
            ("[[menu]]\nseparator = true\ncommand = 'rename'", "separator cannot"),
            ("[[menu]]\ncommand = 'rename'\n[[menu]]\ncommand = 'rename'", "duplicate entry id"),
            ("[[menu]]\ncommand = 'rename'\nid = 'a b'", "use only letters"),
            ("[[menu]]\ncommand = 'rename'\nwhen = { sometimes = true }", "unknown option"),
            ("[[menu]]\nitems = [{command = 'touch'}]", "needs a 'title'"),
            ("[[sendto]]\ncommand = 'copy-to'", "needs a 'name'"),
        ],
    )
    def test_rejects(self, text: str, message: str) -> None:
        with pytest.raises(ConfigError, match=message):
            model.parse(tomllib.loads(text))

    def test_bad_toml_names_the_file(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.toml"
        path.write_text("[[menu]\n", "utf-8")
        with pytest.raises(ConfigError, match=r"bad\.toml"):
            model.load(path)

    def test_validate_commands(self) -> None:
        config = config_from("""
            [[menu]]
            command = "no-such-command"
            [[menu]]
            id = "bad-option"
            command = "rename"
            options = { colour = "red" }
            [[menu]]
            id = "bad-value"
            command = "copy-path"
            options = { format = "telepathy" }
            [[menu]]
            id = "bad-ask"
            command = "touch"
            ask = ["nonexistent"]
            [[menu]]
            id = "missing-required"
            command = "exec"
            [[menu]]
            id = "fine"
            command = "copy-to"
        """)
        problems = "\n".join(model.validate_commands(config))
        for fragment in (
            "no-such-command",
            "bad-option",
            "bad-value",
            "bad-ask",
            "missing-required",
        ):
            assert fragment in problems
        assert "'fine'" not in problems, "prompted options need no preset"


class TestMenuPlan:
    CONFIG = """
        [settings]
        menu_title = "Tools"
        icon = "x.ico"
        [[menu]]
        id = "path"
        command = "copy-path"
        [[menu]]
        separator = true
        [[menu]]
        title = "More"
          [[menu.items]]
          id = "sizes"
          command = "folder-size"
          [[menu.items]]
          id = "hidden-one"
          command = "touch"
          enabled = false
        [[menu]]
        id = "sha"
        title = "Hash it"
        command = "checksum"
        icon = "h.ico"
        when = { files = true, dirs = false, extensions = [".iso", "img"], max = 1, shift = true }
    """

    def plan(self, text: str | None = None) -> dict[str, dict]:
        keys = menu.build_plan(config_from(text or self.CONFIG), LAUNCHER)
        return {k.path.removeprefix("HKCU\\Software\\Classes\\"): k.values for k in keys}

    def test_files_target(self) -> None:
        plan = self.plan()
        root = "*\\shell\\MenuForge"
        assert plan[root] == {
            "MUIVerb": "Tools",
            "SubCommands": "",
            "Icon": "x.ico",
            "MultiSelectModel": "Player",
        }
        assert plan[f"{root}\\shell\\01_path"] == {
            "MUIVerb": "Copy path",
            "MultiSelectModel": "Player",
        }
        command = plan[f"{root}\\shell\\01_path\\command"][""]
        assert command == 'pythonw.exe -m menuforge.shell.launcher --entry path --target files "%1"'
        sha = plan[f"{root}\\shell\\02_sha"]
        assert sha == {
            "MUIVerb": "Hash it",
            "Extended": "",
            "AppliesTo": 'System.FileName:"*.iso" OR System.FileName:"*.img"',
            "MultiSelectModel": "Single",
            "Icon": "h.ico",
            "CommandFlags": 0x20,
        }
        assert not any("More" in k or "sizes" in k for k in plan if k.startswith("*")), (
            "a submenu with no entry for files must not appear"
        )

    def test_folder_and_background_targets(self) -> None:
        plan = self.plan()
        more = "Directory\\shell\\MenuForge\\shell\\02_menu"
        assert plan[more] == {
            "MUIVerb": "More",
            "SubCommands": "",
            "CommandFlags": 0x20,
            "MultiSelectModel": "Player",
        }
        background = plan["Directory\\Background\\shell\\MenuForge"]
        assert "MultiSelectModel" not in background
        assert f"{more}\\shell\\01_sizes\\command" in plan
        assert not any("hidden-one" in k for k in plan)
        assert not any(k.startswith("Directory\\shell") and "sha" in k for k in plan)
        background = plan["Directory\\Background\\shell\\MenuForge\\shell\\01_path\\command"][""]
        assert background.endswith('--target background "%V"')
        assert (
            "MultiSelectModel"
            not in plan["Directory\\Background\\shell\\MenuForge\\shell\\01_path"]
        )
        assert not any(k.startswith("Drive") for k in plan)

    def test_flat_menu(self) -> None:
        plan = self.plan(self.CONFIG.replace("[settings]", "[settings]\nsubmenu = false"))
        assert "*\\shell\\MenuForge.01_path\\command" in plan
        assert "*\\shell\\MenuForge" not in plan

    def test_paths_with_spaces_are_quoted(self) -> None:
        launcher_argv = [
            "C:\\Program Files\\py\\pythonw.exe",
            "-m",
            "x",
            "--config",
            "C:\\my cfg.toml",
        ]
        keys = menu.build_plan(config_from(self.CONFIG), launcher_argv)
        command = next(k.values[""] for k in keys if k.path.endswith("01_path\\command"))
        assert command.startswith(
            '"C:\\Program Files\\py\\pythonw.exe" -m x --config "C:\\my cfg.toml" '
        )

    def test_install_is_idempotent_and_uninstall_is_scoped(self) -> None:
        backend = MemoryRegistry()
        foreign = "HKCU\\Software\\Classes\\*\\shell\\OtherApp"
        backend.set_value(foreign, "MUIVerb", "Other")
        config = config_from(self.CONFIG)
        count = menu.install(config, backend, LAUNCHER)
        snapshot = dict(backend._keys)
        assert menu.install(config, backend, LAUNCHER) == count and backend._keys == snapshot
        assert len(menu.owned_keys(backend)) == 3

        flat = config_from(self.CONFIG.replace("[settings]", "[settings]\nsubmenu = false"))
        menu.install(flat, backend, LAUNCHER)
        assert not backend.exists("HKCU\\Software\\Classes\\*\\shell\\MenuForge"), (
            "old layout removed"
        )
        assert menu.uninstall(backend) > 0 and menu.owned_keys(backend) == []
        assert backend.values(foreign) == {"MUIVerb": "Other"}

    def test_default_config_plan_ids_resolve(self) -> None:
        config = full_config()
        for key in menu.build_plan(config, LAUNCHER):
            if key.path.endswith("\\command"):
                entry_id = key.values[""].split("--entry ")[1].split(" ")[0]
                assert config.find(entry_id) is not None


class TestApps:
    @pytest.fixture
    def backend(self) -> MemoryRegistry:
        reg = MemoryRegistry()
        reg.set_value("HKCR\\*\\shell\\edit", "", "&Edit")
        reg.set_value("HKCR\\*\\shell\\MenuForge", "MUIVerb", "MenuForge")
        reg.set_value("HKCR\\Directory\\shell\\git_gui", "MUIVerb", "Git GUI Here")
        reg.set_value("HKCR\\*\\shellex\\ContextMenuHandlers\\7-Zip", "", "{23170F69}")
        reg.set_value("HKCR\\*\\shellex\\ContextMenuHandlers\\{AAAA}", "", "Named Handler")
        reg.set_value("HKCR\\*\\shellex\\ContextMenuHandlers\\Junk", "", "not-a-clsid")
        return reg

    def test_list(self, backend: MemoryRegistry) -> None:
        found = {c.ref: c for c in apps.list_commands(backend)}
        assert set(found) == {
            "*/verb/edit", "Directory/verb/git_gui", "*/handler/7-Zip", "*/handler/{AAAA}",
        }  # fmt: skip
        assert (
            found["*/verb/edit"].label == "&Edit" and found["*/handler/7-Zip"].clsid == "{23170F69}"
        )
        assert found["*/handler/{AAAA}"].label == "Named Handler" and all(
            c.enabled for c in found.values()
        )

    def test_disable_enable_roundtrip(self, backend: MemoryRegistry) -> None:
        apps.set_enabled(backend, "*/verb/edit", False)
        apps.set_enabled(backend, "*/HANDLER/7-zip", False)
        assert backend.values("HKCU\\Software\\Classes\\*\\shell\\edit") == {
            "LegacyDisable": "",
            "DisabledByMenuForge": "",
        }
        assert "{23170F69}" in backend.values(apps.BLOCKED)
        assert backend.values("HKCR\\*\\shell\\edit") == {"": "&Edit"}, "never touches HKCR"
        # The fake has no HKCU->HKCR merge, so check the blocked list (which is HKCU) end to end.
        handler = next(c for c in apps.list_commands(backend) if c.name == "7-Zip")
        assert not handler.enabled
        apps.set_enabled(backend, "*/handler/7-Zip", True)
        apps.set_enabled(backend, "*/verb/edit", True)
        assert backend.values(apps.BLOCKED) == {}
        assert backend.values("HKCU\\Software\\Classes\\*\\shell\\edit") == {}
        with pytest.raises(CommandError):
            apps.set_enabled(backend, "*/verb/nope", False)


class TestCollect:
    def test_single_process(self, tmp_path: Path) -> None:
        assert launcher.collect("e", ["a", "b", "a"], 0.01, tmp_path) == ["a", "b"]
        assert list(tmp_path.iterdir()) == []

    def test_follower_defers_to_live_leader(self, tmp_path: Path) -> None:
        (tmp_path / "e.lock").touch()
        assert launcher.collect("e", ["x"], 0.01, tmp_path) is None
        (tmp_path / "e.lock").unlink()
        assert launcher.collect("e", ["y"], 0.01, tmp_path) == ["x", "y"], (
            "leader picks up the orphan"
        )

    def test_stale_lock_is_taken_over(self, tmp_path: Path) -> None:
        import os

        (tmp_path / "e.lock").touch()
        os.utime(tmp_path / "e.lock", (1, 1))
        assert launcher.collect("e", ["x"], 0.01, tmp_path) == ["x"]

    def test_entries_do_not_mix(self, tmp_path: Path) -> None:
        (tmp_path / "a.b.lock").touch()
        launcher.collect("a.b", ["other"], 0.01, tmp_path)
        assert launcher.collect("a", ["mine"], 0.01, tmp_path) == ["mine"]

    def test_concurrent_processes_yield_exactly_one_full_selection(self, tmp_path: Path) -> None:
        """Simulates Explorer starting one launcher per selected file."""
        script = (
            "import sys, json; from pathlib import Path; from menuforge.shell import launcher; "
            "r = launcher.collect('entry', [sys.argv[2]], 1.5, Path(sys.argv[1])); "
            "print(json.dumps(r))"
        )
        count = 12
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", script, str(tmp_path), f"C:\\file {i}.txt"],
                stdout=subprocess.PIPE,
                text=True,
            )
            for i in range(count)
        ]
        results = [json.loads(p.communicate(timeout=60)[0]) for p in procs]
        leaders = [r for r in results if r]
        merged = sorted(path for r in leaders for path in r)
        assert merged == sorted(f"C:\\file {i}.txt" for i in range(count)), (
            "no path lost or duplicated"
        )
        assert len(leaders) == 1, f"expected one leader, got {len(leaders)}"
        assert list(tmp_path.iterdir()) == []


class TestCli:
    def test_overview_version_and_listing(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main([]) == 0 and "menuforge <command>" in capsys.readouterr().out
        assert cli.main(["--version"]) == 0 and "MenuForge" in capsys.readouterr().out
        assert cli.main(["commands"]) == 0
        out = capsys.readouterr().out
        assert "rename" in out and "Clipboard" in out
        assert cli.main(["commands", "--json"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert {"name", "options", "destructive"} <= set(listed[0])

    def test_help_for_command(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exit_info:
            cli.main(["help", "sync"])
        out = capsys.readouterr().out
        assert exit_info.value.code == 0 and "--mode {update,mirror,two-way}" in out
        assert "--dry-run" in out

    def test_run_command_text_and_json(
        self, tree: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code = cli.main(["rename", str(tree / "a.txt"), "--rule", "prefix:x-", "--dry-run"])
        out = capsys.readouterr().out
        assert code == 0 and "1 planned" in out and (tree / "a.txt").exists()
        code = cli.main(["checksum", str(tree / "a.txt"), "--algorithm", "md5", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert (
            code == 0
            and payload["data"]["algorithm"] == "md5"
            and payload["summary"] == {"info": 1}
        )

    def test_flags_map_to_options(self, tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        dest = tree.parent / "out"
        code = cli.main(
            ["copy-to", str(tree), "--to", str(dest), "--include", "*.txt", "--include", "*.log",
             "--flatten", "--conflict", "skip", "-q"]
        )  # fmt: skip
        assert code == 0 and capsys.readouterr().out == ""
        assert sorted(p.name for p in dest.iterdir()) == ["a.txt", "b.TXT", "c.log", "d.txt"]

    def test_wildcards_are_expanded(self, tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["copy-path", str(tree / "*.txt"), "--format", "name", "--json", "-n"]) == 0
        assert json.loads(capsys.readouterr().out)["data"]["text"].splitlines() == [
            "a.txt",
            "b.TXT",
        ]
        assert cli.main(["copy-path", str(tree / "*.nothing"), "-n"]) == 2

    def test_exit_codes(self, tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["no-such-thing"]) == 1 and "unknown command" in capsys.readouterr().err
        assert cli.main(["rename", str(tree / "a.txt")]) == 2  # no rules
        assert cli.main(["copy-to", str(tree / "a.txt")]) == 2  # required --to, non-interactive
        assert cli.main(["rename", str(tree / "missing"), "--rule", "trim"]) == 1
        assert cli.main(["rename", str(tree / "a.txt"), "--rule", "suffix:?"]) == 1  # report error
        assert cli.main(["--config", "x"]) == 1

    def test_delete_needs_yes_when_not_interactive(self, tree: Path) -> None:
        assert cli.main(["delete-permanent", str(tree / "a.txt")]) == 2
        assert (tree / "a.txt").exists()
        assert cli.main(["delete-permanent", str(tree / "a.txt"), "--yes"]) == 0
        assert not (tree / "a.txt").exists()

    def test_undo(self, tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["undo"]) == 0 and "Nothing to undo" in capsys.readouterr().out
        cli.main(["rename", str(tree / "a.txt"), "--rule", "case:upper"])
        assert (tree / "A.txt").exists() and cli.main(["undo", "--list"]) == 0
        assert "rename" in capsys.readouterr().out
        assert cli.main(["undo"]) == 0 and "a.txt" in [p.name for p in tree.iterdir()]

    def test_config_commands(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["config", "path"]) == 0
        path = Path(capsys.readouterr().out.strip())
        assert path == paths.config_path() and not path.exists()
        assert cli.main(["config", "init"]) == 0 and path.exists()
        assert cli.main(["config", "init"]) == 2, "refuses to overwrite"
        assert cli.main(["config", "init", "--force"]) == 0
        capsys.readouterr()
        assert cli.main(["config", "validate"]) == 0 and "OK:" in capsys.readouterr().out
        assert cli.main(["config", "show"]) == 0 and "Copy as >" in capsys.readouterr().out
        assert cli.main(["config", "init", "--force", "--full"]) == 0
        assert path.read_text("utf-8") == model.default_text(full=True)
        capsys.readouterr()
        assert cli.main(["config", "default", "--full"]) == 0
        assert "take-ownership" in capsys.readouterr().out
        assert cli.main(["config", "show", "--full"]) == 2
        path.write_text('[[menu]]\ncommand = "rename"\noptions = { nope = 1 }\n', "utf-8")
        assert cli.main(["config", "validate"]) == 2 and "nope" in capsys.readouterr().err

    def test_shell_plan_and_plugin_from_config(
        self, tmp_path: Path, tree: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        plugin = tmp_path / "shout.py"
        plugin.write_text(
            textwrap.dedent("""
            import dataclasses
            from menuforge.core.command import Command
            from menuforge.core.options import opt

            @dataclasses.dataclass
            class ShoutOptions:
                times: int = opt(1, help="How many exclamation marks")

            class Shout(Command):
                name = "shout"
                title = "Shout"
                description = "Example plugin."
                Options = ShoutOptions

                def run(self, ctx, opts):
                    for path in ctx.selection:
                        ctx.report.info("shout", path.name.upper() + "!" * opts.times)
            """),
            "utf-8",
        )
        config = tmp_path / "c.toml"
        config.write_text(
            f"[settings]\nplugin_paths = ['{plugin.as_posix()}']\n"
            "[[menu]]\ncommand = 'shout'\noptions = { times = 2 }\n",
            "utf-8",
        )
        args = ["--config", str(config)]
        assert cli.main(["shout", str(tree / "a.txt"), "--times", "3", *args]) == 0
        assert "A.TXT!!!" in capsys.readouterr().out
        assert cli.main(["config", "validate", *args]) == 0
        capsys.readouterr()
        assert cli.main(["shell", "plan", *args]) == 0
        out = capsys.readouterr().out
        assert (
            "--entry shout --target files" in out
            and "MUIVerb = Shout" in out
            and str(config) in out
        )
        assert cli.main(["commands", *args]) == 0 and "[plugin]" in capsys.readouterr().out
