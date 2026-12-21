"""Variable expansion for custom commands.

Syntax: ``{variable}`` or ``{variable|filter:arg|filter...}``; ``{{`` and ``}}``
are literal braces. An argument that consists of exactly one list variable
(``{paths}``, ``{names}``) expands to one argument per selected item, so paths
with spaces never need quoting.

Variables
    paths, names            all selected items (lists)
    path, name, stem, ext   the first selected item
    path2, name2, stem2...  the Nth selected item (1-based)
    parent                  folder containing the selection
    parent_name             that folder's name
    folder                  the selected folder if exactly one folder is selected, else parent
    drive                   drive of the first item ("C:")
    count                   number of selected items
    pathsfile, namesfile    path of a temp file listing the items, one per line (UTF-8)
    date                    now; ``{date:%Y-%m-%d}`` takes a strftime format
    env:NAME                environment variable
    input:Prompt            ask the user for text
    openfile:Prompt, savefile:Prompt, pickfolder:Prompt   show a picker

Filters
    replace:old:new   regex:pattern:repl   upper   lower   posix   url   unc   quote
"""

import contextlib
import datetime as dt
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path

from menuforge.core.util import common_parent
from menuforge.errors import OptionError
from menuforge.ui.prompt import Prompter

_TOKEN = re.compile(r"\{\{|\}\}|\{([^{}]+)\}")
_INDEXED = re.compile(r"^(path|name|stem|ext)(\d*)$")
_SPLIT = re.compile(r"(?<!\\):")


def _split(text: str) -> list[str]:
    return [part.replace("\\:", ":") for part in _SPLIT.split(text)]


class Expander:
    def __init__(
        self,
        selection: Sequence[Path],
        prompter: Prompter,
        answers: dict[str, str] | None = None,
        plan_only: bool = False,
    ) -> None:
        self.selection = list(selection)
        self.prompter = prompter
        # Dry runs and up-front validation: no questions asked, no list files written.
        self.plan_only = plan_only
        self.temp_files: list[str] = []
        # Pass one dict to several expanders to ask each question once per run,
        # not once per item.
        self._answers: dict[str, str] = {} if answers is None else answers

    # -- variables ---------------------------------------------------------

    def _listfile(self, lines: list[str]) -> str:
        if self.plan_only:
            return "<list file>"
        fd, name = tempfile.mkstemp(prefix="menuforge-", suffix=".txt", text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        self.temp_files.append(name)
        return name

    def _ask(self, kind: str, message: str) -> str:
        key = f"{kind}:{message}"
        if self.plan_only:
            return self._answers.get(key, f"<{kind}: {message}>")
        if key not in self._answers:
            p = self.prompter
            self._answers[key] = {
                "input": lambda: p.input(message),
                "openfile": lambda: p.pick_file(message),
                "savefile": lambda: p.pick_file(message, save=True),
                "pickfolder": lambda: p.pick_folder(message),
            }[kind]()
        return self._answers[key]

    def value(self, name: str) -> str | list[str]:
        sel = self.selection
        head, _, arg = name.partition(":")
        if head in ("input", "openfile", "savefile", "pickfolder"):
            return self._ask(head, arg or head)
        if head == "env":
            return os.environ.get(arg, "")
        if head == "date":
            try:
                return dt.datetime.now().strftime(arg or "%Y-%m-%d")
            except ValueError:
                raise OptionError(f"{{{name}}}: invalid date format") from None
        if name == "paths":
            return [str(p) for p in sel]
        if name == "names":
            return [p.name for p in sel]
        if name == "count":
            return str(len(sel))
        if name == "pathsfile":
            return self._listfile([str(p) for p in sel])
        if name == "namesfile":
            return self._listfile([p.name for p in sel])
        if name in ("parent", "parent_name", "folder", "drive"):
            if not sel:
                raise OptionError(f"{{{name}}} needs a selection")
            parent = common_parent(sel)
            if name == "parent":
                return str(parent)
            if name == "parent_name":
                return parent.name
            if name == "drive":
                return sel[0].drive
            return str(sel[0]) if len(sel) == 1 and sel[0].is_dir() else str(parent)
        if match := _INDEXED.match(name):
            index = int(match.group(2) or 1)
            if not 1 <= index <= len(sel):
                raise OptionError(f"{{{name}}}: only {len(sel)} item(s) selected")
            item = sel[index - 1]
            return {
                "path": str(item),
                "name": item.name,
                "stem": item.stem,
                "ext": item.suffix,
            }[match.group(1)]
        raise OptionError(f"unknown template variable {{{name}}}")

    # -- filters -----------------------------------------------------------

    @staticmethod
    def _filter(value: str, spec: str) -> str:
        name, *args = _split(spec)
        try:
            if name == "replace":
                return value.replace(args[0], args[1])
            if name == "regex":
                return re.sub(args[0], args[1], value)
            if name == "upper":
                return value.upper()
            if name == "lower":
                return value.lower()
            if name == "posix":
                return value.replace("\\", "/")
            if name == "url":
                try:
                    return Path(value).as_uri()
                except ValueError:
                    raise OptionError(
                        "template filter 'url' needs a full path (use {path|url})"
                    ) from None
            if name == "unc":
                from menuforge.core import winapi

                return winapi.unc_path(value)
            if name == "quote":
                return f'"{value}"'
        except IndexError:
            raise OptionError(f"template filter '{name}' is missing an argument") from None
        except re.error as exc:
            raise OptionError(f"template filter regex: {exc}") from None
        raise OptionError(f"unknown template filter '{name}'")

    def _evaluate(self, expression: str) -> str | list[str]:
        name, *filters = expression.split("|")
        value = self.value(name.strip())
        for spec in filters:
            if isinstance(value, list):
                value = [self._filter(v, spec.strip()) for v in value]
            else:
                value = self._filter(value, spec.strip())
        return value

    # -- public ------------------------------------------------------------

    def expand(self, text: str) -> str:
        """Expand into one string; list variables are joined with spaces."""

        def replace(match: re.Match[str]) -> str:
            if match.group(0) == "{{":
                return "{"
            if match.group(0) == "}}":
                return "}"
            value = self._evaluate(match.group(1))
            return " ".join(value) if isinstance(value, list) else value

        return _TOKEN.sub(replace, text)

    def expand_args(self, args: Sequence[str]) -> list[str]:
        """Expand an argv template; a lone list variable becomes several arguments."""
        result: list[str] = []
        for arg in args:
            whole = _TOKEN.fullmatch(arg)
            if whole and whole.group(1):
                value = self._evaluate(whole.group(1))
                result.extend(value if isinstance(value, list) else [value])
            else:
                result.append(self.expand(arg))
        return result

    def cleanup(self) -> None:
        for name in self.temp_files:
            with contextlib.suppress(OSError):
                os.unlink(name)
        self.temp_files.clear()
