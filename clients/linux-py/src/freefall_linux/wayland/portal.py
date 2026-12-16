"""xdg-desktop-portal rules, pure so they are tested anywhere (port of
portal.rs, plus where a window sits in its stream). The D-Bus calls are in
`calls`.

- Full screen is a monitor source. Private mode is a window source, so the
  compositor streams that one window and nothing else. The user picks the
  source in the compositor's dialog on every run.
- GlobalShortcuts binds the stop shortcut: a Wayland client can not see keys
  typed into other windows, so there is no "Esc twice" here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DESTINATION = "org.freedesktop.portal.Desktop"
OBJECT = "/org/freedesktop/portal/desktop"

# GNOME binds shortcuts only for an app it knows: an installed APP_ID.desktop.
APP_ID = "ai.freefall.linux"

SOURCE_MONITOR = 1
SOURCE_WINDOW = 2
CURSOR_EMBEDDED = 2  # drawn into the frames, so the model sees it

STOP_SHORTCUT_ID = "freefall-stop"
STOP_SHORTCUT_TRIGGER = "LOGO+Escape"


class PortalError(RuntimeError):
    pass


def source_type(private: bool) -> int:
    return SOURCE_WINDOW if private else SOURCE_MONITOR


def request_path(unique_name: str, token: str) -> str:
    """The Request object a portal call answers on: the sender's unique name
    without ':' and with '.' as '_', then the handle token."""
    return f"{OBJECT}/request/{unique_name.lstrip(':').replace('.', '_')}/{token}"


def check_response(code: int) -> None:
    if code == 1:
        raise PortalError("the user cancelled the portal dialog")
    if code != 0:
        raise PortalError("the portal request failed")


@dataclass(frozen=True)
class Stream:
    """One PipeWire stream the portal started."""

    node: int
    position: tuple[int, int] | None = None  # in the compositor's logical space (monitors)
    size: tuple[int, int] | None = None
    source_type: int | None = None


def _pair(v) -> tuple[int, int] | None:
    ok = isinstance(v, (tuple, list)) and len(v) == 2 and all(isinstance(i, int) for i in v)
    return (v[0], v[1]) if ok else None


def parse_streams(results: dict) -> list[Stream]:
    """`streams` of a Start response: `a(ua{sv})`, variants as (signature, value)."""
    out = []
    for node, props in results.get("streams", ("", []))[1]:
        p = {k: v[1] for k, v in props.items()}
        out.append(Stream(node, _pair(p.get("position")), _pair(p.get("size")), p.get("source_type")))
    return out


def pick_stream(streams: list[Stream], private: bool) -> Stream:
    """The stream to capture. Private mode takes only what the portal says is
    a window: a whole screen, or a source it does not name, is refused."""
    if not streams:
        raise PortalError("the portal started no stream")
    s = streams[0]
    if private and s.source_type != SOURCE_WINDOW:
        raise PortalError("Private mode needs a window, and the portal did not give one (was a whole screen picked?)")
    return s


def bound_trigger(results: dict) -> str:
    """The keys of the stop shortcut, from a BindShortcuts response
    (`a(sa{sv})`). A shortcut the user never confirmed, or one with no keys,
    is no way to stop the agent."""
    for sid, props in results.get("shortcuts", ("", []))[1]:
        trigger = str(props.get("trigger_description", ("s", ""))[1]).strip()
        if sid == STOP_SHORTCUT_ID and trigger:
            return re.sub(r"<(\w+)>", r"\1+", trigger)  # GNOME: "Press <Super>Escape"
    raise PortalError("no keys are bound to the stop shortcut")


# ------------------------------------------------------------------ windows in a stream

IRect = tuple[int, int, int, int]

# GNOME's display scales are quarter steps (1, 1.25, ... 4), or within 1%.
MIN_SCALE, MAX_SCALE = 1.0, 4.0
TOLERANCE_PX = 2.0


@dataclass(frozen=True)
class Placement:
    """Where a window's accessibility coordinates land in the stream:
    pixel = origin + scale * coordinate."""

    x: float
    y: float
    scale: float

    def apply(self, e: IRect) -> tuple[float, float, float, float]:
        s = self.scale
        return (self.x + e[0] * s, self.y + e[1] * s, e[2] * s, e[3] * s)


def _scale(s: float) -> bool:
    quarter = round(s * 4) / 4
    return MIN_SCALE <= quarter <= MAX_SCALE and abs(s - quarter) <= 0.01 * quarter


def _fit(window: IRect, visible: IRect, stream: tuple[int, int] | None) -> Placement | None:
    """How one accessibility window matches the visible (opaque) part of the
    stream, or None. GTK 4 counts from the visible window; GTK 3 from the
    corner of its shadow, which the stream holds from pixel 0,0."""
    x, y, w, h = window
    vx, vy, vw, vh = visible
    if w <= 0 or h <= 0:
        return None
    # A window nearly as tall as the screen is cut off at the stream's edge.
    cut = stream is not None and vy + vh >= stream[1]
    s = vw / w
    if _scale(s) and (abs(h * s - vh) <= TOLERANCE_PX * s or (cut and vh < h * s <= vh + vy + TOLERANCE_PX * s)):
        return Placement(vx - x * s, vy - y * s, s)
    # A shadow is as wide on the left as on the right, and no thinner below.
    s = (vw + 2 * vx) / w
    below = h * s - vy - vh
    if _scale(s) and not cut and vy - TOLERANCE_PX * s <= below <= 3 * max(vy, 1) + TOLERANCE_PX * s:
        return Placement(-x * s, -y * s, s)
    return None


def placements(
    windows: list[IRect | None], visible: IRect | None, stream: tuple[int, int] | None = None
) -> list[Placement | None]:
    """For each of the target's accessibility windows, where it sits in the
    stream of the one window the user picked. The stream does not say which
    window it shows, so a window is placed only when it is the single one
    whose size fits: no position is better than a wrong one. (The brain leaves out elements
    without one.)"""
    fits = [_fit(w, visible, stream) if w is not None and visible is not None else None for w in windows]
    if sum(f is not None for f in fits) != 1:
        return [None] * len(windows)
    return fits
