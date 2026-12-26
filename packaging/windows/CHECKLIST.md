# Manual check in Explorer (about 10 minutes)

The automated tests cannot click in Explorer, open the built programs' dialogs or answer an
administrator prompt. This list covers exactly those. Do it once per build you want to rely on.

It uses only a new folder in your temp folder, and `shell try`, which puts the registry back
when you press Enter. **During the trial the menu is real: use it only on the test folder.**

Stop at the first step that fails and note the step number, what you saw, and the last lines of
`%LOCALAPPDATA%\menuforge\launcher.log`.

## Prepare

In PowerShell, from the project folder:

```powershell
$mf = (Resolve-Path 'packaging\windows\dist\menuforge\menuforge.exe').Path
$t = Join-Path $env:TEMP "menuforge-check-$(Get-Date -Format HHmmss)"
New-Item -ItemType Directory "$t\files", "$t\source", "$t\target" | Out-Null
1..20 | ForEach-Object { Set-Content "$t\files\note $_.txt" "file $_" }
Set-Content "$t\files\old.tmp" 'delete me'
Set-Content "$t\source\keep.txt" 'keep'
Set-Content "$t\target\extra.txt" 'extra'
& $mf doctor
explorer $t
& $mf config init --full --config "$t\menu.toml"
& $mf shell try --config "$t\menu.toml"
```

The last command waits until you press Enter in this window. Leave it open.

- [ ] **1.** `doctor` ends with "No problems found."
- [ ] **2.** `shell try` says the menu is live and waits.

On Windows 11 every step below starts with *Show more options* (or Shift+F10).

## The menu

- [ ] **3.** Right-click `files\note 1.txt`: there is one **MenuForge** entry, its submenus open,
      and Tools > *Register DLL* is not offered for a `.txt` file.
- [ ] **4.** **Copy path**, then paste somewhere: the full path. No console window flashes.
- [ ] **5.** Shift+right-click the empty area of the `files` folder: **Terminal here** and
      **Terminal here (administrator)** are both there. Without Shift, only the first.
- [ ] **5a.** Right-click the empty area of `files`, **MenuForge Quick** > **UUID**, then paste: a
      UUID. Nothing opened. The same menu is on the desktop, and not on a file.
- [ ] **5b.** **Secret (hex)**, then paste: 64 characters. Press Win+V: the UUID is in the history
      (if you have it on), the secret is not.
- [ ] **5c.** Wait a minute after 5b without copying anything, then paste: nothing.
- [ ] **5d.** Copy `{"a":1}`, then **Convert copied text** > **Format JSON**, and paste: three
      lines.

## Many files at once

- [ ] **6.** Select all 20 notes and choose **Advanced rename...**. **One** dialog opens, not 20.
- [ ] **7.** Enter the rule `prefix:x_`. The preview lists 20 files. Apply: all 20 are renamed.
- [ ] **8.** In a second PowerShell window go to the project folder and run
      `packaging\windows\dist\menuforge\menuforge.exe undo`: all 20 have their old names again.
- [ ] **9.** Do step 6 again, but cancel the dialog. Nothing changes.

## Deleting, with the Recycle Bin

- [ ] **10.** Right-click the `files` folder, Folder > **Delete files by pattern...**, pattern
      `*.tmp`. The recycle box is ticked, and the preview lists only `old.tmp`. Apply: the file is
      in the Recycle Bin.
- [ ] **11.** Right-click `source`, Organize > **Synchronize folders...**, target the `target`
      folder, mode `mirror`. The preview shows `keep.txt` copied and `extra.txt` going to the
      Recycle Bin. Apply, and check both.

## Administrator prompt

- [ ] **12.** Shift+right-click the empty area of `files`, **Terminal here (administrator)**.
      Windows asks for permission and names Windows Command Processor, or the terminal you
      chose, never a program from the test folder. Answer **No**: nothing opens, and MenuForge
      says so or stays quiet, but does not crash.
- [ ] **13.** Again, answer **Yes**: an elevated Command Prompt opens in the `files` folder.
      Close it. Without Shift, **Terminal here** opens a normal one in the same folder.

## Saved options

- [ ] **13g.** Right-click a file, **Rename...**, fill in `lower`, **Save as menu entry...**, give it
      a name: nothing is renamed yet. Cancel. Right-click again: the new entry is there, and shows
      its preview without asking for rules.

## Windows jobs

- [ ] **13a.** Right-click empty space, **MenuForge Quick** > Windows tools > **Task Manager** and
      **Services** open. Windows > **Show or hide file name extensions** changes open folder
      windows at once; choose it again to go back.
- [ ] **13b.** **Select all** in the `files` folder: everything in it is selected.
- [ ] **13c.** Windows > **Block keyboard**, confirm: typing does nothing. Ctrl+Alt+Del, then
      Cancel: it works again. The same with the mouse.
- [ ] **13d.** Right-click `source`, Access > **Block access**: the folder does not open. **Unblock
      access**: it does. **Take ownership**: after the administrator prompt a window lists `keep.txt`.
      **Give ownership back** lists it again. Compare `icacls source /T` from before and after.
- [ ] **13e.** Right-click a USB drive, Drive > **Change drive icon...**, `shell32.dll,43`: the icon
      changes (reopen the window). **Restore drive icon** brings the old one back.
- [ ] **13f.** Save your work, close folder windows, then Windows > **Rebuild icon cache**: the
      taskbar goes and comes back.

## Clean up

- [ ] **14.** Press Enter in the first window: "Trial over". Right-click a file: MenuForge is gone
      (or your previous menu is back).
- [ ] **15.** `& $mf doctor "$t"` reports no leftovers.

## Settings window and keyboard shortcuts

After the trial, because saving in this window changes the menu for real (and here takes it back).

- [ ] **16.** `& $mf settings` opens the window. On *Menu entries* untick **Timestamp**; on
      *Windows* tick the **Menus** and **Keyboard shortcuts**; *Save*. Right-click empty space
      in a folder: **MenuForge Quick** has no Timestamp.
- [ ] **17.** Press Ctrl+Alt+U in any program and paste: a UUID (the first time can take a second).
- [ ] **17a.** *Add...* an entry: name `List`, menu *MenuForge Quick*, command `dir`, tick *Keep its
      window open*; OK, *Save*. Right-click empty space, **List**: a Command Prompt shows that
      folder. Untick the entry, *Save*: gone from the menu, still in the window. *Delete* it.
- [ ] **17b.** *Add...*, command `notepad {paths}`, *Test...*: choose a text file, and the full
      path of Notepad is shown. *Run it for real* opens the file. Cancel the entry.
- [ ] **17b2.** *Show full menu*, *Save*: right-click empty space, **MenuForge Quick** > **Token
      (hex)**, paste: 16 characters. *Show short menu*, *Save*: it is gone from the menu again.
- [ ] **17c.** *Undo last save...*: the menu goes back to how it was before the last save. Press it
      again: the newer one is back.
- [ ] **18.** Untick both again and *Save*. The menus are gone, Ctrl+Alt+U does nothing, and
      *MenuForge Quick* is gone from the Start menu.
- [ ] **19.** `& $mf config restore` twice: the first time brings the settings before the last
      save back, the second time the last ones again. `& $mf uninstall --dry-run` says there is
      nothing to remove.

Then delete the `menuforge-check-...` folder and empty those two files from the Recycle Bin.

## Optional: "Send to"

Only if you use `[[sendto]]` entries: run `sendto sync`, use one entry on two selected files, and
check that both were handled in one run. `menuforge uninstall` removes the shortcuts again.
