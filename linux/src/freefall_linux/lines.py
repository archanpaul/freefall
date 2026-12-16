"""The command lines the brain sends in `computer.commands` (port of
clients/core/src/lines.rs), the same grammar as the Python and Swift parsers:

    move X Y            click X Y [left|right|middle] [xN]    double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                       type "text"
    press KEY[+KEY]     hold KEY | release KEY                 wait MS
    press #N            type #N "text"                         focus #N
    open "App or folder"
    inspect/say/done/note/task/point ...   (no input: acknowledged as noop)

The brain strips bullets, backticks and `click(...)` brackets, then sends most
lines as the model wrote them: `hotkey ctrl+t`, `click 10, 20` and
`type hello` arrive like that and must mean here what the brain checked.
Element lines always arrive in the form above.

Drawing on screen is not implemented here: this client does not send the
`draw` capability, so the brain sends it only `point` and the v1 ink lines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LEFT, RIGHT, MIDDLE = "left", "right", "middle"
BUTTONS = (LEFT, RIGHT, MIDDLE)

MAX_TYPE_CHARS = 2_000
MAX_WAIT_MS = 10_000
MAX_OPEN_CHARS = 200
I32_MIN, I32_MAX = -(2**31), 2**31 - 1


class LineError(ValueError):
    pass


@dataclass(frozen=True)
class Move:
    x: int
    y: int


@dataclass(frozen=True)
class Click:
    x: int
    y: int
    button: str = LEFT
    count: int = 1


@dataclass(frozen=True)
class Double:
    x: int
    y: int


@dataclass(frozen=True)
class Drag:
    x1: int
    y1: int
    x2: int
    y2: int


@dataclass(frozen=True)
class Scroll:
    x: int
    y: int
    dx: int
    dy: int


@dataclass(frozen=True)
class Type:
    text: str


@dataclass(frozen=True)
class Press:
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Hold:
    key: str


@dataclass(frozen=True)
class Release:
    key: str


@dataclass(frozen=True)
class Wait:
    ms: int


@dataclass(frozen=True)
class PressElement:
    n: int


@dataclass(frozen=True)
class TypeElement:
    n: int
    text: str


@dataclass(frozen=True)
class FocusElement:
    n: int


@dataclass(frozen=True)
class Open:
    """Open or bring forward an app, or open a folder, by name. Posts no input
    events, but it acts."""

    target: str


@dataclass(frozen=True)
class NoInput:
    """say, done, note, task, inspect, point: nothing is posted."""

    verb: str


Line = (
    Move
    | Click
    | Double
    | Drag
    | Scroll
    | Type
    | Press
    | Hold
    | Release
    | Wait
    | PressElement
    | TypeElement
    | FocusElement
    | Open
    | NoInput
)
ELEMENT_LINES = (PressElement, TypeElement, FocusElement)


def is_element(line: Line) -> bool:
    return isinstance(line, ELEMENT_LINES)


def point(line: Line) -> tuple[int, int] | None:
    """The frame-pixel point a pointer line acts on (first point for drag)."""
    if isinstance(line, (Move, Click, Double, Scroll)):
        return line.x, line.y
    if isinstance(line, Drag):
        return line.x1, line.y1
    return None


def posts_input(line: Line) -> bool:
    return not isinstance(line, (NoInput, Wait))


_SPLIT = re.compile(r"[\s,]+")


def _tokens(rest: str) -> list[str]:
    """Arguments, separated by spaces or commas."""
    return [t for t in _SPLIT.split(rest) if t]


def _is_digits(s: str) -> bool:
    return bool(s) and all("0" <= c <= "9" for c in s)


def _int(toks: list[str]) -> int:
    """A whole or decimal number in the i32 range, rounded half to even like
    the Python and Swift parsers. No exponents. Consumes the first token."""
    if not toks:
        raise LineError("missing number")
    t = toks.pop(0)
    unsigned = t[1:] if t.startswith("-") else t
    whole, dot, part = unsigned.partition(".")
    if not dot:
        part = "0"
    if not (_is_digits(whole) and _is_digits(part)):
        raise LineError("not a number")
    v = float(t)
    if not I32_MIN <= v <= I32_MAX:
        raise LineError("number out of range")
    return round(v)


def _is_word(c: str) -> bool:
    return c.isalnum() or c == "_"


def _element_id(rest: str) -> tuple[int, str]:
    """`#N` and what follows it."""
    if not rest.startswith("#"):
        raise LineError("missing #N")
    digits = rest[1:]
    end = 0
    while end < len(digits) and "0" <= digits[end] <= "9":
        end += 1
    n_text, tail = digits[:end], digits[end:]
    if n_text and int(n_text) <= 0xFFFFFFFF:
        n = int(n_text)
        if 1 <= n <= 100_000 and not (tail and _is_word(tail[0])):
            return n, tail.strip()
    raise LineError("bad element id")


def _is_quoted(s: str) -> bool:
    return len(s) >= 2 and s[0] in "\"'" and s[0] == s[-1]


def _unquote(s: str) -> str:
    """The text of a line: quoted (`"` or `'`, with `\\\\ \\" \\' \\n \\t` escapes)
    or as written. An unknown escape stays as it is, so the client types
    exactly the text the brain checked."""
    s = s.strip()
    if not s or s[0] not in "\"'":
        return s
    quote = s[0]
    escaped = False
    closed = False
    for c in s[1:]:
        if not escaped and c == quote:
            closed = True
            break
        escaped = not escaped and c == "\\"
    if not closed:
        raise LineError("unterminated string")
    if not _is_quoted(s):
        return s
    out: list[str] = []
    body = s[1:-1]
    i = 0
    while i < len(body):
        c = body[i]
        i += 1
        if c != "\\":
            out.append(c)
            continue
        if i >= len(body):
            out.append("\\")
            break
        nxt = body[i]
        i += 1
        if nxt == "n":
            out.append("\n")
        elif nxt == "t":
            out.append("\t")
        elif nxt in "\"'\\":
            out.append(nxt)
        else:
            out.append("\\" + nxt)
    return "".join(out)


def _typed(text: str) -> str:
    if not text:
        raise LineError("type needs text")
    if len(text) > MAX_TYPE_CHARS:
        raise LineError("text too long")
    return text


def _ascii_lower(s: str) -> str:
    return "".join(c.lower() if c.isascii() else c for c in s)


def _combo(rest: str) -> tuple[str, ...]:
    """`cmd+shift+t`, `ctrl + t`, `cmd++` (cmd and "+")."""
    if "+" not in rest:
        toks = _tokens(rest)
        if not toks:
            raise LineError("missing key")
        return (_ascii_lower(toks[0]),)
    text = _ascii_lower("".join(rest.split()))
    keys = text.split("+")
    if text.endswith("++"):
        keys = keys[:-2] + ["+"]
    if any(k == "" for k in keys):
        raise LineError("empty key in combo")
    return tuple(keys)


_CANONICAL = {
    "doubleclick": "double",
    "double_click": "double",
    "dblclick": "double",
    "rightclick": "click",
    "right_click": "click",
    "mouse_move": "move",
    "hover": "move",
    "key": "press",
    "hotkey": "press",
    "keypress": "press",
    "sleep": "wait",
    "finish": "done",
    "write": "type",
}


def parse(line: str) -> Line:
    line = line.strip()
    end = 0
    while end < len(line) and ((line[end].isascii() and line[end].isalpha()) or line[end] == "_"):
        end += 1
    word, rest = line[:end], line[end:]
    if rest and _is_word(rest[0]):
        first = line.split()[0] if line.split() else ""
        raise LineError(f"unknown verb {first}")
    word = word.lower()
    right = word in ("rightclick", "right_click")
    verb = _CANONICAL.get(word, word)
    rest = rest.strip()
    if verb == "focus" or (verb in ("press", "click", "type") and rest.startswith("#")):
        return _element(verb, right, rest)
    quoted = rest[1:] if rest.startswith(":") else rest  # `type: "text"` is accepted too
    toks = _tokens(rest)
    if verb == "move":
        return Move(_int(toks), _int(toks))
    if verb == "click":
        x, y = _int(toks), _int(toks)
        button = RIGHT if right else LEFT
        count = 1
        for t in toks:
            opt = _ascii_lower(t)
            if opt in BUTTONS:
                button = opt
            elif opt in ("x1", "x2", "x3"):
                count = int(opt[1])
            else:
                raise LineError(f"unknown click option {t}")
        return Click(x, y, button, count)
    if verb == "double":
        return Double(_int(toks), _int(toks))
    if verb == "drag":
        return Drag(_int(toks), _int(toks), _int(toks), _int(toks))
    if verb == "scroll":
        return Scroll(_int(toks), _int(toks), _int(toks), _int(toks))
    if verb == "type":
        return Type(_typed(_unquote(quoted)))
    if verb == "press":
        return Press(_combo(rest))
    if verb in ("hold", "release"):
        if not toks:
            raise LineError("missing key")
        key = _ascii_lower(toks.pop(0))
        if key == "mouse":
            # hold mouse [left|right|middle] / release mouse [...]: a button, left by default.
            button = _ascii_lower(toks.pop(0)) if toks else LEFT
            if button not in BUTTONS:
                raise LineError(f"unknown mouse button {button!r}")
            key = f"mouse_{button}"
        return Hold(key) if verb == "hold" else Release(key)
    if verb == "wait":
        ms = _int(toks)
        if not 0 <= ms <= MAX_WAIT_MS:
            raise LineError("wait out of range")
        return Wait(ms)
    if verb == "open":
        target = _unquote(quoted)
        if not target.strip() or len(target) > MAX_OPEN_CHARS or any(_is_control(c) for c in target):
            raise LineError("open needs an app or folder name")
        return Open(target)
    if verb in ("inspect", "say", "done", "note", "task", "point"):
        return NoInput(verb)
    if verb == "":
        raise LineError("empty line")
    raise LineError(f"unknown verb {verb}")


def _is_control(c: str) -> bool:
    # Rust's char::is_control: the Cc category (C0, DEL and C1).
    o = ord(c)
    return o < 0x20 or 0x7F <= o <= 0x9F


def _element(verb: str, right: bool, rest: str) -> Line:
    """`press #N`, `click #N`, `type #N "text"`, `focus #N`."""
    n, tail = _element_id(rest)
    if verb == "type":
        if not _is_quoted(tail):
            raise LineError("type #N needs quoted text")
        return TypeElement(n, _typed(_unquote(tail)))
    if right or tail:
        raise LineError(f"{verb} #N takes no options")
    return FocusElement(n) if verb == "focus" else PressElement(n)
