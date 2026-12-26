# Every entry of Easy Context Menu, in MenuForge

[Easy Context Menu](https://www.sordum.org/7615/easy-context-menu-v1-6/) (EcMenu, by Sordum) is a
free program that adds commands to the Windows context menu. This page lists each entry it offers
and what does the same job here. MenuForge is a separate program and shares no code with it.

The list was taken from `Items.ini` in the EcMenu 1.6 download of 28 September 2026 (checked
26 December 2026). EcMenu shows most of its entries on the desktop and on This PC as well; they
are listed once.

## Get them

They are all in the [full menu](menus.md), so without a settings file of your own:

```powershell
menuforge config init --full
menuforge shell install
```

If you have your own `menuforge.toml`, keep it. Print the full menu with
`menuforge config default --full` and copy the blocks you want: the submenus `access` and `drive`, the entries
`notepad` and `powershell`, and from `[[quick]]` the submenus `windows`, `windows-tools` and `power`
and the entry `select-all`. Then run `menuforge config validate` and `menuforge shell install`.

Hide what you do not want with `menuforge config disable <id>`, for example `"@power"`. Any of them
can also be run in a terminal; the tables show the command.

## Desktop and empty space in a folder

These are in **MenuForge** or **MenuForge Quick** when you right-click empty space.

| EcMenu | MenuForge entry | Command |
|---|---|---|
| Open Command Prompt Here | Terminal here | `terminal` |
| Select All Files | Select all | `select-all` |

### Tools: the submenu Windows

| EcMenu | MenuForge entry | Command |
|---|---|---|
| Delete Temporary Files | Delete temporary files | `clean-temp` |
| Restart Windows Explorer | Restart Explorer | `restart-explorer` |
| Reduce Memory | Free memory | `free-memory` |
| Block Mouse And Keyboard | Block keyboard and mouse | `block-input --mouse` |
| Block Keyboard | Block keyboard | `block-input` |
| Show or Hide Hidden Files and Folders | Show or hide hidden files | `explorer-view --what hidden-files` |
| Show or Hide File Extensions | Show or hide file name extensions | `explorer-view --what extensions` |
| Rebuild Shell Icon Cache | Rebuild icon cache | `restart-explorer --rebuild-icons` |
| Fix Print Spooler | Clear stuck print jobs | `fix-printing` |
| Copy IP | Copy IP address, or Copy public IP address | `copy-ip`, `copy-ip --public` |

### System Tools: the submenu Windows tools

All of these are `windows-tool --tool <name>`.

| EcMenu | MenuForge entry | Name |
|---|---|---|
| Computer Management | Computer Management | `computer-management` |
| Task Manager | Task Manager | `task-manager` |
| Task Scheduler | Task Scheduler | `task-scheduler` |
| Command Prompt | Command Prompt | `command-prompt` |
| Registry Editor | Registry Editor | `registry-editor` |
| Run | Run... | `run` |
| Snipping Tool | Screen snip | `snipping-tool` |
| Sticky Notes | Sticky Notes | `sticky-notes` |
| Programs and Features | Installed programs | `programs` |
| All Tasks | All settings in one list | `all-settings` |
| Msconfig | System Configuration | `system-configuration` |
| Device Manager | Device Manager | `device-manager` |
| Services | Services | `services` |
| Network Connections | Network connections | `network-connections` |
| Control Panel | Control Panel | `control-panel` |
| Empty Recycle Bin | Empty Recycle Bin (in the submenu Windows) | the command `empty-recycle-bin` |

### Turn Off Options: the submenu Power

All of these are `power --action <name>`.

| EcMenu | MenuForge entry | Name |
|---|---|---|
| Turn Off Menu | Shut down dialog... | `menu` |
| Lock User | Lock | `lock` |
| Switch User | Switch user | `switch-user` |
| Log Off | Sign out | `sign-out` |
| Sleep | Sleep | `sleep` |
| Hibernate | Hibernate | `hibernate` |
| Restart | Restart | `restart` |
| Shut Down | Shut down | `shut-down` |
| Shut Down Force | Shut down without saving | `force-shut-down` |

## This PC

EcMenu has Tools, System Tools and Turn Off Options there too. MenuForge can do it for every entry
that needs no file, but leaves it off: in Windows 10, opening This PC can start an entry that sits
directly in its menu (EcMenu's entry *My Computer (for Win10 bug)* exists for that reason). MenuForge
puts them only in a submenu there, to avoid this.

To switch it on, tick **This PC** for the entry in `menuforge settings`, or add this line to it:

```toml
when = { files = false, dirs = false, background = true, computer = true }
```

## Drives: the submenu Drive

| EcMenu | MenuForge entry | How |
|---|---|---|
| Open Command Prompt Here | Terminal here | `terminal` |
| Disk Cleanup | Disk Cleanup | runs `cleanmgr.exe` |
| Defrag | Optimize (administrator) | runs `defrag.exe`, which trims an SSD instead |
| Change Icon | Change drive icon..., Restore drive icon | `change-icon`, for your account only |

## Folders and files

| EcMenu | For | MenuForge entry | Command |
|---|---|---|---|
| Open Command Prompt Here | folders | Terminal here | `terminal` |
| Windows PowerShell | folders | PowerShell here | `terminal --shell powershell` |
| Take Ownership | both | Access > Take ownership, Give ownership back | `take-ownership`, `take-ownership --restore` |
| Block Access | both | Access > Block access, Unblock access | `block-access`, `block-access --unblock` |
| Change Icon | folders | Folder > Change folder icon... | `change-icon` |
| Copy Folder Contents List | folders | Copy as > Copy content | `copy-content` |
| Permanently Delete | both | Delete > Delete permanently | `delete-permanent` |
| Change Attributes | both | Attributes | `attrib` |
| Open with Notepad | files | Open in Notepad | runs `notepad.exe` |
| Copy Text Contents | files | Copy as > Copy content | `copy-content` |

## Programs (.exe)

| EcMenu | MenuForge entry | Command |
|---|---|---|
| Run with Parameters | Tools > Run with arguments... | `run-args` |
| Add To Firewall | Access > Block in firewall | `firewall-block` |
| Delete From Firewall | Access > Unblock in firewall | `firewall-block --unblock` |

## What its own window does

| EcMenu | MenuForge |
|---|---|
| Tick entries, Apply Changes, Uninstall All | `menuforge settings`, or `config disable` and `shell install`; `menuforge uninstall` |
| List Editor: add programs, folders and submenus | **Add...** in the settings window, or `exec` in the settings file |
| Icon, Shift-click, administrator, position | `icon`, `when.shift`, the option `admin`, the order in the file |
| ContextMenu Cleaner | `menuforge apps list`, `apps disable`. It switches off and never deletes |
| Save and load settings | **Export...** and **Import...**, `menuforge config restore` |

The Top, Middle and Bottom of the Windows menu cannot be chosen: MenuForge's entries stay together.
EcMenu's options to remove shortcut arrows and the "- Shortcut" text, and to change the UAC
settings, are not entries of its menu and have no counterpart.
