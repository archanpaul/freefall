"""AT-SPI accessibles to normalized nodes, and the walk over one application's
tree (port of atspi.rs).

The walk is pure over `Source`: the real source talks D-Bus (`bus`), tests
use a scripted one. Rules it keeps:

- Only the application whose D-Bus connection pid is the bound target (and
  whose /proc start time matches) is walked. Other applications' trees are
  never read: for them only the pid of the connection is asked.
- Password text is never read: no Text call is made on it, and nothing under
  it is walked or listed.
- Hidden subtrees (no SHOWING state) are skipped, and the walk is capped in
  nodes, depth and time. It ends at the first call that times out: the session
  handles Esc twice only between reads, so a hung application must not hold it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ..privacy import AxNode, ProcessProbe, Rect, TargetBinding

_ROLES = {
    "password text": "field",
    "push button": "button",
    "toggle button": "button",
    "button": "button",
    "text": "field",
    "entry": "field",
    "editbar": "field",
    "terminal": "terminal",  # not a text field for the focus floor: Return runs a command
    "link": "link",
    "page tab": "tab",
    "menu item": "menuitem",
    "check menu item": "menuitem",
    "radio menu item": "menuitem",
    "table cell": "cell",
    "list item": "row",
    "table row": "row",
    "tree item": "row",
    "check box": "checkbox",
    "radio button": "radio",
    "combo box": "combobox",
    "slider": "slider",
    "spin button": "slider",
    "label": "text",
    "static": "text",
    "paragraph": "text",
    "heading": "text",
    "caption": "text",
    "image": "image",
    "icon": "image",
    # GTK 4's own names. It calls password fields "text box" too: only their
    # role number tells them apart (`NodeInfo.secure`).
    "text box": "field",
    "search box": "field",
    "checkbox": "checkbox",
    "switch": "checkbox",
    "radio": "radio",
    "menu item checkbox": "menuitem",
    "menu item radio": "menuitem",
    "tab": "tab",
    "grid cell": "cell",
    "row": "row",
    "frame": "window",
    "window": "window",
    "dialog": "window",
}


def role(name: str) -> tuple[str, bool]:
    """AT-SPI role name to a normalized role, and whether it is protected text
    (never listed)."""
    return _ROLES.get(name, "group"), name == "password text"


# ATSPI_ROLE_PASSWORD_TEXT: checked as well as the name, so a translated role
# name can not hide a password field.
ROLE_PASSWORD_TEXT = 40

# AtspiStateType bits used here.
EDITABLE = 7
ENABLED = 8
SENSITIVE = 24
SHOWING = 25
VISIBLE = 30


def has_state(states: list[int], bit: int) -> bool:
    """Whether `bit` is set in an AT-SPI state set (`au`, 32 states per word)."""
    i = bit // 32
    return i < len(states) and bool(states[i] & (1 << (bit % 32)))


@dataclass(frozen=True)
class ObjRef:
    """An accessible object: D-Bus unique name of its application plus path."""

    bus: str
    path: str


@dataclass
class NodeInfo:
    role: int = 0
    role_name: str = ""
    name: str = ""
    description: str = ""
    states: list[int] = field(default_factory=list)
    interfaces: list[str] = field(default_factory=list)
    extents: tuple[int, int, int, int] | None = (
        None  # Component.GetExtents: screen coordinates, or the window's (Wayland)
    )

    def secure(self) -> bool:
        return self.role == ROLE_PASSWORD_TEXT or role(self.role_name)[1]

    def has(self, iface: str) -> bool:
        return any(i == iface or i.rsplit(".", 1)[-1] == iface for i in self.interfaces)


class SourceTimeout(Exception):
    """A source call the application did not answer in time."""


class Source(Protocol):
    """The D-Bus side of AT-SPI. The walk calls `text` only for nodes that are
    not password text."""

    def apps(self) -> list[ObjRef]: ...
    def pid(self, bus: str) -> int | None: ...
    def info(self, obj: ObjRef) -> NodeInfo: ...
    def children(self, obj: ObjRef) -> list[ObjRef]: ...
    def text(self, obj: ObjRef, max_chars: int) -> str | None: ...
    def do_action(self, obj: ObjRef, preferred: tuple[str, ...]) -> None:
        """Action.DoAction on the first action named in `preferred`. An element
        with none of them is refused: action 0 could be anything."""
        ...

    def grab_focus(self, obj: ObjRef) -> None: ...
    def insert_text(self, obj: ObjRef, text: str) -> None: ...


MAX_NODES = 3000
MAX_DEPTH = 48
MAX_TEXT = 500
MAX_SECONDS = 3.0  # one read; what was read by then is used
PRESS_ACTIONS = ("click", "press", "activate", "toggle", "jump", "open")


@dataclass(frozen=True)
class Listed:
    """One listed element and the object it came from (for acting on it)."""

    role: str
    title: str | None
    label: str | None
    rect: tuple[int, int, int, int]
    obj: ObjRef


def _some(s: str) -> str | None:
    return s if s.strip() else None


def _round(v: float) -> int:
    # Rust's f64::round: half away from zero.
    return int(v + 0.5) if v >= 0 else -int(-v + 0.5)


def to_frame(e: tuple[int, int, int, int], region: Rect, frame: tuple[int, int]) -> tuple[int, int, int, int]:
    """Screen extents to pixels of a frame that shows `region` at `frame` size."""
    sx, sy = frame[0] / region[2], frame[1] / region[3]
    return (
        _round((e[0] - region[0]) * sx),
        _round((e[1] - region[1]) * sy),
        _round(e[2] * sx),
        _round(e[3] * sy),
    )


# Wayland: for the target's accessibility windows (their extents, or None),
# where each sits in the captured stream. A result maps extents to stream
# pixels with `apply`; None means unknown.
Place = Callable[[list[tuple[int, int, int, int] | None]], list]


def _alive(probe: ProcessProbe, target: TargetBinding) -> bool:
    return probe.start_time(target.pid) == target.start_time


def target_apps(src: Source, target: TargetBinding, probe: ProcessProbe) -> list[ObjRef]:
    """The bound target's application roots: only connections whose pid is the
    target and whose process start time still matches."""
    return [a for a in src.apps() if src.pid(a.bus) == target.pid and _alive(probe, target)]


class _Walk:
    def __init__(
        self, src: Source, target: TargetBinding, probe: ProcessProbe, buses, region, frame, clock, place=None
    ) -> None:
        self.src, self.target, self.probe = src, target, probe
        self.buses: dict[str, bool] = buses  # every bus name met so far, and whether it is the target's
        self.region, self.frame = region, frame
        self.nodes = 0
        self.listed: list[Listed] = []
        self.clock = clock
        self.deadline = clock() + MAX_SECONDS
        self.hung = False
        self.place: Place | None = place
        self.placed: dict[ObjRef, object] = {}  # each window's placement, when `place` is set
        self.placement: object | None = None  # of the window being walked

    def locate(self, apps: list[ObjRef]) -> None:
        """Wayland: find where each window of the target sits in the stream,
        before anything in it is read."""
        windows, extents = [], []
        for app in apps:
            try:
                for w in self.src.children(app):
                    if not self.owned_by_target(w.bus):
                        continue
                    info = self.src.info(w)
                    if has_state(info.states, SHOWING):
                        windows.append(w)
                        extents.append(info.extents)
            except SourceTimeout:
                self.hung = True
                return
            except Exception:  # noqa: BLE001 - a window closed meanwhile
                continue
        self.placed = dict(zip(windows, self.place(extents), strict=True))

    def rect(self, extents) -> tuple[int, int, int, int]:
        """Extents in frame pixels. All zero when the position is unknown."""
        if extents and self.place is not None:
            extents = self.placement.apply(extents) if self.placement is not None else None
        return to_frame(extents, self.region, self.frame) if extents else (0, 0, 0, 0)

    def owned_by_target(self, bus: str) -> bool:
        """A child can live on another connection (an embedded plug): it is
        walked only when that connection's pid is the target too."""
        if bus not in self.buses:
            self.buses[bus] = self.src.pid(bus) == self.target.pid and _alive(self.probe, self.target)
        return self.buses[bus]

    def node(self, obj: ObjRef, depth: int) -> AxNode | None:
        if depth > MAX_DEPTH or self.nodes >= MAX_NODES or self.hung or self.clock() >= self.deadline:
            return None
        self.nodes += 1
        if depth == 1:
            self.placement = self.placed.get(obj)
        try:
            info = self.src.info(obj)
        except SourceTimeout:
            self.hung = True
            return None
        except Exception:
            return None
        # The application root has no SHOWING state; below it, hidden subtrees
        # (other tabs, closed menus) are skipped.
        if depth > 0 and not has_state(info.states, SHOWING):
            return None
        secure = info.secure()
        rect = self.rect(info.extents)
        norm, _ = role("password text" if secure else info.role_name)
        enabled = has_state(info.states, ENABLED) or has_state(info.states, SENSITIVE)
        # Password text: no Text call, no children, never listed.
        text = None
        if not secure and norm in ("field", "terminal") and info.has("Text"):
            try:
                text = self.src.text(obj, MAX_TEXT)
            except SourceTimeout:
                self.hung = True
        if norm == "field" and not secure and not has_state(info.states, EDITABLE):
            norm = "text"  # read-only, such as a text editor's overview strip
        n = AxNode(
            role=norm,
            title=_some(info.name),
            label=_some(info.description),
            value=None if secure else text,
            enabled=enabled,
            secure=secure,
            owner=self.target,
            rect=rect,
        )
        if secure or self.hung:
            return n
        self.listed.append(Listed(norm, n.title, n.label, rect, obj))
        try:
            kids = self.src.children(obj)
        except SourceTimeout:
            self.hung = True
            kids = []
        except Exception:
            kids = []
        for child in kids:
            if child.bus != obj.bus and not self.owned_by_target(child.bus):
                continue
            c = self.node(child, depth + 1)
            if c is not None:
                n.children.append(c)
        return n


def read_tree(
    src: Source,
    target: TargetBinding,
    probe: ProcessProbe,
    region: Rect,
    frame: tuple[int, int],
    clock: Callable[[], float] = time.monotonic,
    place: Place | None = None,
) -> tuple[list[AxNode], list[Listed]]:
    """Walk the target's applications into nodes (rects in frame pixels), and
    the objects behind every listable node."""
    apps = target_apps(src, target, probe)
    w = _Walk(src, target, probe, {a.bus: True for a in apps}, region, frame, clock, place)
    if place is not None:
        w.locate(apps)
    roots = [n for n in (w.node(a, 0) for a in apps) if n is not None]
    return roots, w.listed


def find(listed: list[Listed], element: dict) -> Listed | None:
    """The listed object an element of the table refers to (same role, title,
    label and rect as the last walk saw). Without a position, two elements of
    the same name can not be told apart, and neither is returned."""
    rect = (element.get("x"), element.get("y"), element.get("w"), element.get("h"))
    same = [
        item
        for item in listed
        if item.role == element.get("role")
        and item.title == element.get("title")
        and item.label == element.get("label")
        and item.rect == rect
    ]
    if not same or (len(same) > 1 and rect == (0, 0, 0, 0)):
        return None
    return same[0]
