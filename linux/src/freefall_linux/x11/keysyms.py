"""Key names (the brain's `press` grammar) to X keysyms, and pointer buttons
to X button numbers. Pure (port of keysyms.rs). XTest needs a keycode: the
backend looks the keysym up in the keyboard map."""

from __future__ import annotations

NAMED = {
    # The brain names keys the macOS way: "delete" is backspace.
    "delete": 0xFF08,
    "backspace": 0xFF08,
    "tab": 0xFF09,
    "return": 0xFF0D,
    "enter": 0xFF0D,
    "escape": 0xFF1B,
    "esc": 0xFF1B,
    "forwarddelete": 0xFFFF,
    "home": 0xFF50,
    "left": 0xFF51,
    "up": 0xFF52,
    "right": 0xFF53,
    "down": 0xFF54,
    "pageup": 0xFF55,
    "pagedown": 0xFF56,
    "end": 0xFF57,
    "insert": 0xFF63,
    "help": 0xFF6A,
    "space": 0x0020,
    "capslock": 0xFFE5,
    "shift": 0xFFE1,
    "rightshift": 0xFFE2,
    "control": 0xFFE3,
    "ctrl": 0xFFE3,
    "rightcontrol": 0xFFE4,
    "option": 0xFFE9,
    "alt": 0xFFE9,
    "rightoption": 0xFFEA,
    # cmd is the Super key. With `platform: "linux"` the brain plans ctrl shortcuts.
    "cmd": 0xFFEB,
    "win": 0xFFEB,
    "super": 0xFFEB,
    "rightcmd": 0xFFEC,
    "mute": 0x1008FF12,
    "volumedown": 0x1008FF11,
    "volumeup": 0x1008FF13,
}

ESCAPE = 0xFF1B
SHIFT = 0xFFE1
# Modifier keysyms: drive input must not start while the user holds one.
MODIFIERS = (0xFFE1, 0xFFE2, 0xFFE3, 0xFFE4, 0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC)


class KeysymError(ValueError):
    pass


def char_keysym(c: str) -> int | None:
    """A keysym for one character: Latin-1 maps to itself, the rest of
    Unicode to 0x01000000 + code point (the X convention)."""
    cp = ord(c)
    if c == "\n":
        return 0xFF0D
    if c == "\t":
        return 0xFF09
    if cp < 0x20 or 0x7F <= cp < 0xA0:
        return None
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x0100_0000 + cp


def keysym(key: str) -> int:
    k = key.lower()
    if k in NAMED:
        return NAMED[k]
    if k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 12:
        return 0xFFBE + int(k[1:]) - 1
    if len(k) == 1:
        sym = char_keysym(k)
        if sym is not None:
            return sym
    raise KeysymError(f"unsupported Linux key: {key}")


X_BUTTONS = {"left": 1, "middle": 2, "right": 3}


def x_button(button: str) -> int:
    return X_BUTTONS[button]


def scroll_buttons(dx: int, dy: int) -> list[tuple[int, int]]:
    """Scroll clicks as X buttons (4/5 vertical, 6/7 horizontal): one press
    and release per unit, at most 100."""
    out = []
    if dy:
        out.append((4 if dy < 0 else 5, min(abs(dy), 100)))
    if dx:
        out.append((6 if dx < 0 else 7, min(abs(dx), 100)))
    return out
