# MenuForge runbook

Step-by-step commands for setting up, running, configuring, and for choosing between a
trial that leaves nothing behind and a permanent install. Background and the full command
list are in [README.md](README.md).

Every command below is written as `menuforge ...`. Use whichever form matches how you run it:

| You have | Type |
|---|---|
| The source folder and uv | `uv run menuforge ...` (from the project folder) |
| Installed it with uv (section 1) | `menuforge ...` or `mf ...` |
| The stand-alone build | `menuforge.exe ...` (from its folder, or with that folder on `PATH`) |

## Which mode do I want?

| Goal | Section | What changes on the PC |
|---|---|---|
| See what a command would do | 2, `--dry-run` | nothing |
| Use the commands from a terminal | 2 | only the files you point it at |
| Try it without touching my settings | 4a | nothing outside one folder you choose |
| See the Explorer menu once, then have it gone | 4b | registry, put back when you press Enter |
| Keep the Explorer menu | 5 | registry (per user), backed up, reversible |
| Remove everything | 7 | |

## 1. Set up

Needs Windows 10 or 11. From source you also need [uv](https://docs.astral.sh/uv/); it
fetches a suitable Python (3.12 or later) by itself.

**Run from the source folder (nothing installed):**

```powershell
cd path\to\menuforge            # the folder with pyproject.toml
uv sync                       # once: creates .venv
uv run menuforge --version
```

**Install the command for your user:**

```powershell
uv tool install ".[all]"      # with image conversion and encryption
uv tool install .             # without them
menuforge --version
```

`uv tool uninstall menuforge` removes it again.

**Stand-alone programs (no Python on the target PC):** build once with
`packaging\windows\build.ps1`, copy `packaging\windows\dist\menuforge\` to where it should live,
and run `menuforge.exe` from there. Details:
[packaging/windows/README.md](packaging/windows/README.md).

Setting up changes nothing in Explorer. The context menu appears only after section 4b or 5.

## 2. Run commands

```powershell
menuforge commands                      # every command, grouped
menuforge help zip                      # options of one command
menuforge <command> [options] <files and folders>
```

Examples:

```powershell
menuforge copy-path report.docx                         # full path to the clipboard
menuforge copy-path report.docx --format parent         # folder path, without the file name
menuforge zip Photos notes.txt --name backup            # backup.zip
menuforge gzip big.log                                  # big.log.gz
menuforge extract backup.zip
menuforge split video.mkv --size 700MB                  # video.mkv.001, .002, ... + manifest
menuforge join video.mkv.001
menuforge json-to-csv data.json
menuforge csv-to-json data.csv --nested
menuforge rename *.jpg --rules "prefix:2026_" --dry-run
```

Options every command accepts:

| Option | Effect |
|---|---|
| `-n`, `--dry-run` | Show what would happen. Changes no file, clipboard or setting |
| `-y`, `--yes` | Do not ask for confirmation |
| `--json` | Machine-readable result |
| `-q`, `--quiet` | Print only problems |
| `--config PATH` | Use this config file for this one run |

Exit codes: `0` done, `1` some items failed, `2` bad options or configuration, or a deletion that
needed `--yes` in a script, `130` cancelled.

`menuforge undo` reverts the last batch of renames and moves (`undo --dry-run` shows it
first). This also works for a run that was interrupted. It does not bring back deleted or
overwritten files; look for those in the Recycle Bin, where `delete-pattern` puts them.

## 3. Configure

MenuForge works without a config file; it then uses its built-in default
menu, which is short. The full menu has every command: [docs/menus.md](docs/menus.md).

```powershell
menuforge config path         # where the file is (or would be)
menuforge config init         # write the commented default there
menuforge config init --full  # or the full menu, with examples (--force replaces your file)
menuforge config update       # after an update: list entries your file lacks; name them to add them
menuforge config edit         # open it in your editor
menuforge config validate     # check it; always do this after editing
menuforge config show         # the menu as MenuForge understands it
```

The file is TOML. `[settings]` holds options such as `menu_title`; each `[[menu]]` block is
an entry, a submenu (`items`) or a separator. The comments in the file document every key.

**Switch entries on and off without editing the file:**

```powershell
menuforge config list                   # every entry and submenu, with its reference and on/OFF
menuforge config disable zip            # one entry, by id
menuforge config disable "@copy-as"     # a whole submenu, by @id (quote it in PowerShell)
menuforge config enable zip
```

These write only `menuforge.state.json` next to the config file. If the Explorer menu is
installed, run `menuforge shell install` afterwards so Explorer shows the change. Until then a
click on a switched-off entry only shows a message; it does not run.

Config changes affect the CLI at once. They reach the Explorer menu's *layout* (titles,
order, which entries exist) only after `menuforge shell install`; option presets of an
existing entry apply on the next click without reinstalling.

The second menu, **MenuForge Quick** (UUID, secrets, password, timestamp), comes from the
`[[quick]]` blocks. Keyboard shortcuts are the `[hotkeys]` lines: `menuforge hotkeys sync` sets them
up and `menuforge hotkeys remove` removes them.

**Jobs for Windows itself** are in the full menu, in **MenuForge Quick**: the submenus *Windows*, *Windows tools* and
*Power*. In a terminal, for example:

```powershell
menuforge windows-tool --tool services
menuforge clean-temp --dry-run
menuforge explorer-view --what extensions --set show
menuforge block-access secret.txt               # and back: --unblock
menuforge shell restore                         # takes back the last explorer-view or drive icon
```

[docs/easy-context-menu.md](docs/easy-context-menu.md) says which blocks to copy to a file you
already have, and how to have them on This PC.

All of this, choosing the full or the short menu, and adding entries of your own, can also be done in a window: `menuforge settings`, or
**MenuForge Quick > Settings...**. *Undo last save...* in it goes back completely;
`menuforge config restore` restores only the files.

## 4. Temporary use: nothing permanent

### 4a. A sandbox for settings and state

Point `MENUFORGE_HOME` at a scratch folder. Config, on/off switches, undo journal, logs and
backups then live there and your real ones are never read or written:

```powershell
$env:MENUFORGE_HOME = "$env:TEMP\menuforge-trial"   # this terminal window only
menuforge config init --full
menuforge config disable shred
menuforge zip C:\some\test\folder --dry-run
```

Close the terminal (or `Remove-Item Env:MENUFORGE_HOME`) and MenuForge is back on your real
settings. Delete the scratch folder whenever you like.

For a single run with a different config, without the variable: `menuforge <command> --config
trial.toml ...`.

This sandbox covers MenuForge's own files. Commands still act on the files you name, so
use `--dry-run` or test copies. It does not sandbox the registry: for that, see 4b.

### 4b. The Explorer menu, for one session

```powershell
menuforge shell try
```

This installs the context menu, tells you it is live, and waits. Right-click things in
Explorer for as long as you like (Windows 11: *Show more options*, or Shift+F10). Press
Enter in the terminal and the registry is put back exactly as it was before: no menu if
there was none, your previous menu if there was one.

- To try a different menu than your real one: `menuforge shell try --config trial.toml`.
- Ctrl+C ends the trial the same way as Enter.
- If the terminal window is closed or the PC is switched off while it waits, the menu
  stays. Nothing is lost: `menuforge shell restore` removes it, and the trial prints the
  exact command when it starts.
- What you do *with* the menu during the trial is real. Deleting a file through it
  deletes the file.
- Clicks during the trial use your real settings folders (Explorer does not see a
  `MENUFORGE_HOME` set in a terminal), unless you passed `--config`.

To look without installing anything at all, `menuforge shell plan` prints every registry
key the install would write.

## 5. Permanent use: the Explorer menu

```powershell
menuforge config validate
menuforge shell install       # per user, no administrator rights
menuforge shell status        # what is installed, and whether it still matches the config
```

It stays until you remove it, across restarts and sign-outs. Run `shell install` again
after changing the menu layout, after `config enable/disable`, and after moving or
updating the program (the menu stores the program's full path).

Before relying on a new build, spend ten minutes on the
[manual check](packaging/windows/CHECKLIST.md): it covers what the tests cannot.

To use a config file kept somewhere else permanently: `menuforge shell install --config
D:\my\menu.toml`. That path is stored in the menu, so clicks use that file.

"Send to" entries (`[[sendto]]` blocks in the config) are separate: `menuforge sendto sync`.

## 6. Undo a change to the menu

Every change to the registry is saved first.

```powershell
menuforge shell restore                 # back to before the most recent change
menuforge shell restore                 # ...and again to undo that restore
menuforge shell backups                 # list them, newest first
menuforge shell restore 20261221-1937   # a specific one, by the start of its name
```

Each backup also has a `.reg` file beside it in `%LOCALAPPDATA%\menuforge\backups\`.
Double-clicking that file restores the same state without MenuForge.

## 7. Remove everything

```powershell
menuforge uninstall --dry-run           # list what would be removed
menuforge uninstall                     # asks first; --yes skips the question
```

This removes the context menus, the "Send to" entries and keyboard shortcuts MenuForge created, and
the off-switches it set on other programs' commands. It works even if the config file is broken.
Off-switches set by you or another tool stay.

`menuforge shell restore` brings the menu and off-switches back; `menuforge sendto sync` and
`menuforge hotkeys sync` create the shortcuts again.

Then delete, if you want no trace:

| What | Where |
|---|---|
| Config and on/off state | `%APPDATA%\menuforge\` |
| Undo journal, backups, log | `%LOCALAPPDATA%\menuforge\` |
| The program | `uv tool uninstall menuforge`, or delete the stand-alone folder |

Run `menuforge uninstall` before deleting the program. If the program is already gone, import
the newest `.reg` backup from before the install, or delete the `MenuForge` and `MenuForge.*`
keys under `HKCU\Software\Classes\*\shell`, `...\Directory\shell`,
`...\Directory\Background\shell` and `...\Drive\shell`, and the folder *MenuForge Quick* in the
Start menu.

## 8. When something looks wrong

Start with `menuforge doctor`: it checks everything below that can be checked, changes nothing,
and names the command that fixes each problem. Add a folder (`menuforge doctor D:\Photos`) to
look there for files left by an interrupted run.

| Symptom | Check |
|---|---|
| "another MenuForge is changing settings" | Another window is installing, restoring or switching entries. Wait and try again |
| "another sync is using ..." | A sync of the same or an overlapping folder is running. Let it finish |
| "nothing to mirror in ..." | The source is empty: check that the drive or network share is connected |
| A script stops with exit code 2 at a deletion | Bulk deletes ask first: add `--yes` |
| "no Recycle Bin here" | A network folder, a USB stick, or the bin is switched off in Windows. Add `--no-recycle`, or untick *recycle* in the dialog, to delete permanently |
| "kept: too large for it" | The item is larger than that drive's Recycle Bin. Make the bin larger (right-click it, *Properties*) or use `--no-recycle` |
| A submenu you switched off is back | It was renamed. Switch it off again and give it an `id` in the config |
| Files named `.mf-<letters>.tmp` | Your files, from an interrupted rename: `menuforge undo` puts the names back |
| Files named `.<letters>.mftmp` | Left by an interrupted run; delete them when no command is running |
| Menu not visible on Windows 11 | It is under *Show more options* (Shift+F10) by design |
| Menu shows old entries | `menuforge shell status`, then `menuforge shell install` |
| A click does nothing or shows an error | `%LOCALAPPDATA%\menuforge\launcher.log` |
| "configuration has problems" | `menuforge config validate` names the entry and the key |
| Menu broke after moving the program | `menuforge shell install` from the new location |
| Want the previous menu back | `menuforge shell restore` |
| A keyboard shortcut does nothing | `menuforge doctor`, then `menuforge hotkeys sync`. Another program may use the same keys |
| Want the settings from before the last save | *Undo last save...* in the settings window |
