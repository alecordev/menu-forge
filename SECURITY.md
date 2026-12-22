# Security

## Reporting a problem

Please do not open a public issue for a security problem. Use **Report a vulnerability** on the
repository's *Security* tab, and say which version you use, what you did and what happened.
Only the newest version gets fixes.

## What MenuForge protects against

- **Files with harmful names.** A file name is always data: it cannot start a program or be read as
  an option of a command line, also not in Command Prompt or a batch file.
- **Programs planted in a folder.** Programs are looked up on `PATH` or in Windows itself, never in
  the folder you clicked.
- **Archives and manifests** that point outside the folder they are extracted to.
- **Edited backups.** Restoring one can only touch the registry keys MenuForge uses.
- **Imported menu entries.** All their commands are shown before any is added, and icons on other
  computers are left out.
- **Secrets on the clipboard** are kept out of the clipboard history and cleared after a minute.

## What it does not

- Menu entries, plugins and `exec` run programs with your rights, by design. Add only what you
  trust.
- Anyone who can write to your configuration folder can change what your menu does.
- `shred` cannot guarantee that data is gone from an SSD.
- The stand-alone programs are not signed.
