"""Client-side safety (port of clients/core/src/safety.rs): Esc twice stops
everything, user input interrupts the agent, the session mode gates every
command, and confirmations default to deny."""

from __future__ import annotations

from dataclasses import dataclass, field

from .protocol import BACKGROUND, DRIVE, DRY_RUN, GUIDE

# Tag put on every input event the agent posts, so the monitor can tell agent
# input from the user's. Same value as the brain, the Swift and Rust clients.
EVENT_TAG = 0x05C7_D1FE


@dataclass
class KillSwitch:
    window_s: float = 1.0
    last_escape: float | None = None
    reason: str | None = None

    def stopped(self) -> bool:
        return self.reason is not None

    def on_escape(self, t: float) -> bool:
        """True when this Esc is the second within the window."""
        if self.last_escape is not None and 0.0 <= t - self.last_escape <= self.window_s:
            self.trigger("Esc pressed twice")
            self.last_escape = None
            return True
        self.last_escape = t
        return False

    def trigger(self, why: str) -> None:
        if self.reason is None:
            self.reason = why

    def reset(self) -> None:
        self.reason = None
        self.last_escape = None


# User event kinds.
KEY_DOWN = "key_down"
KEY_UP = "key_up"
MOUSE_DOWN = "mouse_down"
MOUSE_UP = "mouse_up"
MOUSE_MOVE = "mouse_move"
SCROLL = "scroll"


@dataclass(frozen=True)
class UserEvent:
    kind: str
    t: float
    escape: bool = False  # KEY_DOWN only: the key was Esc
    tag: int = 0  # the tag the OS reports for the event (EVENT_TAG for agent input)


IGNORE = "ignore"
INTERRUPT = "interrupt"  # the user took over: NACK pending commands, release held input
KILL_ALL = "kill_all"  # Esc twice: stop everything, release everything
_STRENGTH = {IGNORE: 0, INTERRUPT: 1, KILL_ALL: 2}


def stronger(a: str, b: str) -> str:
    return a if _STRENGTH[a] >= _STRENGTH[b] else b


@dataclass
class InputArbiter:
    kill: KillSwitch = field(default_factory=KillSwitch)
    moves: list[float] = field(default_factory=list)

    def observe(self, e: UserEvent, agent_busy: bool) -> str:
        if e.tag == EVENT_TAG:
            return IGNORE
        if e.kind == KEY_DOWN and e.escape:
            if self.kill.on_escape(e.t):
                return KILL_ALL
            return INTERRUPT if agent_busy else IGNORE
        if not agent_busy:
            return IGNORE
        if e.kind in (KEY_DOWN, MOUSE_DOWN, SCROLL):
            return INTERRUPT
        if e.kind == MOUSE_MOVE:
            self.moves = [t for t in self.moves if e.t - t <= 0.25]
            self.moves.append(e.t)
            return INTERRUPT if len(self.moves) >= 3 else IGNORE
        return IGNORE  # key up, mouse up


# What a client without UI answers to `confirm.request`.
CONFIRM_DENY = "deny"
CONFIRM_APPROVE = "approve"
CONFIRM_ASK = "ask"  # the user, in the terminal


class ModeRefused(ValueError):
    """The `bad_command` reason a command gets back."""


def check_mode(session_mode: str, cmd_mode: str | None, drive_consent: bool, bound: bool) -> None:
    """May a command with `cmd_mode` run in a session in `session_mode`?"""
    if cmd_mode is not None and cmd_mode != session_mode:
        raise ModeRefused(f"bad_command: mode {cmd_mode} in a {session_mode} session")
    if session_mode == DRY_RUN:
        return
    if session_mode == GUIDE:
        # Defense in depth: the brain never sends acting lines in guide, and
        # the client refuses them anyway.
        raise ModeRefused("bad_command: guide mode never acts")
    if session_mode == BACKGROUND:
        if not bound:
            raise ModeRefused("no_target_app")
        return
    if session_mode == DRIVE:
        if not drive_consent:
            raise ModeRefused("bad_command: drive needs consent")
        return
    raise ModeRefused(f"bad_command: unknown mode {session_mode}")
