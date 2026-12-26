"""zip / gzip / extract, and switching menu entries on and off."""

import gzip
import io
import json
import lzma
import tarfile
import zipfile
from pathlib import Path

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core import paths
from menuforge.errors import ConfigError, OptionError
from menuforge.shell import menu

from .conftest import Runner, names


def snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
    }


def leftovers(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.name.endswith(".mftmp")]


class TestZip:
    def test_single_file(self, run: Runner, tree: Path) -> None:
        ctx = run("zip", [tree / "a.txt"])
        assert not ctx.report.failed
        with zipfile.ZipFile(tree / "a.zip") as archive:
            assert archive.namelist() == ["a.txt"]
            assert archive.read("a.txt") == b"alpha\n"
        assert (tree / "a.txt").exists() and not leftovers(tree)

    def test_folder_keeps_structure_and_empty_folders(self, run: Runner, tree: Path) -> None:
        (tree / "sub" / "hollow").mkdir()
        run("zip", [tree / "sub"])
        with zipfile.ZipFile(tree / "sub.zip") as archive:
            listed = set(archive.namelist())
            assert {"sub/", "sub/d.txt", "sub/deep/e.bin", "sub/hollow/"} <= listed
            assert archive.read("sub/deep/e.bin") == bytes(range(256)) * 4
            assert archive.testzip() is None

    def test_several_items_named_after_their_folder(self, run: Runner, tree: Path) -> None:
        run("zip", [tree / "a.txt", tree / "sub", tree / "sub" / "d.txt"])
        with zipfile.ZipFile(tree / "root.zip") as archive:
            listed = archive.namelist()
        assert listed.count("sub/d.txt") == 1, "an item inside a selected folder is stored once"
        assert "a.txt" in listed

    def test_name_out_and_level(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        run("zip", [tree / "a.txt", tree / "c.log"], name="pair.ZIP", out=tmp_path / "o", level=0)
        with zipfile.ZipFile(tmp_path / "o" / "pair.zip") as archive:
            assert sorted(archive.namelist()) == ["a.txt", "c.log"]
            assert archive.getinfo("a.txt").compress_type == zipfile.ZIP_STORED

    def test_each(self, run: Runner, tree: Path) -> None:
        run("zip", [tree / "a.txt", tree / "sub"], each=True)
        assert {"a.zip", "sub.zip"} <= set(names(tree))

    def test_conflict_policies(self, run: Runner, tree: Path) -> None:
        (tree / "a.zip").write_bytes(b"old")
        run("zip", [tree / "a.txt"])
        assert (tree / "a.zip").read_bytes() == b"old" and zipfile.is_zipfile(tree / "a (2).zip")
        ctx = run("zip", [tree / "a.txt"], conflict="skip")
        assert ctx.report.counts["skipped"] == 1
        assert run("zip", [tree / "a.txt"], conflict="error").report.failed
        run("zip", [tree / "a.txt"], conflict="overwrite")
        assert zipfile.is_zipfile(tree / "a.zip")

    def test_dry_run_changes_nothing(self, run: Runner, tree: Path) -> None:
        before = snapshot(tree)
        ctx = run("zip", [tree / "sub", tree / "a.txt"], dry_run=True, delete_original=True)
        assert snapshot(tree) == before
        assert ctx.report.counts["planned"] == 3  # the archive and two deletes

    def test_delete_original(self, run: Runner, tree: Path) -> None:
        run("zip", [tree / "sub", tree / "a.txt"], delete_original=True)
        assert not (tree / "sub").exists() and not (tree / "a.txt").exists()
        with zipfile.ZipFile(tree / "root.zip") as archive:
            assert archive.read("sub/d.txt") == b"delta\n"

    def test_failure_keeps_originals_and_leaves_no_archive(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = zipfile.ZipFile.write

        def flaky(self: zipfile.ZipFile, filename: object, *args: object, **kw: object) -> None:
            if str(filename).endswith("d.txt"):
                raise PermissionError(13, "Permission denied")
            real(self, filename, *args, **kw)  # type: ignore[arg-type]

        monkeypatch.setattr(zipfile.ZipFile, "write", flaky)
        ctx = run("zip", [tree / "sub", tree / "a.txt"], each=True, delete_original=True)
        errors = [e for e in ctx.report.entries if e.status == "error"]
        assert len(errors) == 1 and "d.txt" in errors[0].detail
        assert (tree / "sub" / "d.txt").exists() and not (tree / "sub.zip").exists()
        assert (tree / "a.zip").exists() and not (tree / "a.txt").exists(), "others still done"
        assert not leftovers(tree)

    def test_invalid_requests(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.mkdir()
        (other / "a.txt").write_bytes(b"x")
        for options, selection in (
            ({"level": 10}, [tree / "a.txt"]),
            ({"name": "x", "each": True}, [tree / "a.txt"]),
            ({"name": "bad/name"}, [tree / "a.txt"]),
            ({"out": tree / "sub" / "deep"}, [tree / "sub"]),
            ({}, [tree / "a.txt", other / "a.txt"]),
        ):
            with pytest.raises(OptionError):
                run("zip", selection, **options)
        assert not list(tree.glob("*.zip"))

    def test_archive_never_replaces_its_own_source(self, run: Runner, tree: Path) -> None:
        (tree / "a.zip").write_bytes(b"not really a zip")
        ctx = run("zip", [tree / "a.zip"], conflict="overwrite")
        assert ctx.report.failed and (tree / "a.zip").read_bytes() == b"not really a zip"


class TestGzip:
    def test_files(self, run: Runner, tree: Path) -> None:
        ctx = run("gzip", [tree / "a.txt", tree / "sub" / "deep" / "e.bin"])
        assert not ctx.report.failed
        assert gzip.decompress((tree / "a.txt.gz").read_bytes()) == b"alpha\n"
        packed = tree / "sub" / "deep" / "e.bin.gz"
        assert gzip.decompress(packed.read_bytes()) == bytes(range(256)) * 4
        assert (tree / "a.txt").exists() and not leftovers(tree)

    def test_folder_becomes_tar_gz(self, run: Runner, tree: Path) -> None:
        run("gzip", [tree / "sub", tree / "empty"])
        with tarfile.open(tree / "sub.tar.gz") as archive:
            assert {"sub", "sub/d.txt", "sub/deep", "sub/deep/e.bin"} == set(archive.getnames())
            member = archive.extractfile("sub/d.txt")
            assert member is not None and member.read() == b"delta\n"
        with tarfile.open(tree / "empty.tar.gz") as archive:
            assert archive.getnames() == ["empty"]

    def test_skips_gz_and_honours_conflict(self, run: Runner, tree: Path) -> None:
        run("gzip", [tree / "a.txt"])
        ctx = run("gzip", [tree / "a.txt.gz", tree / "a.txt"])
        assert ctx.report.counts["skipped"] == 1
        assert names(tree).count("a.txt (2).gz") == 1
        assert run("gzip", [tree / "a.txt"], conflict="error").report.failed

    def test_out_delete_original_and_dry_run(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        before = snapshot(tree)
        ctx = run("gzip", [tree / "a.txt"], dry_run=True, delete_original=True)
        assert snapshot(tree) == before and ctx.report.counts["planned"] == 2
        run("gzip", [tree / "a.txt", tree / "sub"], out=tmp_path / "o", delete_original=True)
        assert names(tmp_path / "o") == ["a.txt.gz", "sub.tar.gz"]
        assert not (tree / "a.txt").exists() and not (tree / "sub").exists()

    def test_invalid_requests(self, run: Runner, tree: Path) -> None:
        with pytest.raises(OptionError):
            run("gzip", [tree / "a.txt"], level=0)
        with pytest.raises(OptionError):
            run("gzip", [tree / "sub"], out=tree / "sub")

    def test_failed_item_is_kept_and_does_not_stop_the_rest(self, run: Runner, tree: Path) -> None:
        (tree / "a.txt.gz").write_bytes(b"in the way")
        ctx = run("gzip", [tree / "a.txt", tree / "c.log"], conflict="error", delete_original=True)
        assert ctx.report.counts["error"] == 1
        assert (tree / "a.txt").exists() and (tree / "a.txt.gz").read_bytes() == b"in the way"
        assert gzip.decompress((tree / "c.log.gz").read_bytes()) == b"gamma\n"
        assert not (tree / "c.log").exists()


class TestExtract:
    def test_zip_round_trip(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        (tree / "sub" / "hollow").mkdir()
        run("zip", [tree / "sub", tree / "a.txt"], name="bundle")
        ctx = run("extract", [tree / "bundle.zip"], out=tmp_path / "x")
        assert not ctx.report.failed
        out = tmp_path / "x" / "bundle"
        assert (out / "a.txt").read_bytes() == b"alpha\n"
        assert (out / "sub" / "deep" / "e.bin").read_bytes() == bytes(range(256)) * 4
        assert (out / "sub" / "hollow").is_dir() and not leftovers(tmp_path)

    def test_single_top_folder_is_not_nested_twice(self, run: Runner, tree: Path) -> None:
        run("zip", [tree / "sub"], out=tree / "o")
        run("extract", [tree / "o" / "sub.zip"])
        assert (tree / "o" / "sub" / "d.txt").read_bytes() == b"delta\n"
        assert not (tree / "o" / "sub" / "sub").exists()

    def test_tar_gz_and_gz(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        run("gzip", [tree / "sub", tree / "a.txt"], out=tmp_path / "o")
        ctx = run("extract", [tmp_path / "o" / "sub.tar.gz", tmp_path / "o" / "a.txt.gz"])
        assert not ctx.report.failed
        assert (tmp_path / "o" / "sub" / "deep" / "e.bin").stat().st_size == 1024
        assert (tmp_path / "o" / "a.txt").read_bytes() == b"alpha\n"

    def test_xz_and_bz2(self, run: Runner, tmp_path: Path) -> None:
        import bz2

        (tmp_path / "n.txt.xz").write_bytes(lzma.compress(b"xz data"))
        (tmp_path / "m.txt.bz2").write_bytes(bz2.compress(b"bz data"))
        run("extract", [tmp_path / "n.txt.xz", tmp_path / "m.txt.bz2"])
        assert (tmp_path / "n.txt").read_bytes() == b"xz data"
        assert (tmp_path / "m.txt").read_bytes() == b"bz data"

    def test_zip_under_another_extension(self, run: Runner, tmp_path: Path) -> None:
        with zipfile.ZipFile(tmp_path / "lib.jar", "w") as archive:
            archive.writestr("inside.txt", "hi")
        run("extract", [tmp_path / "lib.jar"])
        assert (tmp_path / "lib" / "inside.txt").read_text() == "hi"

    def test_conflicts_and_dry_run(self, run: Runner, tree: Path) -> None:
        run("zip", [tree / "sub"])
        before = snapshot(tree)
        ctx = run("extract", [tree / "sub.zip"], dry_run=True, delete_archive=True)
        assert snapshot(tree) == before and ctx.report.counts["planned"] == 2
        run("extract", [tree / "sub.zip"])
        assert (tree / "sub (2)" / "d.txt").exists(), "the existing folder is left alone"
        assert run("extract", [tree / "sub.zip"], conflict="skip").report.counts["skipped"] == 1
        assert run("extract", [tree / "sub.zip"], conflict="error").report.failed
        run("extract", [tree / "sub.zip"], delete_archive=True)
        assert not (tree / "sub.zip").exists() and (tree / "sub (3)").is_dir()

    def test_hostile_zip_stays_inside_the_folder(self, run: Runner, tmp_path: Path) -> None:
        box = tmp_path / "box"
        box.mkdir()
        with zipfile.ZipFile(box / "evil.zip", "w") as archive:
            archive.writestr("../../escaped.txt", "x")
            archive.writestr("/rooted.txt", "x")
            archive.writestr("fine.txt", "ok")
        run("extract", [box / "evil.zip"])
        assert not (tmp_path / "escaped.txt").exists() and not (box / "escaped.txt").exists()
        inside = {p.name for p in (box / "evil").rglob("*") if p.is_file()}
        assert inside == {"escaped.txt", "rooted.txt", "fine.txt"}

    def test_hostile_tar_is_refused(self, run: Runner, tmp_path: Path) -> None:
        box = tmp_path / "box"
        box.mkdir()
        with tarfile.open(box / "evil.tar", "w") as archive:
            info = tarfile.TarInfo("../escaped.txt")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        ctx = run("extract", [box / "evil.tar", box / "evil.tar"])
        assert ctx.report.failed and not (tmp_path / "escaped.txt").exists()
        assert names(box) == ["evil.tar"], "nothing half-extracted is left behind"

    def test_bad_archives_do_not_stop_the_batch(self, run: Runner, tree: Path) -> None:
        (tree / "broken.zip").write_bytes(b"this is not a zip")
        whole = gzip.compress(bytes(range(256)) * 8)
        (tree / "cut.gz").write_bytes(whole[: len(whole) // 2])
        run("zip", [tree / "c.log"])
        ctx = run(
            "extract",
            [tree / "broken.zip", tree / "cut.gz", tree / "a.txt", tree / "c.zip"],
        )
        errors = [e for e in ctx.report.entries if e.status == "error"]
        assert len(errors) == 3
        assert (tree / "c" / "c.log").read_bytes() == b"gamma\n"
        assert not (tree / "broken").exists() and not (tree / "cut").exists()
        assert not leftovers(tree)


class TestCopyFolderPath:
    def test_default_menu_offers_both_path_forms(self, run: Runner, tree: Path) -> None:
        config = model.load()
        full, folder = config.find("copy-path"), config.find("copy-folder-path")
        assert full is not None and folder is not None
        ctx = run("copy-path", [tree / "a.txt"], **full.options)
        assert ctx.report.data["text"] == str(tree / "a.txt")
        ctx = run("copy-path", [tree / "a.txt"], **folder.options)
        assert ctx.report.data["text"] == str(tree)


CONFIG = """
[[menu]]
id = "rename"
command = "rename"

[[menu]]
title = "Tools"

  [[menu.items]]
  id = "Split"
  command = "split"

  [[menu.items]]
  title = "More"

    [[menu.items.items]]
    id = "join"
    command = "join"

[[menu]]
id = "fixed-off"
command = "touch"
enabled = false

[[sendto]]
name = "Zip it"
command = "zip"
"""


class TestToggle:
    @pytest.fixture
    def config(self, tmp_path: Path) -> Path:
        path = tmp_path / "menu.toml"
        path.write_text(CONFIG, "utf-8")
        return path

    def test_refs(self, config: Path) -> None:
        listed = [(ref, shown) for ref, _entry, shown in model.refs(model.load(config))]
        assert listed == [
            ("rename", True),
            ("@tools", True),
            ("Split", True),
            ("@tools/more", True),
            ("join", True),
            ("fixed-off", False),
            ("sendto-zip-it", True),
        ]

    def test_disable_and_enable(self, config: Path) -> None:
        text = config.read_text("utf-8")
        assert model.set_enabled(config, ["SPLIT", "@Tools/More"], False) == [
            "Split",
            "@tools/more",
        ]
        assert config.read_text("utf-8") == text, "the user's file is never rewritten"
        state = json.loads(model.state_path(config).read_text("utf-8"))
        assert state == {"disabled": ["@tools/more", "split"]}
        loaded = model.load(config)
        shown = {ref: on for ref, _entry, on in model.refs(loaded)}
        assert not shown["Split"] and not shown["@tools/more"] and not shown["join"]
        assert shown["rename"] and shown["@tools"]
        assert all(e.enabled for e in model.load(config, state=False).entries() if e.id == "Split")

        model.set_enabled(config, ["split"], True)
        assert model.read_disabled(config) == {"@tools/more"}

    def test_disabled_entries_leave_the_menu_plan(self, config: Path) -> None:
        def planned() -> str:
            return "\n".join(key.path for key in menu.build_plan(model.load(config)))

        assert "_Split" in planned() and "_join" in planned()
        model.set_enabled(config, ["@tools"], False)
        after = planned()
        assert "_Split" not in after and "_join" not in after and "_rename" in after

    def test_refusals(self, config: Path) -> None:
        with pytest.raises(ConfigError, match="no menu entry 'nope'"):
            model.set_enabled(config, ["rename", "nope"], False)
        assert not model.state_path(config).exists(), "nothing is written when one ref is wrong"
        with pytest.raises(ConfigError, match="enabled = false"):
            model.set_enabled(config, ["fixed-off"], True)

    def test_stale_refs_are_ignored_then_dropped(self, config: Path) -> None:
        model.state_path(config).write_text('{"disabled": ["removed-entry", "rename"]}', "utf-8")
        assert not model.load(config).find("rename").enabled  # type: ignore[union-attr]
        model.set_enabled(config, ["join"], False)
        assert model.read_disabled(config) == {"rename", "join"}

    @pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"disabled": "rename"}'])
    def test_damaged_state_file_is_an_error(self, config: Path, text: str) -> None:
        model.state_path(config).write_text(text, "utf-8")
        with pytest.raises(ConfigError, match="delete it"):
            model.load(config)

    def test_cli(self, config: Path, capsys: pytest.CaptureFixture[str]) -> None:
        args = ["--config", str(config)]
        assert cli.main(["config", "disable", "rename", "@tools", *args]) == 0
        assert "Disabled: rename, @tools" in capsys.readouterr().out
        assert cli.main(["config", "list", *args]) == 0
        lines = capsys.readouterr().out.splitlines()
        state = {line.split()[1]: line.split()[0] for line in lines}
        assert state["rename"] == "OFF" and state["Split"] == "OFF" and state["join"] == "OFF"
        assert state["sendto-zip-it"] == "on"
        assert cli.main(["config", "enable", "rename", *args]) == 0
        capsys.readouterr()
        assert cli.main(["config", "enable", *args]) == 2
        assert cli.main(["config", "disable", "nope", *args]) == 2
        assert cli.main(["config", "show", "extra", *args]) == 2
        assert "takes no arguments" in capsys.readouterr().err

    def test_works_on_the_built_in_default_without_a_config_file(self) -> None:
        assert not paths.config_path().exists()
        model.set_enabled(None, ["folder-size", "@compress"], False)
        assert not paths.config_path().exists()
        loaded = model.load()
        assert not loaded.find("folder-size").enabled  # type: ignore[union-attr]
        plan = "\n".join(key.path for key in menu.build_plan(loaded))
        assert "_folder-size" not in plan and "_zip" not in plan and "_rename" in plan
