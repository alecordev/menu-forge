"""Registry backups and rollback, Send To safety, JSON/CSV conversion, frozen launcher."""

import copy
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from menuforge import cli
from menuforge.config import model
from menuforge.core import paths, winapi
from menuforge.errors import CommandError
from menuforge.shell import apps, backup, menu, sendto
from menuforge.shell import registry as shell_registry
from menuforge.shell.registry import MemoryRegistry
from tests.conftest import Runner

LAUNCHER = ["pythonw.exe", "-m", "menuforge.shell.launcher"]
FILES = "HKCU\\Software\\Classes\\*\\shell"
OTHER = f"{FILES}\\OtherApp"


def config_from(text: str) -> model.Config:
    return model.parse(tomllib.loads(text))


SMALL = config_from("[[menu]]\ncommand = 'copy-path'\n")
BIGGER = config_from("[[menu]]\ncommand = 'copy-path'\n[[menu]]\ncommand = 'rename'\n")


def state(backend: MemoryRegistry) -> dict[str, Any]:
    """Every key that holds values. Empty parent keys (Classes\\Directory\\shell and the
    like) are created on the way to ours and deliberately left: they are not ours to delete."""
    return copy.deepcopy({key: entry for key, entry in backend._keys.items() if entry[1]})


@pytest.fixture
def reg() -> MemoryRegistry:
    backend = MemoryRegistry()
    backend.set_value(OTHER, "MUIVerb", "Someone else's entry")
    backend.set_value(f"{OTHER}\\command", "", "other.exe")
    return backend


class TestInstallBackups:
    def test_every_change_is_backed_up_and_reversible(self, reg: MemoryRegistry) -> None:
        clean = state(reg)
        menu.install(SMALL, reg, LAUNCHER)
        first = state(reg)
        (saved,) = backup.listing()
        assert saved.with_suffix(".reg").is_file()
        assert all(tree is None for tree in backup.load(saved).trees.values()), "nothing before"

        menu.install(BIGGER, reg, LAUNCHER)
        second = state(reg)
        assert len(backup.listing()) == 2 and second != first

        backup.restore(reg)  # newest backup = the state before the second install
        assert state(reg) == first
        backup.restore(reg)  # newest is now "before the restore": undoes it
        assert state(reg) == second
        backup.restore(reg, backup.listing()[-1].stem)  # the very first one, by name
        assert state(reg) == clean and reg.exists(OTHER)

    def test_unchanged_install_touches_nothing(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)
        assert menu.in_sync(reg, menu.build_plan(SMALL, LAUNCHER))
        menu.install(SMALL, reg, LAUNCHER)
        assert state(reg) == before and len(backup.listing()) == 1
        assert not menu.in_sync(reg, menu.build_plan(BIGGER, LAUNCHER))

    def test_uninstall_is_backed_up(self, reg: MemoryRegistry) -> None:
        assert menu.uninstall(reg) == 0 and backup.listing() == [], "nothing to do, no backup"
        menu.install(SMALL, reg, LAUNCHER)
        installed = state(reg)
        assert menu.uninstall(reg) == 3 and menu.owned_keys(reg) == []
        backup.restore(reg)
        assert state(reg) == installed

    def test_failed_install_is_rolled_back(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)

        class Failing(MemoryRegistry):
            writes = 0

            def set_value(self, key: str, name: str, value: Any) -> None:
                Failing.writes += 1
                if Failing.writes == 7:
                    raise PermissionError(5, "Access is denied")
                super().set_value(key, name, value)

        reg.__class__ = Failing
        with pytest.raises(CommandError, match="rolled back, nothing changed"):
            menu.install(BIGGER, reg, LAUNCHER)
        assert state(reg) == before

    def test_write_that_does_not_stick_is_rolled_back(self, reg: MemoryRegistry) -> None:
        before = state(reg)

        class Lossy(MemoryRegistry):
            def set_value(self, key: str, name: str, value: Any) -> None:
                if name != "MUIVerb":
                    super().set_value(key, name, value)

        reg.__class__ = Lossy
        with pytest.raises(CommandError, match="does not hold what was just written"):
            menu.install(SMALL, reg, LAUNCHER)
        assert state(reg) == before

    def test_no_backup_no_change(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = state(reg)

        def full_disk(snapshot: backup.Snapshot) -> Path:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(backup, "save", full_disk)
        with pytest.raises(CommandError, match="nothing was changed"):
            menu.install(SMALL, reg, LAUNCHER)
        assert state(reg) == before

    def test_restore_removes_menu_keys_added_since(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        flat = config_from("[settings]\nsubmenu = false\n[[menu]]\ncommand = 'copy-path'\n")
        nested = state(reg)
        menu.install(flat, reg, LAUNCHER)
        assert any(key.startswith(f"{FILES}\\MenuForge.") for key in menu.owned_keys(reg))
        backup.restore(reg)
        assert state(reg) == nested

    def test_old_backups_are_pruned(
        self, reg: MemoryRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(backup, "KEEP", 3)
        for config in (SMALL, BIGGER, SMALL, BIGGER, SMALL):
            menu.install(config, reg, LAUNCHER)
        assert len(backup.listing()) == 3
        assert len(list(backup.backups_dir().glob("*.reg"))) == 3


class TestBackupFiles:
    def test_tampered_backup_cannot_touch_foreign_keys(self, reg: MemoryRegistry) -> None:
        menu.install(SMALL, reg, LAUNCHER)
        before = state(reg)
        path = backup.listing()[0]
        for edit in (
            lambda doc: doc["trees"].update({OTHER: None}),
            lambda doc: doc["trees"].update({"HKCU\\Software\\Classes": None}),
            lambda doc: doc["trees"].update({f"{FILES}\\MenuForge\\shell": None}),
            lambda doc: doc["values"].append(
                {"key": OTHER, "name": "MUIVerb", "key_existed": True, "value": None}
            ),
            lambda doc: doc["values"].append(
                {"key": apps.BLOCKED, "name": "NotAClsid", "key_existed": True, "value": None}
            ),
        ):
            document = json.loads(path.read_text("utf-8"))
            edit(document)
            path.write_text(json.dumps(document), "utf-8")
            with pytest.raises(CommandError, match=r"does not (own|manage)"):
                backup.restore(reg)
            assert state(reg) == before

    @pytest.mark.parametrize(
        "text", ["{broken", "[]", '{"format": 99}', '{"format": 1, "trees": {"k": 5}}']
    )
    def test_damaged_backup_is_refused(self, reg: MemoryRegistry, text: str) -> None:
        folder = backup.backups_dir()
        folder.mkdir(parents=True)
        (folder / "20990101-000000-000000-bad.json").write_text(text, "utf-8")
        before = state(reg)
        with pytest.raises(CommandError, match="backup"):
            backup.restore(reg)
        assert state(reg) == before

    def test_find(self, reg: MemoryRegistry) -> None:
        with pytest.raises(CommandError, match="no backups"):
            backup.find(None)
        menu.install(SMALL, reg, LAUNCHER)
        menu.install(BIGGER, reg, LAUNCHER)
        with pytest.raises(CommandError, match="2 backups named"):
            backup.find("20")
        with pytest.raises(CommandError, match="no backup named"):
            backup.find("nope")

    def test_value_types_survive_the_round_trip(self, reg: MemoryRegistry) -> None:
        top = f"{FILES}\\MenuForge"
        reg.set_raw(top, "Expand", 2, "%SystemRoot%\\x.dll")
        reg.set_raw(top, "Multi", 7, ["one", "two"])
        reg.set_raw(top, "Binary", 3, b"\x00\xff\x10")
        reg.set_raw(top, "Big", 11, 2**40)
        reg.set_value(top, "Flags", 0x20)
        reg.set_value(f"{top}\\command", "", 'C:\\a "b" %1\\')
        before = reg.export(top)
        menu.uninstall(reg)
        assert not reg.exists(top)
        backup.restore(reg)
        assert reg.export(top) == before

        text = backup.listing()[-1].with_suffix(".reg").read_bytes()
        assert text.startswith(b"\xff\xfe"), "regedit wants UTF-16 with a byte-order mark"
        reg_file = text.decode("utf-16")
        assert reg_file.startswith("Windows Registry Editor Version 5.00\r\n")
        assert "[-HKEY_CURRENT_USER\\Software\\Classes\\*\\shell\\MenuForge]" in reg_file
        assert '@="C:\\\\a \\"b\\" %1\\\\"' in reg_file
        assert '"Flags"=dword:00000020' in reg_file
        assert '"Binary"=hex(3):00,ff,10' in reg_file
        assert '"Multi"=hex(7):6f,00,6e,00,65,00,00,00,74,00,77,00,6f,00,00,00,00,00' in reg_file
        assert '"Expand"=hex(2):25,00,53,00' in reg_file
        assert '"Big"=hex(b):00,00,00,00,00,01,00,00' in reg_file

    def test_real_backend_class_exports_with_types(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tests.test_platform import FakeWinreg

        fake = FakeWinreg()
        monkeypatch.setitem(sys.modules, "winreg", fake)
        monkeypatch.setattr(sys, "platform", "win32")
        real = shell_registry.WinRegistry()
        assert real.export(f"{FILES}\\MenuForge") is None
        menu.install(SMALL, real, LAUNCHER)
        tree = real.export(f"{FILES}\\MenuForge")
        assert tree is not None and tree["values"]["MUIVerb"] == [1, "MenuForge"]
        installed = copy.deepcopy(fake.keys)
        menu.uninstall(real)
        backup.restore(real)
        assert fake.keys == installed
        with pytest.raises(PermissionError, match="outside HKCU"):
            real.set_raw("HKLM\\Software\\X", "a", 1, "b")
        with pytest.raises(PermissionError, match="outside HKCU"):
            real.create_key("HKCR\\x")


class TestAppsBackups:
    @pytest.fixture
    def other(self) -> MemoryRegistry:
        backend = MemoryRegistry()
        backend.set_value("HKCR\\*\\shell\\edit", "", "Edit")
        handler = "HKCR\\*\\shellex\\ContextMenuHandlers\\Zipper"
        backend.set_value(handler, "", "{11111111-2222-3333-4444-555555555555}")
        return backend

    def test_disable_then_restore_leaves_no_trace(self, other: MemoryRegistry) -> None:
        before = state(other)
        apps.set_enabled(other, "*/verb/edit", False)
        apps.set_enabled(other, "*/handler/Zipper", False)
        user_key = f"{apps.USER_CLASSES}\\*\\shell\\edit"
        assert "LegacyDisable" in other.values(user_key) and other.values(apps.BLOCKED)
        assert len(backup.listing()) == 2
        backup.restore(other)  # the handler
        backup.restore(other, backup.listing()[-1].stem)  # the verb
        assert not other.exists(user_key), "the key made for the switch is removed again"
        assert not other.exists(apps.BLOCKED)
        assert state(other) == before

    def test_existing_value_is_put_back_exactly(self, other: MemoryRegistry) -> None:
        user_key = f"{apps.USER_CLASSES}\\*\\shell\\edit"
        other.set_value(user_key, "Icon", "mine.ico")
        other.set_value(user_key, "LegacyDisable", "set by the user")
        apps.set_enabled(other, "*/verb/edit", True)
        assert "LegacyDisable" not in other.values(user_key)
        backup.restore(other)
        assert other.values(user_key) == {"Icon": "mine.ico", "LegacyDisable": "set by the user"}


class TestSendToSafety:
    CONFIG = config_from("[[sendto]]\nname = 'Archive it'\ncommand = 'zip'\n")
    OURS = "MenuForge: zip".encode("utf-16-le")

    @pytest.fixture
    def folder(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            for spec in json.loads(kwargs["env"]["MENUFORGE_SENDTO"]):
                Path(spec["path"]).write_bytes(b"new " + self.OURS)
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(sendto.subprocess, "run", fake_run)
        target = tmp_path / "SendTo"
        target.mkdir()
        return target

    def test_foreign_shortcut_of_the_same_name_is_never_replaced(self, folder: Path) -> None:
        (folder / "Archive it.lnk").write_bytes(b"the user's own shortcut")
        with pytest.raises(CommandError, match="not created by MenuForge; nothing was changed"):
            sendto.sync(self.CONFIG, folder)
        assert (folder / "Archive it.lnk").read_bytes() == b"the user's own shortcut"

    def test_replaced_and_removed_shortcuts_are_copied_first(self, folder: Path) -> None:
        assert sendto.sync(self.CONFIG, folder) == (1, 0)
        assert not list(backup.backups_dir().glob("*-sendto")), "nothing existed to back up"
        (folder / "Archive it.lnk").write_bytes(b"v1 " + self.OURS)
        renamed = config_from("[[sendto]]\nname = 'Zip'\ncommand = 'zip'\n")
        assert sendto.sync(renamed, folder) == (1, 1)
        (kept,) = backup.backups_dir().glob("*-sendto")
        assert (kept / "Archive it.lnk").read_bytes() == b"v1 " + self.OURS
        assert [p.name for p in folder.iterdir()] == ["Zip.lnk"]

    def test_own_shortcut_is_recognised_without_the_manifest(self, folder: Path) -> None:
        sendto.sync(self.CONFIG, folder)
        (paths.state_dir() / "sendto.json").write_text("{damaged", "utf-8")
        assert sendto.sync(self.CONFIG, folder) == (1, 0)


class TestCli:
    @pytest.fixture
    def reg(self, monkeypatch: pytest.MonkeyPatch) -> MemoryRegistry:
        backend = MemoryRegistry()
        monkeypatch.setattr(shell_registry, "WinRegistry", lambda: backend)
        monkeypatch.setattr(winapi, "notify_shell_changed", lambda path=None: None)
        return backend

    def test_backups_and_restore(
        self, reg: MemoryRegistry, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["shell", "restore"]) == 1 and "no backups" in capsys.readouterr().err
        assert cli.main(["shell", "install"]) == 0
        out = capsys.readouterr().out
        assert "Previous state backed up" in out and "shell restore" in out
        assert cli.main(["shell", "install"]) == 0
        assert "backed up" not in capsys.readouterr().out, "nothing changed the second time"
        assert cli.main(["shell", "status"]) == 0
        status = capsys.readouterr().out
        assert "matches the configuration" in status and "Backups: 1" in status
        assert cli.main(["shell", "backups"]) == 0
        listed = capsys.readouterr().out
        assert "1 backup(s)" in listed and "before: shell install" in listed
        assert cli.main(["shell", "restore"]) == 0 and menu.owned_keys(reg) == []
        assert "again undoes this" in capsys.readouterr().out
        assert cli.main(["shell", "restore"]) == 0 and len(menu.owned_keys(reg)) == 4
        assert cli.main(["shell", "status", "extra"]) == 2

    def test_try_puts_everything_back(
        self,
        reg: MemoryRegistry,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["shell", "try"]) == 2, "refused without a terminal: nothing to end it"
        assert menu.owned_keys(reg) == [] and backup.listing() == []
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        seen: list[int] = []

        def interrupted() -> None:
            seen.append(len(menu.owned_keys(reg)))
            raise KeyboardInterrupt

        monkeypatch.setattr(cli, "_wait_for_enter", interrupted)
        assert cli.main(["shell", "try"]) == 0
        assert seen == [4], "the menu was live while waiting"
        assert menu.owned_keys(reg) == [], "and is gone afterwards, even after Ctrl+C"
        assert "Trial over" in capsys.readouterr().out

        assert cli.main(["shell", "install"]) == 0
        installed = copy.deepcopy(reg._keys)
        assert cli.main(["shell", "try"]) == 0
        assert "nothing to try" in capsys.readouterr().out and reg._keys == installed
        other = paths.config_path()
        other.write_text("[[menu]]\ncommand = 'rename'\n", "utf-8")
        monkeypatch.setattr(cli, "_wait_for_enter", lambda: None)
        assert cli.main(["shell", "try"]) == 0
        assert reg._keys == installed, "a trial over an existing menu restores that menu"

    def test_status_reports_drift(
        self, reg: MemoryRegistry, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["shell", "install"]) == 0
        other = tmp_path / "c.toml"
        other.write_text("[[menu]]\ncommand = 'rename'\n", "utf-8")
        capsys.readouterr()
        assert cli.main(["shell", "status", "--config", str(other)]) == 0
        assert "differs from the configuration" in capsys.readouterr().out

    def test_config_init_force_keeps_the_old_file(self, capsys: pytest.CaptureFixture[str]) -> None:
        path = paths.config_path()
        path.write_text("# my careful edits\n", "utf-8")
        assert cli.main(["config", "init", "--force"]) == 0
        assert "Previous file kept as" in capsys.readouterr().out
        (kept,) = path.parent.glob("menuforge.toml.*.bak")
        assert kept.read_text("utf-8") == "# my careful edits\n"


class TestFrozenLauncher:
    def test_uses_the_windowless_program_beside_the_executable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(tmp_path / "menuforge.exe"))
        with pytest.raises(CommandError, match=r"menuforgew\.exe must be in the same folder"):
            menu.launcher_argv()
        (tmp_path / "menuforgew.exe").write_bytes(b"")
        config = tmp_path / "c.toml"
        assert menu.launcher_argv(config) == [
            str(tmp_path / "menuforgew.exe"),
            "--config",
            str(config.resolve()),
        ]


# ------------------------------------------------------------------ JSON / CSV

PEOPLE = [
    {"id": 1, "name": "Ana", "address": {"city": "Lima", "zip": "00123"}, "tags": ["a", "b"]},
    {"id": 2, "name": 'Bo "B", Jr.', "active": True, "address": {"city": "Åre"}, "note": None},
]


def write_json(path: Path, data: Any) -> Path:
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    return path


class TestJsonToCsv:
    def test_flattens_and_unions_columns(self, run: Runner, tmp_path: Path) -> None:
        source = write_json(tmp_path / "people.json", PEOPLE)
        ctx = run("json-to-csv", [source])
        assert not ctx.report.failed
        raw = (tmp_path / "people.csv").read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), "Excel needs the signature to read UTF-8"
        assert raw.decode("utf-8-sig").split("\r\n") == [
            "id,name,address.city,address.zip,tags,active,note",
            '1,Ana,Lima,00123,"[""a"", ""b""]",,',
            '2,"Bo ""B"", Jr.",Åre,,,true,',
            "",
        ]

    def test_options(self, run: Runner, tmp_path: Path) -> None:
        source = write_json(tmp_path / "p.json", PEOPLE)
        run(
            "json-to-csv", [source], delimiter="tab", flatten=False, excel=False, out=tmp_path / "o"
        )
        lines = (tmp_path / "o" / "p.tsv").read_text("utf-8").splitlines()
        assert lines[0].split("\t") == ["id", "name", "address", "tags", "active", "note"]
        assert (
            json.loads(lines[1].split("\t")[2].replace('""', '"').strip('"'))
            == PEOPLE[0]["address"]
        )

    def test_other_shapes(self, run: Runner, tmp_path: Path) -> None:
        wrapped = write_json(tmp_path / "w.json", {"total": 2, "items": [{"a": 1}, {"a": 2}]})
        single = write_json(tmp_path / "s.json", {"a": 1, "b": {"c": 2}})
        scalars = write_json(tmp_path / "n.json", [1, "two", None])
        (tmp_path / "l.jsonl").write_bytes(b'{"a": 1}\n\n{"a": 2, "b": 3}\n')
        run("json-to-csv", [wrapped, single, scalars, tmp_path / "l.jsonl"], excel=False)

        def rows(name: str) -> list[str]:
            return (tmp_path / name).read_text("utf-8").splitlines()

        assert rows("w.csv") == ["a", "1", "2"]
        assert rows("s.csv") == ["a,b.c", "1,2"]
        assert rows("n.csv") == ["value", "1", "two", '""']
        assert rows("l.csv") == ["a,b", "1,", "2,3"]

    def test_bad_input_conflicts_and_dry_run(self, run: Runner, tmp_path: Path) -> None:
        good = write_json(tmp_path / "good.json", [{"a": 1}])
        (tmp_path / "bad.json").write_bytes(b"{not json")
        (tmp_path / "bin.json").write_bytes(b"\x00\x01\x02")
        ctx = run("json-to-csv", [tmp_path / "bad.json", tmp_path / "bin.json", good], dry_run=True)
        assert ctx.report.counts["planned"] == 3 and not list(tmp_path.glob("*.csv"))
        ctx = run("json-to-csv", [tmp_path / "bad.json", tmp_path / "bin.json", good])
        assert ctx.report.counts["error"] == 2 and (tmp_path / "good.csv").exists()
        assert not (tmp_path / "bad.csv").exists() and not list(tmp_path.glob("*.mftmp"))
        run("json-to-csv", [good])
        assert (tmp_path / "good (2).csv").exists()
        assert run("json-to-csv", [good], conflict="error").report.failed
        ctx = run("json-to-csv", [good], max_size="2", conflict="overwrite")
        assert ctx.report.failed and "over the --max-size limit" in ctx.report.entries[0].detail


class TestCsvToJson:
    def test_types_are_inferred_conservatively(self, run: Runner, tmp_path: Path) -> None:
        source = tmp_path / "t.csv"
        source.write_bytes(
            "\ufeffid,code,price,ok,name,empty\r\n"
            '1,007,1.50,true,"Ann, Jr.",\r\n'
            "-2,1e3,1.5.2,FALSE,+5,\r\n".encode()
        )
        run("csv-to-json", [source])
        assert json.loads((tmp_path / "t.json").read_text("utf-8")) == [
            {"id": 1, "code": "007", "price": 1.5, "ok": True, "name": "Ann, Jr.", "empty": None},
            {
                "id": -2,
                "code": 1000.0,
                "price": "1.5.2",
                "ok": "FALSE",
                "name": "+5",
                "empty": None,
            },
        ]

    def test_delimiters_headers_and_ragged_rows(self, run: Runner, tmp_path: Path) -> None:
        semi = tmp_path / "s.csv"
        semi.write_bytes(b"a;a;;b\n1;2;3\n\n4;5;6;7;8\n")
        tabs = tmp_path / "t.tsv"
        tabs.write_bytes(b"x\ty\n1\t2,3\n")
        run("csv-to-json", [semi, tabs], types=False, indent=0)
        assert json.loads((tmp_path / "s.json").read_text("utf-8")) == [
            {"a": "1", "a_2": "2", "column3": "3", "b": "", "column5": ""},
            {"a": "4", "a_2": "5", "column3": "6", "b": "7", "column5": "8"},
        ]
        assert json.loads((tmp_path / "t.json").read_text("utf-8")) == [{"x": "1", "y": "2,3"}]
        run("csv-to-json", [tabs], header=False, lines=True, delimiter="tab")
        assert (tmp_path / "t.jsonl").read_text("utf-8").splitlines() == [
            '{"column1": "x", "column2": "y"}',
            '{"column1": 1, "column2": "2,3"}',
        ]

    def test_round_trip_with_nested(self, run: Runner, tmp_path: Path) -> None:
        data = [
            {"id": 1, "who": {"name": "Ana", "at": {"city": "Åre"}}, "ok": True},
            {"id": 2, "who": {"name": "Bo", "at": {"city": "Lima"}}, "ok": False},
        ]
        run("json-to-csv", [write_json(tmp_path / "d.json", data)], out=tmp_path / "o")
        run("csv-to-json", [tmp_path / "o" / "d.csv"], nested=True)
        assert json.loads((tmp_path / "o" / "d.json").read_text("utf-8")) == data

    def test_nested_name_clashes_lose_nothing(self, run: Runner, tmp_path: Path) -> None:
        source = tmp_path / "c.csv"
        source.write_bytes(b"a,a.b,c.d,c\n1,2,3,4\n")
        run("csv-to-json", [source], nested=True)
        assert json.loads((tmp_path / "c.json").read_text("utf-8")) == [
            {"a": 1, "a.b": 2, "c": {"d": 3, "": 4}}
        ]

    def test_legacy_encoding_empty_file_and_bad_options(self, run: Runner, tmp_path: Path) -> None:
        latin = tmp_path / "l.csv"
        latin.write_bytes("name\nJos\xe9\n".encode("cp1252"))
        empty = tmp_path / "e.csv"
        empty.write_bytes(b"")
        run("csv-to-json", [latin, empty])
        assert json.loads((tmp_path / "l.json").read_text("utf-8")) == [{"name": "José"}]
        assert json.loads((tmp_path / "e.json").read_text("utf-8")) == []
        from menuforge.errors import OptionError

        with pytest.raises(OptionError):
            run("csv-to-json", [latin], indent=99)
        with pytest.raises(OptionError):
            run("csv-to-json", [latin], max_size="lots")
