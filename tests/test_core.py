import dataclasses
import threading
from pathlib import Path

import pytest

from menuforge.core import journal
from menuforge.core.options import build, coerce, opt, schema
from menuforge.core.parallel import pmap
from menuforge.core.registry import Registry, registry
from menuforge.core.template import Expander
from menuforge.core.util import detect_encoding, human_size, parse_size, unique_path
from menuforge.core.walk import Matcher, iter_files, scan
from menuforge.errors import Cancelled, CommandError, OptionError
from menuforge.ui.prompt import NullPrompter


@dataclasses.dataclass(slots=True)
class Sample:
    name: str = opt(help="required")
    count: int = opt(1)
    ratio: float = opt(0.5)
    flag: bool = opt(False)
    maybe: bool | None = opt(None)
    where: Path | None = opt(None)
    tags: list[str] = opt(factory=list)
    mode: str = opt("a", choices=("a", "b"))


class TestOptions:
    def test_schema(self) -> None:
        specs = {s.name: s for s in schema(Sample)}
        assert specs["name"].required and not specs["count"].required
        assert specs["tags"].multiple and specs["tags"].default == []
        assert specs["maybe"].nullable and specs["where"].type is Path
        assert specs["count"].flag == "--count"

    def test_build_coerces(self) -> None:
        result = build(
            Sample, {"name": "x", "count": "3", "flag": "yes", "tags": "a; b", "where": "~/f"}
        )
        assert (result.count, result.flag, result.tags) == (3, True, ["a", "b"])
        assert result.where == Path("~/f").expanduser()

    def test_dashes_in_keys(self) -> None:
        @dataclasses.dataclass
        class Dashed:
            max_size: int = opt(1)

        assert build(Dashed, {"max-size": 5}).max_size == 5

    @pytest.mark.parametrize(
        "raw",
        [
            {},
            {"name": ""},
            {"name": "x", "bogus": 1},
            {"name": "x", "count": "many"},
            {"name": "x", "count": True},
            {"name": "x", "mode": "z"},
            {"name": "x", "flag": "perhaps"},
            {"name": "x", "tags": 5},
        ],
    )
    def test_build_rejects(self, raw: dict) -> None:
        with pytest.raises(OptionError):
            build(Sample, raw)

    def test_empty_string_falls_back_to_default(self) -> None:
        spec = next(s for s in schema(Sample) if s.name == "count")
        assert coerce(spec, "") == 1

    def test_unsupported_type(self) -> None:
        @dataclasses.dataclass
        class Bad:
            data: dict = opt(factory=dict)

        with pytest.raises(TypeError):
            schema(Bad)


class TestUtil:
    def test_sizes(self) -> None:
        assert parse_size("4096") == 4096
        assert parse_size("1.5kb") == 1536
        assert parse_size("2 MiB") == 2 << 20
        assert human_size(0) == "0 B" and human_size(1536) == "1.50 KB"
        with pytest.raises(OptionError):
            parse_size("big")

    def test_detect_encoding(self) -> None:
        assert detect_encoding(b"plain") == "utf-8"
        assert detect_encoding("é".encode()) == "utf-8"
        assert detect_encoding("é".encode("cp1252")) == "cp1252"
        assert detect_encoding("x".encode("utf-16")) == "utf-16"
        assert detect_encoding(b"\xef\xbb\xbfx") == "utf-8-sig"
        assert detect_encoding(b"a\0b") is None

    def test_unique_path(self, tmp_path: Path) -> None:
        first = tmp_path / "f.txt"
        assert unique_path(first) == first
        first.touch()
        (tmp_path / "f (2).txt").touch()
        assert unique_path(first).name == "f (3).txt"


class TestWalk:
    def test_matcher(self) -> None:
        m = Matcher(["*.txt"], ["tmp*"])
        assert m("A.TXT") and not m("a.log") and not m("tmp.txt")
        assert Matcher()("anything")
        assert Matcher(["sub/*.txt"])("d.txt", "sub/d.txt")
        assert not Matcher(["sub/*.txt"])("d.txt", "other/d.txt")

    def test_scan(self, tree: Path) -> None:
        assert {e.name for e in scan(tree)} == {"a.txt", "b.TXT", "c.log", "d.txt", "e.bin"}
        assert {e.name for e in scan(tree, recursive=False)} == {"a.txt", "b.TXT", "c.log"}
        assert {e.name for e in scan(tree, files=False, dirs=True)} == {"sub", "deep", "empty"}
        txt = scan(tree, matcher=Matcher(["*.txt"]))
        assert {e.name for e in txt} == {"a.txt", "b.TXT", "d.txt"}

    def test_exclude_prunes_folders(self, tree: Path) -> None:
        assert {e.name for e in scan(tree, matcher=Matcher(exclude=["sub"]))} == {
            "a.txt", "b.TXT", "c.log",
        }  # fmt: skip

    def test_iter_files_and_errors(self, tree: Path) -> None:
        files = list(iter_files([tree / "a.txt", tree / "sub"], matcher=Matcher(["*.txt"])))
        assert sorted(Path(f).name for f in files) == ["a.txt", "d.txt"]
        errors: list[str] = []
        assert list(scan(tree / "missing", on_error=lambda p, e: errors.append(p))) == []
        assert len(errors) == 1


class TestParallel:
    @pytest.mark.parametrize("workers", [1, 4])
    def test_results(self, workers: int) -> None:
        assert sorted(pmap(lambda x: x * 2, range(100), workers=workers)) == list(range(0, 200, 2))

    def test_lazy_consumption(self) -> None:
        consumed = []

        def source():
            for i in range(10_000):
                consumed.append(i)
                yield i

        iterator = pmap(lambda x: x, source(), workers=2)
        next(iterator)
        assert len(consumed) < 100
        iterator.close()

    def test_exception_and_cancel(self) -> None:
        def boom(x: int) -> int:
            raise ValueError("boom")

        with pytest.raises(ValueError):
            list(pmap(boom, range(5), workers=3))
        cancel = threading.Event()
        cancel.set()
        for workers in (1, 3):
            with pytest.raises(Cancelled):
                list(pmap(lambda x: x, range(5), workers=workers, cancel=cancel))


class TestTemplate:
    def test_variables(self, tree: Path) -> None:
        sel = [tree / "a.txt", tree / "sub" / "d.txt"]
        ex = Expander(sel, NullPrompter())
        assert ex.expand("{name} {stem}{ext} {count}") == "a.txt a.txt 2"
        assert ex.expand("{name2}") == "d.txt"
        assert ex.expand("{{literal}}") == "{literal}"
        assert ex.value("paths") == [str(p) for p in sel]
        assert ex.expand("{drive}") == sel[0].drive
        assert Expander([tree], NullPrompter()).expand("{folder}") == str(tree)
        assert Expander([tree / "a.txt"], NullPrompter()).expand("{folder}") == str(tree)

    def test_args_and_filters(self, tree: Path) -> None:
        sel = [tree / "a.txt", tree / "c.log"]
        ex = Expander(sel, NullPrompter())
        assert ex.expand_args(["-x", "{paths}", "{name|upper}"]) == [
            "-x", str(sel[0]), str(sel[1]), "A.TXT",
        ]  # fmt: skip
        assert ex.expand_args(["{names|replace:.txt:.bak}"]) == ["a.bak", "c.log"]
        assert ex.expand("{name|regex:^(.)(.*)$:\\2\\1}") == ".txta"
        assert ex.expand("{path|posix}") == sel[0].as_posix()
        assert ex.expand("{path|url}").startswith("file:///")

    def test_listfile_and_cleanup(self, tree: Path) -> None:
        ex = Expander([tree / "a.txt"], NullPrompter())
        listing = Path(ex.expand("{pathsfile}"))
        assert listing.read_text("utf-8").strip() == str(tree / "a.txt")
        ex.cleanup()
        assert not listing.exists()

    def test_errors(self, tree: Path) -> None:
        ex = Expander([tree / "a.txt"], NullPrompter())
        for bad in ("{nope}", "{path9}", "{name|wat}", "{name|replace:x}"):
            with pytest.raises(OptionError):
                ex.expand(bad)
        with pytest.raises(CommandError):
            ex.expand("{input:Value}")


class TestJournal:
    def test_undo_roundtrip(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        src, dst = tmp_path / "a.txt", tmp_path / "new" / "b.txt"
        src.write_text("x")
        j = journal.Journal(store, "rename")
        (tmp_path / "new").mkdir()
        j.record("mkdir", str(tmp_path / "new"))
        src.rename(dst)
        j.record("move", str(src), str(dst))
        assert j.close() is not None

        label, done, problems = journal.undo_last(store, dry_run=True)
        assert (label, len(done), problems) == ("rename", 2, []) and dst.exists()
        label, done, problems = journal.undo_last(store)
        assert problems == [] and src.exists() and not (tmp_path / "new").exists()
        assert journal.undo_last(store) == ("", [], [])

    def test_undo_reports_conflicts(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        j = journal.Journal(store, "move")
        j.record("move", str(tmp_path / "a"), str(tmp_path / "gone"))
        j.close()
        _, done, problems = journal.undo_last(store)
        assert done == [] and len(problems) == 1
        assert not journal.batches(store), "an item that is gone cannot block older batches"

    def test_partial_undo_keeps_only_what_is_left(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        for name in ("a2", "b2"):
            (tmp_path / name).write_bytes(name.encode())
        (tmp_path / "a").write_bytes(b"in the way")
        j = journal.Journal(store, "move")
        j.record("move", str(tmp_path / "a"), str(tmp_path / "a2"))
        j.record("move", str(tmp_path / "b"), str(tmp_path / "b2"))
        j.close()
        _, done, problems = journal.undo_last(store)
        assert len(done) == 1 and len(problems) == 1 and (tmp_path / "b").exists()
        _, done, problems = journal.undo_last(store)
        assert done == [] and len(problems) == 1, "the reverted move is not reported again"
        (tmp_path / "a").unlink()
        _, done, problems = journal.undo_last(store)
        assert len(done) == 1 and not problems and not journal.batches(store)
        assert (tmp_path / "a").read_bytes() == b"a2"

    def test_dry_run_follows_a_rename_chain(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        (tmp_path / "b").write_bytes(b"was a")
        (tmp_path / "a").write_bytes(b"was c")
        j = journal.Journal(store, "rename")
        j.record("move", str(tmp_path / "a"), str(tmp_path / "b"))
        j.record("move", str(tmp_path / "c"), str(tmp_path / "a"))
        j.close()
        _, done, problems = journal.undo_last(store, dry_run=True)
        assert len(done) == 2 and problems == [], "the dry run predicts what the undo does"
        _, done, problems = journal.undo_last(store)
        assert len(done) == 2 and problems == []
        assert (tmp_path / "a").read_bytes() == b"was a" and (
            tmp_path / "c"
        ).read_bytes() == b"was c"

    def test_damaged_journal_lines_are_skipped(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        (tmp_path / "b").write_bytes(b"x")
        j = journal.Journal(store, "move")
        j.record("move", str(tmp_path / "a"), str(tmp_path / "b"))
        path = j.close()
        assert path is not None and not list(store.glob("*.partial"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write('{"op": "move", "src": "tru')
        _, done, problems = journal.undo_last(store)
        assert len(done) == 1 and problems == [] and (tmp_path / "a").exists()

    def test_cross_volume_move_is_undone_by_copying(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import errno
        import os

        store = tmp_path / "journal"
        (tmp_path / "b").write_bytes(b"x")
        j = journal.Journal(store, "move")
        j.record("move", str(tmp_path / "a"), str(tmp_path / "b"))
        j.close()

        real = os.rename

        def cross_device(src: Path, dst: Path) -> None:
            if Path(src).name == "b":  # the temp copy is on the right volume already
                raise OSError(errno.EXDEV, "different volume")
            real(src, dst)

        monkeypatch.setattr(os, "rename", cross_device)
        _, done, problems = journal.undo_last(store)
        assert len(done) == 1 and problems == [] and (tmp_path / "a").read_bytes() == b"x"

    def test_keep_is_never_zero(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        j = journal.Journal(store, "x", keep=0)
        j.record("move", "a", "b")
        j.close()
        assert len(journal.batches(store)) == 1

    def test_empty_batch_writes_nothing_and_old_batches_pruned(self, tmp_path: Path) -> None:
        store = tmp_path / "journal"
        assert journal.Journal(store, "x").close() is None
        for _ in range(4):
            j = journal.Journal(store, "x", keep=2)
            j.record("move", "a", "b")
            j.close()
        assert len(journal.batches(store)) == 2


class TestRegistry:
    def test_builtins_resolve(self) -> None:
        names = registry.names()
        assert len(names) >= 35
        for cls in registry.all():
            assert cls.name in names and cls.title and cls.description
            schema(cls.Options)  # every options class must be introspectable

    def test_unknown_suggests(self) -> None:
        with pytest.raises(CommandError, match="rename"):
            registry.get("renam")

    def test_plugin_file(self, tmp_path: Path) -> None:
        plugin = tmp_path / "hello.py"
        plugin.write_text(
            "from menuforge.core.command import Command\n"
            "class Hello(Command):\n"
            "    name = 'hello'\n    title = 'Hello'\n"
            "    def run(self, ctx, opts):\n        ctx.report.info('hello', ctx.selection[0])\n",
            "utf-8",
        )
        reg = Registry()
        reg.load_plugins([str(tmp_path)])
        assert reg.get("hello").title == "Hello" and not reg.is_builtin("hello")
        reg.load_plugins([str(tmp_path)])  # idempotent

    def test_plugin_cannot_shadow_builtin(self, tmp_path: Path) -> None:
        plugin = tmp_path / "evil.py"
        plugin.write_text(
            "from menuforge.core.command import Command\n"
            "class Evil(Command):\n    name = 'rename'\n    title = 'x'\n"
            "    def run(self, ctx, opts): pass\n",
            "utf-8",
        )
        with pytest.raises(CommandError, match="already registered"):
            Registry().load_plugins([str(plugin)])

    def test_broken_plugin(self, tmp_path: Path) -> None:
        plugin = tmp_path / "broken.py"
        plugin.write_text("raise RuntimeError('nope')", "utf-8")
        with pytest.raises(CommandError, match="failed to load"):
            Registry().load_plugins([str(plugin)])
