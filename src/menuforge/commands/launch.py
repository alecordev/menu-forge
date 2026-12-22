"""Commands that start other programs: terminal, run with arguments, regsvr, exec."""

import dataclasses
import os
import re
import subprocess
import sys
from pathlib import Path

from menuforge.core import cmdline, programs, winapi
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
    # Never leave the search to Windows: it would look in the clicked folder first.
    # This also applies PATHEXT, so "code" finds code.cmd.
    argv = [programs.require(argv[0]), *argv[1:]]
    if Path(argv[0]).suffix.lower() in (".bat", ".cmd"):
        # Windows hands these to cmd.exe, where a folder called "a&b" would run "b".
        return start_line(cmdline.join(argv), cwd=cwd, admin=admin, wait=wait, flags=flags)
    if admin and not winapi.is_admin():
        winapi.run_elevated(argv[0], argv[1:], cwd)
        return 0
    try:
        process = subprocess.Popen(argv, cwd=cwd, creationflags=flags)
    except OSError as exc:
        raise OSError(exc.errno, f"cannot start {argv[0]}: {exc.strerror or exc}") from None
    return process.wait() if wait else 0


def start_line(
    line: str,
    *,
    cwd: str | None = None,
    keep: bool = False,
    admin: bool = False,
    wait: bool = False,
    flags: int = 0,
) -> int:
    """Run a line made with core.cmdline in cmd.exe, in ``cwd``. An empty one is just a prompt."""
    shell = programs.require("cmd.exe")
    admin = admin and not winapi.is_admin()
    if cwd and (admin or cwd.startswith("\\\\")):
        # An elevated program starts in System32 whatever it is told, and cmd.exe cannot start
        # in a network folder. So go there first; without that, do not run anything.
        line = f"pushd {cmdline.quote(cwd, internal=True)}" + (f" && ({line})" if line else "")
        cwd = winapi.system_folder()
    if len(line) > cmdline.LIMIT:
        raise OSError("too many items for one Command Prompt line; use {pathsfile} instead")
    tail = f'/S /{"K" if keep else "C"} "{line}"' if line else "/K"
    if admin:
        winapi.run_elevated(shell, tail, cwd)
        return 0
    process = subprocess.Popen(f'"{shell}" {tail}', executable=shell, cwd=cwd, creationflags=flags)
    return process.wait() if wait else 0


@dataclasses.dataclass(slots=True)
class TerminalOptions:
    shell: str = opt(
        "",
        choices=("", "auto", "wt", "pwsh", "powershell", "cmd"),
        help="Which terminal (default: the one in the settings)",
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
            shell = next((s for s in ("wt", "pwsh", "powershell") if programs.find(s)), "cmd")
        if shell == "wt":
            return ["wt.exe", "-d", folder.replace(";", "\\;")]  # ";" starts another command
        if shell in ("pwsh", "powershell"):
            # Said explicitly, because an elevated program starts in System32. PowerShell takes
            # typographic quotes for quotes too; doubled, each stands for itself.
            literal = re.sub("(['\u2018-\u201b])", r"\1\1", folder)
            go = f"Set-Location -LiteralPath '{literal}'"
            return [f"{shell}.exe", "-NoExit", "-NoLogo", "-Command", go]
        return ["cmd.exe"]

    def run(self, ctx: Context, opts: TerminalOptions) -> None:
        item = ctx.selection[0]
        folder = str(item if item.is_dir() else item.parent)
        argv = self.argv(opts.shell or ctx.settings.terminal, folder)

        def launch() -> None:
            if argv == ["cmd.exe"]:
                start_line("", cwd=folder, keep=True, admin=opts.admin, flags=_NEW_CONSOLE)
            else:
                start(argv, cwd=folder, admin=opts.admin, flags=_NEW_CONSOLE)

        ctx.fs.apply("open", folder, launch, argv[0])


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
    found = programs.find("py") or programs.find("python")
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
                code = start(argv, admin=True, wait=True)
                if code:
                    raise OSError(f"regsvr32 failed with exit code {code}")

            ctx.fs.apply("unregister" if opts.unregister else "register", library, register)


@dataclasses.dataclass(slots=True)
class ExecOptions:
    program: str = opt(help="Program to run (templates allowed)")
    args: list[str] | None = opt(None, help="Arguments; default is {paths}. See the README")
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
    shell: bool = opt(
        False, help="Run in Command Prompt: for dir, echo and the like, and for | > && as arguments"
    )
    keep_open: bool = opt(False, help="In a Command Prompt window that stays open afterwards")
    priority: str = opt("normal", choices=tuple(_PRIORITIES), help="Process priority")


def _existing(program: str) -> str:
    """The full path of a program, or the error that starting it would give."""
    found = programs.require(program)
    if os.path.isabs(found) and not os.path.lexists(found):
        raise FileNotFoundError(2, f"cannot start {program}: there is no such file")
    return found


class Exec(Command):
    name = "exec"
    title = "Run program"
    description = "Run any program on the selection; the building block for custom commands."
    group = "Launch"
    accepts = Accepts(background=True, min=0)
    Options = ExecOptions

    @staticmethod
    def _line(program: str, template: list[str], expander: Expander) -> str:
        """What the configuration says is a command; what is filled in is only ever data."""
        words, command = [], True  # command: the next word is the name of one
        for raw in [None, *template]:
            if raw in cmdline.OPERATORS:
                words.append(str(raw))
                command = raw in ("&", "&&", "|", "||")
                continue
            for word in [program] if raw is None else expander.expand_args([raw]):
                if command and word.lower() not in cmdline.INTERNAL:
                    word = programs.require(word)  # never one from the clicked folder
                words.append(cmdline.quote(word))
                command = False
        return " ".join(words)

    def run(self, ctx: Context, opts: ExecOptions) -> None:
        if not opts.program.strip():
            raise OptionError("exec: 'program' is required")
        flags = _PRIORITIES[opts.priority] | (_NO_WINDOW if opts.hidden else 0)
        template = ["{paths}"] if opts.args is None else opts.args
        shell = opts.shell or opts.keep_open
        if opts.keep_open:
            if opts.hidden:
                raise OptionError("exec: a window that stays open cannot be hidden as well")
            flags |= _NEW_CONSOLE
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
        asks = any(  # for a value only known once it runs
            marker in text
            for text in (opts.program, opts.cwd, *template)
            for marker in ("{input", "{openfile", "{savefile", "{pickfolder")
        )

        def one(selection: list[Path]) -> None:
            expander = Expander(selection, ctx.prompter, answers, plan_only=ctx.dry_run)
            try:
                program = expander.expand(opts.program)
                argv = [program, *expander.expand_args(template)]
                cwd = expander.expand(opts.cwd) if opts.cwd else None
                if cwd is None and selection:
                    cwd = str(expander.value("folder"))
                label: object = selection[0] if len(selection) == 1 else f"{len(selection)} item(s)"

                if ctx.dry_run and not asks:
                    try:
                        shown = (
                            self._line(program, template, expander)
                            if shell
                            else subprocess.list2cmdline([_existing(program), *argv[1:]])
                        )
                    except OSError as exc:
                        ctx.report.error("run", label, exc.strerror or str(exc))
                        return
                    ctx.report.add("run", label, shown, "planned")
                    return

                def launch() -> None:
                    if shell:
                        code = start_line(
                            self._line(program, template, expander),
                            cwd=cwd, keep=opts.keep_open, admin=opts.admin, wait=wait, flags=flags,
                        )  # fmt: skip
                    else:
                        code = start(argv, cwd=cwd, admin=opts.admin, wait=wait, flags=flags)
                    if code:
                        raise OSError(f"exit code {code}")

                ctx.fs.apply("run", label, launch, subprocess.list2cmdline(argv))
            finally:
                if wait:
                    expander.cleanup()

        if asks and not ctx.dry_run:
            # Prompts must not come from several worker threads at once.
            workers = 1
        else:
            workers = ctx.workers if opts.mode == "parallel" else 1
        try:
            for _ in pmap(one, batches, workers=workers, cancel=ctx.cancel):
                pass
        except OSError as exc:
            raise CommandError(f"exec: {exc}") from None
