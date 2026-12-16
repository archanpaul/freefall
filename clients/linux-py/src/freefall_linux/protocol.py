"""Client <-> brain wire contract, v1 (port of clients/protocol/src/lib.rs).

The source of truth is `protocol/freefall-protocol.v1.json`; tests/test_spec.py
checks this module against it. Payloads are plain dicts: optional fields that
are None are left out, as the Rust client's serde attributes do.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

SESSION_PATH = "/v1/session"
DEFAULT_BRAIN_URL = "ws://127.0.0.1:8765/v1/session"

# client -> brain
SESSION_CREATE = "session.create"
INPUT_TEXT_APPEND = "input.text.append"
INPUT_AUDIO_END = "input.audio.end"
COMMAND_RESULTS = "computer.command.results"
INPUT_NACK = "computer.input.nack"
TASK_ACTIVATE = "task.activate"
TASK_DISMISS = "task.dismiss"
TASK_FINISH = "task.finish"
CONFIRM_REPLY = "confirm.reply"
CLIENT_STATE = "client.state"
FRAME_META = "media.frame.meta"
LIVE_START = "live.start"
LIVE_STOP = "live.stop"
AX_RESULT = "ax.result"
AX_ELEMENTS = "ax.elements"
MEMORY_SET = "memory.set"  # macOS app companion events; not sent by this client
ROUTINES_SET = "routines.set"
ANSWER_INSERT = "answer.insert"
DRAW_EVENT = "draw.event"  # only clients with the `draw` capability (not this one)
# brain -> client
SESSION_CREATED = "session.created"
LABEL_UPDATED = "computer.label.updated"
COMMANDS = "computer.commands"
SAFETY_STARTED = "computer.safety.started"
SAFETY_FINISHED = "computer.safety.finished"
CONFIRM_REQUEST = "confirm.request"
INK_DRAW = "ink.draw"
SAY = "say"
TASK_UPDATED = "task.updated"
CLOCK_REPORT = "clock.report"
ERROR = "error"
LIVE_STATE = "live.state"
LIVE_TRANSCRIPT = "live.transcript"
LIVE_ACTIVITY = "live.activity"
AX_QUERY = "ax.query"

CLIENT_TO_BRAIN = (
    SESSION_CREATE,
    INPUT_TEXT_APPEND,
    INPUT_AUDIO_END,
    COMMAND_RESULTS,
    INPUT_NACK,
    TASK_ACTIVATE,
    TASK_DISMISS,
    TASK_FINISH,
    CONFIRM_REPLY,
    CLIENT_STATE,
    FRAME_META,
    LIVE_START,
    LIVE_STOP,
    AX_RESULT,
    AX_ELEMENTS,
    MEMORY_SET,
    ROUTINES_SET,
    ANSWER_INSERT,
    DRAW_EVENT,
)
BRAIN_TO_CLIENT = (
    SESSION_CREATED,
    LABEL_UPDATED,
    COMMANDS,
    SAFETY_STARTED,
    SAFETY_FINISHED,
    CONFIRM_REQUEST,
    INK_DRAW,
    SAY,
    TASK_UPDATED,
    CLOCK_REPORT,
    ERROR,
    LIVE_STATE,
    LIVE_TRANSCRIPT,
    LIVE_ACTIVITY,
    AX_QUERY,
)

# Capabilities this client implements. `live` and `voice.out` come later.
CAPABILITIES = ("ax.query", "ax.elements")

# Modes, by their wire names.
DRY_RUN = "dry-run"  # plan every event, post nothing (the default)
BACKGROUND = "background"  # act on the bound target only, without the user's pointer
DRIVE = "drive"  # post real input; needs explicit drive consent
GUIDE = "guide"  # explain, point and draw; the client refuses every acting line
MODES = (DRY_RUN, BACKGROUND, DRIVE, GUIDE)
DEFAULT_MODE = DRY_RUN


def posts_nothing(mode: str) -> bool:
    """Modes where nothing is ever posted to an app."""
    return mode in (DRY_RUN, GUIDE)


# `platform` in session.create: which keyboard the planner writes for.
PLATFORMS = ("macos", "windows", "linux")


def platform_of(client_name: str) -> str | None:
    """The platform a client declares from its name; other names declare none
    (the brain then assumes its own OS)."""
    base = client_name.split("/")[0]
    return {"freefall-windows": "windows", "freefall-linux": "linux", "freefall-linux-py": "linux"}.get(base)


NACK_USER_INPUT = "user-input"
NACK_ESCAPE = "escape"
NACK_PERMISSION = "permission"


def strip_none(d: dict) -> dict:
    """Leave out optional fields that are None (serde's skip_serializing_if)."""
    return {k: v for k, v in d.items() if v is not None}


def encode(kind: str, session: str | None, ts: float, id_: int, data: dict) -> str:
    """One client envelope as JSON text."""
    env: dict[str, Any] = {"type": kind, "id": f"evt_{id_:016x}"}
    if session is not None:
        env["session"] = session
    env["ts"] = ts
    env["data"] = data
    return json.dumps(env, ensure_ascii=False, separators=(",", ":"))


# ------------------------------------------------------------------ client payloads


def display_info(id_: int, width_pt: float, height_pt: float, scale: float, origin: tuple[float, float]) -> dict:
    return {"id": id_, "width_pt": width_pt, "height_pt": height_pt, "scale": scale, "origin": list(origin)}


def ax_element(
    *,
    role: str,
    x: int,
    y: int,
    w: int,
    h: int,
    n: int | None = None,
    title: str | None = None,
    label: str | None = None,
    placeholder: str | None = None,
    id: str | None = None,
    value: str | None = None,
    enabled: bool | None = None,
) -> dict:
    """An element of an `ax.elements` table; `enabled` is False for a disabled
    element and left out when enabled."""
    return strip_none(
        {
            "n": n,
            "role": role,
            "title": title,
            "label": label,
            "placeholder": placeholder,
            "id": id,
            "value": value,
            "enabled": enabled,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
        }
    )


# ------------------------------------------------------------------ brain events


class ProtocolError(ValueError):
    pass


@dataclass
class BrainEvent:
    """A decoded brain event. Events this client does not act on keep their
    kind and data as they came."""

    kind: str
    data: dict


def _need(kind: str, data: dict, fields: dict[str, type | tuple[type, ...]]) -> None:
    for name, typ in fields.items():
        if name not in data:
            raise ProtocolError(f"bad {kind} data: missing field `{name}`")
        value = data[name]
        if isinstance(value, bool) and typ in (int, float, (int, float)):
            raise ProtocolError(f"bad {kind} data: `{name}` has the wrong type")
        if not isinstance(value, typ):
            raise ProtocolError(f"bad {kind} data: `{name}` has the wrong type")


def _optional(kind: str, data: dict, name: str, typ: type | tuple[type, ...]) -> None:
    value = data.get(name)
    if value is None:
        return
    if isinstance(value, bool) and typ is not bool or not isinstance(value, typ):
        raise ProtocolError(f"bad {kind} data: `{name}` has the wrong type")


def _count(kind: str, data: dict, name: str) -> None:
    """An optional u32 (seq, frame_seq, n)."""
    _optional(kind, data, name, int)
    value = data.get(name)
    if value is not None and not 0 <= value <= 0xFFFFFFFF:
        raise ProtocolError(f"bad {kind} data: `{name}` out of range")


NUMBER = (int, float)


def _check_command(cmd: object) -> None:
    kind = COMMANDS
    if not isinstance(cmd, dict):
        raise ProtocolError(f"bad {kind} data: a command is not an object")
    _need(kind, cmd, {"cmd_id": str, "line": str})
    _count(kind, cmd, "seq")
    _count(kind, cmd, "frame_seq")
    mode = cmd.get("mode")
    if mode is not None and mode not in MODES:
        raise ProtocolError(f"bad {kind} data: unknown mode {mode!r}")
    target = cmd.get("target")
    if target is not None:
        if not isinstance(target, dict):
            raise ProtocolError(f"bad {kind} data: `target` has the wrong type")
        _need(kind, target, {"x": NUMBER, "y": NUMBER})
        _count(kind, target, "display")
    element = cmd.get("element")
    if element is not None:
        if not isinstance(element, dict):
            raise ProtocolError(f"bad {kind} data: `element` has the wrong type")
        _need(kind, element, {"table": str, "n": int})
        _count(kind, element, "n")


def parse_event(text: str) -> BrainEvent:
    """Decode one brain envelope; unknown event types are an error."""
    try:
        env = json.loads(text)
    except json.JSONDecodeError as e:
        raise ProtocolError(f"bad envelope: {e}") from None
    if not isinstance(env, dict) or not isinstance(env.get("type"), str) or not isinstance(env.get("data"), dict):
        raise ProtocolError("bad envelope: needs a string `type` and an object `data`")
    kind, data = env["type"], env["data"]
    if kind == SESSION_CREATED:
        _need(kind, data, {"session": str, "brain": str})
        _optional(kind, data, "provider", str)
        _optional(kind, data, "decider", str)
    elif kind == LABEL_UPDATED:
        _need(kind, data, {"label": str})
        _optional(kind, data, "detail", str)
    elif kind == COMMANDS:
        _need(kind, data, {"cmds": list})
        _count(kind, data, "frame_seq")
        for cmd in data["cmds"]:
            _check_command(cmd)
        # As on Swift and Rust, the batch supplies only missing frame references.
        if data.get("frame_seq") is not None:
            data = dict(data)
            data["cmds"] = [
                cmd if cmd.get("frame_seq") is not None else {**cmd, "frame_seq": data["frame_seq"]}
                for cmd in data["cmds"]
            ]
    elif kind == CONFIRM_REQUEST:
        _need(kind, data, {"confirm_id": str, "summary": str, "countdown_s": NUMBER})
        _optional(kind, data, "cmd_id", str)
    elif kind == SAY:
        _need(kind, data, {"text": str})
    elif kind == ERROR:
        _need(kind, data, {"code": str, "message": str})
    elif kind == AX_QUERY:
        _need(kind, data, {"query_id": str})
        _optional(kind, data, "app", str)
    elif kind == TASK_UPDATED:
        _need(kind, data, {"state": str, "title": str})
        if "task_id" not in data:
            raise ProtocolError(f"bad {kind} data: missing field `task_id`")
    elif kind not in BRAIN_TO_CLIENT:
        raise ProtocolError(f"unknown event {kind}")
    return BrainEvent(kind, data)
