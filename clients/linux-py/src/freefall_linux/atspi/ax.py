"""The `Accessibility` backend over AT-SPI: read the bound target's tree, and
act on its elements without the pointer (Action, Component.GrabFocus,
EditableText). Generic over the D-Bus seam (port of ax.rs)."""

from __future__ import annotations

from ..backend import FOCUS, PRESS, Insert
from ..privacy import AxNode, ProcessProbe, Rect, TargetBinding
from . import walk


class AtspiAx:
    def __init__(self, src: walk.Source, probe: ProcessProbe, place: walk.Place | None = None) -> None:
        self.src = src
        self.place = place  # Wayland: where the target's windows sit in the stream
        self.probe = probe
        # Objects behind the last tree read (the session re-reads right before acting).
        self.listed: list[walk.Listed] = []
        self.last_target: TargetBinding | None = None

    def tree(self, target: TargetBinding, region: Rect, frame: tuple[int, int]) -> list[AxNode]:
        roots, self.listed = walk.read_tree(self.src, target, self.probe, region, frame, place=self.place)
        self.last_target = target
        return roots

    def act(self, target: TargetBinding, element: dict, action) -> str:
        if self.last_target != target or self.probe.start_time(target.pid) != target.start_time:
            raise RuntimeError("stale_target")
        found = walk.find(self.listed, element)
        if found is None:
            raise RuntimeError("stale_target")
        if action == PRESS:
            self.src.do_action(found.obj, walk.PRESS_ACTIONS)
            return "ax-press"
        if action == FOCUS:
            self.src.grab_focus(found.obj)
            return "ax-focus"
        assert isinstance(action, Insert)
        self.src.insert_text(found.obj, action.text)
        return "ax-insert"


class NoAccessibility:
    """Full-screen sessions: no AT-SPI connection, nothing read."""

    def tree(self, target: TargetBinding, region: Rect, frame: tuple[int, int]) -> list[AxNode]:
        return []

    def act(self, target: TargetBinding, element: dict, action) -> str:
        raise RuntimeError("no_target_app")
