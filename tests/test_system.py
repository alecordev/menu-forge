"""Tests that touch the real desktop session. Opt in with:  uv run pytest -m system

They are excluded from the default run because they briefly open windows, use
the real clipboard (text is restored), write a scratch key under HKCU\\Software,
put four small files in the Recycle Bin, and change the access rules of files of their own.
"""

import os
import threading
from pathlib import Path

import pytest

from menuforge.config import model
from menuforge.core import winapi
from menuforge.core.context import Report
from menuforge.core.options import schema

pytestmark = [pytest.mark.system, pytest.mark.skipif(os.name != "nt", reason="Windows only")]

# conftest.py makes this fail in every test. The one that is about it uses it on its own files.
_set_security = winapi.set_security


def test_clipboard_roundtrip() -> None:
    previous = winapi.clipboard_get_text()
    if not previous:
        pytest.skip("clipboard holds no text (maybe an image); not overwriting it")
    try:
        winapi.clipboard_set_text("MenuForge ✓ ünïcödé\nline 2")
        assert winapi.clipboard_get_text() == "MenuForge ✓ ünïcödé\nline 2"
    finally:
        winapi.clipboard_set_text(previous)


def test_recycle(tmp_path: Path) -> None:
    victim = tmp_path / "menuforge-selftest-recycle-me.txt"
    victim.write_text("safe to delete")
    winapi.recycle(str(victim))
    assert not victim.exists()
    several = [tmp_path / f"menuforge-selftest-recycle-me-{n}.txt" for n in range(3)]
    for path in several:
        path.write_text("safe to delete")
    winapi.recycle(*map(str, several))
    assert not any(path.exists() for path in several)
    with pytest.raises(OSError):
        winapi.recycle(str(tmp_path / "does-not-exist.txt"))


def test_access_rules_go_back_exactly(tmp_path: Path) -> None:
    """On files of our own, which needs no administrator."""
    from menuforge.core import ownership

    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "f.txt").write_text("x")
    for path in (tmp_path / "folder" / "f.txt", tmp_path / "folder"):
        before = winapi.get_security(str(path))
        plain = ownership.granted(before, winapi.user_sid(), folder=path.is_dir())
        for wanted in (plain, plain.replace("D:", "D:P", 1), before):
            text, protected = ownership.writable(wanted)
            _set_security(str(path), text, protected=protected)
            assert winapi.get_security(str(path)) == wanted


def test_real_registry_backend() -> None:
    from menuforge.shell.registry import WinRegistry

    backend = WinRegistry()
    root = f"HKCU\\Software\\MenuForge-selftest-{os.getpid()}"
    try:
        backend.set_value(f"{root}\\a\\command", "", 'x "%1"')
        backend.set_value(f"{root}\\a", "Flags", 0x20)
        backend.set_value(f"{root}\\b", "Extended", "")
        assert backend.exists(root) and backend.subkeys(root) == ["a", "b"]
        assert backend.values(f"{root}\\a") == {"Flags": 0x20}
        assert backend.values(f"{root}\\a\\command") == {"": 'x "%1"'}
        backend.delete_value(f"{root}\\b", "Extended")
        backend.delete_value(f"{root}\\b", "Extended")  # absent: no error
        assert backend.values(f"{root}\\b") == {}
        with pytest.raises(PermissionError):
            backend.set_value("HKLM\\Software\\MenuForge-selftest", "x", "y")
        with pytest.raises(PermissionError):
            backend.delete_tree("HKCR\\MenuForge-selftest")
    finally:
        backend.delete_tree(root)
    assert not backend.exists(root) and backend.subkeys(root) == []


def test_other_apps_listing_reads_real_registry() -> None:
    from menuforge.shell import apps
    from menuforge.shell.registry import WinRegistry

    commands = apps.list_commands(WinRegistry())
    assert commands, "a Windows install always has some shell verbs"
    assert all(c.ref.count("/") >= 2 for c in commands)


def test_sendto_shortcuts(tmp_path: Path) -> None:
    from menuforge.shell import sendto

    config = model.parse(
        {"sendto": [{"name": "Self test: copy", "command": "copy-to", "options": {"to": "x"}}]}
    )
    folder = tmp_path / "SendTo"
    folder.mkdir()
    assert sendto.sync(config, folder) == (1, 0)
    (link,) = folder.iterdir()
    assert link.name == "Self test_ copy.lnk" and link.stat().st_size > 100
    assert sendto.sync(model.parse({}), folder) == (0, 1) and list(folder.iterdir()) == []


def test_locking_processes_names_this_process(tmp_path: Path) -> None:
    held = tmp_path / "held.txt"
    held.write_text("x")
    with open(held, "rb"):
        holders = winapi.locking_processes(str(held))
    assert os.getpid() in [pid for pid, _name in holders]


class TestTk:
    @pytest.fixture
    def ui(self):
        from menuforge.ui.tk import TkUI

        ui = TkUI()
        yield ui
        ui.close()

    @staticmethod
    def press(ui, key: str, delay: int = 250) -> None:
        def fire() -> None:
            windows = [w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel"]
            windows[-1].event_generate(key)

        ui.root.after(delay, fire)

    def test_form_for_every_builtin_option_type(self, ui) -> None:
        from menuforge.core.registry import registry

        # Build the form for the commands with the most varied option types.
        for name in ("find-replace", "attrib", "touch", "copy-to", "encrypt", "convert-image"):
            specs = schema(registry.get(name).Options)
            self.press(ui, "<Return>")
            values = ui.form(
                name, specs, {"find": "needle", "to": "C:/x", "include": ["*.a", "*.b"]}
            )
            assert values is not None and set(values) == {s.name for s in specs}
            if name == "find-replace":
                assert values["find"] == "needle" and values["include"] == "*.a;*.b"
                assert values["regex"] is False
            if name == "attrib":
                assert values["readonly"] is None
        self.press(ui, "<Escape>")
        assert ui.form("cancel", schema(registry.get("touch").Options), {}) is None

    def test_report_window(self, ui) -> None:
        report = Report()
        report.add("rename", "a.txt", "-> b.txt", "planned")
        self.press(ui, "<Escape>")
        assert ui.show_report("Preview", report, ask_apply=True) is False

    def test_progress_runs_work_and_marshals_prompts(self, ui) -> None:
        cancel, report = threading.Event(), Report()
        seen = {}

        def work() -> str:
            seen["thread"] = threading.get_ident()
            # A prompt from the worker thread must be executed on the Tk thread.
            seen["form"] = ui.form("from worker", [], {})
            return "done"

        self.press(ui, "<Return>", delay=600)
        assert ui.run_with_progress("Working", work, cancel, report) == "done"
        assert seen["thread"] != threading.get_ident() and seen["form"] == {}

        def failing() -> None:
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            ui.run_with_progress("Failing", failing, cancel, report)
