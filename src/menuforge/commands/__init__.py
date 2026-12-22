"""Built-in commands.

This module must stay import-free: it is only the lazy lookup table. Each
command module is imported on first use (see core.registry).
"""

BUILTINS: dict[str, str] = {
    # rename / organise
    "rename": "menuforge.commands.rename:Rename",
    "organize": "menuforge.commands.transfer:Organize",
    "pack": "menuforge.commands.transfer:Pack",
    "unpack": "menuforge.commands.transfer:Unpack",
    "merge-folders": "menuforge.commands.transfer:MergeFolders",
    # copy / move
    "copy-to": "menuforge.commands.transfer:CopyTo",
    "move-to": "menuforge.commands.transfer:MoveTo",
    "duplicate": "menuforge.commands.transfer:Duplicate",
    "sync": "menuforge.commands.sync:Sync",
    # delete
    "delete-permanent": "menuforge.commands.delete:DeletePermanent",
    "delete-pattern": "menuforge.commands.delete:DeletePattern",
    "delete-empty": "menuforge.commands.delete:DeleteEmpty",
    "delete-locked": "menuforge.commands.delete:DeleteLocked",
    "shred": "menuforge.commands.delete:Shred",
    # content
    "find-replace": "menuforge.commands.find_replace:FindReplace",
    "split": "menuforge.commands.split:Split",
    "join": "menuforge.commands.split:Join",
    "checksum": "menuforge.commands.checksum:Checksum",
    "dedupe": "menuforge.commands.dedupe:Dedupe",
    "encrypt": "menuforge.commands.crypto:Encrypt",
    "decrypt": "menuforge.commands.crypto:Decrypt",
    "convert-image": "menuforge.commands.image:ConvertImage",
    # archives
    "zip": "menuforge.commands.archive:Zip",
    "gzip": "menuforge.commands.archive:Gzip",
    "extract": "menuforge.commands.archive:Extract",
    # convert
    "json-to-csv": "menuforge.commands.convert:JsonToCsv",
    "csv-to-json": "menuforge.commands.convert:CsvToJson",
    # clipboard
    "copy-path": "menuforge.commands.clipboard:CopyPath",
    "copy-content": "menuforge.commands.clipboard:CopyContent",
    "clip-append": "menuforge.commands.clipboard:ClipAppend",
    "clip-save": "menuforge.commands.clipboard:ClipSave",
    # generate (the Quick menu)
    "uuid": "menuforge.commands.generate:Uuid",
    "secret": "menuforge.commands.generate:Secret",
    "password": "menuforge.commands.generate:Password",
    "timestamp": "menuforge.commands.generate:Timestamp",
    "clip-convert": "menuforge.commands.convert_text:ConvertText",
    "settings": "menuforge.commands.settings:OpenSettings",
    # metadata
    "touch": "menuforge.commands.times:Touch",
    "attrib": "menuforge.commands.times:Attrib",
    # folders / links
    "new-folder": "menuforge.commands.folders:NewFolder",
    "folder-size": "menuforge.commands.folders:FolderSize",
    "change-icon": "menuforge.commands.folders:ChangeIcon",
    "symlink": "menuforge.commands.links:Symlink",
    # launch
    "terminal": "menuforge.commands.launch:Terminal",
    "run-args": "menuforge.commands.launch:RunArgs",
    "regsvr": "menuforge.commands.launch:Regsvr",
    "exec": "menuforge.commands.launch:Exec",
    "mail": "menuforge.commands.mail:Mail",
}
