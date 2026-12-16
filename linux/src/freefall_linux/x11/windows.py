"""Top-level windows as X11 lists them, and which of them a Private-mode
frame may be built from (port of windows.rs). Pure: `server.X11` fills
`X11Window` from `_NET_CLIENT_LIST_STACKING` (or the root's children without
a window manager), `_NET_WM_PID`, the geometry and the map state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TypeVar

from ..privacy import ProcessProbe, Rect, TargetBinding, WindowInfo

IRect = tuple[int, int, int, int]


@dataclass(frozen=True)
class X11Window:
    id: int  # the client window (holds _NET_WM_PID)
    # Its top-level ancestor (the window manager's frame, or the window itself
    # without one). Composite names a pixmap for this one.
    frame: int
    pid: int | None
    rect: IRect  # client area in root coordinates (no decorations)
    offset: tuple[int, int] = (0, 0)  # client origin inside the frame
    viewable: bool = True
    hidden: bool = False  # _NET_WM_STATE_HIDDEN (minimized)


@dataclass(frozen=True)
class Owned:
    win: X11Window
    owner: TargetBinding


def owned(windows: list[X11Window], probe: ProcessProbe) -> list[Owned]:
    """Windows with a pid whose process still exists; bottom to top."""
    out = []
    for w in windows:
        if w.pid is None:
            continue
        st = probe.start_time(w.pid)
        if st is not None:
            out.append(Owned(w, TargetBinding(w.pid, st)))
    return out


def _f(r: IRect) -> Rect:
    return (float(r[0]), float(r[1]), float(r[2]), float(r[3]))


def infos(owned: list[Owned]) -> list[WindowInfo]:
    return [WindowInfo(o.owner, _f(o.win.rect), o.win.viewable and not o.win.hidden) for o in owned]


def private_infos(owned: list[Owned], target: TargetBinding | None, painted: Callable[[int], bool]) -> list[WindowInfo]:
    """The listing for Private mode: a window of `target` counts as on screen
    only when `painted(frame)` says the app drew all of it since its pixmap was
    made (see `PaintTracker`). Until then no frame shows it."""
    out = infos(owned)
    if target is not None:
        out = [
            replace(info, on_screen=False) if o.owner == target and not painted(o.win.frame) else info
            for info, o in zip(out, owned, strict=True)
        ]
    return out


def clip(a: Rect, b: Rect) -> Rect | None:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    return (x1, y1, x2 - x1, y2 - y1) if x2 > x1 and y2 > y1 else None


class SourceError(RuntimeError):
    pass


def private_sources(
    owned: list[Owned], target: TargetBinding, keep: tuple[Rect, ...], display: Rect
) -> list[X11Window]:
    """The target's windows a Private-mode frame is built from, bottom to top.
    Every rect in `keep` must be one of them (clipped to the display), and only
    windows owned by `target` are ever returned. Anything else raises: the
    frame is not built (fail closed)."""
    mine = [o for o in owned if o.owner == target and o.win.viewable and not o.win.hidden]
    out: list[X11Window] = []
    for k in keep:
        found = next((o for o in mine if clip(_f(o.win.rect), display) == tuple(k)), None)
        if found is None:
            raise SourceError("a planned window is no longer the target's")
        if all(w.id != found.win.id for w in out):
            out.append(found.win)
    if not out:
        raise SourceError("no target window")
    order = [o.win.id for o in owned]
    return sorted(out, key=lambda w: order.index(w.id))


def _subtract(a: IRect, b: IRect) -> list[IRect]:
    """What is left of `a` without `b`, as up to four rectangles."""
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    if x2 <= x1 or y2 <= y1:
        return [a]
    parts = [
        (a[0], a[1], a[2], y1 - a[1]),
        (a[0], y2, a[2], a[1] + a[3] - y2),
        (a[0], y1, x1 - a[0], y2 - y1),
        (x2, y1, a[0] + a[2] - x2, y2 - y1),
    ]
    return [p for p in parts if p[2] > 0 and p[3] > 0]


@dataclass
class _Paint:
    client: IRect  # client area inside the frame
    size: tuple[int, int] = (0, 0)  # frame size, then from ConfigureNotify
    armed: bool = False  # damage counts only from `arm` on
    missing: list[IRect] = field(default_factory=list)  # client area not drawn yet

    def reset(self) -> None:
        self.armed = False
        self.missing = [self.client]


T = TypeVar("T")


@dataclass
class PaintTracker:
    """Whether each redirected top-level frame holds only its app's own pixels.

    When Composite first redirects a window, or reallocates its pixmap (map
    after a minimize, resize), the server seeds the pixmap from the screen,
    other windows stacked on top included. A frame may use the window only
    after the Damage extension has reported drawing, made after that moment,
    on every part of the client area: the exact area, not its bounding box, so
    two small updates in opposite corners do not vouch for what is between.

    Creating a Damage object reports the whole window at once, drawn or not,
    and a resize may copy old pixels along. So a new or reset frame ignores
    damage until `arm`, which the caller calls once it has read everything
    reported so far and right before it clears the Damage object. Until it is
    painted the window counts as not on screen: Private mode sends no frame of it."""

    frames: dict[int, _Paint] = field(default_factory=dict)

    def tracked(self, frame: int) -> bool:
        return frame in self.frames

    def track(self, frame: int, client: IRect) -> None:
        """Start tracking a frame just redirected; not armed yet."""
        p = _Paint(tuple(client))
        p.reset()
        self.frames[frame] = p

    def forget(self, frame: int) -> None:
        self.frames.pop(frame, None)

    def unarmed(self) -> list[int]:
        return [f for f, p in self.frames.items() if not p.armed]

    def set_size(self, frame: int, size: tuple[int, int]) -> None:
        """The frame's geometry, read before the events queued so far are
        applied: the last ConfigureNotify among them wins."""
        p = self.frames.get(frame)
        if p is not None:
            p.size = tuple(size)

    def arm(self, frame: int) -> None:
        """Damage reported from here on is the app drawing into this pixmap."""
        p = self.frames.get(frame)
        if p is not None:
            p.reset()
            p.armed = True

    def update_client(self, frame: int, client: IRect) -> None:
        """The listing saw the client area at `client`: a move or resize inside
        the frame means a new pixmap and a fresh wait."""
        p = self.frames.get(frame)
        if p is not None and p.client != tuple(client):
            p.client = tuple(client)
            p.reset()

    def on_damage(self, frame: int, area: IRect) -> None:
        """DamageNotify with `area` relative to the frame."""
        p = self.frames.get(frame)
        if p is not None and p.armed:
            p.missing = [part for m in p.missing for part in _subtract(m, area)]

    def on_map_change(self, frame: int) -> None:
        """MapNotify or UnmapNotify: the pixmap is new or gone."""
        p = self.frames.get(frame)
        if p is not None:
            p.reset()

    def on_configure(self, frame: int, width: int, height: int) -> None:
        """ConfigureNotify: a new size means a new pixmap; a move does not."""
        p = self.frames.get(frame)
        if p is not None:
            if p.size != (width, height):
                p.reset()
            p.size = (width, height)

    def painted(self, frame: int) -> bool:
        p = self.frames.get(frame)
        return p is not None and p.armed and not p.missing

    def keep_painted(self, reads: list[tuple[int, T]]) -> list[T]:
        """Pixels read per frame, kept only for frames still painted. Called
        after the events that arrived during the read are applied."""
        return [r for frame, r in reads if self.painted(frame)]
