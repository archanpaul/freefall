"""What a client may capture and read (port of clients/core/src/privacy.rs).

Two capture scopes. Full screen is the default: the display the user picked.
Private mode binds the session to one app instance (pid plus process start
time) and fails closed: frames hold only that process's windows, a frame from
anything else or after the process is gone stops capture for good, and no
window means no frame (never a fallback to the full display).

Accessibility reads are always limited to the bound target: element tables
never hold another process's elements, and secure (password) fields and
everything under them are never listed. The OS backends normalize roles
(AT-SPI roles) before calling in here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .protocol import ax_element

Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class TargetBinding:
    """One app instance. A pid alone can be reused; the start time pins it."""

    pid: int
    start_time: int  # Linux: /proc start time in clock ticks


@dataclass(frozen=True)
class FullScreen:
    display: int = 1

    @property
    def binding(self) -> TargetBinding | None:
        return None


@dataclass(frozen=True)
class Private:
    display: int
    target: TargetBinding
    name: str

    @property
    def binding(self) -> TargetBinding | None:
        return self.target


CaptureScope = FullScreen | Private


@dataclass(frozen=True)
class WindowInfo:
    """A top-level window as the OS lists it, rect in global points."""

    owner: TargetBinding
    rect: Rect
    on_screen: bool


@dataclass(frozen=True)
class CapturePlan:
    region: Rect  # area captured, [x, y, w, h] in global points
    keep: tuple[Rect, ...] | None = None  # Private mode: everything outside these is blacked out
    windows: int | None = None  # Private mode: number of the target's windows in the frame


class NoTargetWindow(Exception):
    """Private mode and the target has no on-screen window: capture nothing."""

    def __str__(self) -> str:
        return "NoTargetWindow"


CROP_PADDING_PT = 8.0


def intersect(a: Rect, b: Rect) -> Rect | None:
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[0] + a[2], b[0] + b[2])
    y2 = min(a[1] + a[3], b[1] + b[3])
    return (x1, y1, x2 - x1, y2 - y1) if x2 > x1 and y2 > y1 else None


def private_display(binding: TargetBinding, displays: list[dict], windows: list[WindowInfo]) -> int | None:
    """For the first visible window of this app instance (windows listed
    topmost first), the display showing the largest part of it. On equal
    areas the earlier display (primary first) wins."""
    for window in windows:
        if window.owner != binding or not window.on_screen:
            continue
        best, area = None, 0.0
        for d in displays:
            x, y = d["origin"]
            r = intersect(window.rect, (x, y, d["width_pt"], d["height_pt"]))
            if r is not None and r[2] * r[3] > area:
                area = r[2] * r[3]
                best = d["id"]
        if best is not None:
            return best
    return None


def plan_capture(scope: CaptureScope, display_bounds: Rect, windows: list[WindowInfo]) -> CapturePlan:
    """Decide what one frame may show. Raises NoTargetWindow in Private mode
    when the target has nothing on this display."""
    if isinstance(scope, FullScreen):
        return CapturePlan(region=tuple(display_bounds))
    binding = scope.target
    mine: list[Rect] = []
    for w in windows:
        if w.owner == binding and w.on_screen and w.rect[2] > 0 and w.rect[3] > 0:
            r = intersect(w.rect, display_bounds)
            if r is not None:
                mine.append(r)
    if not mine:
        raise NoTargetWindow
    x1 = min(r[0] for r in mine)
    y1 = min(r[1] for r in mine)
    x2 = max(r[0] + r[2] for r in mine)
    y2 = max(r[1] + r[3] for r in mine)
    p = CROP_PADDING_PT
    region = intersect((x1 - p, y1 - p, x2 - x1 + 2 * p, y2 - y1 + 2 * p), display_bounds)
    if region is None:
        raise NoTargetWindow
    return CapturePlan(region=region, keep=tuple(mine), windows=len(mine))


class ProcessProbe(Protocol):
    def start_time(self, pid: int) -> int | None:
        """The process's start time, or None when it is gone."""
        ...


class FrameGuard:
    """Checks every frame before it is sent. In Private mode the first frame
    from another process, or any frame after the target exited or its pid was
    reused, latches the guard: capture stops for the rest of the session."""

    def __init__(self, scope: CaptureScope) -> None:
        self.binding = scope.binding
        self.tripped: str | None = None

    def allow(self, owner: TargetBinding | None, probe: ProcessProbe) -> bool:
        """`owner` is the process the capture backend says the frame came from."""
        if self.tripped is not None:
            return False
        if self.binding is None:
            return True
        why = None
        if owner != self.binding:
            why = "frame not from the bound target"
        elif probe.start_time(self.binding.pid) != self.binding.start_time:
            why = "target exited or its pid was reused"
        if why is not None:
            self.tripped = why
            return False
        return True


@dataclass
class AxNode:
    """One accessibility node as an OS backend reads it, rect in frame pixels."""

    # Normalized role: button, field, link, tab, menuitem, cell, row, checkbox,
    # radio, combobox, slider, text, image, group, window, ...
    role: str
    title: str | None = None
    label: str | None = None
    placeholder: str | None = None
    id: str | None = None
    value: str | None = None
    enabled: bool = True
    secure: bool = False  # password or other protected text: never listed, nor anything under it
    owner: TargetBinding | None = None
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    children: list[AxNode] = field(default_factory=list)


MAX_ELEMENTS = 150
CONTROLS = (
    "button",
    "field",
    "link",
    "tab",
    "menuitem",
    "cell",
    "row",
    "checkbox",
    "radio",
    "combobox",
    "slider",
    "document",
    "terminal",
)
CONTENT = ("text", "image")


def _half(v: int) -> int:
    """Integer division by two truncating toward zero, as Rust's `/` does."""
    return int(v / 2) if v < 0 else v // 2


def _covers(rect, at: tuple[int, int]) -> bool:
    x, y, w, h = rect
    return x <= at[0] < x + w and y <= at[1] < y + h


def control_at(table: list[dict], at: tuple[int, int]) -> dict | None:
    """The innermost listed control at a point. None when there is none, or
    when controls overlap without one lying inside the other: the table does
    not say which is on top."""

    def rect(e: dict) -> tuple:
        return e["x"], e["y"], e["w"], e["h"]

    hits = [e for e in table if e["role"] in CONTROLS and _covers(rect(e), at)]
    if not hits:
        return None
    best = min(hits, key=lambda e: e["w"] * e["h"])
    x, y, w, h = rect(best)
    for e in hits:
        ex, ey, ew, eh = rect(e)
        if x < ex - 1 or y < ey - 1 or x + w > ex + ew + 1 or y + h > ey + eh + 1:
            return None
    return best


def secure_at(roots: list[AxNode], at: tuple[int, int]) -> bool:
    """Whether a password field is at the point. Those are never listed."""
    return any((n.secure and _covers(n.rect, at)) or secure_at(n.children, at) for n in roots)


def element_table(roots: list[AxNode], binding: TargetBinding, frame: tuple[int, int]) -> tuple[list[dict], bool]:
    """The numbered element table of the bound target: enabled controls, then
    disabled ones, then text and images, each in reading order; at most 150
    (`truncated` when more). Nodes of other processes, secure fields and their
    subtrees, and nodes whose centre is outside the frame are dropped."""
    found: list[tuple[int, AxNode]] = []

    def walk(n: AxNode) -> None:
        if n.secure or n.owner != binding:
            return  # the whole subtree
        cx = n.rect[0] + _half(n.rect[2])
        cy = n.rect[1] + _half(n.rect[3])
        inside = 0 <= cx < frame[0] and 0 <= cy < frame[1]
        group = None
        if n.role in CONTROLS:
            group = 0 if n.enabled else 1
        elif n.role in CONTENT:
            group = 2
        if group is not None and inside:
            found.append((group, n))
        for c in n.children:
            walk(c)

    for r in roots:
        walk(r)
    found.sort(key=lambda gn: (gn[0], gn[1].rect[1], gn[1].rect[0]))
    truncated = len(found) > MAX_ELEMENTS
    table = [
        ax_element(
            n=i + 1,
            role=n.role,
            title=n.title,
            label=n.label,
            placeholder=n.placeholder,
            id=n.id,
            value=n.value,
            enabled=None if n.enabled else False,
            x=n.rect[0],
            y=n.rect[1],
            w=n.rect[2],
            h=n.rect[3],
        )
        for i, (_, n) in enumerate(found[:MAX_ELEMENTS])
    ]
    return table, truncated


def frontmost_for_wire(frontmost: TargetBinding | None, scope: CaptureScope) -> str | None:
    """`client.state.frontmost_app`: the target's name when it is frontmost,
    else None. Another app's name never leaves the client."""
    if isinstance(scope, Private) and frontmost == scope.target:
        return scope.name
    return None
