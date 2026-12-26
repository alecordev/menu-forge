# Changelog

Versions follow [semantic versioning](https://semver.org/). Before 1.0, options and file formats
may still change between minor versions; a change that needs action from you is marked **Action**.

## Unreleased

- *Save as menu entry...* in the dialog that asks for options: keeps what you filled in as an entry
  of its own, next to the one you used. Passwords are never saved.
- `take-ownership --restore` deletes the records nothing depends on any more.

## 0.2.0 (2026-12-26)

- Jobs for Windows in MenuForge Quick: open its tools, power, restart Explorer, rebuild the icon
  cache, show hidden files and extensions, clean the temporary folder, empty the Recycle Bin, free
  memory, clear print jobs, block the keyboard, copy the IP address, select all.
- Access: take ownership, block access and block a program in the firewall, with the way back.
  Owners and access rules are recorded before they change.
- Selecting many files starts faster, and `clean-temp` opens only files that are old enough.
- A menu on drives (terminal, cleanup, optimize, icon), and optionally on This PC (`computer`).
- The default menu is short now. The menu with every command, and with examples of your own entries,
  is `config init --full`; both are in [docs/menus.md](docs/menus.md).
- *Show full menu* and *Show short menu* in the settings window, which keep your own entries.
- `token-hex`: copy random hex digits like Python's `secrets.token_hex(n)`. The length is
  `token_bytes` in the settings, 8 by default.
- **Action:** if you use MenuForge without a settings file, run `menuforge config init --full` to keep
  the menu you have, or `menuforge shell install` to get the short one. Until then, entries that are
  no longer in the menu only show a message.
- `config update` lists the entries your settings file lacks and adds the ones you name.
- `--print` for `uuid`, `token-hex` and `timestamp`, for use in scripts.
- Fixed: adding, copying, moving and importing entries in the settings window failed when
  `plugin_paths` was relative to the settings file.
- **Action:** a settings file you already have does not get the new entries by itself; add them with
  `menuforge config update`.

## 0.1.0 (2026-12-22)

First public version.

- File commands for the terminal and the Explorer context menu: rename, copy, move, sync, find and
  replace, split and join, checksums, duplicates, archives, encryption, image and data conversion.
- Dry runs, previews, conflict policies that never overwrite silently, and `undo`.
- MenuForge Quick: UUIDs, secrets, passwords, timestamps and conversions of copied text.
- A settings window to switch, add, test, share and undo menu entries, and keyboard shortcuts.
- Menus, shortcuts and "Send to" entries per user, backed up before each change, with `doctor`
  to check them and `uninstall` to remove them.
- Commands of your own through the settings window, the configuration file or plugins.
- Stand-alone Windows programs that need no Python.
