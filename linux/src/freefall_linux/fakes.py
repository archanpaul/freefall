"""Fake OS backends (port of clients/core/src/fakes.rs): a fixture frame, a
scripted accessibility tree, an input recorder. They never touch the real
screen, pointer or keyboard, so the whole client is testable anywhere."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import resources

from .backend import FOCUS, PRESS, Backends, Frame, Insert
from .plan import Held, PlannedEvent
from .privacy import AxNode, CapturePlan, Rect, TargetBinding, WindowInfo
from .protocol import BACKGROUND, DRIVE, display_info, posts_nothing

# 1280x800 JPEG: white, a blue button-sized block in the middle.
FIXTURE_JPEG = resources.files("freefall_linux").joinpath("data/frame.jpg").read_bytes()
FIXTURE_SIZE = (1280, 800)


@dataclass
class FakeCapture:
    display: dict = field(default_factory=lambda: display_info(1, 1280.0, 800.0, 1.0, (0.0, 0.0)))
    windows_list: list[WindowInfo] = field(default_factory=list)
    owner: TargetBinding | None = None  # the owner Private-mode frames report
    grabs: int = 0

    def refresh(self) -> None:
        pass

    def displays(self) -> list[dict]:
        return [dict(self.display)]

    def display_bounds(self, display: int) -> Rect | None:
        if display != self.display["id"]:
            return None
        x, y = self.display["origin"]
        return (x, y, self.display["width_pt"], self.display["height_pt"])

    def windows(self) -> list[WindowInfo]:
        return list(self.windows_list)

    def grab(self, display: int, plan: CapturePlan) -> Frame:
        self.grabs += 1
        # The fixture stands in for whatever the plan allows; Private-mode
        # frames report the owner the test set.
        owner = self.owner if plan.keep is not None else None
        return Frame(FIXTURE_JPEG, FIXTURE_SIZE[0], FIXTURE_SIZE[1], owner)


@dataclass
class FakeAccessibility:
    nodes: list[AxNode] = field(default_factory=list)
    acted: list[tuple[str, object]] = field(default_factory=list)
    reads: list[TargetBinding] = field(default_factory=list)

    def tree(self, target: TargetBinding, region: Rect, frame: tuple[int, int]) -> list[AxNode]:
        self.reads.append(target)
        return list(self.nodes)

    def act(self, target: TargetBinding, element: dict, action) -> str:
        name = element.get("title") or element.get("label") or ""
        self.acted.append((name, action))
        if action == PRESS:
            return "ax-press"
        if action == FOCUS:
            return "ax-focus"
        assert isinstance(action, Insert)
        return "ax-insert"


@dataclass
class FakeInput:
    """Records what would be posted and what the agent would hold.
    `fail_after` makes the next post stop after that many events, like an
    input call cut short; the fake then releases, as a real backend must."""

    posted: list[tuple[str, PlannedEvent]] = field(default_factory=list)
    held_state: Held = field(default_factory=Held)
    released: list[list[str]] = field(default_factory=list)  # every release, with what it let go of
    fail_after: int | None = None

    def name(self) -> str:
        return "fake"

    def post(self, events: list[PlannedEvent], mode: str, target: TargetBinding | None) -> str:
        assert not posts_nothing(mode), "dry-run and guide must never reach an input backend"
        cut, self.fail_after = self.fail_after, None
        for e in events[: cut if cut is not None else len(events)]:
            self.posted.append((mode, e))
            self.held_state.apply(e)
        if cut is not None and cut < len(events):
            self.release_all()
            raise RuntimeError("input: blocked part way (fake)")
        return "pid-events" if mode == BACKGROUND and target is not None else "hid-events"

    def held(self) -> list[str]:
        return self.held_state.names()

    def release_all(self) -> list[str]:
        return self._release_with(self.held_state.release_events())

    def let_go(self) -> list[str]:
        return self._release_with(self.held_state.let_go_events())

    def _release_with(self, ups: list[PlannedEvent]) -> list[str]:
        names = self.held_state.names()
        mode = self.posted[-1][0] if self.posted else DRIVE
        self.posted.extend((mode, e) for e in ups)
        self.held_state.clear()
        self.released.append(names)
        return names


@dataclass
class FakeProbe:
    alive: dict[int, int] = field(default_factory=dict)

    def start_time(self, pid: int) -> int | None:
        return self.alive.get(pid)


@dataclass
class FakeHandles:
    """The fakes, to inspect after they are handed to a session."""

    capture: FakeCapture
    ax: FakeAccessibility
    input: FakeInput
    probe: FakeProbe


def backends(target: TargetBinding | None = None) -> tuple[Backends, FakeHandles]:
    """Fake backends. `target` makes the fake capture report frames from that
    app instance and lists one window for it; it is also alive in the probe."""
    capture = FakeCapture()
    probe = FakeProbe()
    if target is not None:
        capture.owner = target
        capture.windows_list.append(WindowInfo(target, (100.0, 100.0, 800.0, 500.0), True))
        probe.alive[target.pid] = target.start_time
    ax = FakeAccessibility()
    inp = FakeInput()
    return Backends(capture, ax, inp, probe), FakeHandles(capture, ax, inp, probe)
