"""The OS seams (port of clients/core/src/backend.rs). The X11 and AT-SPI
backends implement these; `fakes` implements them for tests on any machine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .plan import PlannedEvent
from .privacy import AxNode, CapturePlan, ProcessProbe, Rect, TargetBinding, WindowInfo


@dataclass(frozen=True)
class Frame:
    """One encoded frame."""

    jpeg: bytes
    width: int
    height: int
    # The process the pixels came from: the binding for a Private-mode frame
    # built only from that process's windows, None for full screen.
    owner: TargetBinding | None = None


class Capture(Protocol):
    def refresh(self) -> None:
        """Re-read the display layout before bounds are used for a frame. The
        session calls this at the top of every capture cycle."""
        ...

    def displays(self) -> list[dict]: ...

    def display_bounds(self, display: int) -> Rect | None:
        """`[x, y, w, h]` of a display in global points."""
        ...

    def windows(self) -> list[WindowInfo]:
        """Top-level windows with their owning process (for Private mode)."""
        ...

    def grab(self, display: int, plan: CapturePlan) -> Frame:
        """Capture what `plan` allows: its region, masked to `plan.keep` when set."""
        ...


# Accessibility actions.
PRESS = "press"
FOCUS = "focus"


@dataclass(frozen=True)
class Insert:
    text: str


AxAction = str | Insert  # PRESS, FOCUS or Insert(text)


class Accessibility(Protocol):
    def tree(self, target: TargetBinding, region: Rect, frame: tuple[int, int]) -> list[AxNode]:
        """The bound target's accessibility tree, rects in pixels of the frame
        that shows `region` at `frame` size. Reads only that process."""
        ...

    def act(self, target: TargetBinding, element: dict, action: AxAction) -> str:
        """Act on an element without the pointer (invoke, focus, set value).
        Returns the `observed.via` value: ax-press, ax-focus, ax-insert."""
        ...


class Input(Protocol):
    def name(self) -> str:
        """`input_backend` in session.create."""
        ...

    def post(self, events: list[PlannedEvent], mode: str, target: TargetBinding | None) -> str:
        """Post events; returns `observed.via`. Background mode delivers to
        `target` only; drive mode posts system input."""
        ...

    def held(self) -> list[str]:
        """Keys and buttons the agent holds down now (`Held.names`)."""
        ...

    def release_all(self) -> list[str]:
        """Let go of everything the agent holds; returns what was released."""
        ...

    def let_go(self) -> list[str]:
        """Let go as a stop does: a held button first goes back to where it
        went down (`Held.let_go_events`)."""
        ...


@dataclass
class Backends:
    """Every OS seam a client needs, so the session is OS-neutral."""

    capture: Capture
    ax: Accessibility
    input: Input
    probe: ProcessProbe
