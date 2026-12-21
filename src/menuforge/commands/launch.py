"""Commands that start other programs: terminal, run with arguments, regsvr, exec."""

import dataclasses
import os
import shutil
import subprocess
import sys
from pathlib import Path

from menuforge.core import winapi
from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.parallel import pmap
from menuforge.core.template import Expander
from menuforge.core.walk import Matcher, iter_files
from menuforge.errors import CommandError, OptionError

_PRIORITIES = {
    "normal": 0,
    "idle": 0x40,
    "below-normal": 0x4000,
    "above-normal": 0x8000,
    "high": 0x80,
}
_NEW_CONSOLE = 0x10
_NO_WINDOW = 0x08000000


def start(
    argv: list[str],
    *,
    cwd: str | None = None,
    admin: bool = False,
    wait: bool = False,
    flags: int = 0,
) -> int:
    """Start a program. Returns its exit code when waiting, else 0."""
    if admin and not winapi.is_admin():
        winapi.run_elevated(argv[0], argv[1:], cwd)
        return 0
    # CreateProcess does not apply PATHEXT, so "code" would not find code.cmd.
    argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    try:
        process = subprocess.Popen(argv, cwd=cwd, creationflags=flags)
    except OSError as exc:
        raise OSError(exc.errno, f"cannot start {argv[0]}: {exc.strerror or exc}") from None
    return process.wait() if wait else 0


@dataclasses.dataclass(slots=True)
class TerminalOptions:
    shell: str = opt(
        "", choices=("", "auto", "wt", "pwsh", "powershell", "cmd"), help="Which terminal"
    )
    admin: bool = opt(False, help="Open elevated")


class Terminal(Command):
    name = "terminal"
    title = "Terminal here"
    description = "Open a terminal in the selected folder (or the folder of the selected file)."
    group = "Launch"
    accepts = Accepts(background=True, max=1)
    Options = TerminalOptions

    @staticmethod
    def argv(shell: str, folder: str) -> list[str]:
        if shell == "auto":
            shell = next((s for s in ("wt", "pwsh", "powershell") if shutil.which(s)), "cmd")
        if shell == "wt":
            return ["wt.exe", "-d", folder]
        if shell in ("pwsh", "powershell"):
            return [f"{shell}.exe", "-NoExit", "-NoLogo"]
        return [os.environ.get("COMSPEC", "cmd.exe"), "/K"]

    def run(self, ctx: Context, opts: TerminalOptions) -> None:
        item = ctx.selection[0]
        folder = str(item if item.is_dir() else item.parent)
        argv = self.argv(opts.shell or ctx.settings.terminal, folder)
        ctx.fs.apply(
            "open",
            folder,
            lambda: start(argv, cwd=folder, admin=opts.admin, flags=_NEW_CONSOLE),
            argv[0],
        )


@dataclasses.dataclass(slots=True)
class RunArgsOptions:
    args: str = opt("", prompt=True, help="Arguments to pass")
    admin: bool = opt(False, prompt=True, help="Run as administrator")


def split_args(text: str) -> list[str]:
    """Split typed arguments the way Windows programs do.

    Blanks separate arguments; double quotes group and are not part of the value
    (``--name "two words"`` and ``--name="two words"`` both work). An unclosed quote
    runs to the end, as it does on a real command line.
    """
    args: list[str] = []
    current: list[str] = []
    quoted = started = False
    for char in text:
        if char == '"':
            quoted = not quoted
            started = True
        elif char in " \t" and not quoted:
            if started:
                args.append("".join(current))
                current, started = [], False
        else:
            current.append(char)
            started = True
    if started:
        args.append("".join(current))
    return args


def python_program() -> str:
    """The interpreter for .py files: ours, or one from PATH in a stand-alone build
    (where sys.executable is MenuForge itself)."""
    if not getattr(sys, "frozen", False):
        return sys.executable.replace("pythonw.exe", "python.exe")
    found = shutil.which("py") or shutil.which("python")
    if not found:
        raise CommandError("run-args: no Python found on PATH to run a .py file")
    return found


class RunArgs(Command):
    name = "run-args"
    title = "Run with arguments..."
    description = "Run the selected program with arguments you type."
    group = "Launch"
    accepts = Accepts(dirs=False, max=1, extensions=(".exe", ".com", ".bat", ".cmd", ".ps1", ".py"))
    Options = RunArgsOptions

    def run(self, ctx: Context, opts: RunArgsOptions) -> None:
        program = ctx.selection[0]
        argv = [str(program), *split_args(opts.args)]
        if program.suffix.lower() == ".ps1":
            argv = ["powershell.exe", "-NoExit", "-ExecutionPolicy", "Bypass", "-File", *argv]
        elif program.suffix.lower() == ".py":
            argv = [python_program(), *argv]
        ctx.fs.apply(
            "run",
            program,
            lambda: start(argv, cwd=str(program.parent), admin=opts.admin, flags=_NEW_CONSOLE),
            opts.args,
        )


@dataclasses.dataclass(slots=True)
class RegsvrOptions:
    unregister: bool = opt(False, help="Unregister instead of register")


class Regsvr(Command):
    name = "regsvr"
    title = "Register DLL"
    description = "Register or unregister COM libraries with regsvr32 (asks for elevation)."
    group = "Launch"
    accepts = Accepts(dirs=False, extensions=(".dll", ".ocx", ".ax"))
    Options = RegsvrOptions

    def run(self, ctx: Context, opts: RegsvrOptions) -> None:
        for library in ctx.selection:
            argv = ["regsvr32.exe", "/s", *(["/u"] if opts.unregister else []), str(library)]

            def register(argv: list[str] = argv) -> None:
                if not winapi.is_admin():
                    winapi.run_elevated(argv[0], argv[1:])
                    return
                code = start(argv, wait=True)
                if code:
                    raise OSError(f"regsvr32 failed with exit code {code}")

            ctx.fs.apply("unregister" if opts.unregister else "register", library, register)


@dataclasses.dataclass(slots=True)
class ExecOptions:
    program: str = opt(help="Program to run (templates allowed)")
    args: list[str] = opt(factory=list, help="Arguments; default is {paths}. See the README")
    cwd: str = opt("", help="Working folder (templates allowed; default {folder})")
    mode: str = opt(
        "once",
        choices=("once", "each", "parallel"),
        help="once: one process gets every item; each: one per item in turn; parallel: one "
        "per item at the same time",
    )
    recursive: bool = opt(False, help="With each/parallel: run for every file inside folders")
    include: list[str] = opt(factory=list, help="With --recursive: only these globs")
    wait: bool = opt(False, help="Wait for the program and report its exit code")
    admin: bool = opt(False, help="Run as administrator")
    hidden: bool = opt(False, help="Do not show a console window")
    priority: str = opt("normal", choices=tuple(_PRIORITIES), help="Process priority")


class Exec(Command):
    name = "exec"
    title = "Run program"
    description = "Run any program on the selection; the building block for custom commands."
    group = "Launch"
    accepts = Accepts(background=True, min=0)
    Options = ExecOptions

    def run(self, ctx: Context, opts: ExecOptions) -> None:
        if not opts.program.strip():
            raise OptionError("exec: 'program' is required")
        flags = _PRIORITIES[opts.priority] | (_NO_WINDOW if opts.hidden else 0)
        template = opts.args or ["{paths}"]
        wait = opts.wait or opts.mode == "each"

        if opts.mode == "once":
            batches = [ctx.selection]
        elif opts.recursive:
            files = iter_files(
                ctx.selection, matcher=Matcher(opts.include), on_error=ctx.walk_error
            )
            batches = [[Path(name)] for name in files]
        else:
            batches = [[item] for item in ctx.selection]

        # Reject a bad template before anything is started.
        probe = Expander(batches[0] if batches else [], ctx.prompter, plan_only=True)
        probe.expand(opts.program)
        probe.expand_args(template)
        if opts.cwd:
            probe.expand(opts.cwd)

        answers: dict[str, str] = {}

        def one(selection: list[Path]) -> None:
            expander = Expander(selection, ctx.prompter, answers, plan_only=ctx.dry_run)
            try:
                program = expander.expand(opts.program)
                argv = [program, *expander.expand_args(template)]
                cwd = expander.expand(opts.cwd) if opts.cwd else None
                if cwd is None and selection:
                    cwd = str(expander.value("folder"))
                label = selection[0] if len(selection) == 1 else f"{len(selection)} item(s)"

                def launch() -> None:
                    code = start(argv, cwd=cwd, admin=opts.admin, wait=wait, flags=flags)
                    if code:
                        raise OSError(f"exit code {code}")

                ctx.fs.apply("run", label, launch, subprocess.list2cmdline(argv))
            finally:
                if wait:
                    expander.cleanup()

        if not ctx.dry_run and any(
            marker in text
            for text in (opts.program, opts.cwd, *template)
            for marker in ("{input", "{openfile", "{savefile", "{pickfolder")
        ):
            # Prompts must not come from several worker threads at once.
            workers = 1
        else:
            workers = ctx.workers if opts.mode == "parallel" else 1
        try:
            for _ in pmap(one, batches, workers=workers, cancel=ctx.cancel):
                pass
        except OSError as exc:
            raise CommandError(f"exec: {exc}") from None
