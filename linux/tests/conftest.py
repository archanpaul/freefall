"""Shared test helpers: a scripted brain on the other end of an in-memory
transport, and fake sessions. Nothing on this machine is captured or touched."""

from __future__ import annotations

import json

import pytest

from freefall_linux import fakes, media
from freefall_linux import protocol as P
from freefall_linux.privacy import Private, TargetBinding
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import Binary, Closed, MemTransport, Text, mem_pair

APP = TargetBinding(4242, 1)
T = 0.2


class Brain:
    def __init__(self, end: MemTransport) -> None:
        self.end = end

    def say(self, kind: str, data: dict) -> None:
        env = {"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data}
        self.end.send_text(json.dumps(env))

    def next(self) -> tuple[str, dict]:
        """The next event from the client (binary frames come back as `media`)."""
        msg = self.end.recv(T)
        assert msg is not None, "client sent nothing"
        if isinstance(msg, Text):
            v = json.loads(msg.text)
            return v["type"], v["data"]
        if isinstance(msg, Binary):
            kind, ts, seq, _ = media.decode(msg.data)
            return "media", {"kind": kind, "ts": ts, "seq": seq}
        assert not isinstance(msg, Closed)
        raise AssertionError(msg)

    def expect(self, kind: str) -> dict:
        k, d = self.next()
        assert k == kind, d
        return d

    def idle(self) -> bool:
        return self.end.recv(0.02) is None

    def drain(self) -> None:
        while not self.idle():
            pass


def make_session(mode: str = P.DRY_RUN, private: bool = False, name: str = "freefall-test/0.1"):
    client_end, brain_end = mem_pair()
    backends, handles = fakes.backends(APP if private else None)
    cfg = ClientConfig(name, mode=mode)
    if private:
        cfg.scope = Private(1, APP, "FixtureApp")
    brain = Brain(brain_end)
    brain.say("session.created", {"session": "s_1", "brain": "freefall/0.2"})
    c = Client(cfg, client_end, backends)
    c.start(1.0)
    create = brain.expect("session.create")
    assert create["mode"] == mode
    return c, brain, handles


def command(brain: Brain, c: Client, cmds) -> list[dict]:
    brain.say("computer.commands", {"cmds": cmds})
    c.pump(T)
    return brain.expect("computer.command.results")["results"]


@pytest.fixture
def session():
    return make_session
