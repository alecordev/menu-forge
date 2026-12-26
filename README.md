# MenuForge

File tools for the terminal and the Windows Explorer context menu: batch rename, copy/move
with filters, folder sync, find and replace, split/join, checksums, duplicate finder,
encryption, image conversion, clipboard helpers and more. One engine, two front ends, one
TOML file to configure it, and a plugin API to extend it.

- **Scriptable.** Every menu action is also `menuforge <command> ...` with `--dry-run` and `--json`.
- **Safe by default.** Dry-run preview before destructive actions, no silent overwrites,
  `menuforge undo` for renames and moves, `menuforge doctor` to find and fix problems.
- **Fast.** `scandir`-based traversal, parallel I/O, lazy imports (running one command loads one
  module).
- **Configurable.** The whole menu (submenus, separators, presets, per-file-type visibility,
  custom programs) is a TOML file.
- **Extensible.** A command is a small Python class; drop a file in a plugin folder.
- **Per-user.** No administrator rights, no DLL loaded into Explorer.

Requires Windows 10 or 11 and Python 3.12 or later. It is developed and tested on Windows 10.
It can also be built into stand-alone programs that need no Python: see
[packaging/windows](packaging/windows/README.md).

## Install

You need [uv](https://docs.astral.sh/uv/), which also fetches Python if necessary. In a copy of
this repository:

```
uv tool install .                    # core
uv tool install ".[all]"             # + image conversion (Pillow) and encryption (cryptography)
```

Installing changes nothing in Explorer yet. To look at the menu first, or to add it:

```
menuforge shell try                  # show the menu until you press Enter, then put everything back
menuforge settings                   # choose menus, entries and keyboard shortcuts in a window
```

Or without the window:

```
menuforge shell install              # add the context menu for the current user
menuforge shell status               # what is installed, and whether it matches the config
menuforge shell restore              # undo the last change to the menu
menuforge doctor                     # check everything and say how to fix what is wrong
menuforge uninstall                  # remove the menu, shortcuts and off-switches
```

[RUNBOOK.md](RUNBOOK.md) has the step-by-step version: set up, run, configure, trial use
that leaves nothing behind, permanent use, and removal.

> **Windows 11:** the entries live in the classic menu, reached with *Show more options*
> or Shift+F10. Entries in the compact Windows 11 menu need a packaged native shell
> extension, which MenuForge deliberately does not ship.

## Using the CLI

```
menuforge commands                               # list everything
menuforge help rename                            # options of one command
menuforge rename *.jpg --rules "regex/IMG_(\d+)/holiday-\1" --rules case:lower --dry-run
menuforge sync D:\Photos --to E:\Backup\Photos --mode mirror -n
menuforge find-replace src --find "foo" --replace "bar" --include "*.py" --backup
menuforge checksum release.zip --algorithm sha256 --write
menuforge dedupe D:\Downloads --action recycle --keep oldest
menuforge undo
```

Options shared by every file command: `-n/--dry-run`, `-y/--yes`, `--json`, `-q/--quiet`,
`--workers N`, `--config PATH`. Wildcards in paths are expanded by MenuForge itself.
Exit codes: `0` success, `1` some items failed, `2` bad usage or configuration, or a question
that needed `--yes` in a script, `130` cancelled (also when you answer a question with no).

## Commands

| Group | Command | What it does |
|---|---|---|
| Organize | `rename` | Batch rename with an ordered chain of rules (see below) |
| | `organize` | Sort files into folders by type, extension, date, first letter or size |
| | `pack` / `unpack` | Move the selection into a new sub-folder / move a folder's contents up |
| | `merge-folders` | Merge several folders into one |
| Copy & Move | `copy-to` / `move-to` | Copy or move with include/exclude filters and a conflict policy |
| | `duplicate` | Copy items next to themselves |
| | `sync` | Update, mirror or two-way sync of two folders (compare by time, size or hash) |
| Delete | `delete-permanent` | Delete without the Recycle Bin |
| | `delete-pattern` | Recursively delete files matching wildcards (to the Recycle Bin; `--no-recycle` deletes for good) |
| | `delete-empty` | Delete empty folders (optionally ignoring `Thumbs.db` and friends) |
| | `delete-locked` | Delete files in use; names the locking process, can schedule for reboot |
| | `shred` | Overwrite then delete |
| Content | `find-replace` | Search/replace text or regex across files, preserving encoding and newlines |
| | `split` / `join` | Split a file into parts with an integrity manifest, and rebuild it |
| | `checksum` | Compute, write and verify MD5/SHA/BLAKE2/CRC32 checksums |
| | `dedupe` | Find identical files; report, delete, recycle or hard-link the extras |
| | `encrypt` / `decrypt` | Password encryption (AES-256-GCM, scrypt) |
| | `convert-image` | Convert and resize images |
| Archive | `zip` | Compress the selection into one `.zip`, or one per item with `--each` |
| | `gzip` | Compress each file to `name.gz` and each folder to `name.tar.gz` |
| | `extract` | Extract `.zip`, `.tar(.gz/.bz2/.xz)`, `.gz`, `.bz2`, `.xz` into a folder or file named after the archive |
| Convert | `json-to-csv` | JSON array of objects (or JSON Lines) to CSV; nested objects become `a.b` columns |
| | `csv-to-json` | CSV/TSV to JSON; `--nested` turns `a.b` columns back into objects |
| Clipboard | `copy-path` | Copy the full path, the folder path (`--format parent`), name, UNC path, `file://` URL, or a custom template |
| | `copy-content` | Copy a file's text, or a folder's listing |
| | `clip-append` / `clip-save` | Append the clipboard to a file / save it as a new file |
| Quick | `uuid` | Copy a new random UUID (version 4) |
| | `secret` | Copy a random secret: 32 bytes as hex, or `--format url`; `--bytes` 16 to 1024 |
| | `token-hex` | Copy random hex digits, like Python's `secrets.token_hex(n)`: 8 bytes, or `token_bytes` in the settings; `--bytes` 1 to 1024 |
| | `password` | Copy a random password: 20 characters; `--length` 12 to 256, `--no-symbols` |
| | `timestamp` | Copy the current UTC time, e.g. `2026-12-22T11:22:35Z` |
| | `clip-convert` | Replace the copied text: `--to json-format`, `json-minify`, `base64-encode`, `base64-decode`, `url-encode`, `url-decode`, `plain` (no formatting) or `sha256` |
| | `settings` | Open the settings window |
| Metadata | `touch` | Set or shift modified, accessed and creation times |
| | `attrib` | Set or clear read-only, hidden, system, archive |
| Folders | `new-folder` | Create one or more (nested) folders |
| | `folder-size` | Measure folders, optionally per sub-folder |
| | `change-icon` | Custom folder icon |
| | `symlink` | Symbolic link, hard link or junction |
| Launch | `terminal` | Open a terminal here |
| | `run-args` | Run a program with typed arguments |
| | `regsvr` | Register/unregister a COM library |
| | `exec` | Run any program on the selection (custom commands) |
| | `mail` | New e-mail draft with the selection attached |
| Access | `take-ownership` | Become the owner of items, with full access; `--restore` gives them back (administrator rights) |
| | `block-access` | Stop everybody, you included, from opening items; `--unblock` allows it again |
| | `firewall-block` | Keep a program off the network with Windows Firewall; `--unblock` (administrator rights) |
| Windows | `windows-tool` | Open Task Manager, Services, Device Manager and 12 more: `--tool` |
| | `power` | Lock, switch user, sign out, sleep, hibernate, restart, shut down: `--action` |
| | `restart-explorer` | Restart the desktop and taskbar; `--rebuild-icons` also clears the icon cache |
| | `explorer-view` | Show or hide `--what hidden-files` or `extensions` in Explorer |
| | `select-all` | Select everything in the Explorer window in front |
| | `clean-temp` | Delete temporary files that are older than 24 hours (`--hours`) and not in use |
| | `empty-recycle-bin` | Empty the Recycle Bin |
| | `free-memory` | Ask Windows to take back memory that programs do not use now |
| | `fix-printing` | Delete stuck print jobs and restart the print spooler (administrator rights) |
| | `block-input` | Ignore the keyboard (`--mouse`: and mouse) for `--seconds`, or until Ctrl+Alt+Del |
| | `copy-ip` | Copy the IP address of this PC; `--public` asks a web service for the public one |

[docs/easy-context-menu.md](docs/easy-context-menu.md) shows which entry does the job of each one in
Easy Context Menu.

### Safety behaviour worth knowing

- **Nothing is overwritten unless you ask.** Conflict policies default to `rename`, `skip`
  or `error`. `--conflict overwrite` replaces what was there *before* the run; two items of
  the same run are never written to one path (the second is reported as an error).
- `convert-image` with only a new size would land on the image itself, so by default it
  writes `name (2).ext`; pass `--conflict overwrite` (or `--suffix`/`--out`) to choose.
  Animated and multi-page images are refused rather than flattened to one frame.
- `find-replace`: an empty `--replace` only searches. To remove matches use
  `--delete-matches`. `--backup` never replaces an existing `.bak` and skips `.bak` files.
- `sync --mode mirror` deletes nothing if any part of the source could not be read. Add
  `--recycle` to send what it removes to the Recycle Bin (the entry in the full menu does).
- The Recycle Bin exists only on fixed drives. On network folders and USB sticks a command that
  should use it stops before changing anything; `--no-recycle` deletes permanently instead.
- `split` refuses to write over part files that already exist (`--overwrite` replaces the
  whole old set). `join --delete-parts` deletes parts only after a manifest-verified join.
- `shred` refuses files that have other hard links, and removes links instead of
  overwriting their targets. No destructive command follows a junction or folder symlink.
- `zip` and `gzip` write an archive only if every item could be read, so
  `--delete-original` never deletes something that is not in the archive. `extract` never
  writes into an existing folder (it makes `name (2)`), and refuses archive members that
  point outside the destination.
- `csv-to-json` converts only unambiguous values: `007`, `1,5` and `TRUE` stay text, so
  codes with leading zeros survive. `json-to-csv` writes a UTF-8 signature so Excel reads
  accents (`--no-excel` to omit it). Both hold the file in memory (`--max-size`, 256 MB).
- `clean-temp` deletes a folder in the temporary folder as a whole or not at all, and refuses to run
  if the variable `TEMP` names something else. What is new or in use stays.
- `take-ownership` and `block-access` refuse whole drives, Windows, your user folder and what
  contains them, and do not follow links. `block-access --unblock` removes every rule that denies
  *Everyone* access to the item, not only MenuForge's.
- `take-ownership` records the owner and access rules of each item before it changes them, in the
  `ownership` folder of the state folder. `--restore` (**Give ownership back**) puts exactly those
  back, for the items you select and what is in them. It goes by path: an item that was moved or
  renamed since is not found, and files made in the meantime are left as they are. Records that
  nothing depends on any more are then deleted.
- `copy-ip --public` is the only command that uses the internet: one request to
  `checkip.amazonaws.com`, or the service in `--url`.
- A folder selected together with items inside it is handled once.
- Relative path options (`--to`, `--out`, `--manifest`, ...) are relative to the folder of
  the selection, which from the CLI is the current directory.
- Empty folders are kept by `copy-to`, `move-to` and `merge-folders`; a filtered move
  removes only the folders it emptied itself.

### Rename rules

`--rules` may be repeated; rules run in order. A rule is `name<sep>arg<sep>arg`, where the
separator is whatever character follows the name, so pick one that does not occur in your text.

| Rule | Example | Effect |
|---|---|---|
| `replace` | `replace:old:new` | Literal replace |
| `regex` | `regex/(\d+)/n\1/i` | Regex replace (`i` = ignore case) |
| `case` | `case:lower` | `lower`, `upper`, `title`, `sentence`, `swap` |
| `prefix` / `suffix` | `prefix:2026_` | Add text |
| `insert` | `insert:3:-` | Insert at position (negative counts from the end) |
| `remove` | `remove:0:4` | Remove `count` characters from `start` |
| `strip` / `trim` | `strip:_` | Strip characters / collapse whitespace |
| `number` | `number:1:1:3:_:prefix` | start, step, padding, separator, position |
| `date` | `date:%Y-%m-%d_:prefix:mtime` | File date |
| `template` | `template:{parent}-{n:03}{ext}` | `{stem} {ext} {name} {n} {parent} {mtime:%Y}` |
| `ext` | `ext:jpg` | Change the extension |
| `ascii` / `sanitize` | `ascii` | Remove accents / replace characters invalid in file names |

`--scope stem|name|ext` chooses what text rules act on (default: the name without extension).
Swaps and chains (`a→b`, `b→a`) are handled; an existing file is never overwritten.

## The settings window

**MenuForge Quick > Settings...** (or `menuforge settings`) opens a window with:

- **Menu entries**: tick what the menus show, add, edit, move and delete entries, and give them a
  keyboard shortcut;
- **General**: every option of `[settings]`;
- **Windows**: whether the menus, keyboard shortcuts and "Send to" entries are installed, and a
  button that checks for problems.

During `menuforge shell try`, saving here makes the menu permanent, and the trial says so when it
ends. *Save* does everything at once or, if any part fails, nothing. It edits only the lines of your
file that change, so your comments and layout stay; a file it cannot edit safely is refused. If
there is no file yet, it writes the commented default one first. The files are copied before each
save. **Undo last save...** goes back to how things were before it, including what was installed in
Windows; pressing it again returns. `menuforge config restore` does the same for the files only.

**Untick an entry to hide it and keep it**: it stays in the list with all its options, and ticking
it brings it back. *Delete* removes it from the file.

**Show full menu** and **Show short menu** switch between the [two menus](docs/menus.md) that come
with MenuForge. The full one adds the entries your file lacks and ticks them all; the short one
only unticks the rest. Your own entries stay as they are, and nothing changes until you press *Save*.

**Add...** makes a new entry in either menu, in a submenu (also a new one) or in "Send to". It runs
any program or command, typed as one line, or one of MenuForge's own commands with options you set:

| Command | Tick | What it does |
|---|---|---|
| `code {paths}` | | opens everything selected in one program |
| `git status` | Keep its window open | shows the result in a Command Prompt in that folder |
| `dir \| more` | In Command Prompt (automatic) | commands of Command Prompt itself, and `\|`, `>`, `&&` |

`{paths}`, `{folder}` and the rest are listed under [Template variables](#template-variables-exec).
Write what you want passed: a command without `{paths}` gets no file names. The window does not
store MenuForge's password options; do not type a password into a command line either, because the
settings file is plain text. Nothing is written until you press *Save*.

- **Test...** (in the Add and Edit window) shows what the entry would do with files you choose: the
  full command line, or that the program was not found. *Run it for real* then does it, and a
  command that changes files changes those files.
- **Duplicate**, **Move to...** (another menu or submenu) and **Add line** (a separator).
- **Export...** writes the selected entries to a file (Ctrl+click selects several; the title of
  a menu stands for all of it). **Import...** adds such a file. Imported entries can run any
  program, so every command is shown first. Keyboard shortcuts, ticks and password options are
  not exported, but command lines are, with all that is in them. Icons on another computer are
  not imported.

## Configuration

MenuForge comes with two menus. The **default** one is short. The **full** one has every command,
already set up, and examples of entries of your own: [docs/menus.md](docs/menus.md) shows both and
how to try the full one without keeping it.

```
menuforge config init                # write the default menu to a commented file
menuforge config init --full         # or the full one
menuforge config default --full      # only print it, to copy blocks from
menuforge config update              # list what the full menu has and your file does not
menuforge config update token-hex "@access"    # and add some of that
```

After editing run `menuforge config validate` and `menuforge shell install`.

```toml
[settings]
menu_title = "MenuForge"
submenu = true              # false: entries directly in the context menu
preview_destructive = true  # dry-run preview window before destructive commands

[[menu]]
id = "rename"
command = "rename"

[[menu]]
id = "copy-as"              # optional, but keeps it switched off if you rename it
title = "Copy as"           # a submenu
  [[menu.items]]
  id = "copy-name"
  title = "Name"
  command = "copy-path"
  options = { format = "name" }

[[menu]]
separator = true

[[menu]]                    # any command can be preset...
id = "clean-build"
title = "Clean build artifacts"
command = "delete-pattern"
options = { patterns = ["*.pyc", "*.obj"] }

[[menu]]                    # ...and `exec` runs any program
id = "to-mp3"
title = "Convert to MP3"
command = "exec"
when = { files = true, dirs = false, extensions = [".wav", ".flac"] }
options = { program = "ffmpeg", mode = "each", args = ["-i", "{path}", "{parent}\\{stem}.mp3"] }

[[sendto]]                  # "Send to" entries: apply with `menuforge sendto sync`
name = "Backup folder"
command = "copy-to"
options = { to = "D:\\Backup", conflict = "newer" }
```

**Terminal here** opens Command Prompt in the folder you clicked. `terminal` in `[settings]` (or
the *General* tab) changes that: `cmd`, `powershell`, `pwsh`, `wt` (Windows Terminal) or `auto` (the
newest one installed). One entry can differ from the rest with `options = { shell = "wt" }`.

Entry keys: `id`, `title`, `command`, `options` (presets), `ask` (options to always ask for),
`icon`, `preview`, `enabled`, `when`, `separator`, `items`.
`when` keys: `files`, `dirs`, `background` (empty area of a folder), `drives`, `computer` (This PC,
only for commands that need no file), `extensions`,
`min`, `max`, `shift` (only while Shift is held). Without `when`, visibility follows what the
command accepts.

### The Quick menu

Small actions that need no file have a menu of their own, **MenuForge Quick**: right-click empty
space in a folder or on the desktop. One click puts a new UUID, secret, password or timestamp on
the clipboard, without a dialog; you only see a message if copying failed.

```toml
[settings]
quick_title = "MenuForge Quick"

[[quick]]
command = "uuid"
when = { files = true, dirs = true, background = true }   # also when a file is clicked
```

`[[quick]]` entries take the same keys as `[[menu]]`, and any command can be one. A config file
without a `[[quick]]` section has no second menu; `menuforge config default` prints the section
to copy.

**Token (hex)**, in the full menu, copies what Python's `secrets.token_hex(n)` gives. `n` is
`token_bytes` in `[settings]` (*Token length* on the *General* tab): 8, which makes 16 characters.
That is fine for a name or a suffix; for keys use **Secret**, which has at least 16 bytes. An entry
with a length of its own: `options = { bytes = 16 }`.

In a script, `menuforge token-hex --print` writes the value to the terminal and leaves the clipboard
alone; `uuid` and `timestamp` have `--print` too. What a terminal shows can end up in a log.

Except with `--print`, secrets, tokens and passwords are never shown, reported or logged, and are marked so that Windows keeps
them out of the clipboard history (Win+V) and does not sync them to other devices. Other clipboard
programs are asked to ignore them too, but may not. After 60 seconds they are cleared from the
clipboard, unless you copied something else in the meantime (`clear_secrets_after`, 0 = never).
A small MenuForge process waits for that and then ends; if you sign out or end it first, the
secret is not cleared.

**Convert copied text** (in the full menu) replaces the text on the clipboard with the result. JSON keeps its numbers
and repeated keys exactly as written; only the spacing changes. If the text is not what the action
needs, the clipboard stays as it is. What is made from a copied secret is treated as a secret too.

### Keyboard shortcuts

```toml
[hotkeys]
uuid = "Ctrl+Alt+U"        # entry id = keys
```

Works for any entry that needs no selected file. Use at least two of Ctrl, Alt and Shift with a
letter, a digit or F1 to F12, then run `menuforge hotkeys sync` (or tick it in the settings
window). `hotkeys list` shows them and `hotkeys remove` takes them all away.

Windows itself watches the keys, through shortcuts in a *MenuForge Quick* folder in the Start menu;
nothing of MenuForge runs in the background. On keyboards with AltGr, Ctrl+Alt is the same as AltGr:
`sync` tells you when a combination already types a character or is used by another program.

### Switching entries on and off

The file actions sit under one cascading menu named by `settings.menu_title` (`submenu = false`
puts them directly in the context menu instead). To hide entries of either menu without
editing the file:

```
menuforge config list                      # every entry and submenu with its reference
menuforge config disable zip "@copy-as"     # an entry by id, a whole submenu by @id
menuforge config enable zip
menuforge shell install                    # apply to Explorer
```

An entry that is switched off does not run, even if Explorer still shows it because
`shell install` has not been run yet.

A submenu without an `id` goes by its title (`"@my-tools"` for "My tools"), so renaming it
switches it on again; `config list`, `config validate`, `shell install` and `doctor` then say
so. Give it an `id` and the title no longer matters.

The switched-off references are kept in `menuforge.state.json` next to the config file; your
TOML is not touched by this. It also works with the built-in default menu, before you have
a config file. `enabled = false` in the TOML still works and wins.

In the GUI, options a command marks as essential are asked in a generated dialog unless the
entry presets them. In a dialog, list values are separated with `;`.

**Save as menu entry...** in that dialog keeps what you filled in as a new entry behind the one you
used, or behind its submenu if that has 16 entries already. It asks for a name and does not run the
command. The new entry asks only for passwords, which are never saved, and for a required value,
list, folder or replacement text that you left empty. It is saved like in the settings window: with a copy first,
and with the installed menu updated. If there is no settings file yet, this makes one.

### Template variables (`exec`)

`args` is a list, so paths never need quoting. `{paths}` or `{names}` alone in an element
expands to one argument per selected item. Without `args` the program gets `{paths}`; `args = []`
passes nothing.

`shell = true` runs the line in Command Prompt, and `keep_open = true` also leaves its window open.
There, an argument that is only `|`, `||`, `&`, `&&`, `<`, `>`, `>>`, `2>`, `2>>` or `2>&1` works as
usual; everything else is passed as plain text, so a file called `a&b` or `%x%` cannot run
anything. For the same reason write `{env:NAME}`, not `%NAME%`. A file name with a line break or
quote is refused, and so is a line over 8000 characters (use `{pathsfile}`).

| Variable | Meaning |
|---|---|
| `{paths}` `{names}` | all selected items |
| `{path}` `{name}` `{stem}` `{ext}` | the first item; `{path2}`, `{name3}`… for the Nth |
| `{parent}` `{parent_name}` | folder containing the selection |
| `{folder}` | the selected folder if exactly one folder is selected, else `{parent}` |
| `{drive}` `{count}` `{date:%Y%m%d}` `{env:NAME}` | misc |
| `{pathsfile}` `{namesfile}` | a temp file listing the items, one per line |
| `{input:Prompt}` `{openfile:Prompt}` `{savefile:Prompt}` `{pickfolder:Prompt}` | ask at run time |

Filters: `{path|posix}`, `{name|upper}`, `{name|lower}`, `{path|url}`, `{path|unc}`,
`{path|quote}`, `{path|replace:.txt:.bak}`, `{name|regex:^(\d+):n\1}`. Use `{{`/`}}` for braces.

## What MenuForge changes on your PC, and how to undo it

MenuForge writes to exactly these places, all per-user, none needing administrator rights:

| What | Where | Written by |
|---|---|---|
| Its own menu | `HKCU\Software\Classes\{*, Directory, Directory\Background, Drive}\shell\MenuForge` (and `CLSID\{20D04FE0-3AEA-1069-A2D8-08002B30309D}` for This PC, if you use it), `MenuForge.Quick` next to it (and `MenuForge.*` with `submenu = false`) | `shell install` / `uninstall` |
| Off-switch of another program's menu verb | `LegacyDisable`, and the marker `DisabledByMenuForge`, in `HKCU\Software\Classes\<class>\shell\<verb>` | `apps disable` / `enable` |
| Off-switch of another program's shell extension | one value in `HKCU\Software\Microsoft\Windows\CurrentVersion\Shell Extensions\Blocked` | `apps disable` / `enable` |
| Send To shortcuts | `%APPDATA%\Microsoft\Windows\SendTo\<name>.lnk` | `sendto sync` |
| Icon of a drive | the default value and the marker `SetByMenuForge` in `HKCU\Software\Classes\Applications\Explorer.exe\Drives\<letter>\DefaultIcon` | `change-icon` on a drive |
| What Explorer shows | `Hidden` or `HideFileExt` in `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced` | `explorer-view` |
| Keyboard shortcuts | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\MenuForge Quick\<name>.lnk` | `hotkeys sync` / `remove` |
| Its own files | config and state folders (see *Where things live*) | |

It never writes outside `HKCU`, never deletes or edits a key that belongs to another
program, and its own setup never changes machine-wide (`HKLM`) settings.

Every one of those changes is backed up first, and can be rolled back:

- **No backup, no change.** Before a key or value is touched, what is there is saved to
  `%LOCALAPPDATA%\menuforge\backups\` with its exact value types. If the backup cannot be
  written, the change is refused.
- **All or nothing.** `shell install` builds and validates the complete menu before
  touching the registry, reads it back afterwards, and puts the previous menu back if
  anything fails half-way. Installing a menu that is already in place changes nothing.
- **`menuforge uninstall`** takes back everything in this table except its own files: the menu,
  its Send To and keyboard shortcuts, the off-switches and drive icons it set. Switches set by you
  or another tool stay, and so does what `explorer-view` chose: that is the same setting as in
  Explorer's own View menu. `--dry-run` lists what it would remove, and it works even if the config is
  broken.
- **`menuforge shell restore`** puts back the state before the most recent change
  (`shell restore <name>` for an older one; `shell backups` lists them). A restore is
  itself backed up, so running it again undoes it.
- **Works without MenuForge.** Next to every backup is a `.reg` file holding the same
  state. Double-click it (or `reg import file.reg`) to restore by hand, even if MenuForge
  is broken or uninstalled.
- **A backup cannot be turned against you.** Restoring refuses any file that names a key
  or value outside the list above, so an edited or damaged backup cannot delete other
  registry keys.
- `sendto sync` never replaces or removes a shortcut it did not create, copies each shortcut
  it replaces or removes to the backups folder first, and puts the folder back if it fails.
- `config init --force` keeps the previous file as `menuforge.toml.<time>.bak`.
- The 40 most recent backups of each kind are kept: registry, Send To, keyboard shortcuts and
  settings. The launcher's log starts anew at about 1 MB and keeps one old file.

Empty parent keys created on the way to MenuForge's own (for example
`HKCU\Software\Classes\Drive\shell`) are left in place after an uninstall or restore: they
have no effect, and removing keys MenuForge does not own is exactly what it promises not to do.

### More than one MenuForge at a time

File commands run side by side; that is how Explorer uses them. These take turns:

- **Settings** (`shell`, `apps`, `sendto`, `hotkeys`, `config`, `uninstall` and saving in the
  settings window) and **`undo`**: one process at a time. A second one waits up to 10 seconds,
  then stops with a message and changes nothing.
- **`sync`** refuses to start while another sync on this PC uses one of its folders, or a folder
  inside or around it.

The locks belong to your Windows account and vanish with the process, so a crash never leaves
anything locked. They do not reach other PCs that work on the same network folder.

### Files that change while a command runs

- Copies, moves and new files are finished under a temporary name first. An interrupted run
  leaves the old file or the new one, never half of one. It may leave a `.<letters>.mftmp`
  file, which is safe to delete once no MenuForge command is running; `sync` ignores these.
- A file that appears where MenuForge is about to write is not replaced; the item is reported.
- `sync`, `find-replace` and `dedupe` leave alone a file that was edited after they read it.
- Replacing a file keeps the access rules set on it, and needs free space for the new copy.

### What cannot be undone

Permanent deletion, `shred`, files replaced by `--conflict overwrite` or `sync`, `sync --mode
mirror` deletions without `--recycle`, and `find-replace` without `--backup`. Commands that
delete in bulk ask first (`--yes` skips the question), and mirroring from an empty source is
refused.

Emptying the Recycle Bin, `clean-temp` and the print jobs deleted by `fix-printing` cannot be
undone either.

These commands change more than your own settings, on your explicit request, and are not covered by
`uninstall` or `shell restore`: `regsvr` (reverse it with `--unregister`), `delete-locked
--on-reboot` (MenuForge cannot cancel a scheduled deletion), `firewall-block` and `block-access`
(reverse them with `--unblock`) and `take-ownership` (`--restore`). All but
`block-access` ask for administrator rights.

## Checking that all is well

```
menuforge doctor                     # add --json for scripts
menuforge doctor D:\Photos           # also look for files left by interrupted runs
```

Checks the configuration, the programs it names, whether the installed menu, "Send to" entries
and keyboard shortcuts match it and start a program that exists, the backups, and interrupted
runs. Each problem comes with the command that fixes it. It changes nothing, and exits with `1`
if there is a problem.

## Other programs' menu entries

```
menuforge apps list
menuforge apps disable "*/handler/SomeExtension"
menuforge apps enable  "*/handler/SomeExtension"
```

Changes are per-user and reversible, and show after Explorer restarts. `enable` removes the
off-switch, and the per-user verb key that held it if nothing else is in that key.
`apps list` reads the merged view (machine-wide and per-user); `disable`/`enable` only ever
write the per-user off-switch described above, and each change is backed up.

## Plugins

```python
# my_plugins/word_count.py
import dataclasses
from menuforge.core.command import Accepts, Command
from menuforge.core.options import opt


@dataclasses.dataclass
class WordCountOptions:
    encoding: str = opt("utf-8", help="Text encoding")


class WordCount(Command):
    name = "word-count"
    title = "Count words"
    description = "Count the words in text files."
    accepts = Accepts(dirs=False)
    informational = True
    Options = WordCountOptions

    def run(self, ctx, opts):
        for path in ctx.selection:
            words = len(path.read_text(opts.encoding).split())
            ctx.report.info("words", path, str(words))
```

```toml
[settings]
plugin_paths = ["C:\\Users\\me\\my_plugins"]

[[menu]]
command = "word-count"
```

The command immediately has CLI flags, a menu entry, a generated dialog, dry-run and JSON
output. Packages can also expose commands through the `menuforge.commands` entry-point group.
Plugins are ordinary Python code running with your privileges: only load ones you trust.

## Where things live

| | Default | Override |
|---|---|---|
| Config | `%APPDATA%\menuforge\menuforge.toml` | `MENUFORGE_CONFIG_DIR`, `--config` |
| State (undo journal, registry backups, earlier owners, log) | `%LOCALAPPDATA%\menuforge` | `MENUFORGE_STATE_DIR` |
| Portable mode | | `MENUFORGE_HOME` holds both |

## Limitations

- `delete-pattern`, `delete-empty`, `delete-locked`, `dedupe --action delete` and
  `sync --mode mirror` need `--yes` in scripts; without it they delete nothing and exit with `2`.
- A command that uses the Recycle Bin refuses to run where the bin is switched off, and keeps
  and reports an item that is too large for it; otherwise Windows would open a window and ask.
  If the size of the bin was never set, 5% of the drive is assumed. `--no-recycle` deletes
  permanently instead.
- Windows 11: classic context menu only (see above).
- Explorer starts one process per selected item for registry-based entries; MenuForge merges
  them into one run after a short settle time (`debounce_ms`).
- `free-memory` rarely makes a PC faster: programs read back what they need. Without administrator
  rights it covers your own programs only.
- `take-ownership`, `firewall-block` and `fix-printing` show their result in an administrator
  window, not in MenuForge's own.
- `select-all` works only while an Explorer window or the desktop is in front.
- `shred` cannot guarantee erasure on SSDs or copy-on-write file systems.
- `mail` opens an `.eml` draft; web-mail users have to import the file.
- `undo` keeps items whose drive is missing (unplugged, offline) for a later `undo`.
- `undo` covers renames, moves and created folders, not deletions or content changes. A
  file replaced by `--conflict overwrite` is not brought back. A run that was killed can be
  undone too, except possibly the one item it was working on; after a power cut the last few
  items may be missing from the record.
- Template filters cannot contain `|`, `{` or `}`, so `{name|regex:...}` is limited to
  patterns without alternation or `{n}` quantifiers.
- Relative `plugin_paths` are relative to the config file. Plugins are ordinary Python code
  and run with your rights: list only files you trust.
- After a launcher process is killed mid-run, clicks on the same entry are ignored for about
  three seconds, and paths left over from the interrupted click are discarded, not reused.

## Development

[AGENTS.md](AGENTS.md) has the design, the rules every change keeps, and how to add a command. It is
written for people and coding agents alike. In PowerShell:

```
uv sync
uv run ruff format .
uv run python scripts/check.py       # all checks side by side: lint, types, tests, smoke test
uv run pytest                        # only the tests; never touches your registry or clipboard
packaging\windows\build.ps1          # optional: stand-alone programs, see packaging/windows
```

Changes are listed in [CHANGELOG.md](CHANGELOG.md). Report security problems as described in
[SECURITY.md](SECURITY.md).

## Licence

[MIT](LICENSE). The software comes without any warranty: it moves, changes and deletes files, so use
`--dry-run` and keep backups.
