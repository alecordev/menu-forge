"""The two menus that come with MenuForge: the short default, and the full one."""

import os
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.config.model import Config, MenuEntry
from menuforge.core import paths
from menuforge.core.registry import registry
from menuforge.shell import backup, doctor, menu, presets
from tests.conftest import Runner, full_config

PAGE = Path(__file__).parents[1] / "docs" / "menus.md"


def lines(entries: list[MenuEntry], depth: int = 0) -> Iterator[str]:
    for entry in entries:
        if entry.is_submenu:
            yield f"{'  ' * depth}{entry.title} >"
            yield from lines(entry.items, depth + 1)
        elif not entry.separator:
            yield "  " * depth + (entry.title or registry.get(entry.command).title)


def drawing(config: Config) -> str:
    menus = (
        (config.settings.menu_title, config.menu),
        (config.settings.quick_title, config.quick),
        ("Send to", config.sendto),
    )
    return "\n".join(
        line for title, entries in menus if entries for line in (title, *lines(entries, 1))
    )


def test_the_page_shows_both_menus() -> None:
    """If this fails after a change to a menu, put what ``drawing`` returns in the page."""
    page = PAGE.read_text("utf-8")
    for config in (model.load(), full_config()):
        assert f"```text\n{drawing(config)}\n```" in page, drawing(config)


def test_default_is_valid_and_short() -> None:
    config = model.load()
    assert config.source is None and model.validate_commands(config) == []
    assert len([entry for entry in config.entries() if not entry.is_submenu]) <= 20


def test_default_is_part_of_the_full_menu() -> None:
    """So that shortcuts, switched-off entries and an installed menu survive the change."""
    default, full = model.load(), full_config()
    assert default.settings == full.settings
    assert default.hotkeys.items() <= full.hotkeys.items()
    for entry in default.entries():
        same = full.find(entry.id)
        assert same is not None, entry.id
        assert (entry.title, entry.command, entry.options, entry.when, entry.ask) == (
            *(same.title, same.command, same.options, same.when, same.ask),
        ), entry.id


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_programs_in_the_full_menu_come_with_windows() -> None:
    assert [f for f in doctor._programs(full_config()) if f.status == "problem"] == []


def test_examples_that_change_files_plan_them(run: Runner, tree: Path) -> None:
    config = full_config()
    date, clean = config.find("example-date-prefix"), config.find("example-clean-build")
    assert date is not None and clean is not None
    report = run(date.command, [tree / "a.txt"], dry_run=True, **date.options).report
    assert report.counts == {"planned": 1}
    (tree / "sub" / "x.tmp").write_bytes(b"x")
    report = run(clean.command, [tree], dry_run=True, **clean.options).report
    assert [Path(entry.path).name for entry in report.entries] == ["x.tmp"]


def test_both_files_are_plain_toml() -> None:
    for full in (False, True):
        text = model.default_text(full=full)
        assert tomllib.loads(text) and "\r" not in text and text.endswith("\n")


# ---------------------------------------------- from one to the other, in the window

FILE = Path("C:/x/menuforge.toml")
MINE = """# my file
[settings]
menu-title = "Mine"

[hotkeys]
uuid = "Ctrl+Alt+K"

# keep this comment
[[menu]]
id = "rename"
title = "My rename"
command = "rename"

[[menu]]
id = "tools"
title = "My tools"

  [[menu.items]]
  id = "my-tool"
  title = "My tool"
  command = "exec"
  options = { program = "code" }

  [[menu.items]]
  command = "shred"
  enabled = false

[[quick]]
command = "uuid"
"""


def loaded(text: str) -> Config:
    config = model.parse(tomllib.loads(text), FILE)
    assert model.validate_commands(config) == []
    return config


def after(config: Config, shown: dict[str, bool]) -> set[str]:
    """The entries that would be in Explorer."""
    model.switch_off(config, {ref.lower() for ref, on in shown.items() if not on})
    return {entry.id for _ref, entry, on in model.refs(config) if on and entry.command}


def every(config: Config) -> dict[str, bool]:
    return {ref: entry.enabled for ref, entry, _on in model.refs(config)}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_from_the_short_file_to_the_full_one(newline: str) -> None:
    text = model.default_text().replace("workers = 0 ", "workers = 3 ")
    text = text.replace('uuid = "Ctrl+Alt+U"', 'uuid = "Ctrl+Alt+K"').replace("\n", newline)
    result = presets.with_full_menu(text, FILE)
    assert result.count("\r\n") == (result.count("\n") if newline == "\r\n" else 0)
    config, full = loaded(result), full_config()
    assert (config.menu, config.quick, config.sendto) == (full.menu, full.quick, full.sendto)
    assert config.settings.workers == 3
    assert config.hotkeys == {"uuid": "Ctrl+Alt+K"}, "no keys that were not asked for"
    assert "# What entries of your own can look like" in result, "with its explanations"


def test_the_full_menu_is_added_to_a_file_of_ones_own() -> None:
    result = presets.with_full_menu(MINE, FILE)
    config = loaded(result)
    ids = [entry.id.lower() for entry in config.entries()]
    assert len(ids) == len(set(ids))
    assert set(ids) == {entry.id.lower() for entry in full_config().entries()} | {"my-tool"}
    own, tools = config.find("rename"), config.menu[1]
    assert own is not None and own.title == "My rename" and "# keep this comment" in result
    assert tools.title == "My tools" and tools.items[0].id == "my-tool" and len(tools.items) > 10
    assert config.settings.menu_title == "Mine" and config.hotkeys == {"uuid": "Ctrl+Alt+K"}
    assert presets.with_full_menu(result, FILE) == result, "a second time adds nothing"


def test_ticks_of_both_menus() -> None:
    config = loaded(presets.with_full_menu(MINE, FILE))
    before = every(config) | {"my-tool": True, "zip": False}
    full = presets.ticks(config, before, full=True)
    everything = {entry.id for entry in full_config().entries()} | {"my-tool"}
    assert after(config, full) == everything - {"shred"}, "'enabled = false' in the file stays"

    config = loaded(presets.with_full_menu(MINE, FILE))
    short = presets.ticks(config, full, full=False)
    assert after(config, short) == {entry.id for entry in model.load().entries()} | {"my-tool"}
    shown = {key.values.get("MUIVerb") for key in menu.build_plan(config, ["x.exe"])}
    assert {"My tools", "My tool", "UUID"} <= shown, "the submenu stays for what is mine in it"
    assert not {"Access", "Power", "Take ownership"} & shown
    config = loaded(MINE)
    off = presets.ticks(config, every(config) | {"my-tool": False}, full=True)
    assert not off["my-tool"], "entries of one's own keep their tick"


# ------------------------------------------------------------- config update


class TestUpdate:
    @pytest.fixture
    def file(self) -> Path:
        paths.config_path().write_bytes(MINE.replace("\n", "\r\n").encode())
        return paths.config_path()

    def update(self, *args: str) -> int:
        return cli.main(["config", "update", *args])

    def test_list_changes_nothing(self, file: Path, capsys: pytest.CaptureFixture[str]) -> None:
        before = file.read_bytes()
        assert self.update() == 0
        out = capsys.readouterr().out
        lines = [line.split()[0] for line in out.splitlines() if line]
        assert {"copy-path", "@access", "take-ownership", "@tools", "split"} <= set(lines)
        assert not {"rename", "uuid", "shred", "@examples/", "my-tool"} & set(lines)
        assert file.read_bytes() == before and not backup.backups_dir().exists()

    def test_add_some_and_go_back(self, file: Path, capsys: pytest.CaptureFixture[str]) -> None:
        before = file.read_bytes()
        assert self.update("token-hex", "SPLIT", "@access", "block-access", "copy-name") == 0
        assert str(file) in capsys.readouterr().out
        config = model.load()
        ids = {entry.id for entry in config.entries()}
        access = {e.id for m in full_config().menu if m.id == "access" for e in m.items}
        assert ids == {"rename", "my-tool", "shred", "uuid"} | access | {
            *("token-hex", "split", "copy-name")
        }
        assert [e.id for e in config.menu[1].items] == ["my-tool", "shred", "split"]
        assert file.read_bytes().count(b"\n") == file.read_bytes().count(b"\r\n")
        assert self.update("token-hex") == 2, "it is there now"
        assert "token-hex" in capsys.readouterr().err
        assert cli.main(["config", "restore"]) == 0 and file.read_bytes() == before

    def test_all(self, file: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert self.update("--all") == 0
        assert {e.id for e in full_config().entries()} <= {e.id for e in model.load().entries()}
        capsys.readouterr()
        assert self.update() == 0 and "every entry" in capsys.readouterr().out

    def test_refusals(self, file: Path, capsys: pytest.CaptureFixture[str]) -> None:
        before = file.read_bytes()
        for wrong in (["token-hex", "nope"], ["--all", "split"], ["uuid"]):
            assert self.update(*wrong) == 2, wrong
        assert cli.main(["config", "show", "--all"]) == 2
        assert file.read_bytes() == before
        for broken in (b"\xff", b"[settings", b"[settings]\nnope = 1\n"):
            file.write_bytes(broken)
            assert self.update("--all") == 2 and file.read_bytes() == broken
        file.unlink()
        capsys.readouterr()
        assert self.update() == 2 and "config init" in capsys.readouterr().err
        assert not file.exists()
