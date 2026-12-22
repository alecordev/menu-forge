"""Keyboard shortcuts as text ("Ctrl+Alt+U") and as the number a Windows shortcut stores."""

SHIFT, CTRL, ALT = 1, 2, 4
_NAMES = {"ctrl": CTRL, "control": CTRL, "alt": ALT, "shift": SHIFT}


def code(text: str) -> int:
    """Modifiers in the high byte, virtual key in the low one. ValueError says what is wrong."""
    *modifiers, key = (part.strip() for part in text.split("+"))
    flags = 0
    for name in modifiers:
        if name.lower() not in _NAMES:
            raise ValueError(f"{text!r}: unknown key {name!r}; use Ctrl, Alt and Shift")
        flags |= _NAMES[name.lower()]
    if flags.bit_count() < 2:
        # One modifier would take over ordinary shortcuts such as Ctrl+C in every program.
        raise ValueError(f"{text!r}: use at least two of Ctrl, Alt and Shift, e.g. Ctrl+Alt+U")
    key = key.upper()
    if len(key) == 1 and key.isascii() and key.isalnum():
        return flags << 8 | ord(key)
    if key in {f"F{n}" for n in range(1, 13)}:
        return flags << 8 | 0x6F + int(key[1:])
    raise ValueError(f"{text!r}: the last key must be a letter A-Z, a digit or F1 to F12")


def name(value: int) -> str:
    flags, key = value >> 8, value & 0xFF
    parts = [
        text for flag, text in ((CTRL, "Ctrl"), (ALT, "Alt"), (SHIFT, "Shift")) if flags & flag
    ]
    return "+".join([*parts, chr(key) if key < 0x70 else f"F{key - 0x6F}"])
