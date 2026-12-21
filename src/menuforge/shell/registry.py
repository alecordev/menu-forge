r"""Registry access behind a small interface, with an in-memory fake for tests.

Keys are written as ``HIVE\path`` with HIVE one of HKCU, HKCR, HKLM. The real
backend refuses to write outside HKCU: MenuForge is per-user and never needs
administrator rights to install its menu.
"""

import sys
from typing import Any, Protocol

from menuforge.errors import UnsupportedError

Value = str | int
# A key with everything below it, exactly as stored:
#   {"values": {name: [registry type, data]}, "subkeys": {name: Tree}}
Tree = dict[str, Any]
REG_SZ, REG_DWORD = 1, 4


class RegistryBackend(Protocol):
    def export(self, key: str) -> Tree | None:
        """The whole key with value types kept, or None if it does not exist.

        Unlike the lenient readers below this raises on a read error: a backup
        that silently misses part of a key is worse than no backup.
        """
        ...

    def set_raw(self, key: str, name: str, kind: int, data: Any) -> None:
        """Write a value with an explicit registry type (used to restore backups)."""
        ...

    def create_key(self, key: str) -> None: ...

    def exists(self, key: str) -> bool: ...

    def subkeys(self, key: str) -> list[str]: ...

    def values(self, key: str) -> dict[str, Value]: ...

    def set_value(self, key: str, name: str, value: Value) -> None: ...

    def delete_value(self, key: str, name: str) -> None: ...

    def delete_tree(self, key: str) -> None: ...


def split_key(key: str) -> tuple[str, str]:
    hive, _, path = key.partition("\\")
    if hive not in ("HKCU", "HKCR", "HKLM"):
        raise ValueError(f"registry key must start with HKCU, HKCR or HKLM: {key}")
    return hive, path


class MemoryRegistry:
    """Dictionary-backed registry. Key names are case-insensitive, like the real one."""

    def __init__(self) -> None:
        self._keys: dict[str, tuple[str, dict[str, Value]]] = {}
        self._kinds: dict[str, dict[str, int]] = {}  # only for values written by set_raw

    def _ensure(self, key: str) -> dict[str, Value]:
        split_key(key)
        parts = key.split("\\")
        for depth in range(1, len(parts) + 1):
            partial = "\\".join(parts[:depth])
            self._keys.setdefault(partial.lower(), (partial, {}))
        return self._keys[key.lower()][1]

    def export(self, key: str) -> Tree | None:
        if key.lower() not in self._keys:
            return None
        values = self._keys[key.lower()][1]
        kinds = self._kinds.get(key.lower(), {})
        return {
            "values": {
                name: [kinds.get(name, REG_DWORD if isinstance(value, int) else REG_SZ), value]
                for name, value in values.items()
            },
            "subkeys": {child: self.export(f"{key}\\{child}") for child in self.subkeys(key)},
        }

    def _stored_name(self, key: str, name: str) -> str:
        """The spelling a value already has: value names are case-insensitive too."""
        values = self._keys.get(key.lower(), ("", {}))[1]
        return next((n for n in values if n.lower() == name.lower()), name)

    def set_raw(self, key: str, name: str, kind: int, data: Any) -> None:
        name = self._stored_name(key, name)
        self._ensure(key)[name] = data
        self._kinds.setdefault(key.lower(), {})[name] = kind

    def create_key(self, key: str) -> None:
        self._ensure(key)

    def exists(self, key: str) -> bool:
        return key.lower() in self._keys

    def subkeys(self, key: str) -> list[str]:
        prefix = key.lower() + "\\"
        return sorted(
            original[len(prefix) :]
            for lowered, (original, _) in self._keys.items()
            if lowered.startswith(prefix) and "\\" not in lowered[len(prefix) :]
        )

    def values(self, key: str) -> dict[str, Value]:
        return dict(self._keys.get(key.lower(), ("", {}))[1])

    def set_value(self, key: str, name: str, value: Value) -> None:
        name = self._stored_name(key, name)
        self._ensure(key)[name] = value
        self._kinds.get(key.lower(), {}).pop(name, None)

    def delete_value(self, key: str, name: str) -> None:
        if key.lower() in self._keys:
            self._keys[key.lower()][1].pop(self._stored_name(key, name), None)

    def delete_tree(self, key: str) -> None:
        lowered = key.lower()
        for existing in [k for k in self._keys if k == lowered or k.startswith(lowered + "\\")]:
            del self._keys[existing]
            self._kinds.pop(existing, None)


class WinRegistry:
    """The real registry (Windows only)."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise UnsupportedError("the Windows registry is only available on Windows")
        import winreg

        self._winreg = winreg
        self._hives = {
            "HKCU": winreg.HKEY_CURRENT_USER,
            "HKCR": winreg.HKEY_CLASSES_ROOT,
            "HKLM": winreg.HKEY_LOCAL_MACHINE,
        }

    def _open(self, key: str, write: bool = False):  # type: ignore[no-untyped-def]
        hive, path = split_key(key)
        if write and hive != "HKCU":
            raise PermissionError(f"refusing to write outside HKCU: {key}")
        access = self._winreg.KEY_READ | (self._winreg.KEY_WRITE if write else 0)
        if write:
            return self._winreg.CreateKeyEx(self._hives[hive], path, 0, access)
        return self._winreg.OpenKey(self._hives[hive], path, 0, access)

    def export(self, key: str) -> Tree | None:
        try:
            handle = self._open(key)
        except FileNotFoundError:
            return None
        with handle:
            subkey_count, value_count, _modified = self._winreg.QueryInfoKey(handle)
            values = {}
            for i in range(value_count):
                name, data, kind = self._winreg.EnumValue(handle, i)
                values[name] = [kind, data]
            children = [self._winreg.EnumKey(handle, i) for i in range(subkey_count)]
        subkeys = {}
        for child in children:
            tree = self.export(f"{key}\\{child}")
            if tree is not None:  # removed by someone else while we were reading
                subkeys[child] = tree
        return {"values": values, "subkeys": subkeys}

    def set_raw(self, key: str, name: str, kind: int, data: Any) -> None:
        with self._open(key, write=True) as handle:
            self._winreg.SetValueEx(handle, name, 0, kind, data)

    def create_key(self, key: str) -> None:
        self._open(key, write=True).Close()

    def exists(self, key: str) -> bool:
        try:
            self._open(key).Close()
        except OSError:
            return False
        return True

    def subkeys(self, key: str) -> list[str]:
        try:
            with self._open(key) as handle:
                count = self._winreg.QueryInfoKey(handle)[0]
                return [self._winreg.EnumKey(handle, i) for i in range(count)]
        except OSError:
            return []

    def values(self, key: str) -> dict[str, Value]:
        try:
            with self._open(key) as handle:
                count = self._winreg.QueryInfoKey(handle)[1]
                result: dict[str, Value] = {}
                for i in range(count):
                    name, value, _kind = self._winreg.EnumValue(handle, i)
                    result[name] = value if isinstance(value, int) else str(value)
                return result
        except OSError:
            return {}

    def set_value(self, key: str, name: str, value: Value) -> None:
        kind = self._winreg.REG_DWORD if isinstance(value, int) else self._winreg.REG_SZ
        with self._open(key, write=True) as handle:
            self._winreg.SetValueEx(handle, name, 0, kind, value)

    def delete_value(self, key: str, name: str) -> None:
        if split_key(key)[0] != "HKCU":
            raise PermissionError(f"refusing to write outside HKCU: {key}")
        if not self.exists(key):
            return  # opening for writing would create the key
        try:
            with self._open(key, write=True) as handle:
                self._winreg.DeleteValue(handle, name)
        except FileNotFoundError:
            pass

    def delete_tree(self, key: str) -> None:
        hive, path = split_key(key)
        if hive != "HKCU":
            raise PermissionError(f"refusing to delete outside HKCU: {key}")
        if not self.exists(key):
            return
        for child in self.subkeys(key):
            self.delete_tree(f"{key}\\{child}")
        self._winreg.DeleteKey(self._hives[hive], path)
