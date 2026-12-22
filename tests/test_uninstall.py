"""``menuforge uninstall``: removes all of ours, nothing else, and can be undone."""

import copy
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core import paths, winapi
from menuforge.shell import apps, backup, hotkeys, menu, removal, sendto
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui import prompt
from tests.fakes import FakeUI

CLSID = "{11111111-2222-3333-4444-555555555555}"
FOREIGN_CLSID = "{99999999-2222-3333-4444-555555555555}"
VERBS = f"{apps.USER_CLASSES}\\*\\shell"
OURS = "MenuForge: zip".encode("utf-16-le")


def state(backend: MemoryRegistry) -> dict[str, Any]:
    return copy.deepcopy({key: entry for key, entry in backend._keys.items() if entry[1]})


@pytest.fixture
def clean(monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
    """A PC with other programs, and switches that somebody else set."""
    backend = MemoryRegistry()
    backend.set_value("HKCR\\*\\shell\\edit", "", "Edit")
    backend.set_value("HKCR\\*\\shellex\\ContextMenuHandlers\\Zipper", "", CLSID)
    backend.set_value(f"{VERBS}\\theirs", "LegacyDisable", "")
    backend.set_value(apps.BLOCKED, FOREIGN_CLSID, "blocked by the user")
    monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
    monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
    return backend


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    target = sendto.sendto_dir()
    target.mkdir(parents=True)
    (target / "Mine.lnk").write_bytes(b"the user's own")
    return target


def install_everything(folder: Path) -> None:
    assert cli.main(["shell", "install"]) == 0
    assert cli.main(["apps", "disable", "*/verb/edit"]) == 0
    assert cli.main(["apps", "disable", "*/handler/Zipper"]) == 0
    (folder / "Zip.lnk").write_bytes(OURS)
    assert cli.main(["hotkeys", "sync"]) == 0 and (hotkeys.folder() / "UUID.lnk").exists()


def test_removes_all_of_ours_and_nothing_else(
    clean: MemoryRegistry, folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = state(clean)
    install_everything(folder)
    installed = state(clean)
    count = len(backup.listing())
    assert cli.main(["uninstall", "--yes"]) == 0
    assert state(clean) == before
    assert not clean.exists(f"{VERBS}\\edit"), "no empty key is left to become a dead entry"
    assert [p.name for p in folder.iterdir()] == ["Mine.lnk"]
    assert not hotkeys.folder().exists(), "the folder in the Start menu goes too"
    (keys,) = backup.backups_dir().glob("*-hotkeys")
    assert (keys / "UUID.lnk").is_file()
    (kept,) = backup.backups_dir().glob("*-sendto")
    assert (kept / "Zip.lnk").read_bytes() == OURS

    assert len(backup.listing()) == count + 1, "the registry part is one change"
    assert cli.main(["shell", "restore"]) == 0
    assert state(clean) == installed
    assert cli.main(["uninstall", "--yes"]) == 0 and state(clean) == before
    capsys.readouterr()
    assert cli.main(["uninstall"]) == 0
    assert "Nothing to remove" in capsys.readouterr().out


def test_dry_run_changes_nothing(
    clean: MemoryRegistry, folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install_everything(folder)
    installed, backups = state(clean), sorted(backup.backups_dir().iterdir())
    capsys.readouterr()
    assert cli.main(["uninstall", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Would remove" in out and "Zip.lnk" in out and CLSID in out and "\\edit" in out
    assert "Mine.lnk" not in out and FOREIGN_CLSID not in out and "theirs" not in out
    assert state(clean) == installed and (folder / "Zip.lnk").exists()
    assert sorted(backup.backups_dir().iterdir()) == backups


def test_asks_first(clean: MemoryRegistry, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_everything(folder)
    installed = state(clean)
    monkeypatch.setattr(prompt, "default_prompter", prompt.NullPrompter)
    assert cli.main(["uninstall"]) == 2, "no terminal to ask in: --yes is needed"
    monkeypatch.setattr(prompt, "default_prompter", lambda: FakeUI(confirm=False))
    assert cli.main(["uninstall"]) == 130
    assert state(clean) == installed and (folder / "Zip.lnk").exists()
    monkeypatch.setattr(prompt, "default_prompter", lambda: FakeUI(confirm=True))
    assert cli.main(["uninstall"]) == 0 and menu.owned_keys(clean) == []


def test_works_without_a_usable_config_or_manifest(clean: MemoryRegistry, folder: Path) -> None:
    before = state(clean)
    install_everything(folder)
    for path in (paths.config_path(), model.state_path(None), paths.state_dir() / "sendto.json"):
        path.write_text("{ not valid", "utf-8")
    assert cli.main(["uninstall", "--yes"]) == 0
    assert state(clean) == before and not (folder / "Zip.lnk").exists()


def test_switch_of_a_program_that_is_gone_is_still_found(
    clean: MemoryRegistry, folder: Path
) -> None:
    install_everything(folder)
    clean.delete_tree("HKCR\\*\\shell\\edit")
    clean.delete_tree("HKCR\\*\\shellex")
    assert cli.main(["uninstall", "--yes"]) == 0
    assert not clean.exists(f"{VERBS}\\edit")
    assert clean.values(apps.BLOCKED) == {FOREIGN_CLSID: "blocked by the user"}


def test_failed_registry_part_is_rolled_back_and_the_rest_still_goes(
    clean: MemoryRegistry, folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install_everything(folder)
    installed = state(clean)

    class Stubborn(MemoryRegistry):
        calls = 0

        def delete_value(self, key: str, name: str) -> None:
            Stubborn.calls += 1
            if Stubborn.calls == 2:
                raise PermissionError(5, "Access is denied")
            super().delete_value(key, name)

    clean.__class__ = Stubborn
    assert cli.main(["uninstall", "--yes"]) == 1
    captured = capsys.readouterr()
    assert "rolled back" in captured.err and "Removed from the registry" not in captured.out
    assert state(clean) == installed and not (folder / "Zip.lnk").exists()


def test_failed_shortcut_removal_puts_them_back(
    clean: MemoryRegistry, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_everything(folder)
    (folder / "Another.lnk").write_bytes(OURS)
    real = Path.unlink

    def locked(self: Path, missing_ok: bool = False) -> None:
        if self.name == "Zip.lnk":
            raise PermissionError(13, "in use")
        real(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)
    assert cli.main(["uninstall", "--yes"]) == 1
    assert {p.name for p in folder.iterdir()} == {"Mine.lnk", "Zip.lnk", "Another.lnk"}
    assert menu.owned_keys(clean) == [], "the registry part does not depend on it"


def test_missing_send_to_folder(clean: MemoryRegistry, tmp_path: Path) -> None:
    assert not removal.build_plan(clean, tmp_path / "nowhere")
