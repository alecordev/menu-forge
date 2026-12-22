"""Command lines for cmd.exe, in which data can never become a command.

cmd.exe does not take a list of arguments: it reads one line, where ``&`` starts another
command and ``%NAME%`` is replaced even inside quotes. File names may contain both. Every
word that is data therefore goes through ``quote``; only operators that stand alone in the
user's own configuration are passed on as they are.
"""

import re

LIMIT = 8000  # cmd.exe takes 8191 characters
OPERATORS = frozenset(("&", "&&", "|", "||", "<", ">", ">>", "2>", "2>>", "2>&1"))
_INTERNAL = """
    assoc call cd chdir cls copy date del dir echo erase exit for ftype if md mkdir mklink
    move path pause popd prompt pushd rd rem ren rename rmdir set start time title type ver
    verify vol"""
#: Commands inside cmd.exe itself: there is no program file to look for.
INTERNAL = frozenset(_INTERNAL.split())
_PLAIN = re.compile(r"[A-Za-z0-9_./:\\@+~-]+")


def quote(word: str, *, internal: bool = False) -> str:
    """One word of a line. ``internal``: cmd.exe itself reads it, not a program."""
    if any(char in word for char in '"\r\n\0'):
        raise OSError(f"cannot be passed to Command Prompt because of a quote in it: {word}")
    if _PLAIN.fullmatch(word):
        return word
    parts = []
    for part in word.split("%"):
        if not internal:  # programs read \" as a quote, so the backslashes are doubled
            part += "\\" * (len(part) - len(part.rstrip("\\")))
        parts.append(f'"{part}"')
    return "^%".join(parts)  # outside the quotes, so that no variable name is recognised


def join(words: list[str]) -> str:
    return " ".join(map(quote, words))
