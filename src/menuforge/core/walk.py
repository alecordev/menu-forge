"""Fast directory traversal built on os.scandir.

``os.DirEntry`` carries the type and (on Windows) the full stat result from the
directory listing itself, so filtering by type, size or time costs no extra
system call per file. Traversal is iterative: no recursion limit, no per-level
generator chain.
"""

import fnmatch
import os
import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path


class Matcher:
    """Case-insensitive glob filter.

    Patterns without a path separator match the entry name; patterns with one
    match the path relative to the walk root (forward slashes). An entry passes
    when it matches some include pattern (or there are none) and no exclude
    pattern. Excluded directories are not descended into.
    """

    __slots__ = ("_exc_name", "_exc_path", "_inc_name", "_inc_path", "has_include")

    def __init__(self, include: Iterable[str] = (), exclude: Iterable[str] = ()) -> None:
        self._inc_name, self._inc_path = self._compile(include)
        self._exc_name, self._exc_path = self._compile(exclude)
        self.has_include = bool(self._inc_name or self._inc_path)

    @staticmethod
    def _compile(patterns: Iterable[str]) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
        names: list[str] = []
        paths: list[str] = []
        for pattern in patterns:
            pattern = pattern.strip().replace("\\", "/")
            if pattern:
                (paths if "/" in pattern else names).append(fnmatch.translate(pattern))

        def join(parts: list[str]) -> re.Pattern[str] | None:
            return re.compile("|".join(parts), re.IGNORECASE) if parts else None

        return join(names), join(paths)

    def excluded(self, name: str, rel: str) -> bool:
        return bool(
            (self._exc_name and self._exc_name.match(name))
            or (self._exc_path and self._exc_path.match(rel))
        )

    def included(self, name: str, rel: str) -> bool:
        if not self.has_include:
            return True
        return bool(
            (self._inc_name and self._inc_name.match(name))
            or (self._inc_path and self._inc_path.match(rel))
        )

    def __call__(self, name: str, rel: str | None = None) -> bool:
        rel = name if rel is None else rel
        return self.included(name, rel) and not self.excluded(name, rel)


ErrorHandler = Callable[[str, OSError], None]


def scan(
    root: str | os.PathLike[str],
    *,
    recursive: bool = True,
    matcher: Matcher | None = None,
    files: bool = True,
    dirs: bool = False,
    follow_links: bool = False,
    on_error: ErrorHandler | None = None,
) -> Iterator[os.DirEntry[str]]:
    """Yield directory entries under ``root`` (top-down, parents before children)."""
    root = os.fspath(root)
    prefix = len(root.rstrip("\\/")) + 1
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError as exc:
            if on_error:
                on_error(current, exc)
            continue
        for entry in entries:
            rel = entry.path[prefix:].replace("\\", "/")
            try:
                is_dir = entry.is_dir(follow_symlinks=follow_links)
            except OSError as exc:
                if on_error:
                    on_error(entry.path, exc)
                continue
            if matcher and matcher.excluded(entry.name, rel):
                continue
            if not follow_links and (entry.is_symlink() or entry.is_junction()):
                # A link is reported as what it points to but never entered: walking
                # into it could leave the selection (and loop). A folder link is
                # therefore neither a file to process nor a tree to descend.
                try:
                    link_to_dir = entry.is_dir(follow_symlinks=True)
                except OSError:
                    link_to_dir = False
                if link_to_dir:
                    if dirs and (matcher is None or matcher.included(entry.name, rel)):
                        yield entry
                    continue
                is_dir = False
            if is_dir:
                if dirs and (matcher is None or matcher.included(entry.name, rel)):
                    yield entry
                if recursive:
                    stack.append(entry.path)
            elif files and (matcher is None or matcher.included(entry.name, rel)):
                yield entry


def iter_files(
    selection: Iterable[Path],
    *,
    recursive: bool = True,
    matcher: Matcher | None = None,
    on_error: ErrorHandler | None = None,
) -> Iterator[str]:
    """Expand a selection into file paths: files as-is, folders walked."""
    for item in selection:
        if item.is_dir():
            for entry in scan(item, recursive=recursive, matcher=matcher, on_error=on_error):
                yield entry.path
        elif matcher is None or matcher(item.name):
            yield str(item)
