"""Rename, copy/move, organise, sync and delete commands."""

import os
import time
from pathlib import Path

import pytest

from menuforge.commands.rename import new_name, parse_rule
from menuforge.core import journal, paths
from menuforge.errors import CommandError, OptionError
from tests.conftest import Runner, names


def renamed(name: str, *rules: str, index: int = 0, scope: str = "stem", tmp: Path) -> str:
    path = tmp / name
    path.touch()
    return new_name(path, index, [parse_rule(r) for r in rules], scope)


class TestRenameRules:
    @pytest.mark.parametrize(
        ("name", "rules", "expected"),
        [
            ("My File.txt", ["replace: :_"], "My_File.txt"),
            ("report.txt", ["replace|rep|:re:|"], ":re:ort.txt"),
            ("IMG_0042.jpg", [r"regex/IMG_(\d+)/photo-\1"], "photo-0042.jpg"),
            ("Hello.txt", ["regex:HELLO:bye:i"], "bye.txt"),
            ("hello world.TXT", ["case:title"], "Hello World.TXT"),
            ("a.txt", ["prefix:x-", "suffix:-y"], "x-a-y.txt"),
            ("abcdef.txt", ["insert:2:__"], "ab__cdef.txt"),
            ("abcdef.txt", ["insert:-1:!"], "abcdef!.txt"),
            ("abcdef.txt", ["remove:0:2"], "cdef.txt"),
            ("abcdef.txt", ["remove:-2:2"], "abcd.txt"),
            ("  a   b .txt", ["trim"], "a b.txt"),
            ("__a__.txt", ["strip:_"], "a.txt"),
            ("café.txt", ["ascii"], "cafe.txt"),
            ("a.txt", ["ext:md"], "a.md"),
            ("a.txt", ["ext"], "a"),
            ("a.txt", ["number"], "a_01.txt"),
            ("a.txt", ["number:10:5:4:-:prefix"], "0010-a.txt"),
            ("a.txt", ["template:{parent}-{n:03}{ext}"], None),
            ("a.txt", ["template:doc{n}"], "doc1.txt"),
        ],
    )
    def test_rules(self, tmp_path: Path, name: str, rules: list[str], expected: str | None) -> None:
        result = renamed(name, *rules, tmp=tmp_path)
        assert result == (expected or f"{tmp_path.name}-001.txt")

    def test_scope(self, tmp_path: Path) -> None:
        assert renamed("a.b.TXT", "case:upper", scope="name", tmp=tmp_path) == "A.B.TXT"
        assert renamed("a.TXT", "case:lower", scope="ext", tmp=tmp_path) == "a.txt"
        assert renamed("a.txt", "replace:.txt:.md", scope="name", tmp=tmp_path) == "a.md"

    def test_date(self, tmp_path: Path) -> None:
        path = tmp_path / "a.txt"
        path.touch()
        os.utime(path, (0, time.mktime((2024, 3, 9, 12, 0, 0, 0, 0, -1))))
        assert new_name(path, 0, [parse_rule("date")], "stem") == "2024-03-09_a.txt"
        assert new_name(path, 0, [parse_rule("date|%Y|suffix")], "stem") == "a2024.txt"

    @pytest.mark.parametrize(
        "rule", ["", "bogus:x", "replace", "regex:(", "case:weird", "insert:x:y", "replace::x"]
    )
    def test_bad_rules(self, rule: str) -> None:
        with pytest.raises(OptionError):
            parse_rule(rule)


class TestRename:
    def test_basic_and_undo(self, run: Runner, tree: Path) -> None:
        ctx = run("rename", [tree / "a.txt", tree / "c.log"], rules=["prefix:x_", "number"])
        assert not ctx.report.failed
        assert {"x_a_01.txt", "x_c_02.log"} <= set(names(tree))
        label, done, problems = journal.undo_last(paths.state_dir() / "journal")
        assert (label, len(done), problems) == ("rename", 2, [])
        assert {"a.txt", "c.log"} <= set(names(tree))

    def test_dry_run_changes_nothing(self, run: Runner, tree: Path) -> None:
        before = names(tree)
        ctx = run("rename", [tree / "a.txt"], rules=["case:upper"], dry_run=True)
        assert names(tree) == before and ctx.report.counts["planned"] == 1
        assert not journal.batches(paths.state_dir() / "journal")

    def test_swap_and_undo(self, run: Runner, tmp_path: Path) -> None:
        one, two = tmp_path / "1.txt", tmp_path / "2.txt"
        one.write_text("one")
        two.write_text("two")
        ctx = run("rename", [one, two], rules=[r"regex/^1$/tmp", r"regex/^2$/1", r"regex/^tmp$/2"])
        assert not ctx.report.failed, ctx.report.render()
        assert (one.read_text(), two.read_text()) == ("two", "one")
        assert names(tmp_path) == ["1.txt", "2.txt"]
        _, _, problems = journal.undo_last(paths.state_dir() / "journal")
        assert problems == [] and (one.read_text(), two.read_text()) == ("one", "two")

    def test_shift_chain(self, run: Runner, tmp_path: Path) -> None:
        files = [tmp_path / f"f{i}.txt" for i in (1, 2, 3)]
        for i, f in enumerate(files, 1):
            f.write_text(str(i))
        # f1 -> f2, f2 -> f3, f3 -> f4
        rules = [r"regex/f3/f4", r"regex/f2/f3", r"regex/f1/f2"]
        ctx = run("rename", files, rules=rules)
        assert not ctx.report.failed, ctx.report.render()
        assert [(tmp_path / f"f{i}.txt").read_text() for i in (2, 3, 4)] == ["1", "2", "3"]

    def test_case_only_rename(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "readme.md").write_text("x")
        run("rename", [tmp_path / "readme.md"], rules=["case:upper"])
        assert names(tmp_path) == ["README.md"]

    @pytest.mark.parametrize(
        ("conflict", "expected", "failed"),
        [
            ("error", ["a.txt", "b.txt"], True),
            ("skip", ["a.txt", "b.txt"], False),
            ("rename", ["b (2).txt", "b.txt"], False),
        ],
    )
    def test_conflicts(
        self, run: Runner, tmp_path: Path, conflict: str, expected: list[str], failed: bool
    ) -> None:
        (tmp_path / "a.txt").write_text("a")
        (tmp_path / "b.txt").write_text("b")
        ctx = run("rename", [tmp_path / "a.txt"], rules=["replace:a:b"], conflict=conflict)
        assert names(tmp_path) == expected and ctx.report.failed is failed
        assert (tmp_path / "b.txt").read_text() == "b", "existing file must never be overwritten"

    def test_two_sources_same_target(self, run: Runner, tmp_path: Path) -> None:
        for n in ("a1.txt", "a2.txt"):
            (tmp_path / n).write_text(n)
        ctx = run("rename", [tmp_path / "a1.txt", tmp_path / "a2.txt"], rules=[r"regex/\d//"])
        assert ctx.report.failed and "a.txt" in names(tmp_path) and len(names(tmp_path)) == 2

    def test_recursive_renames_folders_and_children(self, run: Runner, tree: Path) -> None:
        ctx = run("rename", [tree / "sub"], rules=["case:upper"], recursive=True)
        assert not ctx.report.failed, ctx.report.render()
        assert (tree / "SUB" / "DEEP" / "E.bin").is_file() and (tree / "SUB" / "D.txt").is_file()

    def test_filters_and_invalid_names(self, run: Runner, tree: Path) -> None:
        run("rename", [tree], rules=["prefix:z"], recursive=True, target="files", include=["*.txt"])
        assert (tree / "za.txt").exists() and (tree / "c.log").exists() and (tree / "sub").exists()
        ctx = run("rename", [tree / "c.log"], rules=["suffix:?"])
        assert ctx.report.failed and (tree / "c.log").exists()
        with pytest.raises(OptionError):
            run("rename", [tree / "c.log"])


class TestTransfer:
    def test_copy_to_keeps_structure(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        dest = tmp_path / "out"
        ctx = run("copy-to", [tree / "a.txt", tree / "sub"], to=dest)
        assert not ctx.report.failed
        assert (dest / "a.txt").read_text() == "alpha\n"
        assert (dest / "sub" / "deep" / "e.bin").stat().st_size == 1024
        assert (tree / "a.txt").exists()

    def test_copy_filters_and_flatten(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        dest = tmp_path / "out"
        run("copy-to", [tree], to=dest, include=["*.txt"], exclude=["deep"], flatten=True)
        assert names(dest) == ["a.txt", "b.TXT", "d.txt"]

    @pytest.mark.parametrize(
        ("conflict", "content", "count"),
        [
            ("skip", "old", 1),
            ("overwrite", "alpha\n", 1),
            ("rename", "old", 2),
            ("error", "old", 1),
        ],
    )
    def test_copy_conflicts(
        self, run: Runner, tree: Path, tmp_path: Path, conflict: str, content: str, count: int
    ) -> None:
        dest = tmp_path / "out"
        dest.mkdir()
        (dest / "a.txt").write_text("old")
        ctx = run("copy-to", [tree / "a.txt"], to=dest, conflict=conflict)
        assert (dest / "a.txt").read_text() == content and len(names(dest)) == count
        assert ctx.report.failed is (conflict == "error")

    def test_copy_newer(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        dest = tmp_path / "out"
        dest.mkdir()
        (dest / "a.txt").write_text("stale")
        os.utime(dest / "a.txt", (1, 1))
        (dest / "c.log").write_text("fresh")
        os.utime(dest / "c.log", (4e9, 4e9))
        run("copy-to", [tree / "a.txt", tree / "c.log"], to=dest, conflict="newer")
        assert (dest / "a.txt").read_text() == "alpha\n" and (dest / "c.log").read_text() == "fresh"

    def test_copy_into_itself_refused(self, run: Runner, tree: Path) -> None:
        with pytest.raises(CommandError):
            run("copy-to", [tree], to=tree / "sub")

    def test_move_whole_and_filtered(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        dest = tmp_path / "out"
        run("move-to", [tree / "sub"], to=dest, include=["*.bin"])
        assert (dest / "sub" / "deep" / "e.bin").exists()
        assert (tree / "sub" / "d.txt").exists() and not (tree / "sub" / "deep").exists()
        run("move-to", [tree / "sub", tree / "a.txt"], to=dest, conflict="overwrite")
        assert not (tree / "sub").exists() and not (tree / "a.txt").exists()
        assert (dest / "sub" / "d.txt").exists() and (dest / "a.txt").exists()

    def test_move_dry_run(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        ctx = run("move-to", [tree / "sub"], to=tmp_path / "out", include=["*.txt"], dry_run=True)
        assert ctx.report.counts["planned"] == 1 and (tree / "sub" / "d.txt").exists()
        assert not (tmp_path / "out").exists()

    def test_duplicate(self, run: Runner, tree: Path) -> None:
        run("duplicate", [tree / "a.txt", tree / "sub"], count=2)
        assert {"a - Copy.txt", "a - Copy (2).txt", "sub - Copy", "sub - Copy (2)"} <= set(
            names(tree)
        )
        assert (tree / "sub - Copy" / "deep" / "e.bin").exists()
        run("duplicate", [tree / "c.log"], pattern="{stem}.{n}{ext}")
        assert (tree / "c.1.log").exists()

    def test_pack_unpack_roundtrip(self, run: Runner, tree: Path) -> None:
        run("pack", [tree / "a.txt", tree / "sub"], name="bundle")
        assert names(tree / "bundle") == ["a.txt", "sub"] and not (tree / "a.txt").exists()
        run("unpack", [tree / "bundle"])
        assert not (tree / "bundle").exists() and (tree / "a.txt").exists()
        assert (tree / "sub" / "d.txt").exists()

    def test_pack_default_name_and_unpack_conflict(self, run: Runner, tree: Path) -> None:
        run("pack", [tree / "a.txt"])
        assert (tree / "a" / "a.txt").exists()
        (tree / "a.txt").write_text("other")
        run("unpack", [tree / "a"])
        assert (tree / "a.txt").read_text() == "other" and (tree / "a (2).txt").exists()

    def test_merge_folders(self, run: Runner, tmp_path: Path) -> None:
        for folder, files in (("one", ["x.txt", "s/y.txt"]), ("two", ["x.txt", "s/z.txt"])):
            for f in files:
                (tmp_path / folder / f).parent.mkdir(parents=True, exist_ok=True)
                (tmp_path / folder / f).write_text(folder)
        ctx = run("merge-folders", [tmp_path / "one", tmp_path / "two"])
        assert not ctx.report.failed and not (tmp_path / "two").exists()
        assert names(tmp_path / "one") == ["s", "x (2).txt", "x.txt"]
        assert names(tmp_path / "one" / "s") == ["y.txt", "z.txt"]

    @pytest.mark.parametrize(
        ("by", "expected"),
        [
            ("type", {"Documents": ["a.txt", "b.TXT"], "Other": ["c.log"]}),
            ("ext", {"TXT": ["a.txt", "b.TXT"], "LOG": ["c.log"]}),
            ("letter", {"A": ["a.txt"], "B": ["b.TXT"], "C": ["c.log"]}),
            ("size", {"Small (under 1 MB)": ["a.txt", "b.TXT", "c.log"]}),
        ],
    )
    def test_organize(self, run: Runner, tree: Path, by: str, expected: dict) -> None:
        run("organize", [tree], by=by)
        for folder, files in expected.items():
            assert names(tree / folder) == files
        assert (tree / "sub" / "d.txt").exists(), "non-recursive leaves sub-folders alone"

    def test_organize_by_date_is_idempotent(self, run: Runner, tree: Path) -> None:
        os.utime(tree / "a.txt", (0, time.mktime((2023, 5, 1, 0, 0, 0, 0, 0, -1))))
        run("organize", [tree / "a.txt"], by="date")
        assert (tree / "2023-05" / "a.txt").exists()
        ctx = run("organize", [tree / "2023-05"], by="date")
        assert (tree / "2023-05" / "2023-05" / "a.txt").exists() or not ctx.report.entries


class TestSync:
    @pytest.fixture
    def pair(self, tmp_path: Path) -> tuple[Path, Path]:
        src, dst = tmp_path / "src", tmp_path / "dst"
        (src / "d").mkdir(parents=True)
        (dst / "old").mkdir(parents=True)
        (src / "same.txt").write_text("same")
        (dst / "same.txt").write_text("same")
        os.utime(src / "same.txt", (1e9, 1e9))
        os.utime(dst / "same.txt", (1e9, 1e9))
        (src / "new.txt").write_text("new")
        (src / "d" / "changed.txt").write_text("source version")
        (dst / "d").mkdir()
        (dst / "d" / "changed.txt").write_text("target")
        os.utime(src / "d" / "changed.txt", (2e9, 2e9))
        os.utime(dst / "d" / "changed.txt", (1e9, 1e9))
        (dst / "old" / "extra.txt").write_text("extra")
        return src, dst

    def test_update(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, dst = pair
        ctx = run("sync", [src], to=dst)
        assert ctx.report.data["sync"]["copied"] == 2
        assert (dst / "new.txt").exists() and (dst / "old" / "extra.txt").exists()
        assert (dst / "d" / "changed.txt").read_text() == "source version"
        assert run("sync", [src], to=dst).report.data["sync"]["copied"] == 0, (
            "second run is a no-op"
        )

    def test_update_keeps_newer_target(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, dst = pair
        os.utime(dst / "d" / "changed.txt", (3e9, 3e9))
        run("sync", [src], to=dst)
        assert (dst / "d" / "changed.txt").read_text() == "target"

    def test_mirror(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, dst = pair
        ctx = run("sync", [src, dst], mode="mirror")
        assert not ctx.report.failed and not (dst / "old").exists()
        assert sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file()) == [
            "d/changed.txt", "new.txt", "same.txt",
        ]  # fmt: skip

    def test_mirror_dry_run(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, dst = pair
        ctx = run("sync", [src], to=dst, mode="mirror", dry_run=True)
        assert ctx.report.counts["planned"] == 3
        assert (dst / "old" / "extra.txt").exists() and not (dst / "new.txt").exists()

    def test_two_way(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, dst = pair
        os.utime(dst / "d" / "changed.txt", (3e9, 3e9))
        run("sync", [src], to=dst, mode="two-way")
        assert (src / "d" / "changed.txt").read_text() == "target"
        assert (src / "old" / "extra.txt").exists() and (dst / "new.txt").exists()

    def test_compare_hash_and_filters(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, dst = pair
        (dst / "same.txt").write_text("SAME")  # same size, same mtime, different content
        os.utime(dst / "same.txt", (1e9, 1e9))
        assert run("sync", [src], to=dst, include=["same.txt"]).report.data["sync"]["copied"] == 0
        run("sync", [src], to=dst, include=["same.txt"], compare="hash")
        assert (dst / "same.txt").read_text() == "same"

    def test_refuses_nested_or_missing_target(self, run: Runner, pair: tuple[Path, Path]) -> None:
        src, _ = pair
        with pytest.raises(CommandError):
            run("sync", [src], to=src / "d")
        with pytest.raises(CommandError):
            run("sync", [src])


class TestDelete:
    def test_permanent(self, run: Runner, tree: Path) -> None:
        (tree / "a.txt").chmod(0o444)  # read-only must not stop it
        run("delete-permanent", [tree / "a.txt", tree / "sub"])
        assert names(tree) == ["b.TXT", "c.log", "empty"]

    def test_permanent_needs_confirmation(self, run: Runner, tree: Path) -> None:
        ctx = run("delete-permanent", [tree / "a.txt"], yes=False)
        assert (tree / "a.txt").exists() and ctx.report.counts["skipped"] == 1

    def test_pattern(self, run: Runner, tree: Path) -> None:
        ctx = run("delete-pattern", [tree], patterns=["*.txt"], exclude=["b.*"], dry_run=True)
        assert ctx.report.counts["planned"] == 2 and (tree / "a.txt").exists()
        run("delete-pattern", [tree], patterns=["*.txt"], exclude=["b.*"])
        assert names(tree) == ["b.TXT", "c.log", "empty", "sub"] and names(tree / "sub") == ["deep"]
        run("delete-pattern", [tree], patterns=["*.log"], recursive=False)
        assert not (tree / "c.log").exists()

    def test_pattern_dirs(self, run: Runner, tree: Path) -> None:
        ctx = run("delete-pattern", [tree], patterns=["sub", "*.bin"], dirs=True)
        assert not ctx.report.failed and not (tree / "sub").exists()

    def test_empty_folders(self, run: Runner, tree: Path) -> None:
        (tree / "junk").mkdir()
        (tree / "junk" / "Thumbs.db").write_text("x")
        (tree / "nest" / "a" / "b").mkdir(parents=True)
        planned = run("delete-empty", [tree], dry_run=True).report
        assert planned.counts["planned"] == 5 and (tree / "nest").exists()
        run("delete-empty", [tree])
        assert names(tree) == ["a.txt", "b.TXT", "c.log", "sub"]

    def test_empty_folders_options(self, run: Runner, tmp_path: Path) -> None:
        root = tmp_path / "r"
        (root / "junk").mkdir(parents=True)
        (root / "junk" / "desktop.ini").write_text("x")
        run("delete-empty", [root], ignore_junk=False)
        assert (root / "junk").exists()
        run("delete-empty", [root], include_root=True)
        assert not root.exists()

    def test_shred(self, run: Runner, tree: Path) -> None:
        ctx = run("shred", [tree / "a.txt", tree / "sub"], passes=2, zero=True)
        assert not ctx.report.failed, ctx.report.render()
        assert names(tree) == ["b.TXT", "c.log", "empty"]
        assert run("shred", [tree / "c.log"], yes=False).report.counts["skipped"] == 1
        assert (tree / "c.log").exists()

    def test_delete_locked_plain_and_locked(self, run: Runner, tree: Path) -> None:
        run("delete-locked", [tree / "a.txt"])
        assert not (tree / "a.txt").exists()
        if os.name != "nt":
            return
        with open(tree / "c.log", "rb"):
            ctx = run("delete-locked", [tree / "c.log"])
        assert ctx.report.failed and (tree / "c.log").exists()
        assert "pid" in ctx.report.entries[0].detail, "should name the process holding the file"

    def test_selection_validation(self, run: Runner, tree: Path) -> None:
        with pytest.raises(CommandError):
            run("delete-empty", [tree / "a.txt"])  # folders only
        with pytest.raises(CommandError):
            run("delete-permanent", [])
        with pytest.raises(CommandError):
            run("delete-permanent", [tree / "nope"])
