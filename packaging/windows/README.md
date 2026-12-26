# Stand-alone Windows build

Everything needed to turn MenuForge into programs that run on a PC without Python lives
in this folder. Nothing here is used when MenuForge runs from source, and nothing in
`src/` knows about PyInstaller. The three ways to run it stay equivalent:

| How | Command | Needs |
|---|---|---|
| From source | `uv run menuforge ...` | uv |
| Installed | `uv tool install .` then `menuforge ...` | uv, Python |
| Stand-alone | `menuforge.exe ...` | nothing |

## Build

From any folder, in PowerShell:

```powershell
packaging\windows\build.ps1              # folder build with everything (recommended)
packaging\windows\build.ps1 -OneFile     # two single-file programs
packaging\windows\build.ps1 -Lean        # without Pillow + cryptography (no convert-image, encrypt, decrypt)
packaging\windows\build.ps1 -Small       # -Lean and without OpenSSL: smallest, slower checksums
```

The script fetches PyInstaller through uv for that one run (`uv run --with pyinstaller`), so
PyInstaller is never added to `pyproject.toml`. The first build with a Python version also
downloads that version's licence from Python's GitHub repository, to include it. It builds from
`menuforge.spec`, then runs `smoke.py`, which drives the built program through real commands
inside a temporary folder. Output goes to `dist\`, intermediate files to `build\`; git ignores
both. A folder build and a `-OneFile` build can sit side by side in `dist\`; each run replaces
only its own kind, so rebuild both if you use both. They also use separate `build\` folders.

| File | Purpose |
|---|---|
| `menuforge.spec` | The whole PyInstaller configuration, with the reason for each choice |
| `entry.py` | Start-up script: picks the CLI or the launcher from the program's file name |
| `build.ps1` | Runs PyInstaller with the right switches, then the smoke test |
| `smoke.py` | Checks a built `menuforge.exe` (`python smoke.py path\to\menuforge.exe`), or the source (`--source`) |
| [`CHECKLIST.md`](CHECKLIST.md) | What only a person can check: ten minutes of clicking in Explorer |

## What you get

Measured on the development machine (Windows 10, Python 3.14, PyInstaller 6.22).
Start-up is the median of seven runs; expect it to vary by a few hundredths of a second:

| Build | Size | Files | Start-up (`--version`) |
|---|---|---|---|
| Folder (default) | 45.4 MB | 248 | 0.11 s |
| Folder, `-Lean` | 30.3 MB | 224 | not measured |
| Folder, `-Small` | 22.7 MB | 222 | not measured |
| `-OneFile` | 17.2 MB per program | 2 | not measured |
| `-OneFile -Lean` | 11.5 MB per program | 2 | 1.00 s |
| From source, for comparison | | | 0.17 s |

**Size on disk is not what gets loaded.** The folder build is already split into about
240 pieces, and Windows and Python load each one only when it is first needed: a command
loads its own module, and Pillow, cryptography, Tk and OpenSSL are read from disk only by
the commands that use them. That is why the 45 MB build starts as fast as the 30 MB one
(`copy-path --help`, `convert-image --help` and `encrypt --help` all take about 0.2 s).

**Two programs, always.** Windows decides when a program starts whether it gets a console
window, so one `.exe` cannot be both a command-line tool and a silent menu handler.
`menuforge.exe` is the CLI; `menuforgew.exe` is what Explorer runs (no console flash).
They must stay in the same folder. `menuforge.exe` alone is enough if you only want the
command line; `shell install` then stops with a message that says what is missing.

**Use the folder build for the context menu.** A single-file program unpacks itself to a
temporary folder every time it starts. Explorer starts one launcher per selected file, so
that cost is paid once per file: about nine times the start-up work for every selection.
The single-file build is right for carrying the CLI on a USB stick; the folder build is
right for daily use. Zip the folder to distribute it.

**Licences.** The folder `_internal\licenses` holds the licences of MenuForge and of what is built
in: Python with its libraries, Pillow, cryptography and cffi. Leave it there when you pass the folder on,
and add a copy when you pass on the single-file programs.

## Installing the result

1. Copy `dist\menuforge\` somewhere permanent, for example `%LOCALAPPDATA%\Programs\MenuForge`.
   The registry entries point at `menuforgew.exe` by full path, so decide the location first.
2. Optionally add that folder to `PATH`.
3. `menuforge.exe shell install`.

After moving or updating the folder, run `menuforge.exe shell install` again
(`shell status` says when the menu no longer matches). To remove everything:
`menuforge.exe uninstall` (menus, shortcuts and off-switches; `--dry-run` lists them
first), then delete the folder. Do it in that order: once the program is gone, its menu
entries stay behind and do nothing.

## Configuration stays outside the program

Nothing user-specific is compiled in. The program contains only the read-only
default menu (`default.toml`), used when you have no config file, and the full one (`full.toml`).

| What | Where | Override |
|---|---|---|
| Config file `menuforge.toml`, on/off state | `%APPDATA%\menuforge\` | `MENUFORGE_CONFIG_DIR`, `--config PATH` |
| Undo journal, registry backups, `launcher.log` | `%LOCALAPPDATA%\menuforge\` | `MENUFORGE_STATE_DIR` |
| Both, in one folder (portable use) | | `MENUFORGE_HOME` |
| Plugins (`.py` files) | wherever `settings.plugin_paths` says | |

A stand-alone build and a source checkout on the same PC share these files, so you can
switch between them without losing settings.

Plugins from `plugin_paths` work in the stand-alone build, but they can import only
MenuForge and the standard-library modules that were bundled. Plugins installed as Python
packages (entry points) need the source or installed form.

## Size and reliability choices

These are deliberate; change them in `menuforge.spec` if your needs differ.

- **No UPX.** Compressed executables are the most common cause of antivirus false
  positives with PyInstaller, start more slowly, and occasionally corrupt DLLs.
- **Trimmed by exclusion, not by guesswork.** Standard-library areas MenuForge never
  imports (asyncio, multiprocessing, unittest, sqlite3, ssl, ...) are excluded, along with
  Tcl/Tk time-zone tables, translations and demos. Every command module is imported by
  the smoke test, so a wrong exclusion fails the build rather than a user's click.
- **OpenSSL is kept by default** (8 MB). `hashlib` uses it for hardware-accelerated SHA;
  without it results are identical but `checksum` and `dedupe` are slower. `-Small` drops it.
- **Pillow and cryptography are included by default**, because the full menu offers
  image conversion and encryption. `-Lean` leaves them out (15 MB smaller); those three
  commands then stop with a message naming the missing package.
- **Pillow's AVIF codec is left out** (7.5 MB): `.avif` images are the only loss.
- **No pandas or numpy.** JSON/CSV conversion uses the standard library. pandas would add
  tens of megabytes to the build and a slow import to every start, for no gain in what
  these commands do.
- **Asserts are compiled out, docstrings are kept** (`optimize=1`); help texts come from
  docstrings.
- **Version information is embedded** in both programs from `menuforge.__version__`.

## What this build does not give you

- **It is not signed.** Windows SmartScreen will warn the first time an unsigned program
  downloaded from the internet is run, and some antivirus products flag any PyInstaller program.
  If you distribute it, sign both `.exe` files with your own certificate, e.g. `signtool sign
  /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a menuforge.exe menuforgew.exe`.
- **It is not an installer.** There is no Start-menu entry and no "Apps & features" entry;
  it is a folder you copy and a menu you install with one command.
- **It is specific** to the Windows architecture and Python version it was built with
  (64-bit here). Rebuild after changing either, and after every MenuForge update.
- **Verified here:** the four variants in the table above build and pass `smoke.py` (CLI commands on
  temporary files, the bundled default config, that the menu plan points at `menuforgew.exe`, that
  `uninstall --dry-run` can read the real registry, that the licences are in the folder, and with
  Pillow and cryptography also image conversion and an encrypt/decrypt round trip).
  **Not verified:** `menuforgew.exe` started by Explorer or by a keyboard shortcut, windows of the
  built program other than the settings window, and the Recycle Bin in the built form. Check those
  by hand with [CHECKLIST.md](CHECKLIST.md).
