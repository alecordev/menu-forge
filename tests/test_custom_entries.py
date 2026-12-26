"""Command Prompt lines, and adding, changing, moving and deleting menu entries."""

import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from menuforge.commands import launch
from menuforge.config import entries, model
from menuforge.core import cmdline, programs, winapi
from menuforge.errors import ConfigError, OptionError
from menuforge.shell import custom
from tests.conftest import Runner

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
HIDDEN = 0x08000000
FILE = Path("C:/menuforge.toml")

# ------------------------------------------------------------ command lines

NASTY = ["a&echo HACK", "a b", "x%MARK%y", "%MARK%", "C:\\dir with\\", "a^b", "(z)", "a|b",
         ">out", "ñ 工", "x=1,2;3", "", "!MARK!", "it's"]  # fmt: skip


@windows
class TestCommandPrompt:
    @pytest.fixture
    def show(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """A program that writes down its folder and arguments."""
        monkeypatch.setenv("MARK", "EXPANDED")
        script = tmp_path / "show.py"
        script.write_text(
            "import json, os, sys\n"
            "open(sys.argv[1], 'w').write(json.dumps([os.getcwd(), *sys.argv[2:]]))\n"
        )
        return script

    def test_data_is_never_a_command(self, show: Path, tmp_path: Path) -> None:
        out = tmp_path / "out.json"
        line = cmdline.join([sys.executable, str(show), str(out), *NASTY])
        assert launch.start_line(line, cwd=str(tmp_path), wait=True, flags=HIDDEN) == 0
        assert json.loads(out.read_text())[1:] == NASTY

    def test_batch_files_get_their_arguments_unharmed(self, show: Path, tmp_path: Path) -> None:
        out, batch = tmp_path / "out.json", tmp_path / "my tool&x.cmd"
        batch.write_text(f'@"{sys.executable}" "{show}" %*\r\n')
        assert launch.start([str(batch), str(out), *NASTY], wait=True, flags=HIDDEN) == 0
        assert json.loads(out.read_text())[1:] == NASTY

    @pytest.mark.parametrize("name", ["a&calc", "p%MARK%q", "with (1)", "x^y", "it's"])
    def test_pushd_goes_to_the_folder(self, show: Path, tmp_path: Path, name: str) -> None:
        folder, out = tmp_path / name, tmp_path / "out.json"
        folder.mkdir()
        program = cmdline.join([sys.executable, str(show), str(out)])
        line = f"pushd {cmdline.quote(str(folder), internal=True)} && ({program})"
        assert launch.start_line(line, cwd=str(tmp_path), wait=True, flags=HIDDEN) == 0
        assert os.path.samefile(json.loads(out.read_text())[0], folder)

    def test_exec_runs_internal_commands_and_operators(self, run: Runner, tmp_path: Path) -> None:
        folder = tmp_path / "a&b"
        folder.mkdir()
        ctx = run("exec", [folder], program="echo", args=["{name}", ">", "o.txt"], shell=True,
                  wait=True, hidden=True)  # fmt: skip
        assert not ctx.report.failed
        assert (folder / "o.txt").read_text().strip() == '"a&b"'

    def test_quotes_and_long_lines_are_refused(self, tmp_path: Path) -> None:
        with pytest.raises(OSError, match="quote"):
            cmdline.quote('a" & calc')
        with pytest.raises(OSError, match="pathsfile"):
            launch.start_line("x" * 9000, cwd=str(tmp_path))


@windows
class TestStartLine:
    """What would be started, without starting it."""

    @pytest.fixture
    def seen(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
        calls: list[tuple[Any, ...]] = []

        class Fake:
            def __init__(self, line: str, **kw: Any) -> None:
                calls.append((line, kw["cwd"]))

        monkeypatch.setattr(launch.subprocess, "Popen", Fake)
        monkeypatch.setattr(winapi, "is_admin", lambda: False)
        monkeypatch.setattr(winapi, "run_elevated", lambda *a: calls.append(("admin", *a)))
        return calls

    def test_prompt_in_the_clicked_folder(
        self, run: Runner, tree: Path, seen: list[tuple[Any, ...]]
    ) -> None:
        run("terminal", [tree])
        shell = programs.require("cmd.exe")
        assert seen == [(f'"{shell}" /K', str(tree))]

    def test_elevated_and_network_folders(self, seen: list[tuple[Any, ...]]) -> None:
        shell, system = programs.require("cmd.exe"), winapi.system_folder()
        launch.start_line("", cwd="C:\\a b", keep=True, admin=True)
        launch.start_line("dir", cwd="\\\\srv\\s h", keep=True)
        assert seen == [
            ("admin", shell, '/S /K "pushd "C:\\a b""', system),
            (f'"{shell}" /S /K "pushd "\\\\srv\\s h" && (dir)"', system),
        ]

    def test_a_program_is_never_taken_from_the_clicked_folder(
        self, run: Runner, tmp_path: Path, seen: list[tuple[Any, ...]]
    ) -> None:
        (tmp_path / "planted.exe").touch()
        for args in ([], ["&&", "planted"]):
            program = "planted" if not args else "echo"
            ctx = run("exec", [tmp_path], program=program, args=args, keep_open=True)
            assert ctx.report.failed
        assert not seen

    def test_hidden_and_kept_open_exclude_each_other(self, run: Runner, tmp_path: Path) -> None:
        with pytest.raises(OptionError, match="hidden"):
            run("exec", [tmp_path], program="dir", keep_open=True, hidden=True)


def test_other_terminals_are_told_the_folder() -> None:
    assert launch.Terminal.argv("wt", "C:\\a;b") == ["wt.exe", "-d", "C:\\a\\;b"]
    assert launch.Terminal.argv("pwsh", "C:\\it's")[-1] == "Set-Location -LiteralPath 'C:\\it''s'"


# ----------------------------------------------------------- the file itself

TEXT = """# top
[settings]
workers = 0

# first
[[menu]]
id = "a"      # its id
command = "zip"

[[menu]]
id = "sub"
title = "Sub"

  # inner one
  [[menu.items]]
  command = "touch"
  [menu.items.when]
  files = true

  [[menu.items]]
  separator = true

  [[menu.items]]
  id = "c"
  command = "copy-path"

# last
[[menu]]
id = "z"
command = "zip"

[[quick]]
command = "uuid"
"""


class TestEntries:
    def test_add(self) -> None:
        new = {"id": "n", "command": "exec", "options": {"program": "x", "args": ["a b"]}}
        data = tomllib.loads(TEXT)
        for parent in (("menu",), ("quick",), ("sendto",), ("menu", 1)):
            result = tomllib.loads(entries.add(TEXT, parent, new))
            found: Any = result[parent[0]] if len(parent) == 1 else result["menu"][1]["items"]
            assert found.pop() == new
            assert (result if parent != ("sendto",) else {**result, "sendto": 0}) == (
                data if parent != ("sendto",) else {**data, "sendto": 0}
            )

    def test_update_keeps_the_rest(self) -> None:
        result = entries.update(TEXT, ("menu", 0), {"id": "b", "title": "T"})
        assert result == TEXT.replace(
            'id = "a"      # its id\ncommand = "zip"',
            'id = "b"      # its id\ncommand = "zip"\ntitle = "T"', 1,
        )  # fmt: skip
        inner = entries.update(TEXT, ("menu", 1, 2), {"command": "zip", "id": None})
        assert inner == TEXT.replace('  id = "c"\n  command = "copy-path"', '  command = "zip"')

    def test_delete_takes_its_comment_and_items(self) -> None:
        result = entries.delete(TEXT, ("menu", 1))
        assert "inner one" not in result and "# last" in result
        assert [e["id"] for e in tomllib.loads(result)["menu"]] == ["a", "z"]
        assert "quick" not in tomllib.loads(entries.delete(TEXT, ("quick", 0)))

    def test_move_there_and_back(self) -> None:
        for place, step in ((("menu", 0), 1), (("menu", 2), -1), (("menu", 1, 0), 1)):
            moved = entries.move(TEXT, place, step)
            assert moved != TEXT
            back = entries.move(moved, (*place[:-1], place[-1] + step), -step)
            assert tomllib.loads(back) == tomllib.loads(TEXT)
            assert sorted(moved.split()) == sorted(TEXT.split()), "nothing is lost"

    @pytest.mark.parametrize("text", ["menu = [{ command = 'zip' }]\n", "menu = 'x'\n"])
    def test_other_layouts_are_refused(self, text: str) -> None:
        with pytest.raises(ConfigError, match="nothing was changed"):
            entries.delete(text, ("menu", 0))

    def test_every_entry_of_the_default_file(self) -> None:
        text = model.default_text(full=True)
        config = custom.parse(text, FILE)
        for place, entry in custom.places(config):
            if entry.separator:
                continue
            changed = custom.parse(entries.update(text, place, {"icon": "x.ico"}), FILE)
            assert dict(custom.places(changed))[place].icon == "x.ico"
            assert len(list(custom.places(changed))) == len(list(custom.places(config)))


# --------------------------------------------------------------- the editor


class TestCustom:
    def add(self, text: str, line: str, parent: custom.Place = ("menu",), **kw: Any) -> str:
        item = custom.Item("My tool", "exec", custom.exec_options(line, {}))
        return custom.add(text, parent, item, **kw)

    def test_add_change_delete(self) -> None:
        text = self.add(model.default_text(), 'code --new "{path}" x')
        place, entry = next((p, e) for p, e in custom.places(custom.parse(text, FILE))
                            if e.id == "my-tool")  # fmt: skip
        assert entry.options == {"program": "code", "args": ["--new", "{path}", "x"]}
        changed = custom.change(text, FILE, place, custom.Item("Other", "exec", entry.options))
        found = dict(custom.places(custom.parse(changed, FILE)))[place]
        assert (found.id, found.title) == ("my-tool", "Other"), "the id stays"
        assert custom.delete(text, FILE, place).strip() == model.default_text().strip()

    def test_unique_ids_and_new_submenu(self) -> None:
        text = self.add(self.add(TEXT, "git status"), "git log", submenu="Git")
        ids = [e.id for _p, e in custom.places(custom.parse(text, FILE)) if e.id]
        assert "my-tool" in ids and "my-tool-2" in ids and "git" in ids

    def test_command_lines(self) -> None:
        for line in ("code {paths}", 'x "a b" ""', "git status", "dir | more"):
            assert custom.command_line(custom.exec_options(line, {})) == line
        assert custom.exec_options("dir | more", {})["shell"] is True
        assert custom.exec_options("notepad", {}) == {"program": "notepad", "args": []}
        assert custom.command_line({"program": "x", "args": ['say "hi"']}) is None
        with pytest.raises(OptionError, match="what to run"):
            custom.exec_options("  ", {})

    def test_bad_input_is_named(self) -> None:
        with pytest.raises(ConfigError, match="nonsense"):
            custom.parse(self.add(TEXT, "x {nonsense}"), FILE)
        with pytest.raises(OptionError, match="name"):
            custom.add(TEXT, ("menu",), custom.Item(" ", "zip"))

    def test_an_id_that_was_implied_is_written_down(self) -> None:
        text = TEXT + '\n[hotkeys]\nuuid = "Ctrl+Alt+U"\n'
        result = custom.change(text, FILE, ("quick", 0), custom.Item("New", "uuid"))
        assert tomllib.loads(result)["quick"] == [{"command": "uuid", "id": "uuid", "title": "New"}]

    def test_deleting_takes_the_keys_and_an_empty_submenu(self) -> None:
        text = TEXT + '\n[hotkeys]\nuuid = "Ctrl+Alt+U"\n'
        assert tomllib.loads(custom.delete(text, FILE, ("quick", 0))).get("hotkeys") == {}
        for place in (("menu", 1, 2), ("menu", 1, 1)):
            text = custom.delete(text, FILE, place)
        assert custom.whole(text, ("menu", 1, 0)) == ("menu", 1)

    def test_passwords_are_never_preset(self) -> None:
        assert all(not s.secret for s in custom.form_specs("encrypt"))
        assert "password" not in custom.presets("encrypt", {"password": "x"})


@pytest.mark.parametrize("key", ["plugin_paths", "plugin-paths"])
def test_plugin_folders_relative_to_the_file(tmp_path: Path, key: str) -> None:
    """Every action of the settings window works with them, not only opening it."""
    from menuforge.shell import share

    (tmp_path / "plugins").mkdir()
    file = tmp_path / "menuforge.toml"
    text = f"[settings]\n{key} = ['plugins']\n[[menu]]\nid = 'a'\ncommand = 'rename'\n"
    place, tool = ("menu", 0), custom.Item("Tool", "exec", {"program": "code"})
    for result in (
        custom.add(text, ("menu",), tool),
        custom.add(text, ("menu",), tool, "New submenu"),
        custom.change(text, file, place, custom.Item("Other", "rename")),
        custom.duplicate(text, place),
        custom.relocate(custom.pin(text, place), place, ("quick",)),
        custom.add_separator(text, place),
        custom.delete(custom.duplicate(text, place), file, place),
        share.add(text, {"menu": [{"command": "zip"}]}),
    ):
        assert result != text and f"{key} = ['plugins']" in result
        config = custom.parse(result, file)
        assert config.settings.plugin_paths == [str(tmp_path / "plugins")]
