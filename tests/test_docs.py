"""The documentation says what the program does."""

import re
import shlex
import tomllib
from pathlib import Path

import pytest

import menuforge
from menuforge import cli
from menuforge.config import model
from menuforge.core.options import schema
from menuforge.core.registry import Registry, registry
from tests.conftest import Runner

ROOT = Path(__file__).parents[1]
DOCS = sorted(
    [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md"), *(ROOT / "packaging").rglob("*.md")]
)
DOCS = [path for path in DOCS if not {"dist", "build"} & set(path.relative_to(ROOT).parts)]
README = (ROOT / "README.md").read_text("utf-8")
every_doc = pytest.mark.parametrize("path", DOCS, ids=lambda p: str(p.relative_to(ROOT)))


def blocks(text: str, kind: str) -> list[str]:
    return re.findall(rf"```{kind}\n(.*?)```", text, re.S)


def anchors(path: Path) -> set[str]:
    heads = re.findall(r"^#+ (.+)$", path.read_text("utf-8"), re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads}


@every_doc
def test_links_lead_somewhere(path: Path) -> None:
    for link in re.findall(r"\]\(([^)]+)\)", path.read_text("utf-8")):
        if link.startswith("https://"):
            continue
        file, _, anchor = link.partition("#")
        target = path.parent / file if file else path
        assert target.exists(), link
        assert not anchor or anchor in anchors(target), link


def test_every_command_is_in_the_table() -> None:
    table = README.split("## Commands")[1].split("###")[0]
    cells = " ".join(line.split("|")[2] for line in table.splitlines() if line.count("|") > 3)
    assert set(re.findall(r"`([a-z0-9-]+)`", cells)) == {cls.name for cls in registry.all()}


@every_doc
def test_options_exist(path: Path) -> None:
    known = {f"--{s.name.replace('_', '-')}" for c in registry.all() for s in schema(c.Options)}
    known |= {f"--no-{flag[2:]}" for flag in known}
    scripts = [ROOT / "scripts" / "check.py", ROOT / "packaging" / "windows" / "smoke.py"]
    for file in (Path(cli.__file__), *scripts):
        known |= set(re.findall(r'"(--[a-z-]+)"', file.read_text("utf-8")))
    lines = [
        line
        for line in path.read_text("utf-8").splitlines()
        # Other tools have options of their own.
        if not re.search(r"\buv\b|pytest|git config|--author|pyinstaller", line)
    ]
    assert set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", "\n".join(lines))) <= known


def test_examples_of_the_configuration(tmp_path: Path) -> None:
    for text in blocks(README, "toml"):
        if "plugin_paths" in text:
            continue  # tested below
        if "[hotkeys]" in text:
            text += "[[quick]]\ncommand = 'uuid'\n"
        assert model.validate_commands(model.parse(tomllib.loads(text))) == []


def test_example_plugin(tmp_path: Path, run: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "word_count.py").write_text(blocks(README, "python")[0], "utf-8")
    (tmp_path / "f.txt").write_text("one two three")
    fresh = Registry({})
    fresh.load_plugins([str(tmp_path)])
    monkeypatch.setattr(registry, "get", fresh.get)
    report = run("word-count", [tmp_path / "f.txt"]).report
    assert [entry.detail for entry in report.entries] == ["3"]


@pytest.mark.parametrize("doc", ["README.md", "RUNBOOK.md"])
def test_example_commands_are_understood(doc: str) -> None:
    """Every file command shown, with its options as written."""
    from menuforge.core.options import build

    text = (ROOT / doc).read_text("utf-8")
    names, tried = {cls.name for cls in registry.all()}, 0
    for line in re.findall(r"^menuforge (.+)$", "\n".join(blocks(text, r"\w*")), re.M):
        words = shlex.split(line.split("  #")[0].replace("\\", "\\\\"))
        if words[0] not in names or "<" in line:
            assert words[0] in {*names, *cli.MANAGEMENT, "--version"} or "<" in line, line
            continue
        cls = registry.get(words[0])
        parser = cli._command_parser(cls)
        options = vars(parser.parse_args(words[1:]))
        given = {s.name: options[f"opt_{s.name}"] for s in schema(cls.Options)}
        build(cls.Options, {name: value for name, value in given.items() if value is not None})
        tried += 1
    assert tried >= 5


def test_version_and_licence_agree() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert project["version"] == menuforge.__version__
    assert f"## {menuforge.__version__}" in (ROOT / "CHANGELOG.md").read_text("utf-8")
    assert project["license"] == "MIT" and "MIT License" in (ROOT / "LICENSE").read_text("utf-8")
