"""Small jobs for Windows itself: its tools, Explorer, power, and clean-up.

None of them needs a selection, so they live in the Quick menu.
"""

import contextlib
import dataclasses
import ipaddress
import os
import socket
import subprocess
import time
from pathlib import Path

from menuforge.commands.generate import Quick
from menuforge.commands.launch import start, start_line
from menuforge.core import cmdline, winapi
from menuforge.core.context import Context
from menuforge.core.options import NoOptions, opt
from menuforge.core.util import human_size, is_within
from menuforge.errors import CommandError, OptionError

_NO_WINDOW = 0x08000000
_WAIT = (5.0, 1.0)  # seconds for Explorer to end, and to come back by itself


def _now() -> float:
    return time.time()


def system_program(name: str) -> str:
    """Full path of a program that is part of Windows."""
    return os.path.join(winapi.system_folder(), name)


def windows_folder() -> str:
    return os.path.dirname(winapi.system_folder())


def _run(name: str, *args: str) -> None:
    if code := start([system_program(name), *args], wait=True, flags=_NO_WINDOW):
        raise OSError(f"{name} failed with exit code {code}")


class WindowsJob(Quick):
    """Base: a Quick command listed under Windows."""

    group = "Windows"


# ---------------------------------------------------------- tools of Windows

# name: (program, arguments). {system} and {windows} are filled in from Windows itself.
TOOLS: dict[str, tuple[str, list[str]]] = {
    "computer-management": (r"{system}\mmc.exe", [r"{system}\compmgmt.msc", "/s"]),
    "task-manager": (r"{system}\taskmgr.exe", []),
    "task-scheduler": (r"{system}\mmc.exe", [r"{system}\taskschd.msc", "/s"]),
    "command-prompt": (r"{system}\cmd.exe", []),
    "registry-editor": (r"{windows}\regedit.exe", []),
    "run": (r"{windows}\explorer.exe", ["shell:::{2559A1F3-21D7-11D4-BDAF-00C04F60B9F0}"]),
    "snipping-tool": ("ms-screenclip:", []),
    "sticky-notes": (
        r"{windows}\explorer.exe",
        [r"shell:AppsFolder\Microsoft.MicrosoftStickyNotes_8wekyb3d8bbwe!App"],
    ),
    "programs": (r"{system}\control.exe", ["appwiz.cpl"]),
    "all-settings": (
        r"{windows}\explorer.exe",
        ["shell:::{ED7BA470-8E54-465E-825C-99712043E01C}"],
    ),
    "system-configuration": (r"{system}\msconfig.exe", []),
    "device-manager": (r"{system}\mmc.exe", [r"{system}\devmgmt.msc", "/s"]),
    "services": (r"{system}\mmc.exe", [r"{system}\services.msc", "/s"]),
    "network-connections": (r"{system}\control.exe", ["ncpa.cpl"]),
    "control-panel": (r"{system}\control.exe", []),
}


@dataclasses.dataclass(slots=True)
class WindowsToolOptions:
    tool: str = opt(choices=tuple(TOOLS), prompt=True, help="Which one to open")


class WindowsTool(WindowsJob):
    name = "windows-tool"
    title = "Open a Windows tool..."
    description = "Open a tool that comes with Windows, such as Task Manager or Services."
    Options = WindowsToolOptions

    def run(self, ctx: Context, opts: WindowsToolOptions) -> None:
        program, args = TOOLS[opts.tool]

        def fill(text: str) -> str:
            return text.replace("{system}", winapi.system_folder()).replace(
                "{windows}", windows_folder()
            )

        ctx.fs.apply(
            "open",
            opts.tool,
            lambda: winapi.shell_open(fill(program), [fill(a) for a in args], str(Path.home())),
        )


# --------------------------------------------------------------------- power


@dataclasses.dataclass(slots=True)
class PowerOptions:
    action: str = opt(
        choices=(
            "menu", "lock", "switch-user", "sign-out", "sleep", "hibernate",
            "restart", "shut-down", "force-shut-down",
        ),
        prompt=True,
        help="menu: the Windows dialog; force-shut-down: programs cannot ask to save",
    )  # fmt: skip


class Power(WindowsJob):
    name = "power"
    title = "Power..."
    description = "Lock, switch user, sign out, sleep, hibernate, restart or shut down."
    Options = PowerOptions

    #: What the user has to agree to first, because open programs end.
    _ENDS = {  # noqa: RUF012
        "sign-out": (("/l",), "Sign out? Programs are closed."),
        "restart": (("/r", "/t", "0"), "Restart this PC now?"),
        "shut-down": (("/s", "/t", "0"), "Shut down this PC now?"),
        "force-shut-down": (
            ("/s", "/f", "/t", "0"),
            "Shut down this PC now? Unsaved work is lost: programs are closed without asking.",
        ),
    }

    def run(self, ctx: Context, opts: PowerOptions) -> None:
        def act() -> None:
            match opts.action:
                case "lock":
                    winapi.lock_workstation()
                case "switch-user":
                    winapi.disconnect_session()
                case "sleep":
                    winapi.suspend()
                case "hibernate":
                    _run("shutdown.exe", "/h")
                case "menu":
                    _run(
                        r"WindowsPowerShell\v1.0\powershell.exe", "-NoProfile", "-Command",
                        "(New-Object -ComObject Shell.Application).ShutdownWindows()",
                    )  # fmt: skip
                case action:
                    _run("shutdown.exe", *self._ENDS[action][0])

        if opts.action in self._ENDS and not ctx.confirm(self._ENDS[opts.action][1]):
            return
        ctx.fs.apply("power", opts.action, act)


# ------------------------------------------------------------------ Explorer


@dataclasses.dataclass(slots=True)
class RestartExplorerOptions:
    rebuild_icons: bool = opt(False, help="Also delete the icon cache, so that it is made anew")


class RestartExplorer(WindowsJob):
    name = "restart-explorer"
    title = "Restart Explorer"
    description = "Restart the desktop, taskbar and folder windows; can rebuild the icon cache."
    Options = RestartExplorerOptions

    @staticmethod
    def _wait(running: bool, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while winapi.taskbar_exists() != running:
            if time.monotonic() > end:
                return False
            time.sleep(0.1)
        return True

    def _stop(self) -> None:
        winapi.quit_explorer()  # lets it save its state, and Windows does not start it again
        if not self._wait(False, _WAIT[0]):
            only_ours = f"SESSION eq {winapi.session_id()}"
            _run("taskkill.exe", "/F", "/IM", "explorer.exe", "/FI", only_ours)

    def _start(self) -> None:
        if not self._wait(True, _WAIT[1]):  # after taskkill Windows may do it by itself
            start([os.path.join(windows_folder(), "explorer.exe")])

    def run(self, ctx: Context, opts: RestartExplorerOptions) -> None:
        if not ctx.confirm(
            "Restart Explorer? Folder windows are closed, and copying in progress stops."
        ):
            return
        if not ctx.fs.apply("stop", "Explorer", self._stop):
            return
        try:
            if opts.rebuild_icons:
                for cache in icon_caches():
                    ctx.fs.delete(cache)
        finally:
            ctx.fs.apply("start", "Explorer", self._start)


def icon_caches() -> list[Path]:
    local = os.environ.get("LOCALAPPDATA", "")
    if not os.path.isabs(local):
        return []
    folder = Path(local, "Microsoft", "Windows", "Explorer")
    found = [Path(local, "IconCache.db"), *sorted(folder.glob("iconcache_*.db"))]
    return [path for path in found if path.is_file()]


@dataclasses.dataclass(slots=True)
class ExplorerViewOptions:
    what: str = opt(choices=("hidden-files", "extensions"), prompt=True, help="What to switch")
    set: str = opt("toggle", choices=("toggle", "show", "hide"), help="Show it, hide it or switch")


class ExplorerView(WindowsJob):
    name = "explorer-view"
    title = "Explorer view..."
    description = "Show or hide hidden files, or file name extensions, in Explorer."
    Options = ExplorerViewOptions

    def run(self, ctx: Context, opts: ExplorerViewOptions) -> None:
        from menuforge.shell import explorer

        backend = explorer.registry()
        shown = explorer.is_shown(backend, opts.what)
        wanted = not shown if opts.set == "toggle" else opts.set == "show"

        def change() -> None:
            try:
                explorer.show(backend, opts.what, wanted)
            except CommandError as exc:
                raise OSError(str(exc)) from None
            winapi.refresh_explorer()

        ctx.fs.apply("show" if wanted else "hide", opts.what, change)


class SelectAll(WindowsJob):
    name = "select-all"
    title = "Select all"
    description = "Select everything in the Explorer window in front."
    Options = NoOptions

    def run(self, ctx: Context, opts: NoOptions) -> None:
        ctx.fs.apply("select", "all", winapi.select_all_in_explorer)


# ------------------------------------------------------------------ clean up


@dataclasses.dataclass(slots=True)
class CleanTempOptions:
    hours: int = opt(24, help="Keep what was created or changed in the last N hours")


class CleanTemp(WindowsJob):
    name = "clean-temp"
    title = "Delete temporary files"
    description = "Delete old items from your temporary folder, except those in use."
    destructive = True
    Options = CleanTempOptions

    @staticmethod
    def folder() -> Path:
        """The temporary folder of the user, if it can be nothing else."""
        text = os.environ.get("TEMP", "")
        if not os.path.isabs(text) or not os.path.isdir(text):
            raise OptionError("clean-temp: the variable TEMP does not name a folder")
        folder = Path(os.path.realpath(text))
        # A wrong TEMP must not turn this into deleting the user's files.
        if folder.name.lower() not in ("temp", "tmp") and folder.parent.name.lower() != "temp":
            raise OptionError(f"clean-temp: TEMP is {folder}, which does not look like one")
        for precious in (str(Path.home()), winapi.system_folder()):
            if is_within(precious, folder):
                raise OptionError(f"clean-temp: TEMP is {folder}, which holds more than that")
        return folder

    @staticmethod
    def _unused(item: os.DirEntry[str], limit: float) -> int | None:
        """Bytes in it, or None if any of it is newer than ``limit`` or in use.

        The age comes with the folder listing; whether a file is in use takes a call for each.
        So that is asked last, and only for what is old enough.
        """
        files, size, todo = [], 0, [item]
        while todo:
            entry = todo.pop()
            info = entry.stat(follow_symlinks=False)
            # An extracted file keeps its old modified time; its creation time is recent.
            if max(info.st_mtime, getattr(info, "st_birthtime", info.st_ctime)) > limit:
                return None
            if entry.is_symlink() or entry.is_junction():
                continue  # only the link itself is deleted
            if entry.is_dir(follow_symlinks=False):
                with os.scandir(entry.path) as children:
                    todo.extend(children)
            else:
                files.append(entry.path)
                size += info.st_size
        return None if any(map(winapi.is_in_use, files)) else size

    def run(self, ctx: Context, opts: CleanTempOptions) -> None:
        if opts.hours < 1:
            raise OptionError("clean-temp: hours must be at least 1")
        folder = self.folder()
        if not ctx.confirm(f"Delete what is older than {opts.hours} hours from {folder}?"):
            return
        limit = _now() - opts.hours * 3600
        kept = freed = 0
        with os.scandir(folder) as entries:
            items = sorted(entries, key=lambda entry: entry.name.lower())
        for item in items:
            ctx.check_cancel()
            # A folder goes as a whole or not at all: part of what a running program
            # unpacked there may look unused.
            try:
                size = self._unused(item, limit)
            except OSError:
                size = None  # gone meanwhile, or not ours to read
            if size is None:
                kept += 1
            elif ctx.fs.delete(Path(item.path)):
                freed += size
        ctx.report.data.update({"bytes": freed, "kept": kept})
        done = "to delete" if ctx.dry_run else "deleted"
        detail = f"{human_size(freed)} {done}, {kept} item(s) kept because new or in use"
        ctx.report.info("total", folder, detail)


class EmptyRecycleBin(WindowsJob):
    name = "empty-recycle-bin"
    title = "Empty Recycle Bin"
    description = "Delete everything in the Recycle Bin for good."
    destructive = True
    Options = NoOptions

    def run(self, ctx: Context, opts: NoOptions) -> None:
        items, size = winapi.recycle_bin_content()
        if not items:
            ctx.report.info("empty", "Recycle Bin", "nothing in it")
            return
        detail = f"{items} item(s), {human_size(size)}"
        if ctx.confirm(f"Delete everything in the Recycle Bin for good ({detail})?"):
            ctx.fs.apply("empty", "Recycle Bin", winapi.empty_recycle_bin, detail)


class FreeMemory(WindowsJob):
    name = "free-memory"
    title = "Free memory"
    description = "Ask Windows to take back memory that running programs do not use now."
    Options = NoOptions

    def run(self, ctx: Context, opts: NoOptions) -> None:
        def trim() -> None:
            ctx.report.data["processes"] = winapi.trim_memory()

        ctx.fs.apply("trim", "running programs", trim)


class FixPrinting(WindowsJob):
    name = "fix-printing"
    title = "Clear stuck print jobs"
    description = "Restart the print spooler without its waiting jobs (asks for elevation)."
    Options = NoOptions

    def run(self, ctx: Context, opts: NoOptions) -> None:
        if not ctx.confirm("Delete all waiting print jobs, of every user of this PC?"):
            return
        net = system_program("net.exe")
        jobs = cmdline.quote(system_program(r"spool\PRINTERS") + "\\*", internal=True)
        line = (
            f"{cmdline.join([net, 'stop', 'spooler'])} & del /Q /F {jobs}"
            f" & {cmdline.join([net, 'start', 'spooler'])}"
        )
        ctx.fs.apply(
            "restart", "print spooler", lambda: start_line(line, keep=True, admin=True, flags=0x10)
        )


# ----------------------------------------------------------- keyboard and IP


@dataclasses.dataclass(slots=True)
class BlockInputOptions:
    mouse: bool = opt(False, help="Block the mouse as well")
    seconds: int = opt(120, help="How long, 5 to 3600. Ctrl+Alt+Del ends it earlier")


class BlockInput(WindowsJob):
    name = "block-input"
    title = "Block keyboard"
    description = "Ignore the keyboard (and mouse) for a while, for example to clean them."
    Options = BlockInputOptions

    def run(self, ctx: Context, opts: BlockInputOptions) -> None:
        if not 5 <= opts.seconds <= 3600:
            raise OptionError("block-input: seconds must be between 5 and 3600")
        what = "keyboard and mouse" if opts.mouse else "keyboard"
        ends = f"{opts.seconds} seconds, or until Ctrl+Alt+Del"
        if not ctx.confirm(f"Block the {what} for {ends}?"):
            return
        ctx.fs.apply(
            "block",
            what,
            lambda: winapi.block_input(opts.seconds, mouse=opts.mouse, stop=ctx.cancel.is_set),
            ends,
        )


@dataclasses.dataclass(slots=True)
class CopyIpOptions:
    public: bool = opt(False, help="The address the internet sees; asks the web service in --url")
    url: str = opt("https://checkip.amazonaws.com", help="Service that answers with the address")


class CopyIp(WindowsJob):
    name = "copy-ip"
    title = "Copy IP address"
    description = "Copy the IP address of this PC in its network, or its public one."
    Options = CopyIpOptions

    @staticmethod
    def _local() -> str:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            # Connecting a datagram socket sends nothing; it only picks the network card.
            probe.connect(("192.0.2.1", 9))
            return str(probe.getsockname()[0])

    @staticmethod
    def _public(url: str) -> str:
        # curl is part of Windows. Python's own HTTPS is left out of the stand-alone build.
        argv = [system_program("curl.exe"), "-q", "-fsS", "--max-time", "10", "--url", url]
        result = subprocess.run(
            argv, capture_output=True, text=True, creationflags=_NO_WINDOW, check=False
        )
        if result.returncode:
            raise OSError(result.stderr.strip() or f"curl failed with {result.returncode}")
        try:
            return str(ipaddress.ip_address(result.stdout.strip()))
        except ValueError:
            raise OSError(f"{url} did not answer with an IP address") from None

    def run(self, ctx: Context, opts: CopyIpOptions) -> None:
        if not opts.url.startswith("https://"):
            raise OptionError("copy-ip: the url must start with https://")
        if ctx.dry_run:
            ctx.report.add("copy", self.title, "to clipboard", "planned")
            return
        found = ""

        def find() -> None:
            nonlocal found
            found = self._public(opts.url) if opts.public else self._local()

        with contextlib.suppress(OSError):
            find()
        if not found:
            ctx.fs.apply("find", self.title, find)  # once more, to report why
        if found and self.deliver(ctx, found, found, private=False):
            ctx.report.data["text"] = found
