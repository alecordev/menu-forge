"""Locks between MenuForge processes.

Only changes to MenuForge's own settings, undo, and syncs of the same folder are
serialised. File commands run side by side on purpose: Explorer starts one process per
selected item, and other programs change files too, so those commands are made safe by
never replacing a file they did not expect (see ``FileOps``), not by a lock.

The locks are named Windows mutexes. Windows releases them when their owner exits, however
it exits, so a crash cannot leave anything locked. They belong to the Windows user and not
to a state folder, because two copies with different MENUFORGE_HOME still share one
registry. The owning thread may take a lock it already holds. Off Windows, where there
is no Explorer integration to protect, they do nothing.
"""

import contextlib
import hashlib
import os
import time
from collections.abc import Iterator
from pathlib import Path

from menuforge.core import winapi
from menuforge.errors import CommandError

WAIT = 10.0  # seconds to wait for another process before giving up
NAMESPACE = "MenuForge"  # tests use their own, so they never wait for a real MenuForge
_SLICE = 0.2  # wait in short steps so that Ctrl+C still works


def _name(kind: str, detail: str = "") -> str:
    # Hashed: a mutex name may not contain backslashes and is limited in length.
    digest = hashlib.sha256(f"{winapi.user_name()}\0{detail}".encode("utf-8", "surrogatepass"))
    return f"Global\\{NAMESPACE}-{kind}-{digest.hexdigest()[:32]}"


@contextlib.contextmanager
def exclusive(name: str, busy: str) -> Iterator[None]:
    """Hold the mutex ``name``, or raise CommandError(busy) after WAIT seconds."""
    deadline = time.monotonic() + WAIT
    while True:
        try:
            handle, _existed = winapi.create_mutex(name)
            break
        except PermissionError:
            # It belongs to an elevated MenuForge: it exists, but we may not wait on it.
            if time.monotonic() >= deadline:
                raise CommandError(busy) from None
            time.sleep(_SLICE)
    try:
        while not winapi.wait_mutex(handle, _SLICE):
            if time.monotonic() >= deadline:
                raise CommandError(busy)
        try:
            yield
        finally:
            winapi.release_mutex(handle)
    finally:
        winapi.close_handle(handle)


@contextlib.contextmanager
def settings() -> Iterator[None]:
    """One process at a time may change the registry, Send To or the on/off state."""
    if not winapi.IS_WINDOWS:
        yield
        return
    busy = "another MenuForge is changing settings right now; nothing was changed. Try again"
    with exclusive(_name("settings"), busy):
        yield


@contextlib.contextmanager
def undo() -> Iterator[None]:
    """Two undos at once would revert the same batch."""
    if not winapi.IS_WINDOWS:
        yield
        return
    with exclusive(_name("undo"), "another 'menuforge undo' is running; nothing was changed"):
        yield


@contextlib.contextmanager
def folders(*used: Path) -> Iterator[None]:
    """Refuse at once if another sync uses one of these folders, or one inside or around it.

    The existence of a named mutex is the marker, so nobody waits on these. Each folder
    has a "use" mark, and all folders above it an "inside" mark; whichever of two
    overlapping syncs starts second finds one of the two.
    """
    if not winapi.IS_WINDOWS:
        yield
        return
    handles: list[int] = []

    def mark(kind: str, folder: str) -> bool:
        """Set a mark. Returns whether another process had already set it."""
        try:
            handle, existed = winapi.create_mutex(_name(kind, folder))
        except PermissionError:
            return True
        handles.append(handle)
        return existed

    def taken(kind: str, folder: str) -> bool:
        try:
            handle, existed = winapi.create_mutex(_name(kind, folder))
        except PermissionError:
            return True
        winapi.close_handle(handle)
        return existed

    try:
        with exclusive(_name("sync-start"), "another sync is starting; nothing was changed"):
            real = [Path(os.path.normcase(os.path.realpath(folder))) for folder in used]
            for folder in real:
                above = [str(parent) for parent in folder.parents]
                if (
                    taken("use", str(folder))
                    or taken("inside", str(folder))
                    or any(taken("use", parent) for parent in above)
                ):
                    raise CommandError(
                        f"sync: another sync is using {folder} or a folder that overlaps it; "
                        "nothing was changed"
                    )
            for folder in real:
                mark("use", str(folder))
                for parent in folder.parents:
                    mark("inside", str(parent))
        yield
    finally:
        for handle in handles:
            winapi.close_handle(handle)
