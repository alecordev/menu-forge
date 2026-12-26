# PyInstaller spec for the stand-alone Windows build. Run it through build.ps1.
#
# Switches (environment variables, set by build.ps1):
#   MENUFORGE_ONEFILE=1   two self-extracting .exe files instead of a folder
#   MENUFORGE_LEAN=1      leave Pillow and cryptography out (convert-image, encrypt and
#                         decrypt then stop with a "missing package" message)
#   MENUFORGE_SMALL=1     lean, and also without OpenSSL (checksums noticeably slower)

import os
from importlib.metadata import files
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

import menuforge

HERE = Path(SPECPATH)  # noqa: F821 - injected by PyInstaller
ONEFILE = os.environ.get("MENUFORGE_ONEFILE") == "1"
SMALL = os.environ.get("MENUFORGE_SMALL") == "1"
LEAN = SMALL or os.environ.get("MENUFORGE_LEAN") == "1"

# Commands are looked up by name at run time (commands/__init__.py is a table of
# strings), so PyInstaller cannot see them by following imports: list them all.
hidden = collect_submodules("menuforge")
# default.toml and full.toml are read through importlib.resources; they must travel as data.
datas = collect_data_files("menuforge")
# Whoever gets the program must also get the licences of what is in it. build.ps1 put
# Python's own next to the intermediate files.
ROOT = HERE.parents[1]
datas += [(str(ROOT / "LICENSE"), "licenses/MenuForge")]
datas += [(str(path), "licenses/Python") for path in (HERE / "build" / "licenses").iterdir()]
if not LEAN:
    for package in ("pillow", "cryptography", "cffi"):
        texts = [f for f in files(package) or [] if "licens" in str(f).lower()]
        if not texts:
            raise SystemExit(f"no licence found for {package}")
        datas += [(str(f.locate()), f"licenses/{package}") for f in texts]

# Standard-library parts MenuForge never reaches. Leaving them out is most of the
# size saving that is safe: nothing here is imported by any command.
excludes = [
    "asyncio", "concurrent.futures.process", "multiprocessing",
    "unittest", "doctest", "pydoc", "pydoc_data", "pdb", "bdb", "test",
    "lib2to3", "distutils", "setuptools", "pip", "pkg_resources", "ensurepip", "venv",
    "sqlite3", "_sqlite3", "dbm", "curses", "idlelib", "turtle", "turtledemo",
    "tkinter.test", "xmlrpc", "wsgiref", "http.server", "ftplib", "imaplib",
    "poplib", "smtplib", "telnetlib", "nntplib", "ssl", "_ssl",
    # never wanted in this program, whatever the build environment has installed
    "numpy", "pandas", "pytest", "mypy", "ruff", "IPython",
    # Zstandard support in zipfile/tarfile (Python 3.14+) is optional there and unused here.
    "_zstd", "compression.zstd",
]  # fmt: skip
if LEAN:
    excludes += ["PIL", "cryptography", "cffi", "_cffi_backend"]
else:
    # Pillow's AVIF codec alone is 7.5 MB. Pillow treats it as optional, so without it
    # only .avif images are unsupported.
    excludes += ["PIL._avif"]
if SMALL:
    # hashlib then uses Python's built-in MD5/SHA/BLAKE2 code: same results, but
    # without OpenSSL's hardware-accelerated SHA, so checksum and dedupe run slower.
    excludes += ["_hashlib"]

a = Analysis(  # noqa: F821
    [str(HERE / "entry.py")],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
    optimize=1,  # drops asserts; docstrings stay (argparse help uses them)
)

# Tcl/Tk ships time-zone tables, translations and demos that the generated forms
# never load. Dropping them removes about a thousand small files.
_UNUSED_TK = ("_tcl_data/tzdata/", "_tcl_data/msgs/", "_tk_data/msgs/", "_tk_data/demos/",
              "_tk_data/images/")  # fmt: skip
a.datas = [d for d in a.datas if not d[0].replace("\\", "/").startswith(_UNUSED_TK)]

pyz = PYZ(a.pure)  # noqa: F821

numbers = tuple(int(part) for part in (menuforge.__version__.split(".") + ["0"] * 4)[:4])
version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([
            StringTable("040904B0", [
                StringStruct("FileDescription", "MenuForge file tools"),
                StringStruct("ProductName", "MenuForge"),
                StringStruct("FileVersion", menuforge.__version__),
                StringStruct("ProductVersion", menuforge.__version__),
                StringStruct("OriginalFilename", "menuforge.exe"),
            ])
        ]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)  # fmt: skip


def program(name: str, console: bool):
    common = dict(
        name=name,
        console=console,
        version=version,
        upx=False,  # UPX-packed executables trip antivirus heuristics and start slower
        strip=False,
        disable_windowed_traceback=False,
    )
    if ONEFILE:
        return EXE(pyz, a.scripts, a.binaries, a.datas, [], **common)  # noqa: F821
    return EXE(pyz, a.scripts, [], exclude_binaries=True, **common)  # noqa: F821


cli = program("menuforge", console=True)
gui = program("menuforgew", console=False)

if not ONEFILE:
    COLLECT(cli, gui, a.binaries, a.datas, name="menuforge", upx=False, strip=False)  # noqa: F821
