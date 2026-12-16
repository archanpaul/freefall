"""This client against the protocol schema, protocol/freefall-protocol.v1.json
(port of clients/core/tests/spec.rs, plus full JSON Schema validation of
every payload a fake session sends)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from conftest import APP, command, make_session
from conftest import Brain

from freefall_linux import CLIENT_NAME, fakes, media
from freefall_linux import protocol as P
from freefall_linux.privacy import AxNode, Private, element_table
from freefall_linux.safety import KEY_DOWN, UserEvent
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import Text, mem_pair


def find_spec() -> Path:
    for d in Path(__file__).resolve().parents:
        p = d / "protocol" / "freefall-protocol.v1.json"
        if p.is_file():
            return p
    raise AssertionError("protocol/freefall-protocol.v1.json not found")


SPEC = json.loads(find_spec().read_text())


def events(direction: str) -> set[str]:
    return {e for d in SPEC["$defs"].values() if d.get("x-direction") == direction for e in d.get("x-events", [])}


def validator(def_name: str) -> jsonschema.Validator:
    schema = {"$schema": SPEC.get("$schema"), "$defs": SPEC["$defs"], "$ref": f"#/$defs/{def_name}"}
    cls = jsonschema.validators.validator_for(schema)
    return cls(schema)


def fits(def_name: str, payload: dict) -> None:
    errors = sorted(validator(def_name).iter_errors(payload), key=str)
    assert not errors, f"{def_name}: {[e.message for e in errors]}"


def test_same_events_media_header_and_modes():
    assert set(P.CLIENT_TO_BRAIN) == events("client-to-brain")
    assert set(P.BRAIN_TO_CLIENT) == events("brain-to-client")
    assert SPEC["x-media"]["header_bytes"] == media.HEADER_BYTES
    assert SPEC["x-default-mode"] == P.DEFAULT_MODE
    assert SPEC["x-modes"] == list(P.MODES)
    assert SPEC["x-endpoint"]["default_url"] == P.DEFAULT_BRAIN_URL
    for cap in P.CAPABILITIES:
        assert cap in SPEC["x-capabilities"]
    assert SPEC["$defs"]["SessionCreate"]["properties"]["platform"]["enum"] == list(P.PLATFORMS)


def test_client_payloads_fit_the_spec():
    display = P.display_info(1, 1280.0, 800.0, 1.0, (0.0, 0.0))
    fits("Display", display)
    me = APP
    node = AxNode(role="button", title="Go", enabled=False, owner=me, rect=(1, 1, 4, 4))
    els, _ = element_table([node], me, (10, 10))
    fits("AXElement", els[0])
    fits("AXElements", {"table": "t1", "frame_seq": 1, "frame": [10, 10], "elements": els, "truncated": True})
    fits("AXResult", {"query_id": "q", "app": None, "elements": els, "frame": [10, 10]})
    fits("InputNack", {"scope": P.NACK_USER_INPUT, "cmd_ids": [], "released": []})
    fits("ConfirmReply", {"confirm_id": "c", "approved": False})
    fits("CommandResult", {"cmd_id": "c", "ok": False, "at": 1.0, "error": "stale_target"})


def sent(brain: Brain) -> list[tuple[str, dict]]:
    out = []
    while True:
        msg = brain.end.recv(0.02)
        if msg is None:
            return out
        if isinstance(msg, Text):
            env = json.loads(msg.text)
            out.append((env["type"], env))


@pytest.mark.parametrize("mode, private", [(P.DRY_RUN, False), (P.BACKGROUND, True), (P.GUIDE, True)])
def test_every_envelope_a_session_sends_validates(mode, private):
    """A fake session's whole output, envelope and payload, against the schema."""
    c, brain, h = make_session(mode, private=private)
    h.ax.nodes.append(AxNode(role="button", title="Search", owner=APP, rect=(600, 300, 80, 30)))
    seen: list[tuple[str, dict]] = []
    assert c.capture_once()
    c.capture_once()
    brain.say("confirm.request", {"confirm_id": "k", "summary": "send", "countdown_s": 5})
    c.pump(0.2)
    brain.say("ax.query", {"query_id": "q"})
    c.pump(0.2)
    c.send_state([], (1.0, 2.0), APP)
    seen += sent(brain)
    command(brain, c, [{"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": mode}])
    c.on_user_event(UserEvent(KEY_DOWN, 1.0, escape=True))
    c.on_user_event(UserEvent(KEY_DOWN, 1.2, escape=True))
    seen += sent(brain)
    kinds = {k for k, _ in seen}
    assert {P.FRAME_META, P.CONFIRM_REPLY, P.AX_RESULT, P.CLIENT_STATE, P.INPUT_NACK} <= kinds, kinds
    env_validator = validator("Envelope")
    for _, env in seen:
        errors = [e.message for e in env_validator.iter_errors(env)]
        assert not errors, (env["type"], errors)


def test_session_create_validates():
    client_end, brain_end = mem_pair()
    brain = Brain(brain_end)
    brain.say("session.created", {"session": "s_1", "brain": "x"})
    cfg = ClientConfig(CLIENT_NAME, mode=P.BACKGROUND, scope=Private(1, APP, "gedit"))
    Client(cfg, client_end, fakes.backends(APP)[0]).start(1.0)
    msg = json.loads(brain_end.recv(0.2).text)
    assert msg["type"] == P.SESSION_CREATE
    assert msg["data"]["platform"] == "linux"
    errors = [e.message for e in validator("Envelope").iter_errors(msg)]
    assert not errors, errors


def test_every_brain_example_parses():
    parsed = 0
    for d in SPEC["$defs"].values():
        if d.get("x-direction") != "brain-to-client":
            continue
        for kind in d.get("x-events", []):
            for example in d.get("examples", []):
                env = {"type": kind, "id": "e", "session": "s", "ts": 1.0, "data": example}
                P.parse_event(json.dumps(env))
                parsed += 1
    assert parsed >= 15
