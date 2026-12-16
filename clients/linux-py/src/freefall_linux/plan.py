"""Frame pixels to global points, and a parsed line to the OS-neutral events an
input backend posts (port of clients/core/src/plan.rs). Dry-run reports these
as `observed.planned`."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import lines as L


class PlanError(ValueError):
    pass


@dataclass(frozen=True)
class Mapping:
    """How the pixels of one frame map to global points."""

    region: tuple[float, float, float, float]  # area the frame shows, [x, y, w, h] in global points
    frame: tuple[int, int]  # [width, height] of the frame in pixels

    def to_global(self, px: int, py: int) -> tuple[float, float]:
        w, h = self.frame
        if px < 0 or py < 0 or px >= w or py >= h:
            raise PlanError("bad_command: point outside the frame")
        sx = self.region[2] / w
        sy = self.region[3] / h
        return self.region[0] + (px + 0.5) * sx, self.region[1] + (py + 0.5) * sy


@dataclass(frozen=True)
class MouseMove:
    x: float
    y: float

    def __str__(self) -> str:
        return f"mouse_move {self.x:.1f} {self.y:.1f}"


@dataclass(frozen=True)
class MouseDown:
    button: str

    def __str__(self) -> str:
        return f"mouse_down {self.button}"


@dataclass(frozen=True)
class MouseUp:
    button: str

    def __str__(self) -> str:
        return f"mouse_up {self.button}"


@dataclass(frozen=True)
class ScrollBy:
    dx: int
    dy: int

    def __str__(self) -> str:
        return f"scroll {self.dx} {self.dy}"


@dataclass(frozen=True)
class KeyDown:
    key: str

    def __str__(self) -> str:
        return f"key_down {self.key}"


@dataclass(frozen=True)
class KeyUp:
    key: str

    def __str__(self) -> str:
        return f"key_up {self.key}"


@dataclass(frozen=True)
class Unicode:
    """Text typed as Unicode (no clipboard, no layout dependence). Its string
    form gives only the length, so typed text never reaches a log."""

    text: str

    def __str__(self) -> str:
        return f"unicode {len(self.text)} chars"


@dataclass(frozen=True)
class Sleep:
    ms: int

    def __str__(self) -> str:
        return f"sleep {self.ms}"


PlannedEvent = MouseMove | MouseDown | MouseUp | ScrollBy | KeyDown | KeyUp | Unicode | Sleep


def mouse_button(key: str) -> str | None:
    """`hold mouse right` parses to the key `mouse_right`: that button."""
    return {"mouse_left": L.LEFT, "mouse_right": L.RIGHT, "mouse_middle": L.MIDDLE}.get(key)


def button_name(button: str) -> str:
    return f"mouse_{button}"


@dataclass
class Held:
    """What the agent holds down after the events it posted (drive mode): keys
    pressed and not released, and mouse buttons. Input backends keep one,
    leave these out of the "user holds a modifier" check, and let go of all of
    them on Esc twice, takeover, a failed post and exit."""

    keys: list[str] = field(default_factory=list)
    buttons: list[str] = field(default_factory=list)
    # Where the last posted move went, and where the first held button went
    # down (global points): a stop lets go there.
    pointer: tuple[float, float] | None = None
    pressed_at: tuple[float, float] | None = None

    def apply(self, e: PlannedEvent) -> None:
        """One event that went out (all of its OS records were accepted)."""
        if isinstance(e, KeyDown):
            if e.key not in self.keys:
                self.keys.append(e.key)
        elif isinstance(e, KeyUp):
            self.keys = [k for k in self.keys if k != e.key]
        elif isinstance(e, MouseMove):
            self.pointer = (e.x, e.y)
        elif isinstance(e, MouseDown):
            if e.button not in self.buttons:
                if not self.buttons:
                    self.pressed_at = self.pointer
                self.buttons.append(e.button)
        elif isinstance(e, MouseUp):
            self.buttons = [b for b in self.buttons if b != e.button]
            if not self.buttons:
                self.pressed_at = None

    def is_empty(self) -> bool:
        return not self.keys and not self.buttons

    def names(self) -> list[str]:
        """Names for `computer.input.nack` `released` and `client.state` `held`:
        keys, then mouse_left and friends."""
        return list(self.keys) + [button_name(b) for b in self.buttons]

    def release_events(self) -> list[PlannedEvent]:
        """Events that let go of everything: buttons up first, then keys up in
        the reverse order they went down."""
        return [MouseUp(b) for b in self.buttons] + [KeyUp(k) for k in reversed(self.keys)]

    def let_go_events(self) -> list[PlannedEvent]:
        """What a stop (Esc twice, takeover, a failed post, exit) lets go with:
        a held button first moves back to where it went down, since a button
        fires where it is released. A `release all` line uses
        `release_events`: it ends a drag where the pointer is."""
        back: list[PlannedEvent] = []
        if self.pressed_at is not None and self.buttons:
            back.append(MouseMove(*self.pressed_at))
        return back + self.release_events()

    def clear(self) -> None:
        self.keys.clear()
        self.buttons.clear()
        self.pressed_at = None


def plan(line: L.Line, m: Mapping) -> list[PlannedEvent]:
    """Events for a pixel line. Element lines go through accessibility instead."""

    def at(x: int, y: int) -> MouseMove:
        return MouseMove(*m.to_global(x, y))

    def click(button: str, n: int) -> list[PlannedEvent]:
        out: list[PlannedEvent] = []
        for _ in range(n):
            out += [MouseDown(button), MouseUp(button)]
        return out

    if isinstance(line, L.Move):
        return [at(line.x, line.y)]
    if isinstance(line, L.Click):
        return [at(line.x, line.y), *click(line.button, line.count)]
    if isinstance(line, L.Double):
        return [at(line.x, line.y), *click(L.LEFT, 2)]
    if isinstance(line, L.Drag):
        return [at(line.x1, line.y1), MouseDown(L.LEFT), at(line.x2, line.y2), MouseUp(L.LEFT)]
    if isinstance(line, L.Scroll):
        return [at(line.x, line.y), ScrollBy(line.dx, line.dy)]
    if isinstance(line, L.Type):
        return [Unicode(line.text)]
    if isinstance(line, L.Press):
        return [KeyDown(k) for k in line.keys] + [KeyUp(k) for k in reversed(line.keys)]
    if isinstance(line, L.Hold):
        b = mouse_button(line.key)
        return [MouseDown(b) if b else KeyDown(line.key)]
    if isinstance(line, L.Release):
        if line.key == "all":
            return []  # `release all` lets go of what the input backend holds (session)
        b = mouse_button(line.key)
        return [MouseUp(b) if b else KeyUp(line.key)]
    if isinstance(line, L.Wait):
        return [Sleep(line.ms)]
    return []  # element lines, open and lines without input
