"""Regression tests for the second review round (commands). One test per defect."""

import json
import os
import stat
from pathlib import Path

import pytest

from menuforge.commands import launch
from menuforge.core import util, walk
from menuforge.core.context import Context
from menuforge.core.options import build
from menuforge.errors import CommandError, OptionError
from tests.conftest import Runner, names
from tests.fakes import FakeUI

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def snapshot(root: Path) -> dict[str, bytes | None]:
    """Every path under root with its content (None for folders)."""
    return {
        str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
    }


class TestSyncSafety:
    def test_mirror_deletes_nothing_when_source_is_unreadable(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source, target = tmp_path / "s", tmp_path / "t"
        (source / "sub").mkdir(parents=True)
        (source / "sub" / "b.txt").write_bytes(b"b")
        (target / "sub").mkdir(parents=True)
        (target / "sub" / "b.txt").write_bytes(b"b")
        (target / "sub" / "c.txt").write_bytes(b"c")
        real = os.scandir

        def scandir(path):  # type: ignore[no-untyped-def]
            if os.path.normcase(path) == os.path.normcase(source / "sub"):
                raise PermissionError(13, "Access is denied")
            return real(path)

        monkeypatch.setattr(walk.os, "scandir", scandir)
        ctx = run("sync", [source], to=target, mode="mirror")
        assert names(target / "sub") == ["b.txt", "c.txt"], "unseen is not the same as deleted"
        assert any("nothing was deleted" in e.detail for e in ctx.report.entries)

    def test_names_are_not_casefolded_together(self, run: Runner, tmp_path: Path) -> None:
        source, target = tmp_path / "s", tmp_path / "t"
        source.mkdir()
        (source / "strasse.txt").write_bytes(b"ss")
        (source / "straße.txt").write_bytes(b"eszett")
        run("sync", [source], to=target)
        assert (target / "strasse.txt").read_bytes() == b"ss"
        assert (target / "straße.txt").read_bytes() == b"eszett"

    def test_dotdot_cannot_hide_a_target_inside_the_source(self, run: Runner, tree: Path) -> None:
        sneaky = tree.parent / "x" / ".." / "root" / "inner"
        with pytest.raises(CommandError):
            run("sync", [tree], to=sneaky)
        assert not (tree / "inner").exists()

    def test_mirror_cleanup_respects_exclude(self, run: Runner, tmp_path: Path) -> None:
        source, target = tmp_path / "s", tmp_path / "t"
        source.mkdir()
        (source / "a.txt").write_bytes(b"a")
        (target / "keepempty").mkdir(parents=True)
        (target / "gone").mkdir()
        run("sync", [source], to=target, mode="mirror", exclude=["keepempty"])
        assert names(target) == ["a.txt", "keepempty"]


class TestOverwriteNeverMergesTwoSources:
    def test_flatten_move_with_overwrite(self, run: Runner, tmp_path: Path) -> None:
        src, dst = tmp_path / "src", tmp_path / "dst"
        for sub, data in (("a", b"A"), ("b", b"B")):
            (src / sub).mkdir(parents=True)
            (src / sub / "x.txt").write_bytes(data)
        planned = run("move-to", [src], to=dst, flatten=True, conflict="overwrite", dry_run=True)
        assert planned.report.counts["error"] == 1, "the dry run shows the collision too"
        ctx = run("move-to", [src], to=dst, flatten=True, conflict="overwrite", workers=1)
        assert ctx.report.counts["error"] == 1
        survivors = sorted(p.read_bytes() for p in tmp_path.rglob("x.txt"))
        assert survivors == [b"A", b"B"], "neither file was lost"

    def test_overwrite_still_replaces_what_was_there_before(
        self, run: Runner, tree: Path, tmp_path: Path
    ) -> None:
        dst = tmp_path / "dst"
        dst.mkdir()
        (dst / "a.txt").write_bytes(b"old")
        run("copy-to", [tree / "a.txt"], to=dst, conflict="overwrite")
        assert (dst / "a.txt").read_bytes() == b"alpha\n"


class TestDestinationChecks:
    def test_copy_into_itself_through_dotdot(self, run: Runner, tree: Path) -> None:
        before = snapshot(tree)
        with pytest.raises(CommandError, match="inside the source"):
            run("copy-to", [tree], to=tree.parent / "other" / ".." / "root" / "sub")
        assert snapshot(tree) == before

    def test_merge_into_own_subfolder(self, run: Runner, tree: Path) -> None:
        with pytest.raises(CommandError):
            run(
                "merge-folders",
                [tree / "sub", tree / "empty"],
                to=tree / "sub" / "x" / ".." / "deep",
            )

    def test_is_within(self, tmp_path: Path) -> None:
        assert util.is_within(tmp_path / "a" / "b", tmp_path / "a")
        assert util.is_within(tmp_path / "a", tmp_path / "a")
        assert not util.is_within(tmp_path / "ab", tmp_path / "a")
        assert util.is_within(tmp_path / "x" / ".." / "a" / "b", tmp_path / "a")

    def test_relative_to_handles_drive_roots(self) -> None:
        assert util.relative_to("C:\\data\\x.txt", "C:\\") == "data\\x.txt"
        assert util.relative_to("C:\\data\\x.txt", "C:\\data") == "x.txt"


class TestEmptyFolders:
    def test_copy_keeps_empty_folders(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        (tree / "sub" / "hollow").mkdir()
        run("copy-to", [tree], to=tmp_path / "dst")
        assert (tmp_path / "dst" / "root" / "empty").is_dir()
        assert (tmp_path / "dst" / "root" / "sub" / "hollow").is_dir()
        run("copy-to", [tree / "empty"], to=tmp_path / "dst2")
        assert (tmp_path / "dst2" / "empty").is_dir(), "an empty folder is still a folder"

    def test_filtered_move_leaves_unrelated_empty_folders(
        self, run: Runner, tree: Path, tmp_path: Path
    ) -> None:
        (tree / "pics").mkdir()
        (tree / "pics" / "p.jpg").write_bytes(b"jpg")
        ctx = run("move-to", [tree], to=tmp_path / "dst", include=["*.jpg"])
        assert (tree / "empty").is_dir(), "it was empty before; this run did not empty it"
        assert not (tree / "pics").exists(), "emptied by this run, so removed"
        assert any(e.action == "rmdir" for e in ctx.report.entries), "and the removal is reported"
        assert (tmp_path / "dst" / "root" / "pics" / "p.jpg").exists()

    def test_merge_keeps_empty_folders(self, run: Runner, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        (a / "x").mkdir(parents=True)
        (b / "hollow").mkdir(parents=True)
        (b / "f.txt").write_bytes(b"f")
        run("merge-folders", [a, b])
        assert names(a) == ["f.txt", "hollow", "x"] and not b.exists()

    def test_move_into_existing_folder_dry_run_matches(
        self, run: Runner, tree: Path, tmp_path: Path
    ) -> None:
        (tmp_path / "dst" / "root").mkdir(parents=True)
        before = snapshot(tmp_path)
        run("move-to", [tree], to=tmp_path / "dst", dry_run=True)
        assert snapshot(tmp_path) == before
        run("move-to", [tree], to=tmp_path / "dst")
        assert not tree.exists() and (tmp_path / "dst" / "root" / "empty").is_dir()


class TestRenameNeverLeavesTempNames:
    def test_occupant_that_stays_blocks_the_chain(self, run: Runner, tmp_path: Path) -> None:
        for name in ("a.txt", "aa.txt", "aaa.txt"):
            (tmp_path / name).write_bytes(name.encode())
        selection = [tmp_path / "a.txt", tmp_path / "aa.txt"]
        planned = run("rename", selection, rules=["prefix:a"], conflict="error", dry_run=True)
        assert planned.report.counts["planned"] == 0 and planned.report.counts["error"] == 2
        ctx = run("rename", selection, rules=["prefix:a"], conflict="error")
        assert ctx.report.counts["error"] == 2
        assert names(tmp_path) == ["a.txt", "aa.txt", "aaa.txt"]
        assert (tmp_path / "a.txt").read_bytes() == b"a.txt"

    def test_same_chain_with_rename_policy(self, run: Runner, tmp_path: Path) -> None:
        for name in ("a.txt", "aa.txt", "aaa.txt"):
            (tmp_path / name).write_bytes(name.encode())
        run(
            "rename",
            [tmp_path / "a.txt", tmp_path / "aa.txt"],
            rules=["prefix:a"],
            conflict="rename",
        )
        assert names(tmp_path) == ["aa.txt", "aaa (2).txt", "aaa.txt"]
        assert (tmp_path / "aa.txt").read_bytes() == b"a.txt"
        assert (tmp_path / "aaa (2).txt").read_bytes() == b"aa.txt"

    def test_runtime_failure_restores_the_parked_item(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "a.txt").write_bytes(b"A")
        (tmp_path / "b.txt").write_bytes(b"B")
        real = os.rename

        def rename(src, dst):  # type: ignore[no-untyped-def]
            if Path(src).name == "b.txt":
                raise PermissionError(13, "locked")
            return real(src, dst)

        monkeypatch.setattr(os, "rename", rename)
        # a -> b and b -> c: b cannot move, so a must end up back as a.txt.
        ctx = run(
            "rename", [tmp_path / "a.txt", tmp_path / "b.txt"], rules=["regex:^b$:c", "regex:^a$:b"]
        )
        assert ctx.report.failed
        assert names(tmp_path) == ["a.txt", "b.txt"] and (tmp_path / "a.txt").read_bytes() == b"A"

    def test_rule_keeps_trailing_space_and_rejects_bad_references(
        self, run: Runner, tmp_path: Path
    ) -> None:
        (tmp_path / "a_b.txt").touch()
        run("rename", [tmp_path / "a_b.txt"], rules=["replace:_: "])
        assert names(tmp_path) == ["a b.txt"]
        with pytest.raises(OptionError, match="bad replacement"):
            run("rename", [tmp_path / "a b.txt"], rules=[r"regex:(\w):\9"])
        with pytest.raises(OptionError):
            run("rename", [tmp_path / "a b.txt"], rules=["template:{stem.nope}"])


class TestFindReplace:
    def test_blank_form_field_means_search_only(self, run: Runner, tree: Path) -> None:
        from menuforge.commands.find_replace import FindReplaceOptions

        assert build(FindReplaceOptions, {"find": "x", "replace": ""}).replace is None
        ctx = run("find-replace", [tree / "a.txt"], find="alpha", replace="")
        assert (tree / "a.txt").read_bytes() == b"alpha\n" and ctx.report.data["matches"] == 1

    def test_delete_matches_is_explicit(self, run: Runner, tree: Path) -> None:
        run("find-replace", [tree / "a.txt"], find="alp", delete_matches=True)
        assert (tree / "a.txt").read_bytes() == b"ha\n"
        with pytest.raises(OptionError):
            run("find-replace", [tree / "a.txt"], find="h", replace="x", delete_matches=True)

    def test_backups_are_never_overwritten_or_edited(self, run: Runner, tmp_path: Path) -> None:
        target = tmp_path / "a.txt"
        target.write_bytes(b"one two")
        run("find-replace", [tmp_path], find="one", replace="1", backup=True)
        run("find-replace", [tmp_path], find="two", replace="2", backup=True)
        assert target.read_bytes() == b"1 2"
        assert (tmp_path / "a.txt.bak").read_bytes() == b"one two", "the pristine copy survives"
        assert (tmp_path / "a.txt (2).bak").read_bytes() == b"1 two"
        assert len(names(tmp_path)) == 3

    def test_read_only_file_leaves_no_temp_behind(self, run: Runner, tmp_path: Path) -> None:
        target = tmp_path / "a.txt"
        target.write_bytes(b"one")
        target.chmod(stat.S_IREAD)
        try:
            run("find-replace", [target], find="one", replace="1")
        finally:
            target.chmod(stat.S_IWRITE | stat.S_IREAD)
        assert names(tmp_path) == ["a.txt"]

    def test_user_file_named_like_old_temp_is_untouched(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "a.txt").write_bytes(b"one")
        (tmp_path / "a.txt.mftmp").write_bytes(b"mine")
        run("find-replace", [tmp_path / "a.txt"], find="one", replace="1")
        assert (tmp_path / "a.txt.mftmp").read_bytes() == b"mine"

    def test_utf16_without_bom_gets_no_bom_added(self, run: Runner, tmp_path: Path) -> None:
        target = tmp_path / "u.txt"
        target.write_bytes("hello x".encode("utf-16-le"))
        run("find-replace", [target], find="x", replace="y", encoding="utf-16")
        assert target.read_bytes() == "hello y".encode("utf-16-le")

    def test_dollar_matches_before_crlf_and_line_ends_survive(
        self, run: Runner, tmp_path: Path
    ) -> None:
        target = tmp_path / "w.txt"
        target.write_bytes(b"foo\r\nbar\r\n")
        run("find-replace", [target], find="foo$", replace="x\ny", regex=True)
        assert target.read_bytes() == b"x\r\ny\r\nbar\r\n"

    def test_unencodable_replacement_fails_that_file_only(
        self, run: Runner, tmp_path: Path
    ) -> None:
        (tmp_path / "ansi.txt").write_bytes("caf\xe9 x".encode("cp1252"))
        (tmp_path / "utf.txt").write_bytes("café x".encode())
        ctx = run("find-replace", [tmp_path], find="x", replace="☃", workers=1)
        assert ctx.report.counts["error"] == 1
        assert (tmp_path / "utf.txt").read_bytes() == "café ☃".encode()
        assert (tmp_path / "ansi.txt").read_bytes() == "caf\xe9 x".encode("cp1252")

    def test_bad_group_reference_rejected_up_front(self, run: Runner, tree: Path) -> None:
        with pytest.raises(OptionError, match="bad replacement"):
            run("find-replace", [tree], find="(a)", replace=r"\7", regex=True)


class TestSplitJoin:
    def test_existing_parts_are_not_overwritten(self, run: Runner, tree: Path) -> None:
        original = tree / "sub" / "deep" / "e.bin"
        stray = original.with_name("e.bin.001")
        stray.write_bytes(b"someone else's")
        ctx = run("split", [original], parts=2)
        assert ctx.report.failed and stray.read_bytes() == b"someone else's"
        assert run("split", [original], parts=2, dry_run=True).report.failed, "dry run agrees"

    def test_resplit_with_overwrite_removes_stale_parts(self, run: Runner, tree: Path) -> None:
        original = tree / "sub" / "deep" / "e.bin"
        run("split", [original], parts=5)
        run("split", [original], parts=2, overwrite=True)
        assert names(original.parent) == ["e.bin", "e.bin.001", "e.bin.002", "e.bin.mfsplit.json"]
        original.unlink()
        run("join", [original.with_name("e.bin.001")])
        assert original.read_bytes() == bytes(range(256)) * 4

    def test_parts_option_gives_exactly_that_many(self, run: Runner, tmp_path: Path) -> None:
        file = tmp_path / "ten.bin"
        file.write_bytes(b"0123456789")
        run("split", [file], parts=6)
        sizes = [p.stat().st_size for p in sorted(tmp_path.glob("ten.bin.0*"))]
        assert sizes == [2, 2, 2, 2, 1, 1]
        assert run("split", [file], parts=11, overwrite=True).report.counts["skipped"] == 1
        with pytest.raises(OptionError):
            run("split", [file], parts=1)

    def test_join_uses_manifest_part_list_and_ignores_strays(
        self, run: Runner, tmp_path: Path
    ) -> None:
        file = tmp_path / "f.bin"
        file.write_bytes(b"abcdef")
        run("split", [file], parts=2)
        (tmp_path / "f.bin.003").write_bytes(b"stray")
        file.unlink()
        ctx = run("join", [tmp_path / "f.bin.mfsplit.json"])
        assert not ctx.report.failed and file.read_bytes() == b"abcdef"

    def test_damaged_manifest_is_a_reported_error(self, run: Runner, tmp_path: Path) -> None:
        file = tmp_path / "f.bin"
        file.write_bytes(b"abcdef")
        run("split", [file], parts=2)
        (tmp_path / "f.bin.mfsplit.json").write_text("{ not json")
        ctx = run("join", [tmp_path / "f.bin.001"])
        assert ctx.report.failed and "damaged" in ctx.report.entries[0].detail

    def test_delete_parts_needs_a_manifest(self, run: Runner, tmp_path: Path) -> None:
        file = tmp_path / "f.bin"
        file.write_bytes(b"abcdef")
        run("split", [file], parts=2)
        (tmp_path / "f.bin.mfsplit.json").unlink()
        file.unlink()
        ctx = run("join", [tmp_path / "f.bin.001"], delete_parts=True)
        assert file.read_bytes() == b"abcdef" and (tmp_path / "f.bin.001").exists()
        assert ctx.report.counts["skipped"] == 1

    def test_relative_out_is_under_the_selection_folder(self, run: Runner, tree: Path) -> None:
        original = tree / "sub" / "deep" / "e.bin"
        run("split", [original], parts=2, out=Path("parts"))
        assert (original.parent / "parts" / "e.bin.001").exists()
        assert not Path("parts").exists()


class TestChecksum:
    def test_sidecars_are_not_hashed_again(self, run: Runner, tree: Path) -> None:
        run("checksum", [tree / "sub"], write=True)
        run("checksum", [tree / "sub"], write=True)
        assert not list(tree.rglob("*.sha256.sha256"))

    def test_manifest_does_not_list_itself(self, run: Runner, tree: Path) -> None:
        manifest = tree / "sub" / "SUMS.sha256"
        run("checksum", [tree / "sub"], manifest=manifest)
        run("checksum", [tree / "sub"], manifest=manifest)
        assert "SUMS" not in manifest.read_text()
        assert not run("checksum", [manifest], check=True).report.failed

    def test_check_infers_algorithm_and_reads_bsd_lines(self, run: Runner, tree: Path) -> None:
        import hashlib

        md5 = hashlib.md5(b"alpha\n").hexdigest()
        sha1 = hashlib.sha1(b"beta\n").hexdigest()
        listing = tree / "sums.txt"
        listing.write_text(f"{md5}  a.txt\nSHA1 (b.TXT) = {sha1}\nnonsense\n")
        ctx = run("checksum", [listing], check=True)
        assert ctx.report.counts["ok"] == 2 and ctx.report.counts["error"] == 1

    def test_relative_manifest_is_under_the_selection_folder(self, run: Runner, tree: Path) -> None:
        run("checksum", [tree / "sub"], manifest=Path("rel.sha256"))
        assert (tree / "rel.sha256").exists()


class TestShredAndDelete:
    def test_shred_refuses_files_with_other_hard_links(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "f").mkdir()
        inside, outside = tmp_path / "f" / "x.txt", tmp_path / "other.txt"
        inside.write_bytes(b"shared data")
        os.link(inside, outside)
        ctx = run("shred", [tmp_path / "f"])
        assert ctx.report.failed and outside.read_bytes() == b"shared data"

    def test_folder_and_its_file_selected_together(self, run: Runner, tree: Path) -> None:
        ctx = run("shred", [tree / "sub", tree / "sub" / "d.txt"])
        assert not ctx.report.failed and not (tree / "sub").exists()
        ctx = run("delete-permanent", [tree / "empty", tree, tree / "a.txt"])
        assert not ctx.report.failed and not tree.exists()

    def test_top_level(self, tree: Path) -> None:
        ctx = Context(
            selection=[tree / "sub" / "d.txt", tree / "sub", tree / "a.txt", tree / "a.txt"]
        )
        assert ctx.selection == [tree / "sub" / "d.txt", tree / "sub", tree / "a.txt"]
        assert ctx.top_level() == [tree / "sub", tree / "a.txt"]


class TestPerItemErrors:
    def test_clip_append_unencodable_text(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "a.txt").write_bytes(b"a\n")
        (tmp_path / "b.txt").write_bytes("caf\xe9\n".encode("cp1252"))
        (tmp_path / "c.txt").write_bytes(b"c\n")
        run.clipboard.set_text("emoji 😀")
        ctx = run("clip-append", [tmp_path / n for n in ("a.txt", "b.txt", "c.txt")])
        assert ctx.report.counts["error"] == 1
        assert (tmp_path / "c.txt").read_bytes() == "c\nemoji 😀".encode()
        assert (tmp_path / "b.txt").read_bytes() == "caf\xe9\n".encode("cp1252")

    def test_clip_save_validation(self, run: Runner, tree: Path) -> None:
        run.clipboard.set_text("snow ☃")
        with pytest.raises(OptionError):
            run("clip-save", [tree], name="..\\..\\x.txt")
        with pytest.raises(CommandError, match="utf-8"):
            run("clip-save", [tree], name="x.txt", encoding="ascii")
        with pytest.raises(OptionError):
            run("clip-save", [tree], name="x.txt", encoding="no-such-codec")
        assert not (tree / "x.txt").exists()

    def test_duplicate_and_symlink_patterns_validated_first(self, run: Runner, tree: Path) -> None:
        before = snapshot(tree)
        for pattern in ("{nme}", "a/b{ext}", "{stem.x}"):
            with pytest.raises(OptionError):
                run("duplicate", [tree / "a.txt"], pattern=pattern)
        for pattern in ("{nme}", "x/{name}"):
            with pytest.raises(OptionError):
                run("symlink", [tree / "a.txt"], kind="hardlink", pattern=pattern)
        assert snapshot(tree) == before

    def test_new_folder_creates_nothing_when_one_name_is_bad(self, run: Runner, tree: Path) -> None:
        with pytest.raises(OptionError):
            run("new-folder", [tree], names=["ok", "bad<name", "never"])
        assert not (tree / "ok").exists()

    def test_touch_rejects_unrepresentable_dates(self, run: Runner, tree: Path) -> None:
        with pytest.raises(OptionError):
            run("touch", [tree / "a.txt"], time="0001-01-01")

    def test_touch_shift_applies_once_to_overlapping_selection(
        self, run: Runner, tree: Path
    ) -> None:
        target = tree / "sub" / "d.txt"
        os.utime(target, (1_700_000_000, 1_700_000_000))
        run("touch", [tree / "sub", target], shift="+1h", recursive=True)
        assert target.stat().st_mtime == 1_700_003_600

    def test_unpack_parent_and_child_selected(self, run: Runner, tree: Path) -> None:
        ctx = run("unpack", [tree / "sub", tree / "sub" / "deep"])
        assert not ctx.report.failed and (tree / "d.txt").exists()

    def test_unpack_dry_run_keeps_folder_when_items_are_skipped(
        self, run: Runner, tree: Path
    ) -> None:
        (tree / "d.txt").write_bytes(b"in the way")
        planned = run("unpack", [tree / "sub"], conflict="skip", dry_run=True)
        assert not any(e.action == "rmdir" for e in planned.report.entries)
        run("unpack", [tree / "sub"], conflict="skip")
        assert (tree / "sub" / "d.txt").exists()

    def test_copy_path_relative_across_drives(self, tree: Path) -> None:
        from menuforge.commands.clipboard import format_path

        other = Path("Q:\\elsewhere") if os.name == "nt" else tree
        assert format_path(tree / "a.txt", "relative", other)

    def test_pack_rejects_names_that_escape(self, run: Runner, tree: Path) -> None:
        for name in ("..", "a\\b", "x:y"):
            with pytest.raises(OptionError):
                run("pack", [tree / "a.txt"], name=name)
        assert (tree / "a.txt").exists()


class TestSmallerFixes:
    def test_dedupe_link_failure_leaves_no_stray_link(
        self, run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "a.txt").write_bytes(b"same content")
        (tmp_path / "b.txt").write_bytes(b"same content")

        def refuse(src, dst):  # type: ignore[no-untyped-def]
            raise OSError(5, "Access is denied")

        monkeypatch.setattr(os, "replace", refuse)
        ctx = run("dedupe", [tmp_path], action="hardlink")
        assert ctx.report.failed and names(tmp_path) == ["a.txt", "b.txt"]

    def test_dedupe_links_a_read_only_duplicate(self, run: Runner, tmp_path: Path) -> None:
        (tmp_path / "a.txt").write_bytes(b"same content")
        (tmp_path / "b.txt").write_bytes(b"same content")
        (tmp_path / "b.txt").chmod(stat.S_IREAD)
        ctx = run("dedupe", [tmp_path], action="hardlink")
        assert not ctx.report.failed and (tmp_path / "a.txt").stat().st_nlink == 2
        assert names(tmp_path) == ["a.txt", "b.txt"]

    def test_split_args(self) -> None:
        assert launch.split_args('--name "hello world" x') == ["--name", "hello world", "x"]
        assert launch.split_args('--name="a b"  ""') == ["--name=a b", ""]
        assert launch.split_args('open "unclosed quote') == ["open", "unclosed quote"]
        assert launch.split_args("   ") == []

    def test_exec_dry_run_asks_nothing_and_writes_nothing(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tempfile

        monkeypatch.setattr(tempfile, "mkstemp", lambda **kw: pytest.fail("list file in dry run"))
        run.prompter = FakeUI(inputs=["must stay unused"])
        ctx = run(
            "exec", [tree / "a.txt"], program="tool", args=["{input:Value}", "{pathsfile}"],
            dry_run=True,
        )  # fmt: skip
        assert (
            run.prompter.inputs == ["must stay unused"]
            and "<input: Value>" in ctx.report.entries[0].detail
        )

    def test_exec_rejects_bad_template_before_starting(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launch, "start", lambda *a, **k: pytest.fail("started"))
        with pytest.raises(OptionError):
            run(
                "exec",
                [tree / "a.txt", tree / "c.log"],
                program="tool",
                args=["{name}", "{bogus}"],
                mode="each",
            )
        with pytest.raises(OptionError):
            run("exec", [tree / "a.txt"], program="tool", args=["{date:%Q}"])

    def test_mail_zip_keeps_empty_folders_and_never_overwrites_a_draft(
        self, run: Runner, tree: Path, tmp_path: Path
    ) -> None:
        import zipfile
        from io import BytesIO

        from menuforge.commands.mail import zip_folder

        with zipfile.ZipFile(BytesIO(zip_folder(tree))) as archive:
            listed = sorted(n.replace("\\", "/") for n in archive.namelist())
        assert "root/empty/" in listed and "root/sub/deep/e.bin" in listed
        out = tmp_path / "draft.eml"
        out.write_bytes(b"earlier draft")
        run("mail", [tree / "a.txt"], out=out)
        assert out.read_bytes() == b"earlier draft" and (tmp_path / "draft (2).eml").exists()

    @windows
    def test_change_icon_edge_cases(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from menuforge.core import winapi

        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        run("change-icon", [tree / "empty"], reset=True)
        assert not winapi.get_attributes(str(tree / "empty")) & winapi.FILE_ATTRIBUTE_READONLY
        run("change-icon", [tree / "empty"], icon="C:\\x, y\\a.ico")
        assert "IconResource=C:\\x, y\\a.ico,0" in (tree / "empty" / "desktop.ini").read_text(
            "utf-16"
        )
        ini = tree / "sub" / "desktop.ini"
        raw = "[.ShellClassInfo]\r\nInfoTip=keep me\r\n".encode("utf-16-le")  # no BOM
        ini.write_bytes(raw)
        ctx = run("change-icon", [tree / "sub"], icon="a.ico")
        assert ctx.report.failed and ini.read_bytes() == raw

    def test_animated_image_is_left_alone(self, run: Runner, tmp_path: Path) -> None:
        from PIL import Image

        frames = [Image.new("RGB", (40, 40), color) for color in ("red", "green", "blue")]
        target = tmp_path / "anim.gif"
        frames[0].save(target, save_all=True, append_images=frames[1:], duration=50)
        before = target.read_bytes()
        ctx = run("convert-image", [target], width=20, conflict="overwrite")
        assert ctx.report.failed and target.read_bytes() == before

    def test_two_images_to_one_name_with_overwrite(self, run: Runner, tmp_path: Path) -> None:
        from PIL import Image

        Image.new("RGB", (8, 8), "red").save(tmp_path / "a.png")
        Image.new("RGB", (8, 8), "blue").save(tmp_path / "a.bmp")
        ctx = run("convert-image", [tmp_path], format="jpg", conflict="overwrite", workers=1)
        assert ctx.report.counts["error"] == 1 and (tmp_path / "a.jpg").exists()

    def test_manifest_json_shape_is_unchanged(self, run: Runner, tmp_path: Path) -> None:
        file = tmp_path / "f.bin"
        file.write_bytes(b"abcdef")
        run("split", [file], size="4")
        manifest = json.loads((tmp_path / "f.bin.mfsplit.json").read_text("utf-8"))
        assert sorted(manifest) == ["name", "parts", "sha256", "size"]
        assert manifest["parts"] == ["f.bin.001", "f.bin.002"] and manifest["size"] == 6
