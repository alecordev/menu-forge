"""Take a secret off the clipboard after a while, unless something else was copied since.

A small process of its own does the waiting, so that the command and its terminal can close.
It recognises the secret by a random mark that was put on the clipboard with it, never by
its text, and looks at the mark and clears in one step.
"""

import os
import subprocess
import time

from menuforge.core import winapi
from menuforge.errors import CommandError

_DETACHED, _BREAKAWAY = 0x00000008, 0x01000000


def start(token: str, seconds: int) -> None:
    from menuforge.shell.menu import launcher_argv

    try:
        argv = [*launcher_argv(), "--forget", token, str(seconds)]
    except CommandError as exc:
        raise OSError(f"it stays there until you copy something else: {exc}") from None
    # The single-file build unpacks itself per run; without this the child would use the
    # parent's files, which are deleted when the parent ends.
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    # Not the current folder: it could not be deleted or renamed while this waits.
    folder = winapi.system_folder()
    for flags in (_DETACHED | _BREAKAWAY, _DETACHED):
        try:
            # No inherited output, or a script reading ours would wait as long as this does.
            subprocess.Popen(
                argv,
                cwd=folder,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return
        except PermissionError:
            if flags == _DETACHED:  # some terminals do not let a process outlive them
                raise


def run(token: str, seconds: float) -> None:
    """The waiting process. Ends early when the secret is gone anyway."""
    deadline = time.monotonic() + seconds
    seen = winapi.clipboard_sequence()
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(left, 1.0))
        if (now := winapi.clipboard_sequence()) != seen:
            seen = now
            try:
                if not winapi.clipboard_has(token):
                    return
            except OSError:
                pass  # another program has it open: look again at the end
    for _ in range(20):
        try:
            winapi.clipboard_forget(token)
            return
        except OSError:
            time.sleep(0.5)
