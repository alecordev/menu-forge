"""Entry point of the stand-alone build (used by menuforge.spec only).

One script serves both programs, because they share every byte except the
Windows subsystem flag: ``menuforge.exe`` is the console CLI, ``menuforgew.exe``
is the windowless launcher that Explorer starts. The file name decides.
"""

import sys
from pathlib import Path


def main() -> int:
    if Path(sys.executable).stem.lower() == "menuforgew":
        from menuforge.shell.launcher import main as run
    else:
        from menuforge.cli import main as run
    return run()


if __name__ == "__main__":
    sys.exit(main())
