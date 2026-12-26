"""Entry point Explorer invokes for a context-menu or Send To entry.

Explorer may start one process per selected item. ``collect`` turns that burst
into a single run: every process drops its paths into a spool folder, one of
them becomes the leader, waits until the burst has settled, and claims all
spooled paths. See the protocol notes on ``collect``.

Keep the import section of this module light: it is paid once per selected
item. Tk, logging and the command modules are imported only by the leader.
"""

import contextlib
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from menuforge.core import paths

if TYPE_CHECKING:
    import logging
    import threading

    from menuforge.config.model import Config, MenuEntry
    from menuforge.core.command import Command
    from menuforge.core.context import Context, Report
    from menuforge.core.options import OptionSpec
    from menuforge.ui.lazy import LazyUI
    from menuforge.ui.prompt import Prompter

_POLL = 0.025
# The leader touches its lock on every poll, so a lock this old has no owner.
_STALE_LOCK = 3.0
_MAX_WAIT = 30.0  # only reached if items keep arriving for this long
# Items published this long before the leader's own belong to an earlier click
# whose leader died. Running a command on them now would act on a selection the
# user is no longer looking at, so they are discarded.
_ORPHAN_AGE = 2.0
_LITTER_AGE = 120.0
_MAX_LOG = 1_000_000
_DEFAULT_DEBOUNCE = 0.15


def _log() -> "logging.Logger":
    import logging

    return logging.getLogger("menuforge.launcher")


def _open_log(state: Path) -> None:
    """Send what is logged to launcher.log, from now on."""
    import logging

    log = _log()
    if log.handlers:
        return
    state.mkdir(parents=True, exist_ok=True)
    _trim_log(state / "launcher.log")
    handler = logging.FileHandler(state / "launcher.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(process)d %(levelname)s %(message)s"))
    log.addHandler(handler)


def _close_log() -> None:
    if "logging" in sys.modules:
        for handler in list(_log().handlers):
            _log().removeHandler(handler)
            handler.close()


class _Arguments:
    """What our own registry keys and shortcuts pass. By hand: argparse takes longer to load
    than everything else a follower does."""

    def __init__(self, argv: list[str]) -> None:
        self.entry, self.target = "", "files"
        self.config: Path | None = None
        self.paths: list[str] = []
        rest = iter(argv)
        for word in rest:
            if word not in ("--entry", "--target", "--config"):
                if word.startswith("--"):
                    raise ValueError(f"unknown option {word}")
                self.paths.append(word)
                continue
            value = next(rest, "")
            if not value:
                raise ValueError(f"{word} needs a value")
            if word == "--config":
                self.config = Path(value)
            else:
                setattr(self, word[2:], value)
        if not self.entry:
            raise ValueError("--entry is missing")


def _exclusive(path: Path, content: str = "") -> bool:
    """Create ``path`` only if it does not exist. The one truly atomic step we rely on."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except PermissionError:
        return False  # Windows reports a file that is mid-deletion this way
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    return True


def _age(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def _acquire(lock: Path, token: str) -> bool:
    """Become the leader, taking over from a dead one if necessary."""
    if _exclusive(lock, token):
        return True
    age = _age(lock)
    if age is None or age <= _STALE_LOCK:
        return False  # a live leader exists (or just finished)
    # Only one process may remove a dead leader's lock: two removers could delete
    # each other's fresh locks. The takeover file is that permission.
    takeover = lock.with_suffix(".takeover")
    if not _exclusive(takeover):
        stuck = _age(takeover)
        if stuck is not None and stuck > _STALE_LOCK:
            with contextlib.suppress(OSError):
                takeover.unlink()  # its owner died too; the next click will get through
        return False
    try:
        age = _age(lock)
        if age is not None and age <= _STALE_LOCK:
            return False  # somebody else revived it meanwhile
        with contextlib.suppress(OSError):
            lock.unlink()
        return _exclusive(lock, token)
    finally:
        with contextlib.suppress(OSError):
            takeover.unlink()


def _stamp_of(item: Path) -> int:
    """Publication time (ns) encoded in an item's name, or 0."""
    try:
        return int(item.stem.rpartition("@")[2].split("-")[0])
    except ValueError:
        return 0


def _sweep(spool: Path) -> None:
    """Remove files left behind by processes that died mid-protocol."""
    for path in spool.iterdir():
        if path.suffix in (".tmp", ".claim", ".item", ".takeover"):
            age = _age(path)
            if age is not None and age > _LITTER_AGE:
                with contextlib.suppress(OSError):
                    path.unlink()


def collect(
    entry_id: str,
    items: list[str],
    debounce: float | Callable[[], float],
    spool: Path | None = None,
) -> list[str] | None:
    """Merge the selections of concurrently started launcher processes.

    Returns the full selection if this process is the leader, else None.
    ``debounce`` may be a callable; only the leader calls it (followers must stay
    cheap and silent, so they never load the configuration).

    Protocol:
      1. Write our paths to a private file, then rename it to ``<entry>@<ns>-<pid>.item``.
      2. Try to create ``<entry>.lock`` exclusively. Failing means a leader
         exists; because our item was published *before* that attempt and the
         leader only reads items *after* releasing the lock, it will see ours.
      3. The leader keeps the lock fresh while it waits until no new item has
         appeared for ``debounce`` seconds, then releases it and claims the items.
      4. An item is claimed by exclusively creating ``<item>.claim``. Renaming is
         NOT a mutex on NTFS (two processes can both "succeed"), exclusive
         creation is. So even if two leaders ever overlap, each path is delivered
         to exactly one of them.
    """
    spool = spool or paths.state_dir() / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    # Entry ids are compared case-insensitively by the config loader, and so are
    # file names here: one spelling per entry.
    entry_id = entry_id.lower()
    born = time.time_ns()
    stamp = f"{born}-{os.getpid()}"
    private = spool / f"{entry_id}@{stamp}.tmp"
    private.write_text("\n".join(items), "utf-8")
    private.rename(spool / f"{entry_id}@{stamp}.item")

    lock = spool / f"{entry_id}.lock"
    if not _acquire(lock, stamp):
        return None

    try:
        wait = debounce() if callable(debounce) else debounce
        started = quiet_since = time.monotonic()
        seen = -1
        while True:
            count = sum(1 for _ in spool.glob(f"{entry_id}@*.item"))
            now = time.monotonic()
            if count != seen:
                seen, quiet_since = count, now
            if now - quiet_since >= wait or now - started >= _MAX_WAIT:
                break
            with contextlib.suppress(OSError):
                os.utime(lock)  # heartbeat: tells followers the leader is alive
            time.sleep(_POLL)
    finally:
        # Release only our own lock; after a takeover it may be someone else's.
        with contextlib.suppress(OSError):
            if lock.read_text("utf-8") == stamp:
                lock.unlink()

    selection: dict[str, None] = {}
    oldest = born - int(_ORPHAN_AGE * 1e9)
    for item in sorted(spool.glob(f"{entry_id}@*.item")):
        marker = item.with_suffix(".claim")
        if not _exclusive(marker):
            continue  # another leader owns this one
        try:
            lines = item.read_text("utf-8").splitlines()
            item.unlink()
        except OSError:
            continue  # already consumed by the owner of an earlier claim
        finally:
            with contextlib.suppress(OSError):
                marker.unlink()
        if _stamp_of(item) < oldest:
            _log().warning("discarded %d path(s) left over from an earlier click", len(lines))
            continue
        for line in lines:
            if line:
                selection.setdefault(line)
    with contextlib.suppress(OSError):
        _sweep(spool)
    return list(selection) or None


def clean_paths(raw: list[str]) -> list[str]:
    r"""Undo the damage Windows argument parsing does to quoted paths.

    Explorer substitutes ``"%1"``. For a drive root that is ``"C:\"``, and the C
    runtime reads the backslash-quote as an escaped quote, delivering ``C:"``.
    """
    cleaned = []
    for path in raw:
        if path.endswith('"'):
            path = path[:-1] + "\\"
        if path:
            cleaned.append(path)
    return cleaned


def prepare(entry: "MenuEntry") -> "tuple[type[Command], dict[str, Any], list[OptionSpec]]":
    """The command of an entry, its preset options, and the ones to ask for."""
    from menuforge.core.options import schema
    from menuforge.core.registry import registry

    cls = registry.get(entry.command)
    raw: dict[str, Any] = {k.replace("-", "_"): v for k, v in entry.options.items()}
    forced = {name.replace("-", "_") for name in entry.ask}
    asked = [s for s in schema(cls.Options) if s.name in forced or (s.prompt and s.name not in raw)]
    return cls, raw, asked


def make_context(
    config: "Config",
    cls: "type[Command]",
    selection: list[Path],
    ui: "Prompter",
    cancel: "threading.Event",
    *,
    dry_run: bool,
    approved: bool = False,
) -> "Context":
    from menuforge.core.context import Context, make_journal

    return Context(
        selection=selection,
        cwd=selection[0].parent if selection else Path.cwd(),
        dry_run=dry_run,
        # Approving the preview is the confirmation; do not ask a second time.
        assume_yes=approved,
        settings=config.settings,
        prompter=ui,
        journal=make_journal(config.settings, cls.name, dry_run),
        config_path=config.source,
        cancel=cancel,
    )


def run_entry(config: "Config", entry: "MenuEntry", selection: list[str], ui: "LazyUI") -> None:
    """Ask for missing options, preview if destructive, run, and show the outcome."""
    import threading

    from menuforge.core.options import build
    from menuforge.core.registry import registry
    from menuforge.errors import Cancelled, OptionError

    registry.load_plugins(config.settings.plugin_paths)
    cls, raw, asked = prepare(entry)
    title = (entry.title or cls.title).rstrip(". ")
    paths_selected = [Path(p) for p in selection]
    command = cls()

    def execute(opts: Any, dry_run: bool, approved: bool = False) -> "Report":
        cancel = threading.Event()
        ctx = make_context(
            config, cls, paths_selected, ui, cancel, dry_run=dry_run, approved=approved
        )
        ui.run_with_progress(title, lambda: command.execute(ctx, opts), cancel, ctx.report)
        return ctx.report

    preview = cls.destructive and config.settings.preview_destructive
    if entry.preview is not None:
        preview = entry.preview

    def save(name: str, answers: dict[str, Any]) -> str:
        from menuforge.shell import control
        from menuforge.shell.registry import WinRegistry

        return control.save_preset(config.source, entry, name, raw | answers, WinRegistry())

    keepable = any(not spec.secret for spec in asked)  # a password is never saved
    while True:
        if asked:
            answers = ui.form(title, asked, raw, save=save if keepable else None)
            if answers is None:
                return
            raw.update(answers)
        try:
            # Commands validate option values before touching anything, so an
            # OptionError here means nothing happened and asking again is safe.
            opts = build(cls.Options, raw)
            if preview:
                planned = execute(opts, dry_run=True)
                if not planned.entries:
                    ui.message(title, "Nothing to do.")
                    return
                if not ui.show_report(f"Preview: {title}", planned, ask_apply=True):
                    return
            report = execute(opts, dry_run=False, approved=preview)
            break
        except OptionError as exc:
            if not asked:
                raise
            ui.message(title, str(exc), error=True)
        except Cancelled:
            return
    if report.failed or cls.informational or (config.settings.show_summary and report.entries):
        ui.show_report(title, report)


def _trim_log(path: Path) -> None:
    """Start a new log when it is large, keeping one old one.

    Not logging's RotatingFileHandler: several launchers have the file open at a time, and
    then it cannot be renamed. That is fine here, a later click does it.
    """
    with contextlib.suppress(OSError):
        if path.stat().st_size > _MAX_LOG:
            os.replace(path, path.with_name(path.name + ".1"))


def make_ui() -> "LazyUI":
    """Create the GUI. Separate so the import stays lazy and tests can substitute a fake."""
    from menuforge.ui.lazy import LazyUI

    return LazyUI()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--forget"]:  # not a click: the process that clears a copied secret
        from menuforge.shell import forget

        forget.run(argv[1], float(argv[2]))
        return 0
    if argv == ["--help"]:
        if sys.stdout is not None:
            print("menuforge-launcher --entry ID [--target WHERE] [--config FILE] [PATH ...]")
        return 0
    try:
        args = _Arguments(argv)
    except ValueError as exc:
        if sys.stderr is not None:  # there is none when Explorer starts us
            print(f"menuforge-launcher: {exc}", file=sys.stderr)
        return 2
    state = paths.state_dir()
    ui: LazyUI | None = None

    def show_error(title: str, text: str) -> None:
        nonlocal ui
        try:
            if ui is None:
                ui = make_ui()
            ui.message(title, text, error=True)
        except Exception:
            _log().exception("could not show the error dialog: %s", text)

    try:
        from menuforge.config.model import load
        from menuforge.errors import MenuForgeError

        try:
            received = clean_paths(args.paths)
            loaded: list[Config] = []
            failure: list[MenuForgeError] = []

            def settle_time() -> float:
                # Called by the leader only.
                _open_log(state)
                # A broken config must produce one dialog,
                # not one per selected item, so the burst is still collected first.
                try:
                    loaded.append(load(args.config))
                except MenuForgeError as exc:
                    failure.append(exc)
                    return _DEFAULT_DEBOUNCE
                return max(loaded[0].settings.debounce_ms, 0) / 1000

            if args.target in ("sendto", "background", "hotkey", "computer"):
                # One process with everything in it: no other files are coming, so do not wait.
                settle_time()
                selection: list[str] | None = received
            else:
                selection = collect(args.entry, received, settle_time)
            if not selection and args.target not in ("hotkey", "computer"):  # these select nothing
                return 0
            if failure:
                raise failure[0]
            config = loaded[0]

            ui = make_ui()
            entry = config.find(args.entry)
            if entry is None:
                raise MenuForgeError(
                    f"Menu entry '{args.entry}' is no longer in the configuration.\n\n"
                    "Run 'menuforge shell install' to refresh the context menu."
                )
            if not config.shown(entry):
                # The menu in Explorer may be older than the switch: off means off.
                raise MenuForgeError(
                    f"'{entry.title or entry.id}' is switched off in the configuration, so "
                    "nothing was done.\n\nRun 'menuforge shell install' (or 'sendto sync') to "
                    "remove it from the menu ('hotkeys sync' for its keys), or "
                    "switch it on again with 'menuforge config enable'."
                )
            run_entry(config, entry, selection or [], ui)
            return 0
        except MenuForgeError as exc:
            _log().warning("%s: %s", args.entry, exc)
            show_error("Error", str(exc))
            return 1
    except Exception as exc:
        with contextlib.suppress(OSError):  # the dialog must come even if there can be no log
            _open_log(state)
        _log().exception("launcher failed for entry %s", args.entry)
        show_error("Unexpected error", f"{exc!r}\n\nDetails: {state / 'launcher.log'}")
        return 1
    finally:
        if ui is not None:
            with contextlib.suppress(Exception):
                ui.close()
        _close_log()


if __name__ == "__main__":
    sys.exit(main())
