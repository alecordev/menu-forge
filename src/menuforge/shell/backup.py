r"""Backups and rollback for every registry change MenuForge makes.

The rule is "no backup, no change": before a key or value is touched, what is
there now is captured with its exact value types and written to the state
folder twice, as JSON (what ``menuforge shell restore`` reads) and as a ``.reg``
file that puts the same state back by double-clicking it, even if MenuForge
itself is broken or gone. If the backup cannot be written the change does not
happen; if the change fails half-way it is rolled back from the capture.

A backup records only the keys the change is about. Restoring refuses anything
outside the short list of places MenuForge is allowed to write (its own menu
keys, the ``LegacyDisable`` switch of a verb and its marker, the per-user ``Blocked`` list, and
what shell/explorer.py sets), so an edited or damaged backup file cannot be used to delete
other registry keys.
"""

import contextlib
import dataclasses
import datetime as dt
import json
import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from menuforge import __version__
from menuforge.core import lock, paths
from menuforge.errors import CommandError
from menuforge.shell.registry import REG_DWORD, REG_SZ, RegistryBackend, Tree

FORMAT = 1
KEEP = 40  # backups kept, of the registry and of Send To each; older ones are pruned
_HIVES = {"HKCU": "HKEY_CURRENT_USER", "HKCR": "HKEY_CLASSES_ROOT", "HKLM": "HKEY_LOCAL_MACHINE"}
_REG_EXPAND_SZ, _REG_MULTI_SZ, _REG_QWORD = 2, 7, 11
_STAMP = "%Y%m%d-%H%M%S-%f"
_STAMPED = re.compile(r"\d{8}-\d{6}-\d{6}")


@dataclasses.dataclass(slots=True)
class ValueRef:
    """One registry value as it was: ``value`` is [type, data], or None if absent."""

    key: str
    name: str
    key_existed: bool
    value: list[Any] | None


@dataclasses.dataclass(slots=True)
class Snapshot:
    reason: str
    created: str
    trees: dict[str, Tree | None]  # key -> everything under it (None: it did not exist)
    values: list[ValueRef]
    path: Path | None = None


def backups_dir() -> Path:
    return paths.state_dir() / "backups"


def stamp() -> str:
    return dt.datetime.now().strftime(_STAMP)


def is_stamped(path: Path) -> bool:
    return _STAMPED.match(path.name) is not None


def next_stamp(existing: Iterable[Path]) -> str:
    """A stamp that sorts after every existing backup, even if the clock went back.

    "Newest" is decided by file name. Without this, a backup made after the end of
    daylight saving time or a clock correction would sort below older ones: restore
    would pick the wrong one, and pruning could delete the one just made.
    """
    now = stamp()
    newest = next((m.group() for p in existing if (m := _STAMPED.match(p.name))), "")
    if newest < now:
        return now
    try:
        later = dt.datetime.strptime(newest, _STAMP) + dt.timedelta(microseconds=1)
    except (ValueError, OverflowError):
        return now
    return later.strftime(_STAMP)


# ------------------------------------------------------------------- capture


def capture(
    backend: RegistryBackend,
    reason: str,
    tree_keys: Iterable[str] = (),
    value_refs: Iterable[tuple[str, str]] = (),
) -> Snapshot:
    trees = {key: backend.export(key) for key in tree_keys}
    values = []
    for key, name in value_refs:
        tree = backend.export(key)
        found = None
        if tree is not None:
            found = next((v for n, v in tree["values"].items() if n.lower() == name.lower()), None)
        values.append(ValueRef(key, name, tree is not None, found))
    created = dt.datetime.now().isoformat(timespec="seconds")
    return Snapshot(reason, created, trees, values)


# ------------------------------------------------------------ JSON round trip


def _encode(node: Any) -> Any:
    if isinstance(node, bytes):
        return {"hex": node.hex()}
    if isinstance(node, dict):
        return {key: _encode(value) for key, value in node.items()}
    if isinstance(node, list | tuple):
        return [_encode(value) for value in node]
    return node


def _decode(node: Any) -> Any:
    if isinstance(node, dict):
        if set(node) == {"hex"} and isinstance(node["hex"], str):
            return bytes.fromhex(node["hex"])
        return {key: _decode(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_decode(value) for value in node]
    return node


def _check_tree(tree: Any, where: str) -> None:
    ok = (
        isinstance(tree, dict)
        and isinstance(tree.get("values"), dict)
        and isinstance(tree.get("subkeys"), dict)
        and all(
            isinstance(v, list) and len(v) == 2 and isinstance(v[0], int)
            for v in tree["values"].values()
        )
    )
    if not ok:
        raise CommandError(f"{where}: not a MenuForge registry backup")
    for name, child in tree["subkeys"].items():
        if not name or "\\" in name:
            raise CommandError(f"{where}: invalid key name {name!r}")
        _check_tree(child, where)


def load(path: Path) -> Snapshot:
    try:
        data = _decode(json.loads(path.read_text("utf-8")))
    except (OSError, ValueError) as exc:
        raise CommandError(f"{path}: cannot read the backup ({exc})") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise CommandError(f"{path}: not a MenuForge registry backup (format {FORMAT})")
    try:
        trees = dict(data["trees"])
        values = [ValueRef(**ref) for ref in data["values"]]
        reason, created = str(data["reason"]), str(data["created"])
    except (KeyError, TypeError, ValueError):
        raise CommandError(f"{path}: not a MenuForge registry backup") from None
    for key, tree in trees.items():
        if tree is not None:
            _check_tree(tree, f"{path}: {key}")
    for ref in values:
        valid = ref.value is None or (
            isinstance(ref.value, list) and len(ref.value) == 2 and isinstance(ref.value[0], int)
        )
        if not (isinstance(ref.key, str) and isinstance(ref.name, str) and valid):
            raise CommandError(f"{path}: not a MenuForge registry backup")
    return Snapshot(reason, created, trees, values, path)


# ------------------------------------------------------------------ .reg text


def _reg_key(key: str) -> str:
    hive, _, rest = key.partition("\\")
    return f"{_HIVES[hive]}\\{rest}"


def _reg_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _reg_value(kind: int, data: Any) -> str:
    if kind == REG_SZ and isinstance(data, str) and "\n" not in data and "\r" not in data:
        return f'"{_reg_text(data)}"'
    if kind == REG_DWORD and isinstance(data, int):
        return f"dword:{data & 0xFFFFFFFF:08x}"
    if isinstance(data, str):
        raw = (data + "\0").encode("utf-16-le", "surrogatepass")
    elif isinstance(data, list):
        raw = ("".join(f"{item}\0" for item in data) + "\0").encode("utf-16-le", "surrogatepass")
    elif isinstance(data, int):
        raw = (data & (2**64 - 1)).to_bytes(8 if kind == _REG_QWORD else 4, "little")
    else:
        raw = bytes(data or b"")
    return f"hex({kind:x}):" + ",".join(f"{byte:02x}" for byte in raw)


def _reg_name(name: str) -> str:
    return f'"{_reg_text(name)}"' if name else "@"


def _reg_tree(key: str, tree: Tree, lines: list[str]) -> None:
    lines += ["", f"[{_reg_key(key)}]"]
    lines += [f"{_reg_name(name)}={_reg_value(*value)}" for name, value in tree["values"].items()]
    for name, child in tree["subkeys"].items():
        _reg_tree(f"{key}\\{name}", child, lines)


def reg_text(snapshot: Snapshot) -> str:
    """A .reg file that puts back what the snapshot recorded."""
    lines = [
        "Windows Registry Editor Version 5.00",
        "",
        f"; MenuForge {__version__} backup taken {snapshot.created} before: {snapshot.reason}",
        "; Importing this file puts these keys back the way they were at that moment.",
    ]
    for key, tree in snapshot.trees.items():
        lines += ["", f"[-{_reg_key(key)}]"]
        if tree is not None:
            _reg_tree(key, tree, lines)
    for ref in snapshot.values:
        # A value that did not exist is removed again ("name"=-). The key is left
        # in place even if it was created for it: an empty key changes nothing.
        setting = "-" if ref.value is None else _reg_value(*ref.value)
        lines += ["", f"[{_reg_key(ref.key)}]", f"{_reg_name(ref.name)}={setting}"]
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------------- files


def _write(path: Path, data: bytes) -> None:
    temp = path.with_name(path.name + ".partial")
    temp.write_bytes(data)
    os.replace(temp, path)


def save(snapshot: Snapshot) -> Path:
    folder = backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", snapshot.reason.lower()).strip("-") or "change"
    path = folder / f"{next_stamp(listing())}-{slug}.json"
    document = {
        "format": FORMAT,
        "app_version": __version__,
        "reason": snapshot.reason,
        "created": snapshot.created,
        "trees": snapshot.trees,
        "values": [dataclasses.asdict(ref) for ref in snapshot.values],
    }
    _write(path, json.dumps(_encode(document), indent=1).encode("utf-8"))
    # The registry can hold text that is not valid Unicode; it must not block a backup.
    _write(path.with_suffix(".reg"), reg_text(snapshot).encode("utf-16", "surrogatepass"))
    snapshot.path = path
    for old in listing()[KEEP:]:
        # The backup is already made: an old one that is open elsewhere only stays longer.
        with contextlib.suppress(OSError):
            old.unlink(missing_ok=True)
            old.with_suffix(".reg").unlink(missing_ok=True)
    return path


def listing() -> list[Path]:
    """Registry backups, newest first."""
    try:
        return sorted(backups_dir().glob("*.json"), reverse=True)
    except OSError:
        return []


def find(name: str | None) -> Path:
    """The newest backup, or the one whose file name starts with ``name``."""
    found = listing()
    if not found:
        raise CommandError(f"there are no backups in {backups_dir()}")
    if not name:
        return found[0]
    matches = [p for p in found if p.name.lower().startswith(name.lower())]
    if len(matches) != 1:
        problem = "no backup" if not matches else f"{len(matches)} backups"
        raise CommandError(f"{problem} named {name!r}; see 'menuforge shell backups'")
    return matches[0]


# -------------------------------------------------------------------- restore


def _check_allowed(snapshot: Snapshot) -> None:
    """Refuse to restore anything outside the places MenuForge may write."""
    from menuforge.shell import apps, explorer, menu

    for key in (*snapshot.trees, *(ref.key for ref in snapshot.values)):
        if not key.startswith("HKCU\\"):
            raise CommandError(f"backup names a key MenuForge does not own: {key}")
    roots = [root.lower() for root in menu.TARGETS.values()]
    for key in snapshot.trees:
        root, _, name = key.rpartition("\\")
        if root.lower() not in roots or not menu.is_owned(name):
            raise CommandError(f"backup names a key MenuForge does not own: {key}")
    verb_roots = [f"{apps.USER_CLASSES}\\{scope}\\shell".lower() for scope in apps.CLASSES]
    for ref in snapshot.values:
        root, _, verb = ref.key.rpartition("\\")
        names = (apps.SWITCH.lower(), apps.MARKER.lower())
        switch = root.lower() in verb_roots and bool(verb) and ref.name.lower() in names
        blocked = ref.key.lower() == apps.BLOCKED.lower() and ref.name.startswith("{")
        if not (switch or blocked or explorer.may_restore(ref.key, ref.name)):
            raise CommandError(
                f"backup names a value MenuForge does not manage: {ref.key} [{ref.name}]"
            )


def _write_tree(backend: RegistryBackend, key: str, tree: Tree) -> None:
    backend.create_key(key)
    for name, (kind, data) in tree["values"].items():
        backend.set_raw(key, name, kind, data)
    for name, child in tree["subkeys"].items():
        _write_tree(backend, f"{key}\\{name}", child)


def apply(backend: RegistryBackend, snapshot: Snapshot) -> None:
    """Put the registry back to what ``snapshot`` recorded.

    A key that cannot be restored does not stop the others: everything that can be
    put back is, and then the failures are raised together.
    """
    _check_allowed(snapshot)
    failures = []
    for key, tree in snapshot.trees.items():
        try:
            backend.delete_tree(key)
            if tree is not None:
                _write_tree(backend, key, tree)
        except OSError as exc:
            failures.append(f"{key}: {exc}")
    for ref in snapshot.values:
        try:
            _restore_value(backend, ref)
        except OSError as exc:
            failures.append(f"{ref.key} [{ref.name}]: {exc}")
    if failures:
        raise OSError("; ".join(failures))


def _restore_value(backend: RegistryBackend, ref: ValueRef) -> None:
    if ref.value is not None:
        backend.set_raw(ref.key, ref.name, ref.value[0], ref.value[1])
        return
    backend.delete_value(ref.key, ref.name)
    if not ref.key_existed:
        delete_if_empty(backend, ref.key)  # the key existed only to hold that value


def delete_if_empty(backend: RegistryBackend, key: str) -> None:
    now = backend.export(key)
    if now is not None and not now["values"] and not now["subkeys"]:
        backend.delete_tree(key)


@contextlib.contextmanager
def guarded(
    backend: RegistryBackend,
    reason: str,
    tree_keys: Iterable[str] = (),
    value_refs: Iterable[tuple[str, str]] = (),
) -> Iterator[Snapshot]:
    """Back up, run the change, and roll it back if it does not complete.

    Holds the settings lock throughout. Callers that read the state to decide what to
    change must take it themselves, before reading (it can be taken twice).
    """
    with lock.settings():
        yield from _guarded(backend, reason, tree_keys, value_refs)


def _guarded(
    backend: RegistryBackend,
    reason: str,
    tree_keys: Iterable[str],
    value_refs: Iterable[tuple[str, str]],
) -> Iterator[Snapshot]:
    try:
        snapshot = capture(backend, reason, tree_keys, value_refs)
        save(snapshot)
    except OSError as exc:
        raise CommandError(
            f"{reason}: nothing was changed, because the backup could not be made ({exc})"
        ) from None
    try:
        yield snapshot
    except BaseException as exc:
        try:
            apply(backend, snapshot)
        except Exception as undo:  # report both, and where the manual way back is
            by_hand = snapshot.path.with_suffix(".reg") if snapshot.path else backups_dir()
            raise CommandError(
                f"{reason} failed ({exc}) and the automatic rollback failed too ({undo}). "
                f"To restore by hand, import {by_hand}"
            ) from exc
        if isinstance(exc, Exception):
            raise CommandError(
                f"{reason} failed and was rolled back, nothing changed: {exc}"
            ) from exc
        raise


@lock.settings()
def restore(backend: RegistryBackend, name: str | None = None) -> tuple[Snapshot, Path]:
    """Restore a backup. The state it replaces is backed up first, so this can be undone.

    Returns the restored snapshot and the path of the backup of what it replaced.
    """
    from menuforge.shell import menu

    snapshot = load(find(name))
    _check_allowed(snapshot)
    if snapshot.trees:
        # Menu keys that exist now but are not in the backup did not exist when it
        # was taken (a menu backup always covers every owned key), so they go.
        known = {key.lower() for key in snapshot.trees}
        for key in menu.owned_keys(backend):
            if key.lower() not in known:
                snapshot.trees[key] = None
    refs = [(ref.key, ref.name) for ref in snapshot.values]
    label = snapshot.path.stem if snapshot.path else snapshot.reason
    with guarded(backend, f"restore of {label}", snapshot.trees, refs) as before:
        apply(backend, snapshot)
    assert before.path is not None
    return snapshot, before.path
