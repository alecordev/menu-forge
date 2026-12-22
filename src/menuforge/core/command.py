"""Command base class. A command is: metadata + an options dataclass + run()."""

import dataclasses
from abc import ABC, abstractmethod
from typing import Any, ClassVar

from menuforge.core.context import Context
from menuforge.core.options import NoOptions
from menuforge.errors import CommandError


@dataclasses.dataclass(frozen=True, slots=True)
class Accepts:
    """What selection a command can work on. Drives menu visibility and validation."""

    files: bool = True
    dirs: bool = True
    background: bool = False
    min: int = 1
    max: int | None = None
    extensions: tuple[str, ...] = ()


class Command(ABC):
    """Base class for built-in and plugin commands.

    Subclasses set the class attributes and implement :meth:`run`. They must
    change the file system only through ``ctx.fs`` and report through
    ``ctx.report``; see AGENTS.md for the full contract.
    """

    name: ClassVar[str]
    title: ClassVar[str]
    description: ClassVar[str] = ""
    group: ClassVar[str] = "General"
    accepts: ClassVar[Accepts] = Accepts()
    #: Deletes or overwrites user data: the GUI previews it with a dry run first.
    destructive: ClassVar[bool] = False
    #: The result is the point (sizes, hashes): the GUI always shows the report.
    informational: ClassVar[bool] = False
    Options: ClassVar[type] = NoOptions

    @abstractmethod
    def run(self, ctx: Context, opts: Any) -> None: ...

    def check_selection(self, ctx: Context) -> None:
        acc, count = self.accepts, len(ctx.selection)
        if count < acc.min:
            need = "at least one item" if acc.min == 1 else f"at least {acc.min} items"
            raise CommandError(f"{self.name}: select {need}")
        if acc.max is not None and count > acc.max:
            raise CommandError(f"{self.name}: works on at most {acc.max} item(s), got {count}")
        for path in ctx.selection:
            if not path.exists() and not path.is_symlink():
                raise CommandError(f"{self.name}: not found: {path}")
            is_dir = path.is_dir()
            if is_dir and not acc.dirs:
                raise CommandError(f"{self.name}: works on files, not folders: {path}")
            if not is_dir and not acc.files:
                raise CommandError(f"{self.name}: works on folders, not files: {path}")
            if not is_dir and acc.extensions and path.suffix.lower() not in acc.extensions:
                allowed = ", ".join(acc.extensions)
                raise CommandError(f"{self.name}: unsupported file type {path.name} ({allowed})")

    def execute(self, ctx: Context, opts: Any) -> None:
        """Validate the selection, run, and always flush the undo journal."""
        self.check_selection(ctx)
        try:
            self.run(ctx, opts)
        finally:
            if ctx.journal:
                ctx.journal.close()
                if ctx.journal.problem:
                    ctx.report.error(
                        "undo",
                        self.name,
                        f"does not cover all of this run, recording failed: {ctx.journal.problem}",
                    )
