"""CLI management commands (shell, apps, sendto, config, undo) against fakes."""

import json
import os
from pathlib import Path

import pytest

from menuforge import cli
from menuforge.core import paths, winapi
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui import prompt


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
    """Make the CLI use an in-memory registry and record shell notifications."""
    backend = MemoryRegistry()
    backend.notifications = 0  # type: ignore[attr-defined]
    monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)

    def notify(path: str | None = None) -> None:
        backend.notifications += 1  # type: ignore[attr-defined]

    monkeypatch.setattr(winapi, "notify_shell_changed", notify)
    return backend


class TestShell:
    def test_install_status_uninstall(
        self, reg: MemoryRegistry, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["shell", "status"]) == 0 and "Not installed" in capsys.readouterr().out
        assert cli.main(["shell", "install"]) == 0
        out = capsys.readouterr().out
        assert "Context menu installed" in out and "Shift+F10" in out
        assert reg.exists(
            "HKCU\\Software\\Classes\\*\\shell\\MenuForge\\shell\\01_copy-path\\command"
        )
        assert cli.main(["shell", "status"]) == 0
        status = capsys.readouterr().out
        assert "Installed:" in status and status.count("MenuForge") == 5
        assert cli.main(["shell", "uninstall"]) == 0 and "removed (5" in capsys.readouterr().out
        assert not reg.exists("HKCU\\Software\\Classes\\*\\shell\\MenuForge")
        assert reg.notifications == 2  # type: ignore[attr-defined]

    def test_install_refuses_invalid_config(
        self, reg: MemoryRegistry, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config = tmp_path / "c.toml"
        config.write_text("[[menu]]\ncommand = 'does-not-exist'\n", "utf-8")
        assert cli.main(["shell", "install", "--config", str(config)]) == 2
        assert "does-not-exist" in capsys.readouterr().err
        assert reg.subkeys("HKCU\\Software\\Classes\\*\\shell") == [], "nothing written"

    def test_plan_prints_without_touching_registry(
        self, reg: MemoryRegistry, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["shell", "plan"]) == 0
        out = capsys.readouterr().out
        assert "MUIVerb = MenuForge" in out and "(default) = " in out and reg._keys == {}

    def test_embeds_explicit_config_path(self, reg: MemoryRegistry, tmp_path: Path) -> None:
        config = tmp_path / "my config.toml"
        config.write_text("[[menu]]\ncommand = 'copy-path'\n", "utf-8")
        assert cli.main(["shell", "install", "--config", str(config)]) == 0
        command = reg.values(
            "HKCU\\Software\\Classes\\*\\shell\\MenuForge\\shell\\01_copy-path\\command"
        )[""]
        assert f'--config "{config}"' in str(command)


class TestApps:
    @pytest.fixture(autouse=True)
    def populate(self, reg: MemoryRegistry) -> None:
        reg.set_value("HKCR\\*\\shell\\edit", "", "&Edit")
        reg.set_value("HKCR\\Drive\\shellex\\ContextMenuHandlers\\Scanner", "", "{CAFE}")

    def test_list(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["apps", "list"]) == 0
        out = capsys.readouterr().out
        assert "All files  [*]" in out and "on  */verb/edit" in out and "Drives  [Drive]" in out
        assert cli.main(["apps", "list", "--json"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert {c["ref"] for c in listed} == {"*/verb/edit", "Drive/handler/Scanner"}

    def test_disable_and_enable(
        self, reg: MemoryRegistry, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["apps", "disable", "Drive/handler/Scanner"]) == 0
        assert "Disabled: Scanner" in capsys.readouterr().out
        assert (
            cli.main(["apps", "list"]) == 0
            and "OFF Drive/handler/Scanner" in capsys.readouterr().out
        )
        assert cli.main(["apps", "enable", "Drive/handler/Scanner"]) == 0
        assert "Enabled: Scanner" in capsys.readouterr().out

    def test_errors(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["apps", "disable"]) == 2 and "give a reference" in capsys.readouterr().err
        assert cli.main(["apps", "disable", "*/verb/nope"]) == 1
        assert "no such command" in capsys.readouterr().err


class TestSendTo:
    @pytest.fixture
    def config(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
        path = tmp_path / "c.toml"
        path.write_text(
            "[[sendto]]\nname = 'Stash'\ncommand = 'copy-to'\noptions = { to = 'D:/s' }\n", "utf-8"
        )
        return path

    def test_list(self, config: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["sendto", "list", "--config", str(config)]) == 0
        assert capsys.readouterr().out.strip().endswith(os.path.join("SendTo", "Stash.lnk"))

    def test_sync(
        self, config: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from menuforge.shell import sendto

        monkeypatch.setattr(sendto, "sync", lambda cfg: (len(cfg.sendto), 0))
        assert cli.main(["sendto", "sync", "--config", str(config)]) == 0
        assert "1 shortcut(s) written, 0 removed" in capsys.readouterr().out


class TestConfigAndUndo:
    def test_default_and_edit(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["config", "default"]) == 0 and "[settings]" in capsys.readouterr().out
        assert cli.main(["config", "edit"]) == 2 and "config init" in capsys.readouterr().err
        opened: list[Path] = []
        monkeypatch.setattr(os, "startfile", opened.append, raising=False)
        cli.main(["config", "init"])
        assert cli.main(["config", "edit"]) == 0 and opened == [paths.config_path()]

    def test_show_includes_sendto_and_separators(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config = tmp_path / "c.toml"
        config.write_text(
            "[[menu]]\ncommand = 'copy-path'\noptions = { quote = true }\n"
            "[[menu]]\nseparator = true\n"
            "[[sendto]]\nname = 'Stash'\ncommand = 'copy-to'\noptions = { to = 'x' }\n",
            "utf-8",
        )
        assert cli.main(["config", "show", "--config", str(config)]) == 0
        out = capsys.readouterr().out
        assert "copy-path  [copy-path]  {'quote': True}" in out and "--------" in out
        assert "Send To:" in out and "Stash  [sendto-stash]" in out

    def test_undo_dry_run_and_conflict(
        self, tree: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cli.main(["rename", str(tree / "a.txt"), "--rule", "prefix:x"])
        capsys.readouterr()
        assert cli.main(["undo", "--dry-run"]) == 0
        assert "Would revert 1 operation(s) of 'rename'" in capsys.readouterr().out
        assert (tree / "xa.txt").exists()
        (tree / "a.txt").write_text("someone recreated it")
        assert cli.main(["undo"]) == 1
        assert "original location is occupied" in capsys.readouterr().err
        assert (tree / "xa.txt").exists() and (tree / "a.txt").read_text() == "someone recreated it"
        (tree / "a.txt").unlink()
        assert cli.main(["undo"]) == 0 and (tree / "a.txt").read_bytes() == b"alpha\n"


class TestCliEdges:
    def test_missing_required_option_is_asked_when_interactive(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Scripted(prompt.NullPrompter):
            interactive = True

            def form(self, title, specs, initial):  # type: ignore[no-untyped-def]
                assert [s.name for s in specs] == ["to"]
                return {"to": str(tree.parent / "asked")}

        monkeypatch.setattr(prompt, "default_prompter", Scripted)
        assert cli.main(["copy-to", str(tree / "a.txt")]) == 0
        assert (tree.parent / "asked" / "a.txt").exists()

    def test_keyboard_interrupt_exit_code(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from menuforge.commands.folders import FolderSize

        def interrupted(self: object, ctx: object, opts: object) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(FolderSize, "run", interrupted)
        assert (
            cli.main(["folder-size", str(tree)]) == 130 and "Cancelled" in capsys.readouterr().err
        )

    def test_quiet_prints_only_errors(self, tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert (
            cli.main(
                ["rename", str(tree / "a.txt"), str(tree / "c.log"), "--rule", "suffix:?", "-q"]
            )
            == 1
        )
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err.count("! rename") == 2

    def test_output_survives_unencodable_characters(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import io
        import sys

        raw = io.BytesIO()
        monkeypatch.setattr(
            sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        )
        cli._print("snowman ☃ ok")
        sys.stdout.flush()
        assert raw.getvalue().strip() == b"snowman ? ok"

    def test_module_entry_point(self) -> None:
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "-m", "menuforge", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0 and result.stdout.startswith("MenuForge ")
