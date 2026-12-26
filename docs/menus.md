# The two menus that come with MenuForge

| | Default | Full |
|---|---|---|
| For | everyday use | seeing what MenuForge can do, or a menu to cut down |
| Has | the few actions most people need | every command, already set up, and examples of your own entries |
| Used | when you have no settings file | only when you ask for it |
| File | [default.toml](../src/menuforge/config/default.toml) | [full.toml](../src/menuforge/config/full.toml) |

The default menu is a part of the full one, with the same ids, so you can go from one to the other.
Every command works in a terminal whatever the menu shows.

## Look at the full menu, then have it gone

This uses a file of its own, so your settings stay as they are:

```powershell
menuforge config init --full --config "$env:TEMP\menuforge-demo.toml"
menuforge shell try --config "$env:TEMP\menuforge-demo.toml"
```

Right-click a file, a folder, a drive and empty space. Press Enter in the terminal to remove the menu.
What you do with an entry in the meantime is real.

## Use the full menu

```powershell
menuforge config init --full        # add --force to replace the file you have; it keeps a copy
menuforge shell install
menuforge config disable "@examples" "@power"      # hide what you do not need, then install again
```

`menuforge settings` does the hiding with ticks. It also has the buttons **Show full menu** and
**Show short menu**, which keep your own entries.

## Take only some of it

With a settings file of your own (`menuforge config init` makes one with the default menu):

```powershell
menuforge config update                        # what the full menu has and your file does not
menuforge config update token-hex "@access"    # add an entry, and a submenu
menuforge config update --all                  # add everything
menuforge shell install
```

This is also how you get new entries after an update of MenuForge. Your own entries, comments and
settings stay as they are, and `menuforge config restore` undoes it. To copy blocks by hand instead,
`menuforge config default --full` prints the file.

## What the examples show

| Entry | Shows |
|---|---|
| Compare two text files | exactly two files selected; a window that stays open |
| Find text in these files... | asking for something first; only for some kinds of file |
| Show everything inside as a tree | two programs with a pipe between them |
| Edit in Notepad (administrator) | only while Shift is held; administrator rights |
| Put the file date before the name | a rename rule that is filled in |
| Clean build leftovers | a delete that is filled in, with preview and Recycle Bin |
| Copy only newer files to... | an option that is filled in and still asked for |

They also have an icon, a second keyboard shortcut (password, Ctrl+Alt+Shift+P) and two "Send to"
entries. Shortcuts and "Send to" need `menuforge hotkeys sync` and `menuforge sendto sync`.

## The default menu

```text
MenuForge
  Copy path
  Copy as >
    Name
    Folder path (without the file name)
    Quoted path
    Copy content
  Advanced rename...
  Copy to...
  Move to...
  Compress >
    Compress to .zip
    Extract archive
  SHA-256 checksum
  Size of folders
  Terminal here
MenuForge Quick
  UUID
  Password
  Timestamp
  Settings...
```

## The full menu

Entries appear only where they make sense: *Drive* on drives, *Extract archive* on archives.

```text
MenuForge
  Copy path
  Copy as >
    Name
    Folder path (without the file name)
    Quoted path
    Path with forward slashes
    UNC path
    file:// URL
    Copy content
  Clipboard >
    Append clipboard
    Save clipboard here
  Advanced rename...
  Find and replace...
  Change time...
  Attributes >
    Set read-only
    Clear read-only
    Hide
    Unhide
    Clear read-only (including contents)
  Copy to...
  Move to...
  Duplicate
  Organize >
    Pack into folder...
    Unpack folder
    Merge folders
    Organize into folders...
    Synchronize folders...
    Create link
  Compress >
    Compress to .zip
    Compress each item to its own .zip
    Compress to .gz (folders: .tar.gz)
    Extract archive
  Tools >
    SHA-256 checksum
    MD5 checksum
    Verify checksum list
    Find duplicate files
    Split file...
    Join file parts
    Encrypt...
    Decrypt...
    Convert / resize images...
    Convert JSON to CSV
    Convert CSV to JSON
    Send by e-mail
    Run with arguments...
    Register DLL
    Unregister DLL
  Folder >
    New folder(s)...
    Size of folders
    Size of sub-folders
    Change folder icon...
    Delete empty folders
    Delete files by pattern...
  Terminal here
  PowerShell here
  Terminal here (administrator)
  Open in Notepad
  Access >
    Take ownership
    Give ownership back
    Block access
    Unblock access
    Block in firewall
    Unblock in firewall
  Drive >
    Terminal here
    Disk Cleanup
    Optimize (administrator)
    Change drive icon...
    Restore drive icon
  Delete >
    Delete permanently
    Delete locked file
    Shred files
  Examples >
    Compare two text files
    Find text in these files...
    Show everything inside as a tree
    Edit in Notepad (administrator)
    Put the file date before the name
    Clean build leftovers
    Copy only newer files to...
MenuForge Quick
  UUID
  Secret (hex)
  Secret (URL-safe)
  Token (hex)
  Password
  Timestamp
  Convert copied text >
    Format JSON
    Minify JSON
    Base64 encode
    Base64 decode
    URL encode
    URL decode
    Remove formatting
    SHA-256 of the text
  Windows >
    Delete temporary files
    Restart Explorer
    Free memory
    Block keyboard
    Block keyboard and mouse
    Show or hide hidden files
    Show or hide file name extensions
    Rebuild icon cache
    Clear stuck print jobs
    Copy IP address
    Copy public IP address
    Empty Recycle Bin
  Windows tools >
    Computer Management
    Task Manager
    Task Scheduler
    Command Prompt
    Registry Editor
    Run...
    Screen snip
    Sticky Notes
    Installed programs
    All settings in one list
    System Configuration
    Device Manager
    Services
    Network connections
    Control Panel
  Power >
    Shut down dialog...
    Lock
    Switch user
    Sign out
    Sleep
    Hibernate
    Restart
    Shut down
    Shut down without saving
  Select all
  Settings...
Send to
  Compress to .zip
  SHA-256 checksum
```
