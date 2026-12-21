"""Regression tests for defects found in review. Each test names the failure it guards."""

import errno
import io
import os
import shutil
import sys
from pathlib import Path

import pytest

from menuforge import cli
from menuforge.core.clipboard import MemoryClipboard, ReadOnlyClipboard
from menuforge.core.context import Context
from menuforge.core.walk import scan
from menuforge.errors import CommandError, OptionError
from menuforge.shell import menu
from tests.conftest import Runner, names
from tests.fakes import FakeUI

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def make_junction(target: Path, link: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


class TestDryRunClipboard:
    def test_reads_pass_through_writes_do_not(self) -> None:
        real = MemoryClipboard("on the clipboard")
        view = ReadOnlyClipboard(real)
        assert view.get_text() == "on the clipboard"
        view.set_text("planned")
        assert view.get_text() == "planned" and real.text == "on the clipboard"

    def test_dry_run_of_clipboard_consumers_plans_instead_of_failing(
        self, run: Runner, tree: Path
    ) -> None:
        run.clipboard.text = "appended"
        ctx = run("clip-append", [tree / "a.txt"], dry_run=True)
        assert ctx.report.counts["planned"] == 1 and (tree / "a.txt").read_bytes() == b"alpha\n"
        ctx = run("clip-save", [tree], name="n", dry_run=True)
        assert ctx.report.counts["planned"] == 1 and not (tree / "n.txt").exists()
        assert run.clipboard.text == "appended"

    def test_context_wraps_only_for_dry_runs(self, tree: Path) -> None:
        clip = MemoryClipboard("x")
        assert Context([tree], clipboard=clip).clipboard is clip
        assert isinstance(
            Context([tree], clipboard=clip, dry_run=True).clipboard, ReadOnlyClipboard
        )


@windows
class TestFolderLinks:
    @pytest.fixture
    def linked(self, tmp_path: Path) -> tuple[Path, Path]:
        """work/ contains a junction 'link' -> outside/ (which holds precious.txt)."""
        outside, work = tmp_path / "outside", tmp_path / "work"
        outside.mkdir()
        work.mkdir()
        (outside / "precious.txt").write_bytes(b"keep me")
        (work / "own.txt").write_bytes(b"keep me")
        make_junction(outside, work / "link")
        return work, outside

    def test_scan_never_enters_or_misreports_a_folder_link(self, linked: tuple[Path, Path]) -> None:
        work, _ = linked
        assert [e.name for e in scan(work)] == ["own.txt"]
        assert sorted(e.name for e in scan(work, dirs=True)) == ["link", "own.txt"]
        followed = sorted(e.name for e in scan(work, follow_links=True))
        assert followed == ["own.txt", "precious.txt"]

    @pytest.mark.parametrize(
        ("command", "options"),
        [
            ("delete-pattern", {"patterns": ["*.txt"]}),
            ("delete-permanent", {}),
            ("shred", {}),
            ("find-replace", {"find": "keep", "replace": "lose"}),
            ("rename", {"rules": ["prefix:x"], "recursive": True}),
            ("dedupe", {"action": "delete"}),
            ("touch", {"time": "2001-01-01", "recursive": True}),
        ],
    )
    def test_destructive_commands_do_not_reach_through_a_junction(
        self, run: Runner, linked: tuple[Path, Path], command: str, options: dict
    ) -> None:
        work, outside = linked
        before = (outside / "precious.txt").stat().st_mtime
        run(command, [work], **options)
        precious = outside / "precious.txt"
        assert precious.read_bytes() == b"keep me", f"{command} modified a file behind a junction"
        assert precious.stat().st_mtime == before and names(outside) == ["precious.txt"]

    def test_deleting_a_junction_removes_only_the_link(
        self, run: Runner, linked: tuple[Path, Path]
    ) -> None:
        work, outside = linked
        ctx = run("delete-permanent", [work / "link"])
        assert not ctx.report.failed, ctx.report.render()
        assert not os.path.lexists(work / "link") and (outside / "precious.txt").exists()

    def test_delete_empty_treats_a_link_as_content(self, run: Runner, tmp_path: Path) -> None:
        target = tmp_path / "target"
        target.mkdir()
        holder = tmp_path / "root" / "holder"
        holder.mkdir(parents=True)
        make_junction(target, holder / "link")
        run("delete-empty", [tmp_path / "root"])
        assert target.is_dir(), "the junction's target must survive"

    def test_copy_does_not_follow_folder_links(
        self, run: Runner, linked: tuple[Path, Path]
    ) -> None:
        work, _ = linked
        dest = work.parent / "dest"
        run("copy-to", [work], to=dest)
        copied = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*"))
        assert copied == ["work", "work/own.txt"]


class TestDedupeIdentity:
    def test_overlapping_selection_is_not_a_duplicate(self, run: Runner, tmp_path: Path) -> None:
        root = tmp_path / "r"
        root.mkdir()
        (root / "only.bin").write_bytes(os.urandom(5000))
        ctx = run("dedupe", [root, root / "only.bin", root], action="delete")
        assert ctx.report.data["groups"] == [] and (root / "only.bin").exists()

    def test_hard_links_are_one_file(self, run: Runner, tmp_path: Path) -> None:
        a, b = tmp_path / "a.bin", tmp_path / "b.bin"
        a.write_bytes(os.urandom(5000))
        os.link(a, b)
        ctx = run("dedupe", [tmp_path], action="delete")
        assert ctx.report.data["groups"] == [] and a.exists() and b.exists()

    def test_real_duplicate_still_found_next_to_a_hard_link(
        self, run: Runner, tmp_path: Path
    ) -> None:
        a, b, c = tmp_path / "a.bin", tmp_path / "b.bin", tmp_path / "c.bin"
        a.write_bytes(b"x" * 5000)
        os.link(a, b)
        c.write_bytes(b"x" * 5000)
        (group,) = run("dedupe", [tmp_path]).report.data["groups"]
        assert len(group["duplicates"]) == 1


class TestMoveSemantics:
    def test_no_copy_fallback_for_ordinary_failures(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def locked(src: object, dst: object) -> None:
            raise PermissionError(errno.EACCES, "in use")

        monkeypatch.setattr(os, "rename", locked)
        monkeypatch.setattr(shutil, "move", lambda *a: pytest.fail("must not copy+delete"))
        ctx = run("move-to", [tree / "a.txt"], to=tree.parent / "out")
        assert ctx.report.failed and (tree / "a.txt").exists()

    def test_cross_volume_falls_back_to_copy(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_rename = os.rename

        def cross_device(src: object, dst: object) -> None:
            if str(src).endswith("a.txt"):
                raise OSError(errno.EXDEV, "cross-device link")
            real_rename(src, dst)  # type: ignore[arg-type]

        monkeypatch.setattr(os, "rename", cross_device)
        ctx = run("move-to", [tree / "a.txt"], to=tree.parent / "out")
        assert not ctx.report.failed and not (tree / "a.txt").exists()
        assert (tree.parent / "out" / "a.txt").read_bytes() == b"alpha\n"

    def test_moving_into_own_folder_is_a_no_op(self, run: Runner, tree: Path) -> None:
        before = names(tree)
        for conflict in ("rename", "overwrite", "skip"):
            ctx = run("move-to", [tree / "a.txt", tree / "sub"], to=tree, conflict=conflict)
            assert names(tree) == before and ctx.report.counts["skipped"] == 2
            assert not ctx.report.failed

    def test_copying_folder_into_own_parent_is_refused(self, run: Runner, tree: Path) -> None:
        with pytest.raises(CommandError, match="duplicate"):
            run("copy-to", [tree / "sub"], to=tree)

    def test_folder_onto_existing_folder_merges_instead_of_nesting(
        self, run: Runner, tree: Path, tmp_path: Path
    ) -> None:
        dest = tmp_path / "out"
        (dest / "sub").mkdir(parents=True)
        (dest / "sub" / "existing.txt").write_bytes(b"e")
        run("move-to", [tree / "sub"], to=dest)
        assert not (dest / "sub" / "sub").exists(), "must not nest sub/sub"
        assert (
            names(dest / "sub") == ["d.txt", "deep", "existing.txt"] and not (tree / "sub").exists()
        )

    def test_file_is_never_dropped_into_a_same_named_folder(
        self, run: Runner, tree: Path, tmp_path: Path
    ) -> None:
        dest = tmp_path / "out"
        (dest / "a.txt").mkdir(parents=True)
        for command in ("copy-to", "move-to"):
            ctx = run(command, [tree / "a.txt"], to=dest, conflict="overwrite")
            assert ctx.report.failed and (tree / "a.txt").exists()
            assert list((dest / "a.txt").iterdir()) == []


class TestRenameSelection:
    def test_item_selected_directly_and_via_parent_is_renamed_once(
        self, run: Runner, tree: Path
    ) -> None:
        ctx = run(
            "rename", [tree / "sub", tree / "sub" / "d.txt"], rules=["prefix:x"], recursive=True
        )
        assert not ctx.report.failed, ctx.report.render()
        assert (tree / "xsub" / "xd.txt").exists() and (tree / "xsub" / "xdeep" / "xe.bin").exists()

    def test_template_keeps_format_specs_with_colon_separator(
        self, run: Runner, tree: Path
    ) -> None:
        run("rename", [tree / "a.txt", tree / "c.log"], rules=["template:{n:03}-{stem}"])
        assert {"001-a.txt", "002-c.log"} <= set(names(tree))

    def test_delete_pattern_removes_matching_folder_without_walk_errors(
        self, run: Runner, tree: Path
    ) -> None:
        ctx = run("delete-pattern", [tree], patterns=["sub", "*.bin", "deep"], dirs=True)
        assert not ctx.report.failed and ctx.report.counts["ok"] == 1


class TestCryptoPassword:
    def test_typed_password_must_be_repeated(self, run: Runner, tree: Path) -> None:
        run.prompter = FakeUI(inputs=["secret", "secret"])
        run("encrypt", [tree / "a.txt"])
        run.prompter = FakeUI(inputs=["secret"])
        (tree / "a.txt").unlink()
        run("decrypt", [tree / "a.txt.mfenc"])  # decrypt asks once
        assert (tree / "a.txt").read_bytes() == b"alpha\n"

    def test_mismatch_encrypts_nothing(self, run: Runner, tree: Path) -> None:
        run.prompter = FakeUI(inputs=["secret", "secert"])
        with pytest.raises(OptionError, match="do not match"):
            run("encrypt", [tree / "a.txt"], delete_original=True)
        assert (tree / "a.txt").exists() and not (tree / "a.txt.mfenc").exists()

    def test_password_is_not_in_the_generated_form_or_report(self, run: Runner, tree: Path) -> None:
        from menuforge.commands.crypto import CryptoOptions
        from menuforge.core.options import schema

        assert not any(s.prompt for s in schema(CryptoOptions))
        ctx = run("encrypt", [tree / "a.txt"], password="hunter2-secret")
        assert "hunter2-secret" not in ctx.report.render()
        assert "hunter2-secret" not in str(ctx.report.to_dict())


@windows
class TestWindowsSpecifics:
    def test_change_icon_keeps_existing_ansi_desktop_ini(self, run: Runner, tree: Path) -> None:
        ini = tree / "sub" / "desktop.ini"
        ini.write_bytes(b"[.ShellClassInfo]\r\nInfoTip=Caf\xe9\r\n[ViewState]\r\nMode=4\r\n")
        ctx = run("change-icon", [tree / "sub"], icon="x.ico")
        assert not ctx.report.failed, ctx.report.render()
        lines = ini.read_text("utf-16").splitlines()
        assert lines[:2] == ["[.ShellClassInfo]", "IconResource=x.ico,0"]
        assert "InfoTip=Café" in lines and lines[-2:] == ["[ViewState]", "Mode=4"]
        run("change-icon", [tree / "sub"], reset=True)
        assert "IconResource" not in ini.read_text("utf-16") and "InfoTip=Café" in ini.read_text(
            "utf-16"
        )

    def test_exec_finds_batch_files_through_pathext(
        self, run: Runner, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tools = tmp_path / "tools"
        tools.mkdir()
        (tools / "mftool.cmd").write_text('@echo off\r\necho %~nx1> "%~dp1seen.txt"\r\n')
        monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
        ctx = run("exec", [tree / "a.txt"], program="mftool", wait=True, hidden=True)
        assert not ctx.report.failed, ctx.report.render()
        assert (tree / "seen.txt").read_text().strip() == "a.txt"

    def test_registry_key_ownership_is_case_insensitive(self) -> None:
        assert menu.is_owned("MenuForge") and menu.is_owned("menuforge.01_x")
        assert not menu.is_owned("MenuForgeOther") and not menu.is_owned("Other.MenuForge")


class TestCliStdin:
    def test_dash_reads_paths_from_stdin(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{tree / 'a.txt'}\n\n{tree / 'c.log'}\n"))
        assert cli.main(["copy-path", "-", "--format", "name", "--json", "-n"]) == 0
        assert '"a.txt\\nc.log"' in capsys.readouterr().out

    def test_stdin_is_not_read_implicitly(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Hang(io.StringIO):
            def __iter__(self):  # type: ignore[no-untyped-def]
                pytest.fail("stdin must only be read when '-' is given")

        monkeypatch.setattr(sys, "stdin", Hang())
        assert cli.main(["delete-permanent", "--yes"]) == 1
        assert "select at least one item" in capsys.readouterr().err
