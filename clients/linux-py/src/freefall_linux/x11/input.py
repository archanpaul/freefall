"""Planned events to X11 input operations, and the background-mode rule
(port of input.rs).

Background mode never touches the pointer or the keyboard: on Linux it acts
only through AT-SPI on the bound target's elements (`press #N`, `type #N`),
so coordinate input is refused there. Drive mode posts system input through
XTest (`server.XTestInput`)."""

from __future__ import annotations

from dataclasses import dataclass

from .. import protocol as P
from ..plan import KeyDown, KeyUp, MouseDown, MouseMove, MouseUp, PlannedEvent, ScrollBy, Sleep, Unicode
from ..privacy import TargetBinding
from . import keysyms


@dataclass(frozen=True)
class Motion:
    """Absolute pointer position in global points (X11 root pixels)."""

    x: float
    y: float


@dataclass(frozen=True)
class Button:
    button: str
    press: bool


@dataclass(frozen=True)
class Scroll:
    """X button 4 to 7, `count` clicks."""

    x_button: int
    count: int


@dataclass(frozen=True)
class Key:
    keysym: int
    press: bool


@dataclass(frozen=True)
class Pause:
    ms: int


Op = Motion | Button | Scroll | Key | Pause


class InputError(RuntimeError):
    pass


def ops(events: list[PlannedEvent]) -> list[Op]:
    out: list[Op] = []
    try:
        for e in events:
            match e:
                case MouseMove(x, y):
                    out.append(Motion(x, y))
                case MouseDown(b):
                    out.append(Button(b, True))
                case MouseUp(b):
                    out.append(Button(b, False))
                case ScrollBy(dx, dy):
                    out.extend(Scroll(b, n) for b, n in keysyms.scroll_buttons(dx, dy))
                case KeyDown(k):
                    out.append(Key(keysyms.keysym(k), True))
                case KeyUp(k):
                    out.append(Key(keysyms.keysym(k), False))
                case Unicode(text):
                    for c in text:
                        sym = keysyms.char_keysym(c)
                        if sym is None:
                            raise InputError("bad_command: control character in text")
                        out += [Key(sym, True), Key(sym, False)]
                case Sleep(ms):
                    out.append(Pause(ms))
    except keysyms.KeysymError as err:
        raise InputError(str(err)) from None
    return out


BACKGROUND_REFUSAL = (
    "bad_command: background mode on Linux acts on elements only (press #N, type #N, focus #N); "
    "pointer and keys need drive mode"
)


def refuse(mode: str) -> InputError:
    if mode == P.BACKGROUND:
        return InputError(BACKGROUND_REFUSAL)
    if mode == P.DRIVE:
        return InputError("bad_command: drive mode was not set up for this session")
    return InputError("bad_command: this mode posts nothing")


class ElementsOnly:
    """Background and dry-run input: posts nothing, holds nothing. Drive mode
    gets `server.XTestInput`."""

    elements_only = True  # the session turns clicks into element actions

    def name(self) -> str:
        return "at-spi"

    def post(self, events: list[PlannedEvent], mode: str, target: TargetBinding | None) -> str:
        raise refuse(mode)

    def held(self) -> list[str]:
        return []

    def release_all(self) -> list[str]:
        return []

    def let_go(self) -> list[str]:
        return []
