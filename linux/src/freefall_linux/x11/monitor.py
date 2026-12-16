"""The user's input, watched without consuming it, for `RunHooks.user_events`
(port of monitor.rs).

X11: XInput2 raw events on the root window (every key, button and motion,
whatever window has focus). Events from an XTest device are the agent's own
(drive mode posts through XTest), so they carry `EVENT_TAG` and the arbiter
ignores them. The X side runs on its own thread and sends here through a
queue."""

from __future__ import annotations

import queue
import time

from ..protocol import posts_nothing
from ..safety import EVENT_TAG, KEY_DOWN, KEY_UP, MOUSE_DOWN, MOUSE_MOVE, MOUSE_UP, SCROLL, UserEvent

# XInput2 raw event types (XI2.h).
XI_RAW_KEY_PRESS = 13
XI_RAW_KEY_RELEASE = 14
XI_RAW_BUTTON_PRESS = 15
XI_RAW_BUTTON_RELEASE = 16
XI_RAW_MOTION = 17


def from_raw(evtype: int, detail: int, sourceid: int, escape, xtest, t: float) -> UserEvent | None:
    """One raw XI2 event to a user event. `escape` are the keycodes that carry
    the Escape keysym; `xtest` the XTest slave device ids."""
    esc = False
    if evtype == XI_RAW_KEY_PRESS:
        kind, esc = KEY_DOWN, detail in escape
    elif evtype == XI_RAW_KEY_RELEASE:
        kind = KEY_UP
    elif evtype == XI_RAW_BUTTON_PRESS:
        kind = SCROLL if 4 <= detail <= 7 else MOUSE_DOWN
    elif evtype == XI_RAW_BUTTON_RELEASE:
        if 4 <= detail <= 7:
            return None
        kind = MOUSE_UP
    elif evtype == XI_RAW_MOTION:
        kind = MOUSE_MOVE
    else:
        return None
    return UserEvent(kind, t, escape=esc, tag=EVENT_TAG if sourceid in xtest else 0)


def is_xtest_device(name: str) -> bool:
    """XTest devices are named "Virtual core XTEST pointer" / "... keyboard"."""
    return "XTEST" in name


STOP = "stop"  # sent by the OS side: stop everything at once
DEAD = "dead"  # sent by the OS side when it ends (lost X connection)


def stop_events(t: float) -> list[UserEvent]:
    """Two Escape presses at the same instant: the arbiter's "Esc twice"."""
    esc = UserEvent(KEY_DOWN, t, escape=True)
    return [esc, esc]


class ChannelMonitor:
    """The session's end of the monitor thread. A thread that dies is reported
    as a stop: the user would otherwise have no way to stop the agent."""

    def __init__(self, idle: bool = False) -> None:
        self.q: queue.SimpleQueue = queue.SimpleQueue()
        self.start = time.monotonic()
        self.dead = False
        # An idle monitor has no OS side (dry-run, guide): it never reports a stop.
        self.idle = idle

    def send(self, signal) -> None:
        """For the OS side: a `UserEvent`, `STOP` or `DEAD`."""
        self.q.put(signal)

    def drain(self) -> list[UserEvent]:
        """Events since the last call, for `RunHooks.user_events`. Never blocks."""
        out: list[UserEvent] = []
        while True:
            try:
                s = self.q.get_nowait()
            except queue.Empty:
                return out
            if isinstance(s, UserEvent):
                out.append(s)
            elif s == STOP or (s == DEAD and not self.dead and not self.idle):
                self.dead = self.dead or s == DEAD
                out.extend(stop_events(time.monotonic() - self.start))

    __call__ = drain


class MonitorRequired(RuntimeError):
    pass


def require_monitor(mode: str, monitor: ChannelMonitor | None) -> ChannelMonitor:
    """Acting modes need a way to stop the agent; dry-run and guide post
    nothing, so they run with an idle monitor when none could start."""
    if monitor is not None:
        return monitor
    if posts_nothing(mode):
        return ChannelMonitor(idle=True)
    raise MonitorRequired(
        f"{mode} mode needs a way to stop the agent (Esc twice through XInput2), and none is available"
    )
