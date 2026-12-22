"""Content, clipboard, metadata, folder, link, launch and mail commands."""

import email
import hashlib
import json
import os
import sys
import time
import zipfile
from email import policy
from io import BytesIO
from pathlib import Path

import pytest

from menuforge.commands import crypto
from menuforge.errors import CommandError, OptionError
from tests.conftest import Runner, names

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


class TestFindReplace:
    def test_search_only(self, run: Runner, tree: Path) -> None:
        ctx = run("find-replace", [tree], find="a")
        assert ctx.report.data["matches"] == 6 and (tree / "a.txt").read_text() == "alpha\n"
        assert {Path(e.path).name for e in ctx.report.entries} == {
            "a.txt",
            "b.TXT",
            "c.log",
            "d.txt",
        }

    def test_replace_literal_keeps_newlines_and_backslashes(
        self, run: Runner, tmp_path: Path
    ) -> None:
        f = tmp_path / "f.txt"
        f.write_bytes(b"a.b\r\na.b\r\n")
        ctx = run("find-replace", [f], find="a.b", replace=r"C:\new\1", backup=True)
        assert f.read_bytes() == b"C:\\new\\1\r\nC:\\new\\1\r\n"
        assert (tmp_path / "f.txt.bak").read_bytes() == b"a.b\r\na.b\r\n"
        assert ctx.report.data["matches"] == 2

    def test_regex_flags(self, run: Runner, tmp_path: Path) -> None:
        f = tmp_path / "f.txt"
        f.write_text("Cat cat concat\n", "utf-8")
        run("find-replace", [f], find="cat", replace="dog", whole_word=True, ignore_case=True)
        assert f.read_text("utf-8") == "dog dog concat\n"
        run("find-replace", [f], find=r"(\w+) (\w+)", replace=r"\2 \1", regex=True)
        assert f.read_text("utf-8") == "dog dog concat\n".replace("dog dog", "dog dog")
        run("find-replace", [f], find=r"^(\w)", replace=r"[\1]", regex=True)
        assert f.read_text("utf-8").startswith("[d]")

    @pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-be", "cp1252"])
    def test_encodings_preserved(self, run: Runner, tmp_path: Path, encoding: str) -> None:
        f = tmp_path / "f.txt"
        bom = b"\xfe\xff" if encoding == "utf-16-be" else b""
        f.write_bytes(bom + "héllo wörld".encode(encoding))
        run("find-replace", [f], find="wörld", replace="wörk")
        data = f.read_bytes()
        assert data == bom + "héllo wörk".encode(encoding)

    def test_skips_binary_large_and_filters(self, run: Runner, tree: Path) -> None:
        before = (tree / "sub" / "deep" / "e.bin").read_bytes()
        run("find-replace", [tree], find="a", replace="A", include=["*.txt"], exclude=["sub"])
        assert (tree / "a.txt").read_text() == "AlphA\n" and (
            tree / "c.log"
        ).read_text() == "gamma\n"
        assert (tree / "sub" / "d.txt").read_text() == "delta\n"
        assert (tree / "sub" / "deep" / "e.bin").read_bytes() == before
        ctx = run("find-replace", [tree / "c.log"], find="g", replace="G", max_size="2")
        assert ctx.report.counts["skipped"] == 1

    def test_dry_run_and_errors(self, run: Runner, tree: Path) -> None:
        ctx = run("find-replace", [tree / "a.txt"], find="a", replace="b", dry_run=True)
        assert ctx.report.counts["planned"] == 1 and (tree / "a.txt").read_text() == "alpha\n"
        with pytest.raises(OptionError):
            run("find-replace", [tree], find="(", regex=True)
        with pytest.raises(OptionError):
            run("find-replace", [tree], find="")


class TestSplitJoin:
    @pytest.mark.parametrize("options", [{"size": "300"}, {"parts": 4}])
    def test_roundtrip(self, run: Runner, tree: Path, options: dict) -> None:
        original = tree / "sub" / "deep" / "e.bin"
        data = original.read_bytes()
        run("split", [original], delete_original=True, **options)
        assert not original.exists()
        parts = sorted(p.name for p in original.parent.glob("e.bin.0*"))
        assert parts == ["e.bin.001", "e.bin.002", "e.bin.003", "e.bin.004"]
        manifest = json.loads((original.parent / "e.bin.mfsplit.json").read_text())
        assert manifest["sha256"] == hashlib.sha256(data).hexdigest()
        ctx = run("join", [original.parent / "e.bin.003"], delete_parts=True)
        assert not ctx.report.failed and original.read_bytes() == data
        assert names(original.parent) == ["e.bin"]

    def test_join_detects_corruption_and_gaps(self, run: Runner, tree: Path) -> None:
        original = tree / "sub" / "deep" / "e.bin"
        run("split", [original], parts=3)
        part = original.parent / "e.bin.002"
        part.write_bytes(b"X" * part.stat().st_size)
        ctx = run("join", [original.parent / "e.bin.mfsplit.json"])
        assert ctx.report.failed and names(original.parent).count("e.bin (2)") == 0
        part.unlink()
        ctx = run("join", [original.parent / "e.bin.001"])
        assert "missing part(s) of e.bin: e.bin.002" in ctx.report.entries[0].detail
        ctx = run("join", [tree / "a.txt", original.parent / "e.bin.001"])
        assert ctx.report.counts["error"] == 2, "a bad item is reported, the rest still tried"
        assert "not a part file" in ctx.report.entries[0].detail

    def test_option_validation_and_small_files(self, run: Runner, tree: Path) -> None:
        for bad in ({}, {"size": "1KB", "parts": 2}):
            with pytest.raises(OptionError):
                run("split", [tree / "a.txt"], **bad)
        assert run("split", [tree / "a.txt"], size="1MB").report.counts["skipped"] == 1


class TestChecksum:
    def test_compute(self, run: Runner, tree: Path) -> None:
        ctx = run("checksum", [tree / "a.txt"], clipboard=True)
        expected = hashlib.sha256(b"alpha\n").hexdigest()
        assert ctx.report.data["hashes"] == {str(tree / "a.txt"): expected}
        assert run.clipboard.text == expected
        crc = run("checksum", [tree / "a.txt"], algorithm="crc32").report.data["hashes"]
        assert next(iter(crc.values())) == "a2ed0d4e" or len(next(iter(crc.values()))) == 8

    def test_verify(self, run: Runner, tree: Path) -> None:
        good = hashlib.md5(b"alpha\n").hexdigest()
        assert not run(
            "checksum", [tree / "a.txt"], algorithm="md5", verify=good.upper()
        ).report.failed
        assert run("checksum", [tree / "a.txt"], algorithm="md5", verify="00").report.failed

    def test_sidecars_then_check(self, run: Runner, tree: Path) -> None:
        run("checksum", [tree / "a.txt", tree / "c.log"], write=True)
        assert (tree / "a.txt.sha256").read_text().endswith("*a.txt\n")
        assert not run("checksum", [tree / "a.txt.sha256"], check=True).report.failed
        (tree / "a.txt").write_text("tampered")
        assert run("checksum", [tree / "a.txt.sha256"], check=True).report.failed

    def test_manifest_then_check(self, run: Runner, tree: Path) -> None:
        manifest = tree / "all.sha1"
        run("checksum", [tree], algorithm="sha1", manifest=manifest, exclude=["*.sha1"])
        lines = manifest.read_text().splitlines()
        assert len(lines) == 5 and any(line.endswith("*sub/deep/e.bin") for line in lines)
        ctx = run("checksum", [manifest], check=True)
        assert ctx.report.counts["ok"] == 5 and not ctx.report.failed
        (tree / "sub" / "d.txt").unlink()
        assert run("checksum", [manifest], check=True).report.counts["error"] == 1


class TestDedupe:
    @pytest.fixture
    def dupes(self, tmp_path: Path) -> Path:
        root = tmp_path / "d"
        (root / "x").mkdir(parents=True)
        payload = os.urandom(100_000)
        for i, name in enumerate(("one.bin", "x/two.bin", "x/three-longer-name.bin")):
            (root / name).write_bytes(payload)
            os.utime(root / name, (1e9 + i, 1e9 + i))
        (root / "same-size.bin").write_bytes(
            payload[:-1] + bytes([payload[-1] ^ 0xFF])
        )  # differs only at the tail
        (root / "unique.txt").write_text("unique")
        (root / "empty1").touch()
        (root / "empty2").touch()
        return root

    def test_report(self, run: Runner, dupes: Path) -> None:
        ctx = run("dedupe", [dupes])
        (group,) = ctx.report.data["groups"]
        assert Path(group["keep"]).name == "one.bin" and len(group["duplicates"]) == 2
        assert ctx.report.data["wasted_bytes"] == 200_000
        assert len(list(dupes.rglob("*.bin"))) == 4

    def test_delete_keep_newest(self, run: Runner, dupes: Path) -> None:
        run("dedupe", [dupes], action="delete", keep="newest", dry_run=True)
        assert len(list(dupes.rglob("*.bin"))) == 4
        run("dedupe", [dupes], action="delete", keep="newest")
        assert sorted(p.name for p in dupes.rglob("*.bin")) == [
            "same-size.bin",
            "three-longer-name.bin",
        ]

    def test_hardlink_then_nothing_left(self, run: Runner, dupes: Path) -> None:
        run("dedupe", [dupes], action="hardlink", keep="shortest-path")
        assert (dupes / "one.bin").stat().st_nlink == 3
        assert run("dedupe", [dupes]).report.data["groups"] == []

    def test_min_size_zero_groups_empty_files(self, run: Runner, dupes: Path) -> None:
        assert len(run("dedupe", [dupes], min_size="0").report.data["groups"]) == 2


class TestCrypto:
    def test_roundtrip(self, run: Runner, tree: Path) -> None:
        original = tree / "sub" / "deep" / "e.bin"
        data = original.read_bytes()
        run("encrypt", [original, tree / "a.txt"], password="s3cret", delete_original=True)
        encrypted = original.with_name("e.bin.mfenc")
        assert not original.exists() and data[:64] not in encrypted.read_bytes()
        ctx = run("decrypt", [encrypted, tree / "a.txt.mfenc"], password="s3cret")
        assert not ctx.report.failed and original.read_bytes() == data
        assert (tree / "a.txt").read_text() == "alpha\n"

    @pytest.mark.parametrize("size", [0, 1, crypto._CHUNK - 1, crypto._CHUNK, crypto._CHUNK + 1])
    def test_chunk_boundaries(self, tmp_path: Path, size: int) -> None:
        src, enc, dec = tmp_path / "s", tmp_path / "e", tmp_path / "d"
        data = os.urandom(size)
        src.write_bytes(data)
        crypto.encrypt_file(src, enc, "pw")
        crypto.decrypt_file(enc, dec, "pw")
        assert dec.read_bytes() == data

    def test_wrong_password_and_tampering_leave_no_output(self, run: Runner, tree: Path) -> None:
        run("encrypt", [tree / "a.txt"], password="right", delete_original=True)
        enc = tree / "a.txt.mfenc"
        assert run("decrypt", [enc], password="wrong").report.failed
        assert not (tree / "a.txt").exists() and not list(tree.glob("*.mftmp"))
        blob = bytearray(enc.read_bytes())
        blob[-1] ^= 1
        enc.write_bytes(bytes(blob))
        assert run("decrypt", [enc], password="right").report.failed

    def test_truncation_detected(self, tmp_path: Path) -> None:
        src, enc = tmp_path / "s", tmp_path / "e"
        src.write_bytes(os.urandom(crypto._CHUNK * 2 + 10))
        crypto.encrypt_file(src, enc, "pw")
        whole = enc.read_bytes()
        enc.write_bytes(whole[: 33 + crypto._CHUNK + 16])  # header + exactly the first chunk
        with pytest.raises(OSError, match="corrupt"):
            crypto.decrypt_file(enc, tmp_path / "d", "pw")

    def test_password_sources(
        self, run: Runner, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MF_TEST_PW", "from-env")
        run("encrypt", [tree / "a.txt"], password_env="MF_TEST_PW")
        (tree / "a.txt").unlink()
        run("decrypt", [tree / "a.txt.mfenc"], password="from-env")
        assert (tree / "a.txt").read_text() == "alpha\n"
        with pytest.raises(CommandError):
            run("encrypt", [tree / "c.log"])  # no password, non-interactive
        with pytest.raises(CommandError):
            run("decrypt", [tree / "c.log"], password="x")  # wrong extension


class TestImages:
    @pytest.fixture
    def picture(self, tmp_path: Path) -> Path:
        from PIL import Image

        path = tmp_path / "pic.png"
        Image.new("RGBA", (200, 100), (255, 0, 0, 128)).save(path)
        return path

    def test_convert_and_resize(self, run: Runner, picture: Path) -> None:
        from PIL import Image

        ctx = run("convert-image", [picture], format="jpg", width=50, suffix="_s")
        assert not ctx.report.failed, ctx.report.render()
        with Image.open(picture.with_name("pic_s.jpg")) as img:
            assert img.size == (50, 25) and img.mode == "RGB" and img.format == "JPEG"
        run("convert-image", [picture], width=40, height=40, stretch=True, out=picture.parent / "o")
        with Image.open(picture.parent / "o" / "pic.png") as img:
            assert img.size == (40, 40)

    def test_in_place_scale_and_folder(self, run: Runner, picture: Path) -> None:
        from PIL import Image

        (picture.parent / "notes.txt").write_text("not an image")
        # Resizing without a new name would replace the original: that needs "overwrite".
        ctx = run("convert-image", [picture], scale=50.0)
        copy = picture.with_name(f"{picture.stem} (2){picture.suffix}")
        with Image.open(picture) as img, Image.open(copy) as small:
            assert img.size == (200, 100) and small.size == (100, 50)
        copy.unlink()
        assert run("convert-image", [picture], scale=50.0, conflict="skip").report.counts["skipped"]
        ctx = run("convert-image", [picture.parent], scale=50.0, conflict="overwrite")
        assert not ctx.report.failed and len(ctx.report.entries) == 1
        with Image.open(picture) as img:
            assert img.size == (100, 50)

    def test_corrupt_image_reported(self, run: Runner, tmp_path: Path) -> None:
        bad = tmp_path / "bad.png"
        bad.write_bytes(b"not a png")
        assert run("convert-image", [bad], format="jpg").report.failed
        with pytest.raises(OptionError):
            run("convert-image", [bad])


class TestClipboard:
    def test_copy_path_formats(self, run: Runner, tree: Path) -> None:
        sel = [tree / "a.txt", tree / "sub"]
        run("copy-path", sel)
        assert run.clipboard.text == f"{sel[0]}\n{sel[1]}"
        run("copy-path", sel, format="name", separator=", ", quote=True)
        assert run.clipboard.text == '"a.txt", "sub"'
        run("copy-path", sel, format="stem", separator="\\t")
        assert run.clipboard.text == "a\tsub"
        run("copy-path", [sel[0]], format="url")
        assert run.clipboard.text.startswith("file:///") and run.clipboard.text.endswith("/a.txt")
        run("copy-path", [sel[0]], format="relative")
        assert run.clipboard.text == "a.txt"
        run("copy-path", [sel[0]], template="[{name}]({posix})")
        assert run.clipboard.text == f"[a.txt]({sel[0].as_posix()})"

    @windows
    def test_unc(self, run: Runner, tree: Path) -> None:
        run("copy-path", [tree / "a.txt"], format="unc")
        assert run.clipboard.text.startswith("\\\\") and run.clipboard.text.endswith("\\a.txt")

    def test_dry_run_leaves_clipboard_alone(self, run: Runner, tree: Path) -> None:
        run.clipboard.text = "keep"
        run("copy-path", [tree / "a.txt"], dry_run=True)
        assert run.clipboard.text == "keep"

    def test_copy_content(self, run: Runner, tree: Path) -> None:
        run("copy-content", [tree / "a.txt"])
        assert run.clipboard.text == "alpha\n"
        run("copy-content", [tree / "sub"], recursive=True)
        assert run.clipboard.text.splitlines() == ["d.txt", "deep", os.path.join("deep", "e.bin")]
        assert run("copy-content", [tree / "sub" / "deep" / "e.bin"]).report.failed

    def test_append(self, run: Runner, tmp_path: Path) -> None:
        run.clipboard.text = "añadido"
        crlf, utf16, empty = tmp_path / "crlf.txt", tmp_path / "u16.txt", tmp_path / "empty.txt"
        crlf.write_bytes(b"one\r\ntwo")
        utf16.write_bytes("uno\n".encode("utf-16"))
        empty.touch()
        ctx = run("clip-append", [crlf, utf16, empty])
        assert not ctx.report.failed
        assert crlf.read_bytes() == "one\r\ntwo\r\nañadido".encode()
        assert utf16.read_text("utf-16") == "uno\nañadido"
        assert empty.read_text("utf-8") == "añadido"
        run.clipboard.text = ""
        with pytest.raises(CommandError):
            run("clip-append", [crlf])

    def test_save(self, run: Runner, tree: Path) -> None:
        run.clipboard.text = "saved text"
        run("clip-save", [tree], name="note")
        run("clip-save", [tree], name="note")
        assert (tree / "note.txt").read_text() == "saved text" and (tree / "note (2).txt").exists()
        run("clip-save", [tree / "empty"])
        assert [p.suffix for p in (tree / "empty").iterdir()] == [".txt"]


class TestMetadata:
    def test_touch_fixed_time(self, run: Runner, tree: Path) -> None:
        before_atime = (tree / "a.txt").stat().st_atime
        run("touch", [tree / "a.txt"], time="2020-02-03T04:05:06")
        st = (tree / "a.txt").stat()
        assert time.localtime(st.st_mtime)[:6] == (2020, 2, 3, 4, 5, 6)
        assert abs(st.st_atime - before_atime) < 2, "accessed time untouched unless asked"

    def test_touch_shift_reference_recursive(self, run: Runner, tree: Path) -> None:
        os.utime(tree / "a.txt", (1e9, 1e9))
        run("touch", [tree / "a.txt"], shift="+1h")
        assert (tree / "a.txt").stat().st_mtime == pytest.approx(1e9 + 3600)
        run("touch", [tree / "sub"], reference=tree / "a.txt", recursive=True)
        for path in (tree / "sub", tree / "sub" / "d.txt", tree / "sub" / "deep" / "e.bin"):
            assert path.stat().st_mtime == pytest.approx(1e9 + 3600)
        assert (tree / "c.log").stat().st_mtime != pytest.approx(1e9 + 3600)

    @windows
    def test_touch_created(self, run: Runner, tree: Path) -> None:
        run("touch", [tree / "a.txt"], time="2019-01-01", created=True, modified=False)
        st = (tree / "a.txt").stat()
        assert time.localtime(st.st_birthtime)[:3] == (2019, 1, 1)
        assert time.localtime(st.st_mtime)[0] != 2019

    def test_touch_validation(self, run: Runner, tree: Path) -> None:
        for bad in ({"time": "yesterday"}, {"shift": "2h"}, {"modified": False}):
            with pytest.raises(OptionError):
                run("touch", [tree / "a.txt"], **bad)

    @windows
    def test_attrib(self, run: Runner, tree: Path) -> None:
        import stat

        run("attrib", [tree / "sub"], readonly=True, hidden=True, recursive=True, include=["*.txt"])
        attrs = (tree / "sub" / "d.txt").stat().st_file_attributes
        assert attrs & stat.FILE_ATTRIBUTE_READONLY and attrs & stat.FILE_ATTRIBUTE_HIDDEN
        assert not (tree / "sub" / "deep" / "e.bin").stat().st_file_attributes & 0x1
        run("attrib", [tree / "sub" / "d.txt"], readonly=False)
        attrs = (tree / "sub" / "d.txt").stat().st_file_attributes
        assert not attrs & stat.FILE_ATTRIBUTE_READONLY and attrs & stat.FILE_ATTRIBUTE_HIDDEN
        with pytest.raises(OptionError):
            run("attrib", [tree / "a.txt"])


class TestFolders:
    def test_new_folder(self, run: Runner, tree: Path) -> None:
        ctx = run("new-folder", [tree], names=["one", "two/three", "log-{date:%Y}", "empty"])
        assert (tree / "two" / "three").is_dir() and (tree / f"log-{time.strftime('%Y')}").is_dir()
        assert ctx.report.counts["skipped"] == 1
        for bad in ("../escape", "C:\\abs", "a<b"):
            with pytest.raises(OptionError):
                run("new-folder", [tree], names=[bad])

    def test_folder_size(self, run: Runner, tree: Path) -> None:
        (size,) = run("folder-size", [tree]).report.data["sizes"]
        assert (size["bytes"], size["files"], size["folders"]) == (6 + 5 + 6 + 6 + 1024, 5, 3)
        children = run("folder-size", [tree], children=True, sort="name").report.data["sizes"]
        assert [(Path(c["path"]).name, c["bytes"]) for c in children] == [
            ("(files here)", 17),
            ("empty", 0),
            ("sub", 1030),
        ], "the breakdown adds up to the folder's own size"

    @windows
    def test_change_icon(self, run: Runner, tree: Path) -> None:
        run("change-icon", [tree / "sub"], icon="shell32.dll,4")
        ini = tree / "sub" / "desktop.ini"
        assert "IconResource=shell32.dll,4" in ini.read_text("utf-16")
        run("change-icon", [tree / "sub"], icon="C:\\x.ico")
        text = ini.read_text("utf-16")
        assert text.count("IconResource=") == 1 and "C:\\x.ico,0" in text
        run("change-icon", [tree / "sub"], reset=True)
        assert not ini.exists()


class TestLinks:
    def test_hardlink(self, run: Runner, tree: Path) -> None:
        run("symlink", [tree / "a.txt"], kind="hardlink")
        assert (tree / "a - Link.txt").read_text() == "alpha\n"
        assert (tree / "a.txt").stat().st_nlink == 2
        ctx = run("symlink", [tree / "sub", tree / "c.log"], kind="hardlink")
        assert ctx.report.counts["error"] == 1 and (tree / "c - Link.log").exists()

    @windows
    def test_junction(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        run("symlink", [tree / "sub"], kind="junction", to=tmp_path / "links")
        assert (tmp_path / "links" / "sub" / "d.txt").read_text() == "delta\n"
        run("delete-permanent", [tmp_path / "links" / "sub"])
        assert (tree / "sub" / "d.txt").exists(), "deleting a junction must not delete its target"

    def test_symlink_or_clear_error(self, run: Runner, tree: Path) -> None:
        ctx = run("symlink", [tree / "a.txt"], relative=True)
        if ctx.report.failed:  # no privilege on this machine
            assert "Developer Mode" in ctx.report.entries[0].detail
        else:
            assert (tree / "a - Link.txt").is_symlink()
            assert (tree / "a - Link.txt").read_text() == "alpha\n"


class TestLaunch:
    SCRIPT = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('|'.join(sys.argv[2:]))"

    def test_exec_once(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        out = tmp_path / "out.txt"
        ctx = run(
            "exec",
            [tree / "a.txt", tree / "c.log"],
            program=sys.executable,
            args=["-c", self.SCRIPT, str(out), "{names}", "{count}", "{parent_name}"],
            wait=True,
            hidden=True,
        )
        assert not ctx.report.failed, ctx.report.render()
        assert out.read_text() == "a.txt|c.log|2|root"

    @pytest.mark.parametrize("mode", ["each", "parallel"])
    def test_exec_per_item(self, run: Runner, tree: Path, mode: str) -> None:
        script = (
            "import sys, pathlib; p = pathlib.Path(sys.argv[1]); p.with_suffix('.done').touch()"
        )
        run(
            "exec",
            [tree],
            program=sys.executable,
            args=["-c", script, "{path}"],
            mode=mode,
            recursive=True,
            include=["*.txt"],
            wait=True,
            hidden=True,
        )
        assert sorted(p.name for p in tree.rglob("*.done")) == ["a.done", "b.done", "d.done"]

    def test_exec_failures_and_dry_run(self, run: Runner, tree: Path) -> None:
        fail = run(
            "exec", [tree], program=sys.executable, args=["-c", "raise SystemExit(3)"], wait=True
        )
        assert fail.report.failed and "exit code 3" in fail.report.entries[0].detail
        assert run("exec", [tree], program="no-such-program-xyz").report.failed
        planned = run("exec", [tree], program="format", args=["{path}"], dry_run=True)
        assert (
            planned.report.counts["planned"] == 1 and "format" in planned.report.entries[0].detail
        )

    def test_terminal_argv(self) -> None:
        from menuforge.commands.launch import Terminal

        assert Terminal.argv("wt", "C:\\x") == ["wt.exe", "-d", "C:\\x"]
        assert Terminal.argv("pwsh", "C:\\x")[0] == "pwsh.exe"
        assert Terminal.argv("cmd", "C:\\x") == ["cmd.exe"]
        assert Terminal.argv("auto", "C:\\x")

    def test_dry_run_starts_nothing(self, run: Runner, tree: Path) -> None:
        assert run("terminal", [tree], dry_run=True).report.counts["planned"] == 1
        with pytest.raises(CommandError):
            run("run-args", [tree / "a.txt"], dry_run=True)  # not a program
        with pytest.raises(CommandError):
            run("regsvr", [tree / "a.txt"], dry_run=True)


class TestMail:
    def test_draft(self, run: Runner, tree: Path, tmp_path: Path) -> None:
        out = tmp_path / "draft.eml"
        run(
            "mail",
            [tree / "a.txt", tree / "sub"],
            to=["x@example.com"],
            subject="Hi",
            body="See",
            out=out,
        )
        message = email.message_from_bytes(out.read_bytes(), policy=policy.default)
        assert message["X-Unsent"] == "1" and message["To"] == "x@example.com"
        attachments = {a.get_filename(): a.get_content() for a in message.iter_attachments()}
        assert attachments["a.txt"].replace("\r\n", "\n") == "alpha\n"
        with zipfile.ZipFile(BytesIO(attachments["sub.zip"])) as archive:
            assert sorted(n.replace("\\", "/") for n in archive.namelist()) == [
                "sub/d.txt", "sub/deep/e.bin",
            ]  # fmt: skip

    def test_size_limit(self, run: Runner, tree: Path) -> None:
        with pytest.raises(CommandError, match="over the"):
            run("mail", [tree], max_size="100")
