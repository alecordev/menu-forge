"""Shared fixtures. Every test runs with MenuForge's config/state in a temp folder."""

import os
import tomllib
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from menuforge.commands import access, system
from menuforge.config.model import Config, Settings, default_text, parse
from menuforge.core import lock, recycling, winapi
from menuforge.core.clipboard import MemoryClipboard
from menuforge.core.context import Context, make_journal
from menuforge.core.options import build
from menuforge.core.registry import registry
from menuforge.core.util import unique_path
from menuforge.shell import explorer, forget
from menuforge.shell.registry import MemoryRegistry
from menuforge.ui.prompt import NullPrompter

# What would lock, restart, empty or change the developer's PC: a test that needs one of
# these puts its own in its place.
_DESKTOP = (
    "shell_open", "lock_workstation", "disconnect_session", "suspend", "quit_explorer",
    "refresh_explorer", "empty_recycle_bin", "trim_memory", "select_all_in_explorer",
    "block_input", "enable_file_privileges", "set_security",
)  # fmt: skip


def full_config() -> Config:
    """The menu of `config init --full`, which has every command."""
    return parse(tomllib.loads(default_text(full=True)))


def _untouchable(name: str, *_args: object, **_kwargs: object) -> None:
    raise AssertionError(f"a test reached winapi.{name}")


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    home = tmp_path_factory.mktemp("menuforge-home")
    monkeypatch.setenv("MENUFORGE_HOME", str(home))
    # Send To and the Start menu are looked for here.
    monkeypatch.setenv("APPDATA", str(home / "appdata"))
    # Nothing of the user's PC: no waiting process, no keys, no messages to Explorer.
    monkeypatch.setattr(forget, "start", lambda token, seconds: None)
    monkeypatch.setattr(winapi, "hotkey_is_free", lambda code: True)
    monkeypatch.setattr(winapi, "typed_with", lambda code: "")
    monkeypatch.setattr(winapi, "notify_shortcut", lambda path, created: None)
    memory = MemoryRegistry()
    monkeypatch.setattr(explorer, "registry", lambda: memory)
    for name in _DESKTOP:
        monkeypatch.setattr(winapi, name, partial(_untouchable, name))
    for module in (access, system):  # nor may these start a program, such as icacls or shutdown
        for name in ("start", "start_line"):
            monkeypatch.setattr(module, name, partial(_untouchable, name))
    # Never wait for, or hold up, a real MenuForge or a test run in parallel.
    monkeypatch.setattr(lock, "NAMESPACE", f"MenuForge-test-{os.getpid()}")
    return home


@pytest.fixture(autouse=True)
def recycle_bin(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Stands in for the real Recycle Bin, which no test may touch unless marked system."""
    folder = tmp_path_factory.mktemp("recycle-bin")
    if request.node.get_closest_marker("system"):
        return folder

    def recycle(*items: str) -> None:
        winapi._dll("shell32")  # still refuses off Windows
        for path in items:
            os.rename(path, unique_path(folder / Path(path).name))

    monkeypatch.setattr(winapi, "recycle", recycle)
    # The result must not depend on how the bin of this PC is set up.
    monkeypatch.setattr(recycling, "_registry", MemoryRegistry)
    return folder


class Runner:
    """Runs a command the way the CLI does, minus argument parsing."""

    def __init__(self) -> None:
        self.clipboard = MemoryClipboard()
        self.prompter: Any = NullPrompter()
        self.settings = Settings()

    def __call__(
        self,
        name: str,
        selection: list[Path],
        /,
        *,
        dry_run: bool = False,
        yes: bool = True,
        workers: int = 4,
        **options: Any,
    ) -> Context:
        cls = registry.get(name)
        settings = self.settings
        ctx = Context(
            selection=list(selection),
            cwd=selection[0].parent if selection else Path.cwd(),
            dry_run=dry_run,
            assume_yes=yes,
            workers=workers,
            settings=settings,
            prompter=self.prompter,
            clipboard=self.clipboard,
            journal=make_journal(settings, name, dry_run),
        )
        cls().execute(ctx, build(cls.Options, options))
        return ctx


@pytest.fixture
def run() -> Runner:
    return Runner()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A small folder tree:

    root/a.txt  root/b.TXT  root/c.log  root/sub/d.txt  root/sub/deep/e.bin  root/empty/
    """
    root = tmp_path / "root"
    (root / "sub" / "deep").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "a.txt").write_bytes(b"alpha\n")
    (root / "b.TXT").write_bytes(b"beta\n")
    (root / "c.log").write_bytes(b"gamma\n")
    (root / "sub" / "d.txt").write_bytes(b"delta\n")
    (root / "sub" / "deep" / "e.bin").write_bytes(bytes(range(256)) * 4)
    return root


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())
