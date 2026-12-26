"""Thin ctypes wrappers over the Win32 calls MenuForge needs.

This is the only module allowed to touch ctypes. Every function raises
UnsupportedError off Windows so callers can fail with a clear message.
"""

import ctypes
import dataclasses
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from ctypes import wintypes as wt
from typing import Any

from menuforge.errors import UnsupportedError

IS_WINDOWS = sys.platform == "win32"

FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_ARCHIVE = 0x20
CF_UNICODETEXT = 13
_EPOCH_AS_FILETIME = 116444736000000000


def _dll(name: str) -> Any:
    if not IS_WINDOWS:
        raise UnsupportedError("this operation is only available on Windows")
    return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]


def _last_error(what: str) -> OSError:
    code = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
    return OSError(code, f"{what}: {ctypes.FormatError(code)}")  # type: ignore[attr-defined,unused-ignore]


def system_folder() -> str:
    """C:\\Windows\\System32, asked from Windows and not from an environment variable."""
    kernel32 = _dll("kernel32")
    kernel32.GetSystemDirectoryW.argtypes = [wt.LPWSTR, wt.UINT]
    buffer = ctypes.create_unicode_buffer(260)
    if not kernel32.GetSystemDirectoryW(buffer, len(buffer)):
        raise _last_error("system folder")
    return buffer.value


def user_name() -> str:
    advapi32 = _dll("advapi32")
    advapi32.GetUserNameW.argtypes = [wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    size = wt.DWORD(257)
    buffer = ctypes.create_unicode_buffer(size.value)
    if not advapi32.GetUserNameW(buffer, ctypes.byref(size)):
        raise _last_error("user name")
    return buffer.value.lower()


# ------------------------------------------------------------ named mutexes


def create_mutex(name: str) -> tuple[int, bool]:
    """Open or create a named mutex without owning it: (handle, it already existed).

    Raises PermissionError when it belongs to a process we may not touch (elevated).
    """
    kernel32 = _dll("kernel32")
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    ctypes.set_last_error(0)  # type: ignore[attr-defined,unused-ignore]
    handle = kernel32.CreateMutexW(None, False, name)
    code = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
    if not handle:
        if code == 5:
            raise PermissionError(code, f"mutex {name}")
        raise _last_error(f"mutex {name}")
    return handle, code == 183  # ERROR_ALREADY_EXISTS


def wait_mutex(handle: int, seconds: float) -> bool:
    """Try to own a mutex. True also when its last owner died without releasing it."""
    kernel32 = _dll("kernel32")
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    result = kernel32.WaitForSingleObject(handle, int(seconds * 1000))
    if result == 0xFFFFFFFF:
        raise _last_error("mutex")
    return result in (0, 0x80)  # WAIT_OBJECT_0, WAIT_ABANDONED


def release_mutex(handle: int) -> None:
    kernel32 = _dll("kernel32")
    kernel32.ReleaseMutex.argtypes = [wt.HANDLE]
    kernel32.ReleaseMutex(handle)


def close_handle(handle: int) -> None:
    kernel32 = _dll("kernel32")
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle(handle)


# -------------------------------------------------------------- permissions


def copy_permissions(source: str, target: str) -> None:
    """Give ``target`` the access rules set on ``source`` itself.

    Rules inherited from the folder are not copied: both files are in the same folder.
    Does nothing where the file system has no access rules (FAT).
    """
    advapi32, kernel32 = _dll("advapi32"), _dll("kernel32")
    pointer = ctypes.POINTER(ctypes.c_void_p)
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR, ctypes.c_int, wt.DWORD, pointer, pointer, pointer, pointer, pointer,
    ]  # fmt: skip
    advapi32.GetNamedSecurityInfoW.restype = wt.DWORD
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR, ctypes.c_int, wt.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ]  # fmt: skip
    advapi32.SetNamedSecurityInfoW.restype = wt.DWORD
    advapi32.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wt.WORD), ctypes.POINTER(wt.DWORD),
    ]  # fmt: skip
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    file_object, dacl_info = 1, 0x4
    dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    if advapi32.GetNamedSecurityInfoW(
        source, file_object, dacl_info, None, None,
        ctypes.byref(dacl), None, ctypes.byref(descriptor),
    ):  # fmt: skip
        return
    try:
        if not dacl:
            return
        control, revision = wt.WORD(), wt.DWORD()
        advapi32.GetSecurityDescriptorControl(
            descriptor, ctypes.byref(control), ctypes.byref(revision)
        )
        # SE_DACL_PROTECTED: the file does not inherit from its folder; keep it that way.
        inherit = 0x80000000 if control.value & 0x1000 else 0x20000000
        code = advapi32.SetNamedSecurityInfoW(
            target, file_object, dacl_info | inherit, None, None, dacl, None
        )
        if code:
            raise OSError(code, "cannot keep the permissions of the file being replaced")
    finally:
        kernel32.LocalFree(descriptor)


# ---------------------------------------------------------------- clipboard


def _open_clipboard(user32: Any) -> None:
    user32.OpenClipboard.argtypes = [wt.HWND]
    for _ in range(20):
        if user32.OpenClipboard(None):
            return
        time.sleep(0.02)
    raise _last_error("cannot open the clipboard")


def _clipboard_data(kind: int) -> bytes:
    """What the clipboard, already open, holds in one format."""
    user32, kernel32 = _dll("user32"), _dll("kernel32")
    user32.GetClipboardData.argtypes = [wt.UINT]
    user32.GetClipboardData.restype = wt.HANDLE
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    handle = user32.GetClipboardData(kind)
    pointer = kernel32.GlobalLock(handle) if handle else None
    if not pointer:
        return b""
    try:
        return ctypes.string_at(pointer, kernel32.GlobalSize(handle))
    finally:
        kernel32.GlobalUnlock(handle)


def clipboard_get_text() -> str:
    user32 = _dll("user32")
    _open_clipboard(user32)
    try:
        # Bounded by the block size: the data need not be NUL-terminated.
        raw = _clipboard_data(CF_UNICODETEXT)
    finally:
        user32.CloseClipboard()
    return raw[: len(raw) & ~1].decode("utf-16-le", "surrogatepass").split("\0", 1)[0]


# What password managers set as well. The first asks clipboard programs to look away; the
# other two are read by Windows itself, for Win+V and for syncing to other devices.
_PRIVATE_FORMATS = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)


_MARK_FORMAT = "MenuForge secret"  # says which secret of ours is on the clipboard


def _clipboard_format(name: str) -> int:
    user32 = _dll("user32")
    user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wt.UINT
    number = int(user32.RegisterClipboardFormatW(name))
    if not number:
        raise _last_error("RegisterClipboardFormat")
    return number


def _global_copy(data: bytes) -> int:
    """Copy ``data`` to a memory block of the kind the clipboard takes over."""
    kernel32 = _dll("kernel32")
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
    handle: int | None = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    if not handle:
        raise _last_error("GlobalAlloc")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise _last_error("GlobalLock")
    ctypes.memmove(pointer, data, len(data))
    kernel32.GlobalUnlock(handle)
    return handle


def clipboard_set_text(text: str, *, private: bool = False, token: str = "") -> None:
    """``private`` keeps the text out of the clipboard history and the cloud clipboard.
    ``token`` marks it for ``clipboard_forget``."""
    user32, kernel32 = _dll("user32"), _dll("kernel32")
    kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.SetClipboardData.restype = wt.HANDLE
    # The marks go first: if one cannot be set, the text must not get there either.
    items: list[tuple[int, bytes]] = [
        (_clipboard_format(name), bytes(4))  # a DWORD 0: no
        for name in (_PRIVATE_FORMATS if private else ())
    ]
    if token:
        items.append((_clipboard_format(_MARK_FORMAT), token.encode("ascii") + b"\0"))
    # surrogatepass: file names may contain lone surrogates.
    items.append((CF_UNICODETEXT, text.encode("utf-16-le", "surrogatepass") + b"\0\0"))
    # Prepare the memory first, so a failure leaves the clipboard as it was.
    ours: list[tuple[int, int]] = []  # not yet handed over, so ours to free
    try:
        for kind, data in items:
            ours.append((kind, _global_copy(data)))
        _open_clipboard(user32)
        try:
            user32.EmptyClipboard()
            while ours:
                if not user32.SetClipboardData(*ours[0]):
                    raise _last_error("SetClipboardData")
                ours.pop(0)
        finally:
            user32.CloseClipboard()
    finally:
        for _kind, handle in ours:
            kernel32.GlobalFree(handle)


# ------------------------------------------------------------- recycle bin


def clipboard_sequence() -> int:
    """Changes whenever the clipboard does; cheap, and does not open it."""
    user32 = _dll("user32")
    user32.GetClipboardSequenceNumber.restype = wt.DWORD
    return int(user32.GetClipboardSequenceNumber())


def clipboard_is_private() -> bool:
    """Whether what is there was marked as a secret, by MenuForge or a password manager."""
    user32 = _dll("user32")
    user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    return bool(user32.IsClipboardFormatAvailable(_clipboard_format(_PRIVATE_FORMATS[0])))


def _holds(token: str) -> bool:
    mark = _clipboard_data(_clipboard_format(_MARK_FORMAT))
    return bool(token) and mark.split(b"\0", 1)[0] == token.encode("ascii")


def clipboard_has(token: str) -> bool:
    user32 = _dll("user32")
    _open_clipboard(user32)
    try:
        return _holds(token)
    finally:
        user32.CloseClipboard()


def clipboard_forget(token: str) -> bool:
    """Empty the clipboard if it still holds what was set with ``token``.

    It stays open in between, so nothing copied meanwhile can be lost.
    """
    user32 = _dll("user32")
    _open_clipboard(user32)
    try:
        return _holds(token) and bool(user32.EmptyClipboard())
    finally:
        user32.CloseClipboard()


# ------------------------------------------------------- keyboard shortcuts


def hotkey_is_free(code: int) -> bool:
    """Whether no program has taken these keys (``code`` as in core.hotkey)."""
    user32 = _dll("user32")
    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    flags = code >> 8
    # Shortcuts count Shift, Ctrl, Alt as 1, 2, 4; this call has Shift and Alt swapped.
    modifiers = flags & 2 | (flags & 1) << 2 | (flags & 4) >> 2
    if user32.RegisterHotKey(None, 1, modifiers, code & 0xFF):
        user32.UnregisterHotKey(None, 1)
        return True
    return ctypes.get_last_error() != 1409  # type: ignore[attr-defined,unused-ignore]


def typed_with(code: int) -> str:
    """The character these keys type on the current keyboard layout, or ""."""
    user32 = _dll("user32")
    user32.GetKeyboardLayout.argtypes = [wt.DWORD]
    user32.GetKeyboardLayout.restype = wt.HANDLE
    user32.MapVirtualKeyExW.argtypes = [wt.UINT, wt.UINT, wt.HANDLE]
    user32.ToUnicodeEx.argtypes = [
        wt.UINT, wt.UINT, ctypes.c_char_p, wt.LPWSTR, ctypes.c_int, wt.UINT, wt.HANDLE,
    ]  # fmt: skip
    layout = user32.GetKeyboardLayout(0)
    held = bytearray(256)
    for flag, key in ((1, 0x10), (2, 0x11), (4, 0x12)):
        held[key] = 0x80 if code >> 8 & flag else 0
    key = code & 0xFF
    buffer = ctypes.create_unicode_buffer(8)
    scan = user32.MapVirtualKeyExW(key, 0, layout)
    # Flag 4: do not disturb an accent the user is in the middle of typing.
    count = user32.ToUnicodeEx(key, scan, bytes(held), buffer, len(buffer), 4, layout)
    text = buffer.value[: abs(count)]  # negative: an accent that waits for its letter
    return text if text.isprintable() else ""


# ---------------------------------------------------------------- shortcuts


class _ShellLink:
    """A shortcut in memory: the shell's IShellLinkW object and its IPersistFile side."""

    def __init__(self) -> None:
        self._ole32 = ole32 = _dll("ole32")
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
        ole32.CLSIDFromString.argtypes = [wt.LPCWSTR, ctypes.c_char_p]
        ole32.CoCreateInstance.argtypes = [
            ctypes.c_char_p, ctypes.c_void_p, wt.DWORD, ctypes.c_char_p, ctypes.c_void_p,
        ]  # fmt: skip
        self._link, self._file = ctypes.c_void_p(), ctypes.c_void_p()

    def __enter__(self) -> "_ShellLink":
        # Negative: this thread already chose another mode, which is fine too.
        self._started = self._ole32.CoInitializeEx(None, 2) >= 0
        try:
            kind = self._guid("{00021401-0000-0000-C000-000000000046}")
            wanted = self._guid("{000214F9-0000-0000-C000-000000000046}")
            result = self._ole32.CoCreateInstance(kind, None, 1, wanted, ctypes.byref(self._link))
            self._check(result, "shortcut")
            wanted = self._guid("{0000010B-0000-0000-C000-000000000046}")
            self._call(
                self._link, 0, "shortcut file",
                (ctypes.c_char_p, wanted), (ctypes.c_void_p, ctypes.byref(self._file)),
            )  # fmt: skip
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        for thing in (self._file, self._link):
            if thing:
                self._call(thing, 2, "")  # Release
        if self._started:
            self._ole32.CoUninitialize()

    @staticmethod
    def _check(result: int, what: str) -> None:
        if result < 0:
            code = result & 0xFFFF if result >> 16 & 0x1FFF == 7 else result
            text = ctypes.FormatError(code)  # type: ignore[attr-defined,unused-ignore]
            raise OSError(code, f"{what}: {text}")

    def _guid(self, text: str) -> Any:
        buffer = ctypes.create_string_buffer(16)
        self._check(self._ole32.CLSIDFromString(text, buffer), text)
        return buffer

    def _call(self, thing: Any, number: int, what: str, *args: tuple[Any, Any]) -> None:
        """Call method ``number`` of a COM object with (type, value) pairs."""
        table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        kinds = [kind for kind, _value in args]
        prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *kinds)  # type: ignore[attr-defined,unused-ignore]
        result = prototype(table[number])(thing, *(value for _kind, value in args))
        if number != 2:  # Release returns a count
            self._check(result, what)

    def set(self, number: int, what: str, *args: tuple[Any, Any]) -> None:
        self._call(self._link, number, what, *args)

    def text(self, number: int, what: str, *more: tuple[Any, Any]) -> str:
        buffer = ctypes.create_unicode_buffer(32768)
        self._call(
            self._link, number, what, (wt.LPWSTR, buffer), (ctypes.c_int, len(buffer)), *more
        )
        return buffer.value

    def save(self, path: str) -> None:
        self._call(self._file, 6, path, (wt.LPCWSTR, path), (wt.BOOL, True))

    def load(self, path: str) -> None:
        self._call(self._file, 5, path, (wt.LPCWSTR, path), (wt.DWORD, 0))


@dataclasses.dataclass(frozen=True, slots=True)
class Shortcut:
    target: str
    arguments: str = ""
    description: str = ""
    icon: str = ""
    icon_index: int = 0
    folder: str = ""  # what the program starts in
    hotkey: int = 0  # as in core.hotkey


def write_shortcut(path: str, shortcut: Shortcut) -> None:
    """Create or replace a .lnk file."""
    with _ShellLink() as link:
        link.set(20, shortcut.target, (wt.LPCWSTR, shortcut.target))
        link.set(11, "arguments", (wt.LPCWSTR, shortcut.arguments))
        link.set(7, "description", (wt.LPCWSTR, shortcut.description))
        link.set(9, "working folder", (wt.LPCWSTR, shortcut.folder))
        if shortcut.icon:
            index = (ctypes.c_int, shortcut.icon_index)
            link.set(17, "icon", (wt.LPCWSTR, shortcut.icon), index)
        link.set(13, "keyboard shortcut", (wt.WORD, shortcut.hotkey))
        link.save(path)


def read_shortcut(path: str) -> Shortcut:
    """What a .lnk file says, as stored: nothing is searched for or repaired."""
    with _ShellLink() as link:
        link.load(path)
        index, keys = ctypes.c_int(), wt.WORD()
        icon = link.text(16, "icon", (ctypes.c_void_p, ctypes.byref(index)))
        link.set(12, "keyboard shortcut", (ctypes.c_void_p, ctypes.byref(keys)))
        return Shortcut(
            target=link.text(3, "target", (ctypes.c_void_p, None), (wt.DWORD, 4)),  # raw path
            arguments=link.text(10, "arguments"),
            description=link.text(6, "description"),
            icon=icon,
            icon_index=index.value,
            folder=link.text(8, "working folder"),
            hotkey=keys.value,
        )


def notify_shortcut(path: str, *, created: bool) -> None:
    """Tell Explorer, which watches the keys of Start menu shortcuts."""
    if not IS_WINDOWS:
        return
    shell32 = _dll("shell32")
    shell32.SHChangeNotify.argtypes = [wt.LONG, wt.UINT, ctypes.c_wchar_p, ctypes.c_void_p]
    shell32.SHChangeNotify(0x2 if created else 0x4, 0x0005, path, None)  # SHCNE_CREATE, _DELETE


class _SHFILEOPSTRUCTW(ctypes.Structure):
    if ctypes.sizeof(ctypes.c_void_p) == 4:
        _pack_ = 1  # shellapi.h packs this structure on 32-bit Windows only
    _fields_ = (
        ("hwnd", wt.HWND),
        ("wFunc", wt.UINT),
        ("pFrom", ctypes.c_void_p),  # a list with NULs in it, so not a plain LPCWSTR
        ("pTo", wt.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wt.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wt.LPCWSTR),
    )


def _volume_root(path: str) -> str:
    """The drive root or mount point ``path`` is on, with a backslash at the end."""
    kernel32 = _dll("kernel32")
    kernel32.GetVolumePathNameW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
    root = ctypes.create_unicode_buffer(32768)
    if not kernel32.GetVolumePathNameW(os.path.abspath(path), root, len(root)):
        raise _last_error(path)
    return root.value


def has_recycle_bin(path: str) -> bool:
    """Only fixed drives have one; network shares and USB sticks do not."""
    kernel32 = _dll("kernel32")
    kernel32.GetDriveTypeW.argtypes = [wt.LPCWSTR]
    kernel32.GetDriveTypeW.restype = wt.UINT
    try:
        return bool(kernel32.GetDriveTypeW(_volume_root(path)) == 3)  # DRIVE_FIXED
    except OSError:
        return False


def volume_id(path: str) -> str:
    """The "{...}" id of the volume ``path`` is on."""
    kernel32 = _dll("kernel32")
    kernel32.GetVolumeNameForVolumeMountPointW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
    name = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeNameForVolumeMountPointW(_volume_root(path), name, len(name)):
        raise _last_error(path)
    return "{" + name.value.partition("{")[2].partition("}")[0] + "}"


def recycle(*paths: str) -> None:
    """Send files or folders to the Recycle Bin.

    When this raises, some of them may be there already: look at which ones still exist.
    """
    shell32 = _dll("shell32")
    # FO_DELETE; FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI
    # FOF_WANTNUKEWARNING (0x4000): where there is no Recycle Bin (network shares, some
    # removable drives, items over the quota) the shell would otherwise delete for
    # good and still report success.
    flags = 0x4 | 0x10 | 0x40 | 0x400 | 0x4000
    # Each path ends with a NUL, and another NUL ends the list.
    text = "".join(f"{os.path.abspath(path)}\0" for path in paths) + "\0"
    data = text.encode("utf-16-le", "surrogatepass")
    buffer = (ctypes.c_char * len(data)).from_buffer_copy(data)  # must outlive the call
    op = _SHFILEOPSTRUCTW(None, 3, ctypes.addressof(buffer), None, flags)
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
    result = shell32.SHFileOperationW(ctypes.byref(op))
    if result or op.fAnyOperationsAborted:
        raise OSError(result, f"could not move to the Recycle Bin: {', '.join(paths)}")


# ------------------------------------------------------ times and attributes


def set_creation_time(path: str, timestamp: float) -> None:
    kernel32 = _dll("kernel32")
    kernel32.CreateFileW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE,
    ]  # fmt: skip
    kernel32.CreateFileW.restype = wt.HANDLE
    kernel32.SetFileTime.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    # FILE_WRITE_ATTRIBUTES, share all, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (for folders)
    handle = kernel32.CreateFileW(path, 0x100, 0x7, None, 3, 0x02000000, None)
    if handle in (None, wt.HANDLE(-1).value):
        raise _last_error(path)
    try:
        value = int(timestamp * 10_000_000) + _EPOCH_AS_FILETIME
        filetime = wt.FILETIME(value & 0xFFFFFFFF, value >> 32)
        if not kernel32.SetFileTime(handle, ctypes.byref(filetime), None, None):
            raise _last_error(path)
    finally:
        kernel32.CloseHandle(handle)


def get_attributes(path: str) -> int:
    if not IS_WINDOWS:
        raise UnsupportedError("file attributes are only available on Windows")
    return os.stat(path, follow_symlinks=False).st_file_attributes


def set_attributes(path: str, attributes: int) -> None:
    kernel32 = _dll("kernel32")
    kernel32.SetFileAttributesW.argtypes = [wt.LPCWSTR, wt.DWORD]
    if not kernel32.SetFileAttributesW(path, attributes):
        raise _last_error(path)


# ------------------------------------------------------------ locked files


def delete_on_reboot(path: str) -> None:
    """Schedule deletion at next boot (requires administrator rights)."""
    kernel32 = _dll("kernel32")
    kernel32.MoveFileExW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
    if not kernel32.MoveFileExW(path, None, 0x4):  # MOVEFILE_DELAY_UNTIL_REBOOT
        raise _last_error(path)


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = (("dwProcessId", wt.DWORD), ("ProcessStartTime", wt.FILETIME))


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = (
        ("Process", _RM_UNIQUE_PROCESS),
        ("strAppName", wt.WCHAR * 256),
        ("strServiceShortName", wt.WCHAR * 64),
        ("ApplicationType", ctypes.c_int),
        ("AppStatus", wt.ULONG),
        ("TSSessionId", wt.DWORD),
        ("bRestartable", wt.BOOL),
    )


def locking_processes(path: str) -> list[tuple[int, str]]:
    """Processes holding ``path`` open, as (pid, application name)."""
    rm = _dll("rstrtmgr")
    session = wt.DWORD()
    key = ctypes.create_unicode_buffer(33)
    if rm.RmStartSession(ctypes.byref(session), 0, key):
        return []
    try:
        resources = (wt.LPCWSTR * 1)(path)
        if rm.RmRegisterResources(session, 1, resources, 0, None, 0, None):
            return []
        needed, count, reasons = wt.UINT(), wt.UINT(0), wt.DWORD()
        result = rm.RmGetList(
            session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reasons)
        )
        if result != 234 or not needed.value:  # ERROR_MORE_DATA
            return []
        infos = (_RM_PROCESS_INFO * needed.value)()
        count = wt.UINT(needed.value)
        if rm.RmGetList(
            session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons)
        ):
            return []
        return [(i.Process.dwProcessId, i.strAppName) for i in infos[: count.value]]
    finally:
        rm.RmEndSession(session)


# ------------------------------------------------------------------- paths


def unc_path(path: str) -> str:
    r"""UNC form of a path: the share for mapped drives, \\host\X$ otherwise."""
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return path
    drive, rest = os.path.splitdrive(path)
    if IS_WINDOWS:
        mpr = _dll("mpr")
        size = wt.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if mpr.WNetGetConnectionW(drive, buffer, ctypes.byref(size)) == 0:
            return buffer.value + rest
    return f"\\\\{socket.gethostname()}\\{drive.rstrip(':')}${rest}"


# ------------------------------------------------------------------ launch


def is_admin() -> bool:
    if not IS_WINDOWS:
        return os.geteuid() == 0  # type: ignore[attr-defined,unused-ignore]
    return bool(_dll("shell32").IsUserAnAdmin())


def run_elevated(program: str, args: list[str] | str, cwd: str | None = None) -> None:
    """Start a program through the UAC prompt. A text is passed on as it is (see core.cmdline)."""
    shell32 = _dll("shell32")
    shell32.ShellExecuteW.argtypes = [
        wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int,
    ]  # fmt: skip
    shell32.ShellExecuteW.restype = wt.HINSTANCE
    line = args if isinstance(args, str) else subprocess.list2cmdline(args)
    result = shell32.ShellExecuteW(None, "runas", program, line, cwd, 1)
    if (result or 0) <= 32:
        raise OSError(f"could not start elevated: {program}")


def notify_shell_changed(path: str | None = None) -> None:
    """Tell Explorer that associations or a folder's appearance changed."""
    if not IS_WINDOWS:
        return
    shell32 = _dll("shell32")
    shell32.SHChangeNotify.argtypes = [wt.LONG, wt.UINT, ctypes.c_wchar_p, ctypes.c_void_p]
    if path is None:
        shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    else:
        shell32.SHChangeNotify(0x00001000, 0x0005, path, None)  # SHCNE_UPDATEDIR, SHCNF_PATHW


# ------------------------------------------------------- Windows and Explorer


def shell_open(target: str, args: list[str], cwd: str | None = None) -> None:
    """Open a program, document or URI the way a double-click does.

    Unlike CreateProcess this can ask for administrator rights, which regedit, Task Manager
    and the like need. ``target`` must be a full path or a URI: Windows would look for a bare
    name in the current folder.
    """
    shell32 = _dll("shell32")
    shell32.ShellExecuteW.argtypes = [
        wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int,
    ]  # fmt: skip
    shell32.ShellExecuteW.restype = wt.HINSTANCE
    line = subprocess.list2cmdline(args) or None
    result = shell32.ShellExecuteW(None, "open", target, line, cwd, 1)
    if (result or 0) <= 32:
        raise OSError(f"could not open {target}")


def lock_workstation() -> None:
    if not _dll("user32").LockWorkStation():
        raise _last_error("lock")


def disconnect_session() -> None:
    """Back to the sign-in screen with everything left running."""
    wtsapi32 = _dll("wtsapi32")
    wtsapi32.WTSDisconnectSession.argtypes = [wt.HANDLE, wt.DWORD, wt.BOOL]
    if not wtsapi32.WTSDisconnectSession(None, 0xFFFFFFFF, False):  # WTS_CURRENT_SESSION
        raise _last_error("switch user")


def suspend() -> None:
    powrprof = _dll("powrprof")
    powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
    powrprof.SetSuspendState.restype = ctypes.c_ubyte
    if not powrprof.SetSuspendState(0, 0, 0):
        raise _last_error("sleep")


def taskbar_exists() -> bool:
    """Whether Explorer is running as the desktop."""
    user32 = _dll("user32")
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    return bool(user32.FindWindowW("Shell_TrayWnd", None))


def quit_explorer() -> None:
    """Ask the desktop to end, like Ctrl+Shift+right-click on the taskbar > Exit Explorer."""
    user32 = _dll("user32")
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    if taskbar := user32.FindWindowW("Shell_TrayWnd", None):
        user32.PostMessageW(taskbar, 0x5B4, 0, 0)


def session_id() -> int:
    kernel32 = _dll("kernel32")
    session = wt.DWORD()
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise _last_error("session")
    return session.value


def refresh_explorer() -> None:
    """Make open Explorer windows and the desktop read their view settings again."""
    user32 = _dll("user32")
    user32.FindWindowExW.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowExW.restype = wt.HWND
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    for name in ("Progman", "CabinetWClass"):
        window = None
        while window := user32.FindWindowExW(None, window, name, None):
            user32.PostMessageW(window, 0x111, 41504, 0)  # WM_COMMAND, View > Refresh
    notify_shell_changed()


def empty_recycle_bin() -> None:
    shell32 = _dll("shell32")
    shell32.SHEmptyRecycleBinW.argtypes = [wt.HWND, wt.LPCWSTR, wt.DWORD]
    shell32.SHEmptyRecycleBinW.restype = ctypes.c_long
    result = shell32.SHEmptyRecycleBinW(None, None, 0x7)  # no question, progress or sound
    if result < 0:
        raise OSError(result, f"could not empty the Recycle Bin (0x{result & 0xFFFFFFFF:08x})")


class _SHQUERYRBINFO(ctypes.Structure):
    if ctypes.sizeof(ctypes.c_void_p) == 4:
        _pack_ = 1
    _fields_ = (("cbSize", wt.DWORD), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64))


def recycle_bin_content() -> tuple[int, int]:
    """(items, bytes) in the Recycle Bins of all drives."""
    shell32 = _dll("shell32")
    shell32.SHQueryRecycleBinW.argtypes = [wt.LPCWSTR, ctypes.POINTER(_SHQUERYRBINFO)]
    shell32.SHQueryRecycleBinW.restype = ctypes.c_long
    info = _SHQUERYRBINFO(ctypes.sizeof(_SHQUERYRBINFO))
    result = shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
    if result < 0:
        raise OSError(result, "could not read the Recycle Bin")
    return info.i64NumItems, info.i64Size


def is_in_use(path: str) -> bool:
    """Whether a file cannot be deleted now: a program has it open, or it is not ours."""
    kernel32 = _dll("kernel32")
    kernel32.CreateFileW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE,
    ]  # fmt: skip
    kernel32.CreateFileW.restype = wt.HANDLE
    # DELETE access, sharing nothing: refused while anybody has the file open.
    # OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT (a link itself, not its target)
    handle = kernel32.CreateFileW(path, 0x10000, 0, None, 3, 0x00200000, None)
    if handle in (None, wt.HANDLE(-1).value):
        return True
    close_handle(handle)
    return False


def trim_memory() -> int:
    """Ask Windows to take unused memory from every process we may touch. Returns how many."""
    kernel32 = _dll("kernel32")
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.K32EmptyWorkingSet.argtypes = [wt.HANDLE]
    ids = (wt.DWORD * 65536)()
    used = wt.DWORD()
    if not kernel32.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(used)):
        raise _last_error("processes")
    done = 0
    for pid in ids[: used.value // ctypes.sizeof(wt.DWORD)]:
        # PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA
        if handle := kernel32.OpenProcess(0x500, False, pid):
            done += bool(kernel32.K32EmptyWorkingSet(handle))
            close_handle(handle)
    return done


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _INPUT(ctypes.Structure):
    # The real structure is a union whose largest member is MOUSEINPUT, 8 bytes longer.
    _fields_ = (("type", wt.DWORD), ("ki", _KEYBDINPUT), ("padding", ctypes.c_ubyte * 8))


def select_all_in_explorer() -> None:
    """Press Ctrl+A in the Explorer window or desktop that is in front."""
    user32 = _dll("user32")
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(user32.GetForegroundWindow(), name, len(name))
    if name.value not in ("CabinetWClass", "Progman", "WorkerW"):
        # In another program Ctrl+A could be followed by typing over everything.
        raise OSError("no Explorer window is in front")
    control, a, up = 0x11, 0x41, 0x2
    keys = [(control, 0), (a, 0), (a, up), (control, up)]
    events = (_INPUT * len(keys))(*(_INPUT(1, _KEYBDINPUT(k, 0, flags)) for k, flags in keys))
    if user32.SendInput(len(events), events, ctypes.sizeof(_INPUT)) != len(events):
        raise _last_error("select all")


def _secure_desktop() -> bool:
    """Ctrl+Alt+Del, the lock screen or a UAC prompt is showing."""
    user32 = _dll("user32")
    user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    user32.OpenInputDesktop.restype = wt.HANDLE
    user32.CloseDesktop.argtypes = [wt.HANDLE]
    desktop = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if desktop:
        user32.CloseDesktop(desktop)
    return not desktop


def block_input(seconds: float, *, mouse: bool, stop: Callable[[], bool]) -> None:
    """Swallow every key (and mouse event) until the time is up, ``stop`` or Ctrl+Alt+Del.

    Needs no administrator rights. Windows itself guarantees the way out: Ctrl+Alt+Del cannot
    be blocked, and the hooks vanish with this process.
    """
    user32, kernel32 = _dll("user32"), _dll("kernel32")
    callback = ctypes.WINFUNCTYPE(wt.LPARAM, ctypes.c_int, wt.WPARAM, wt.LPARAM)  # type: ignore[attr-defined,unused-ignore]
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, callback, wt.HINSTANCE, wt.DWORD]
    user32.SetWindowsHookExW.restype = wt.HANDLE
    user32.UnhookWindowsHookEx.argtypes = [wt.HANDLE]
    user32.CallNextHookEx.argtypes = [wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    user32.CallNextHookEx.restype = wt.LPARAM
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    def swallow(code: int, message: int, data: int) -> int:
        # Releases pass, or a key held down at the start would stay down for good.
        # WM_KEYUP, WM_SYSKEYUP, WM_LBUTTONUP, WM_RBUTTONUP, WM_MBUTTONUP
        if code < 0 or message in (0x101, 0x105, 0x202, 0x205, 0x208):
            return int(user32.CallNextHookEx(None, code, message, data))
        return 1

    hook = callback(swallow)  # must stay referenced while it is installed
    module = kernel32.GetModuleHandleW(None)
    handles = []
    try:
        for kind in (13, 14) if mouse else (13,):  # WH_KEYBOARD_LL, WH_MOUSE_LL
            handle = user32.SetWindowsHookExW(kind, hook, module, 0)
            if not handle:
                raise _last_error("block input")
            handles.append(handle)
        end = time.monotonic() + seconds
        message = wt.MSG()
        while time.monotonic() < end and not stop() and not _secure_desktop():
            # Hooks are called while this thread waits for messages.
            user32.MsgWaitForMultipleObjects(0, None, False, 100, 0x04FF)  # QS_ALLINPUT
            while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                pass
    finally:
        for handle in handles:
            user32.UnhookWindowsHookEx(handle)


# -------------------------------------------------------------- ownership


class _LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = (("Low", wt.DWORD), ("High", wt.LONG), ("Attributes", wt.DWORD))


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = (("Count", wt.DWORD), ("Privilege", _LUID_AND_ATTRIBUTES))


def _open_token(access: int) -> int:
    kernel32, advapi32 = _dll("kernel32"), _dll("advapi32")
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    token = wt.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), access, ctypes.byref(token)):
        raise _last_error("token")
    return int(token.value or 0)


def _enable_privilege(name: str) -> None:
    advapi32 = _dll("advapi32")
    advapi32.LookupPrivilegeValueW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p]
    advapi32.AdjustTokenPrivileges.argtypes = [
        wt.HANDLE, wt.BOOL, ctypes.POINTER(_TOKEN_PRIVILEGES), wt.DWORD,
        ctypes.c_void_p, ctypes.c_void_p,
    ]  # fmt: skip
    wanted = _TOKEN_PRIVILEGES(1, _LUID_AND_ATTRIBUTES(0, 0, 2))  # SE_PRIVILEGE_ENABLED
    if not advapi32.LookupPrivilegeValueW(None, name, ctypes.byref(wanted.Privilege)):
        raise _last_error(name)
    token = _open_token(0x28)  # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
    try:
        done = advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(wanted), 0, None, None)
        if not done or ctypes.get_last_error():  # type: ignore[attr-defined,unused-ignore]
            raise _last_error("administrator rights are needed")
    finally:
        close_handle(token)


def user_sid() -> str:
    """The SID of the account this process runs as, as text."""
    advapi32, kernel32 = _dll("advapi32"), _dll("kernel32")
    advapi32.GetTokenInformation.argtypes = [
        wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
    ]  # fmt: skip
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    token = _open_token(0x8)  # TOKEN_QUERY
    try:
        size = wt.DWORD()
        buffer = (ctypes.c_void_p * 64)()  # TOKEN_USER starts with a pointer to the SID
        if not advapi32.GetTokenInformation(
            token, 1, buffer, ctypes.sizeof(buffer), ctypes.byref(size)
        ):
            raise _last_error("account")
        text = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(buffer[0], ctypes.byref(text)):
            raise _last_error("account")
        try:
            return ctypes.wstring_at(text.value or 0)
        finally:
            kernel32.LocalFree(text)
    finally:
        close_handle(token)


def enable_file_privileges() -> None:
    """Let this process read and set the rules of files that shut it out, and list folders
    that do. Needs administrator rights."""
    for privilege in ("SeBackupPrivilege", "SeRestorePrivilege"):
        _enable_privilege(privilege)


_OWNER_AND_DACL = 0x1 | 0x4


def _open_rules(path: str, access: int) -> int:
    kernel32 = _dll("kernel32")
    kernel32.CreateFileW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE,
    ]  # fmt: skip
    kernel32.CreateFileW.restype = wt.HANDLE
    # Share all, OPEN_EXISTING. FILE_FLAG_BACKUP_SEMANTICS is what makes the privileges count
    # (and opens folders); FILE_FLAG_OPEN_REPARSE_POINT opens a link and not its target.
    handle = kernel32.CreateFileW(path, access, 0x7, None, 3, 0x02200000, None)
    if handle in (None, wt.HANDLE(-1).value):
        raise _last_error(path)
    return int(handle)


def get_security(path: str) -> str:
    """Owner and access rules of one item, as SDDL text."""
    advapi32, kernel32 = _dll("advapi32"), _dll("kernel32")
    pointer = ctypes.POINTER(ctypes.c_void_p)
    advapi32.GetSecurityInfo.argtypes = [
        wt.HANDLE, ctypes.c_int, wt.DWORD, pointer, pointer, pointer, pointer, pointer,
    ]  # fmt: skip
    advapi32.GetSecurityInfo.restype = wt.DWORD
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wt.DWORD, wt.DWORD, pointer, ctypes.c_void_p,
    ]  # fmt: skip
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor, text = ctypes.c_void_p(), ctypes.c_void_p()
    handle = _open_rules(path, 0x20000)  # READ_CONTROL
    try:
        code = advapi32.GetSecurityInfo(
            handle, 1, _OWNER_AND_DACL, None, None, None, None, ctypes.byref(descriptor)
        )
        if code:
            raise OSError(code, "cannot read the access rules")
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, _OWNER_AND_DACL, ctypes.byref(text), None
        ):
            raise _last_error("access rules")
        return ctypes.wstring_at(text.value or 0)
    finally:
        close_handle(handle)
        for memory in (descriptor, text):
            if memory:
                kernel32.LocalFree(memory)


def set_security(path: str, sddl: str, *, protected: bool) -> None:
    """Set owner and access rules of one item. What is in a folder is not touched.

    Take ``sddl`` and ``protected`` from ``ownership.writable``.
    """
    advapi32, kernel32 = _dll("advapi32"), _dll("kernel32")
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi32.SetKernelObjectSecurity.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise _last_error("access rules")
    try:
        handle = _open_rules(path, 0x40000 | 0x80000)  # WRITE_DAC | WRITE_OWNER
        try:
            # PROTECTED_ or UNPROTECTED_DACL_SECURITY_INFORMATION
            what = _OWNER_AND_DACL | (0x80000000 if protected else 0x20000000)
            if not advapi32.SetKernelObjectSecurity(handle, what, descriptor):
                raise _last_error(path)
        finally:
            close_handle(handle)
    finally:
        kernel32.LocalFree(descriptor)
