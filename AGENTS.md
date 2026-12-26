# AGENTS.md

Guidance for every coding agent (and human) working in this repository. Read it
before changing anything. `CLAUDE.md` imports this file; keep the rules here, not there.

## What this project is

**MenuForge** is a file-management toolkit for Windows with two front ends over one engine:

- a CLI: `menuforge <command> [options] [paths...]`
- an Explorer context menu and "Send to" entries that run the same commands with small dialogs.

It covers the ground of classic context-menu utilities (batch rename, sync, find and
replace, split/join, checksums, shred, copy path, and so on) and is designed to be faster,
scriptable, configurable through one TOML file, and extensible through plugins.

It is an original implementation. Do not copy names, text, icons, file formats or UI from
any other product, and do not describe it as a clone of one.

### Deliberate non-goals

- **No COM shell extension / no DLL inside Explorer.** The menu is static registry verbs
  under `HKCU`. Consequence: on Windows 11 entries appear under *Show more options*
  (Shift+F10), not in the compact menu. Do not "fix" this by adding a native extension
  without the owner asking for it.
- **No required third-party runtime dependencies.** `pillow` and `cryptography` are
  optional extras, imported lazily inside the commands that need them. Do not reach for
  pandas/numpy for tabular work: `json-to-csv`/`csv-to-json` use the standard library on
  purpose (start-up time and the size of the stand-alone build).
- **No machine-wide changes.** Nothing needs administrator rights to install.

## Commands you will use

Use `uv` for everything. Never call `pip` or a bare `python` to manage the environment.

```
uv sync                                   # create/update .venv with dev tools
uv run python scripts/check.py            # everything below at once, and the smoke test
uv run pytest                             # unit tests (hermetic, a few seconds)
uv run pytest --cov                       # with coverage, including the windows; keep it above 95%
uv run pytest -m system                   # opt-in: real desktop session, see "Guardrails"
uv run ruff format .                      # format
uv run ruff check . --fix                 # lint
uv run mypy                               # type-check src/
uv run menuforge commands                 # run the CLI from the working tree
uv add <pkg> / uv add --dev <pkg>         # dependencies (ask before adding a runtime one)
```

Definition of done for any change: `scripts/check.py` passes (`ruff format`, `ruff check`, `mypy`,
`pytest` with coverage, `packaging/windows/smoke.py` against the source),
new behaviour covered by tests, and docs (`README.md`, `RUNBOOK.md`, `CHANGELOG.md`,
`default.toml` comments, this file) updated when behaviour or contracts changed.

## Layout

```
src/menuforge/
  cli.py                 CLI. Reserved words: commands help shell sendto hotkeys apps config undo doctor uninstall
  errors.py              MenuForgeError hierarchy (messages are shown to users verbatim)
  core/
    options.py           opt() + schema(): one declaration drives CLI flags, GUI form, config validation
    command.py           Command base class, Accepts
    context.py           Context, Report, FileOps (ctx.fs): the only way to mutate the file system
    registry.py          lazy command registry + plugin loading
    lock.py              locks between processes (named mutexes): settings, undo, sync folders
    cmdline.py           lines for cmd.exe in which data can never become a command
    programs.py          finds programs without looking in the current folder
    hotkey.py            "Ctrl+Alt+U" <-> the number a Windows shortcut stores
    ownership.py         access rules as text, and the record that lets `take-ownership` undo
    recycling.py         what the Recycle Bin of a drive accepts (reads the registry, never writes)
    walk.py              os.scandir traversal, Matcher (glob include/exclude)
    parallel.py          pmap(): bounded, lazy thread-pool map
    journal.py           undo journal, written while the run goes on
    template.py          {variable|filter} expansion for custom commands
    winapi.py            ALL ctypes / Win32 calls live here and nowhere else
    clipboard.py paths.py util.py
  config/
    model.py             strict TOML loader -> Config/Settings/MenuEntry/When
    edit.py              changes values in the user's TOML, line by line, and proves the result
    entries.py           the same for adding, changing, moving and deleting menu entries
    saved.py             copies of the settings files, and `config restore`
    default.toml         the default menu, kept short; also documents the config format
    full.toml            every command and examples, for `config init --full`
  commands/              one module per family; __init__.py is ONLY the lazy name table
  shell/
    registry.py          RegistryBackend protocol, WinRegistry (HKCU writes only), MemoryRegistry
    menu.py              build_plan() pure function -> registry keys; install/uninstall
    launcher.py          what Explorer runs; merges per-file processes into one selection
    backup.py            capture/save/restore of registry state; guarded() = backup + rollback
    shortcuts.py         .lnk files, all or nothing; used by sendto.py and hotkeys.py
    apps.py              other programs' menu commands
    control.py           what the settings window reads and saves (no window code)
    presets.py           from the short menu to the full one and back, keeping own entries
    share.py             export and import of entries; an imported file is untrusted data
    custom.py            making and changing entries for that window, on a draft of the file
    forget.py            the waiting process that clears a copied secret
    doctor.py            `doctor`: read-only checks, each with its fix
    explorer.py          Explorer's own settings: hidden files, extensions, drive icons
    removal.py           `uninstall`: finds and removes everything above, without the config
  ui/
    prompt.py            Prompter protocol, ConsolePrompter, NullPrompter
    lazy.py              LazyUI: loads Tk only when there is something to show
    settings.py          the settings window; its logic is in shell/control.py
    entry.py             the dialog for one entry; its logic is in shell/custom.py
    dialogs.py           the Test, Move to and Import windows
    tk.py                TkUI: generated option form, preview/report window, progress
packaging/windows/       PyInstaller spec, build script and smoke test for the stand-alone
                         build. Self-contained: src/ must never import from or depend on it
scripts/check.py         every check, side by side; the only thing to run before a commit
tests/                   pytest; conftest.py has the Runner and tree fixtures, fakes.py the FakeUI;
                         test_docs.py checks the documentation against the program;
                         test_regressions.py / test_review_findings.py / test_review_core.py hold
                         one test per fixed defect
```

## Core contracts (do not break these)

These are what make every command safe, previewable and testable. A change that
violates one is a bug even if tests pass.

1. **All file-system mutation goes through `ctx.fs`** (`move`, `copy`, `delete`, `mkdir`,
   `rmdir`, `write_bytes`, or `apply(action, path, fn)` for anything else). Never call
   `os.remove`, `shutil.*`, `Path.write_*`, `os.rename` and friends directly from a
   command's control flow; wrap them in a function handed to `ctx.fs.apply`.
   That single choke point provides dry-run, cancellation, per-item error capture and
   undo journalling.
2. **Dry run means zero side effects** and must plan exactly what the real run would
   do. No files, no clipboard writes, no processes started, no prompts. If a later step
   depends on an earlier one having happened, model it (see `delete-empty` tracking
   `removed`, `FileOps.reserve` tracking claimed names).
3. **One bad item never aborts the batch.** `ctx.fs.apply` turns `OSError` and
   `UnicodeError` into a report entry. Convert other per-item exceptions (library decode
   errors, etc.) to `OSError` inside the function you pass in, and do the fallible work
   (encoding, parsing) inside that function, not while building its arguments. Raise
   `OptionError`/`CommandError` only for problems with the request as a whole, and do it
   before the first mutation: validate every name, pattern and template up front.
4. **Never overwrite or delete silently.** Resolve destination conflicts with
   `ctx.fs.reserve(dst, policy)` (it also refuses a second write to a path already
   handed out in the same run, even under `overwrite`); the default policy of a new option must be
   non-destructive (`rename`, `skip` or `error`). Irreversible bulk actions call
   `ctx.confirm(...)`. Replace content through `util.temp_sibling` + `util.replace_file`
   (unique temp name, cleaned up on failure). Never delete on the evidence of a listing
   that had read errors (see `sync` mirror).
   **Never write to a destination directly.** Write to `util.temp_sibling`, then
   `ctx.fs.place(temp, dst)`: it replaces only what `reserve` allowed, so a file that appeared
   after the check survives, and a killed run never leaves half a file under a real name.
   Anything that decides first and acts later (`sync`, `dedupe`, `find-replace`) re-checks right
   before acting (`check=` on `copy`/`delete`, `util.check_unchanged`). Every bulk delete asks
   through `ctx.confirm`, and nothing is mirrored from an empty source. A question nobody
   confirmed sets `report.unconfirmed`, and the CLI must not exit with 0 then.
   A command that recycles calls `ctx.require_recycle_bin` first, and sends many items with one
   `ctx.fs.recycle([(path, check), ...])`: it refuses what the bin cannot take, because Windows
   would open a window and ask, which hangs a script.
5. **Everything the user should know goes in `ctx.report`**, not `print`. Structured
   results go in `ctx.report.data` (it becomes the `--json` output; treat keys as API).
6. **User interaction only via `ctx.prompter`; clipboard only via `ctx.clipboard`.**
   Commands must work with `NullPrompter` (non-interactive) and may run on a worker thread.
   A generated secret goes through `ctx.clipboard.set_secret` (no clipboard history, no cloud
   sync) and never into the report, an error message or a log. The one exception is `--print`, which
   the user types to get it on stdout; only commands with `printable` have it. It is cleared later only if its
   token is still on the clipboard, checked and emptied while the clipboard stays open.
7. **Options are a dataclass of `opt()` fields.** Supported types: `bool`, `int`, `float`,
   `str`, `Path`, `T | None`, `list[T]`. Give every option a `help`. Mark with
   `prompt=True` only the few options a user must supply in the GUI. Validate option
   combinations at the top of `run()` and raise `OptionError`.
8. **Set `destructive = True`** on any command that deletes, moves or rewrites user data
   (the GUI previews it first) and `informational = True` when the report is the result.
   Describe what the command needs with `Accepts(...)`; it drives menu visibility.
9. **`ctypes` only in `core/winapi.py`**, with explicit `argtypes`/`restype` for anything
   that takes or returns a handle or pointer. Functions there raise `UnsupportedError`
   off Windows.
10. **Registry access only through `RegistryBackend`.** Writes are `HKCU` only, and
    uninstall may delete only keys MenuForge owns (`MenuForge` / `MenuForge.*` under the
    target roots). `build_plan` stays a pure function.
    **Every registry mutation runs inside `shell.backup.guarded(...)`**: the prior state
    is captured with value types and saved (JSON + `.reg`) before the first write, the
    change is rolled back if it raises, and a failed backup means no change. A new place
    MenuForge writes to must be added to `backup._check_allowed`, to the README table
    "What MenuForge changes on your PC", and get a restore test. Send To changes copy
    the affected `.lnk` files first, are rolled back on failure, and never replace or remove
    a shortcut MenuForge did not create (the file itself is the proof, not the manifest).
    Anything new MenuForge writes to Windows must be recognisable as its own without the
    config, and be covered by `shell/removal.py` (`menuforge uninstall`).
    Cascade parents carry `MultiSelectModel = Player` (else Explorer hides the menu for
    more than 15 items) and `%` in the fixed part of a command line is doubled.
    **Everything that changes settings holds `lock.settings()`**, taken *before* reading the
    state it decides on (`guarded` takes it again; that is fine). Never hold it while waiting
    for the user. Do not add a global one-process limit: Explorer starts one process per item.
11. **The launcher's `collect` protocol is load-bearing.** Exclusive file creation is the
    only mutex used (rename is not exclusive on NTFS). The leader heartbeats its lock,
    releases only its own, claims each item through an exclusive `.claim` marker, and
    discards items older than its own click. Followers never load config or open windows.
    Do not "simplify" any of this without the multi-process test staying green.
12. **Menu entry ids are stable identifiers**, of submenus too (every one in the shipped files
    has one). They compare case-insensitively. The registry stores the id; the launcher
    resolves it against the current config at click time, and refuses an entry that is
    switched off. Never derive ids from position.
13. **Keep start-up cheap.** `commands/__init__.py` contains no imports. `shell/launcher.py`
    imports Tk, logging, config and command modules only after it has become the leader. Optional
    and heavy modules are imported inside functions.
14. **On-disk formats are versioned contracts**: the `MFENC1` encryption container, the
    `.mfsplit.json` manifest, the journal JSONL (`.live` while its run holds it open, and after
    a crash; `.jsonl` once finished), checksum lists (GNU `hash *name`), and
    registry backups (`backups/*.json`, `format: 1`), and
    ownership records (`ownership/*.jsonl`, `menuforge_ownership: 1`, only ever added to;
    `Records.tidy` deletes whole files, and only if `under` gives the same answers without them),
    the entry on/off state (`<config>.state.json`: `{"disabled": [refs]}`, written only by
    `config enable|disable` and what saves through `shell/control.py`). The user's TOML is changed only by the
    settings window, *Save as menu entry* (`control.save_preset`) and `config update`, only through `config/edit.py` and `config/entries.py`, and after
    `saved.keep` made a copy. That copy's `about.json` says which file it is of and what was
    installed, which `control.undo` needs. Exported entries start with `menuforge_entries = 1`.
    Nothing from an imported file may take effect without a click, or be added unseen.
    Do not change their meaning; add a new version instead.

## Adding a command

1. Add or extend a module in `src/menuforge/commands/`: an options dataclass and a
   `Command` subclass with `name` (kebab-case), `title`, `description`, `group`.
2. Register it in `BUILTINS` in `commands/__init__.py` (`"name": "module:Class"`).
3. Add it to `config/full.toml` (and to the short `default.toml`, identically, only if most people
   need it every day), and update `docs/menus.md`: `[[menu]]` for work on
   files, `[[quick]]` for small actions that need no selection (the test suite
   checks every built-in is reachable from the full menu, and that no submenu has more than
   16 entries).
4. Tests, at minimum: the happy path on a real temp tree; a dry run that asserts the tree
   is byte-for-byte unchanged and the report says `planned`; each conflict policy; invalid
   options; a failing item that does not stop the others.
5. Document it in the README command table.

Plugins follow the same contract from outside the tree (entry-point group
`menuforge.commands`, or files listed in `settings.plugin_paths`). A plugin may not
shadow a built-in name.

## Guardrails for agents

These protect the machine you are running on. This project's whole purpose is deleting,
moving and overwriting files; treat that accordingly.

- **Never run a MenuForge command, or any test, against real user files.** Use
  `tmp_path` / `tempfile` fixtures only. Never point a command at the repository, the
  home directory or a drive root "to try it".
- **Never change the developer's desktop state unless explicitly asked in the current
  conversation:** do not run `menuforge uninstall`, `menuforge shell install|uninstall`, `sendto
  sync`, `hotkeys sync|remove`, saving in the settings window, `apps disable|enable`, do not
  write the registry, the real clipboard, the Recycle Bin or the Send To folder. Use
  `MemoryRegistry`, `MemoryClipboard`, `NullPrompter` and monkeypatching instead. `menuforge
  shell plan` is safe: it only prints.
- **Tests that need a window or the clipboard** run in a subprocess on a desktop or window
  station of their own (`test_settings_window.py`, `test_windows_ui.py`, `test_quick.py`), so
  the developer never sees or loses anything.
- **Tests never reach the real Recycle Bin:** the autouse `recycle_bin` fixture replaces it. A test
  that starts a subprocess is not covered by it, so never recycle from one.
- **`-m system` tests are opt-in** and need the owner's go-ahead: they open windows,
  use the real clipboard, write a scratch key under `HKCU\Software` and recycle one file.
  The default `pytest` run must stay hermetic; never remove the `not system` default.
- **No broad shell deletes.** Do not run `rm -rf`, `Remove-Item -Recurse`, `del /s` or
  wildcard deletes to tidy up; let pytest and `tempfile` clean their own directories.
- **Every test runs with `MENUFORGE_HOME` pointed at a temp dir** (autouse fixture in
  `conftest.py`). Do not bypass it; set it yourself in any ad-hoc script.
- **Tests never lock, restart or change the PC:** `conftest.py` makes every such call in `winapi`
  and every program start of `commands/system.py` and `commands/access.py` fail; a test replaces
  the one it is about. Add new ones to that list. Test a check that refuses folders with
  stand-ins, never with the real ones.
- **Never launch real programs from tests** except the Python interpreter itself
  (`sys.executable`). No terminals, `regsvr32`, mail clients, elevation prompts.
- **Do not weaken a safety check to make a test pass** (confirmation, conflict policy,
  HKCU-only guard, "refuse destination inside source", plugin shadowing guard, the
  strict config loader). If a check is wrong, change it deliberately and say so.
- **Never start a program by a bare name.** Go through `launch.start` or `programs.require`:
  Windows looks in the current folder first, and that is the folder the user clicked. For the
  same reason the menu's `python -m` keeps its `-P`.
- **No `shell=True`, no string-built command lines.** Processes get an argv list. The one
  exception is `cmd.exe`, which takes a line: only `launch.start_line`, and only with
  `core/cmdline.py` quoting every word. Batch files go that way too, because Windows gives them
  to `cmd.exe`. Template values are data, never re-parsed as templates or shell syntax.
- **Secrets:** never log, report or echo passwords; never put them in `ctx.report`.
  Do not read `.env*` files.
- **Git:** do not commit, push, tag or rewrite history unless asked. Always use the
  environment's own git identity and credentials: never set or override the author or
  committer name or email (no `git config user.*`, `--author`, `-c user.*` or `GIT_AUTHOR_*`),
  and never add `Co-Authored-By` or other attribution lines, unless explicitly asked. Do not add
  dependencies, change the licence, or bump the version unless asked.
- When something is not verified (for example behaviour inside Explorer that only a
  manual test can show), say so plainly instead of implying it works.

## Engineering guidelines

**Python.** Target 3.12+. Full type hints (`mypy` runs with `disallow_untyped_defs`).
No `from __future__ import annotations` in modules that define option dataclasses
(the schema reads real annotations). Prefer plain functions and small classes; no
metaprogramming beyond the options schema.

**Errors.** User-facing failures derive from `MenuForgeError` and carry a message that
says what was wrong and what to do (`"sync: give a target folder with --to, or select two
folders"`). Never show a traceback for a user mistake; never swallow an unexpected
exception (the launcher logs it to `launcher.log` and shows a dialog).

**Performance.**
- Traverse with `walk.scan` / `walk.iter_files` (one `scandir` per folder, stat from the
  directory entry). Do not use `Path.rglob`/`os.walk` + `stat` in hot paths, and do not
  build `Path` objects per file unless you need them.
- I/O-bound per-file work goes through `pmap(fn, iterable, workers=ctx.workers,
  cancel=ctx.cancel)`. Pass generators; do not materialise file lists unless the
  algorithm needs the whole set (and say why in a comment when you do).
- Hash and copy in large chunks (`hashlib.file_digest`, `shutil.copy2`); never read a
  whole large file into memory without a size cap option.
- Anything shared between `pmap` workers must be thread-safe (`Report` and `FileOps`
  are; your own counters and dicts are not).

**Paths.** Resolve every `Path` option with `ctx.resolve()` (relative to `ctx.cwd`, never
the process directory, and free of `..`). Test containment with `util.is_within`, not
`in parents`. Validate user-typed names with `util.check_name`. Slice relative paths with
`util.relative_to` (drive roots end in a separator). Use `ctx.top_level()` when a folder
and items inside it may both be selected.

**Frozen build.** The same code must run from source and as a PyInstaller program
(`sys.frozen`): never assume `sys.executable` is Python (see `menu.launcher_argv`,
`launch.python_program`), read packaged data only through `importlib.resources`, and keep
user files out of the package. A command added to `BUILTINS` is picked up by the build
automatically; `packaging/windows/smoke.py` imports every command in the built program.

**Windows specifics.** Paths compare case-insensitively: use `os.path.normcase` for equality and
sets (not `casefold`, which equates names the file system keeps apart). Expect read-only files,
locked files (`PermissionError`), junctions and symlinks that must not be followed or
recursively deleted, `\\?\`-length paths, names that differ only by case, and arguments mangled
by the trailing-backslash-before-quote rule. Text files may be UTF-8 (with or without BOM),
UTF-16 or a legacy code page; preserve encoding, BOM and newline style when rewriting
(`util.read_text`, `detect_encoding`).

**Config.** The loader is strict on purpose: unknown keys and wrong types are errors
that name the location. When adding a setting or entry key, add it to the dataclass,
to `default.toml` and `full.toml` with a comment, and to the config tests.

**UI.** The GUI form is generated from the options schema; do not hand-build dialogs
per command. Tk objects are touched only on the Tk thread (`TkUI._call` marshals).

**Tests.** `pytest`, real temp directories rather than mocks of the file system, fakes
for the outside world (registry, clipboard, prompter, subprocess via `sys.executable`).
Assert on the resulting tree and on `ctx.report`, not on implementation details. Use
byte-exact fixtures (`write_bytes`) so sizes and hashes are stable across platforms.
Mark anything Windows-only with the `windows` skip marker. Keep the default suite fast
(seconds) and deterministic: no sleeps to "wait for" things, no network, no reliance on
file timestamps you did not set yourself.

**Docs and style.** Comments explain why, not what. Keep `default.toml` and `full.toml` runnable as
shipped. Line length 100, `ruff format` decides layout.
