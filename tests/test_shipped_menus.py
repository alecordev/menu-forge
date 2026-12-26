"""The two menus that come with MenuForge: the short default, and the full one."""

import os
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from menuforge.config import model
from menuforge.config.model import Config, MenuEntry
from menuforge.core.registry import registry
from menuforge.shell import doctor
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
