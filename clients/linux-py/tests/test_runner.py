"""Port of the tests in clients/core/src/runner.rs, plus the CLI."""

from __future__ import annotations

import json

import pytest
from conftest import Brain

from freefall_linux import cli, fakes
from freefall_linux import protocol as P
from freefall_linux.privacy import Private
from freefall_linux.runner import FAKE_TARGET, TASK_TIMEOUT, UsageError, parse_args, wait_for_task
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import mem_pair


@pytest.mark.parametrize(
    "states, seconds, expected, frames",
    [
        (["done"], 10**12, None, 1),
        (["stopped"], 2, "task stopped", 1),
        (["active"], 1, TASK_TIMEOUT, 1),
        (["active", "done"], 2, None, 2),
    ],
)
def test_refresh_only_while_the_task_is_pending(states, seconds, expected, frames):
    transport, brain_end = mem_pair()
    brain = Brain(brain_end)
    backends, h = fakes.backends(FAKE_TARGET)
    cfg = ClientConfig("test", scope=Private(1, FAKE_TARGET, "Fixture"))
    c = Client(cfg, transport, backends)
    brain.say(P.SESSION_CREATED, {"session": "s_1", "brain": "test"})
    c.start(1.0)
    c.capture_once()
    for state in states:
        brain.say(P.TASK_UPDATED, {"task_id": 1, "state": state, "title": "test"})
    # The first read reaches the one-second refresh boundary.
    clock = iter([0.0, 1.0, 1.0, 1.0])
    assert wait_for_task(c, float(seconds), lambda: next(clock, float(seconds))) == expected
    assert h.capture.grabs == frames
    assert len(h.ax.reads) == frames


def test_dry_run_is_the_default_and_drive_is_refused():
    a = parse_args(["--fake", "--text", "hi"])
    assert (a.mode, a.fake, a.brain) == (P.DRY_RUN, True, P.DEFAULT_BRAIN_URL)
    for bad in (["--text", "  "], ["--mode", "drive"], ["--mode"], ["--bogus"], ["--seconds", "x"]):
        with pytest.raises(UsageError):
            parse_args(bad)
    assert parse_args(["--mode", "background", "--private", "FixtureApp"]).private == "FixtureApp"


def test_cli_refuses_bad_arguments_and_no_display(monkeypatch, capsys):
    assert cli.main(["--mode", "drive"]) == 2
    for name in ("XDG_SESSION_TYPE", "WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["--text", "hi"]) == 2
    assert "no graphical session" in capsys.readouterr().err


def test_cli_reports_an_unreachable_brain(capsys):
    # Port 9 (discard) on loopback: nothing listens there in a test run.
    assert cli.main(["--fake", "--brain", "ws://127.0.0.1:9/v1/session", "--text", "hi"]) == 1
    assert "cannot reach the brain" in capsys.readouterr().err


def test_the_first_frame_and_its_table_go_out_before_the_task():
    from freefall_linux import fakes
    from freefall_linux.privacy import AxNode, Private, TargetBinding
    from freefall_linux.runner import first_frame
    from freefall_linux.session import Client, ClientConfig
    from freefall_linux.transport import mem_pair

    target = TargetBinding(4242, 1)
    backends, h = fakes.backends(target)
    h.ax.nodes = [AxNode("button", title="Press me", owner=target, rect=(10, 10, 80, 30))]
    painted = list(h.capture.windows_list)
    h.capture.windows_list = []  # not repainted since the redirect: no frame yet
    client_end, brain_end = mem_pair()
    cl = Client(ClientConfig("test/0", scope=Private(1, target, "Fixture")), client_end, backends)
    calls = []

    def clock():
        calls.append(None)
        if len(calls) == 3:
            h.capture.windows_list = painted  # the app repainted
        return len(calls) * 0.1

    assert first_frame(cl, 3.0, clock)
    kinds = []
    while (m := brain_end.recv(0)) is not None:
        if hasattr(m, "text"):
            kinds.append(json.loads(m.text)["type"])
    assert kinds == ["media.frame.meta", "ax.elements"]

    h.capture.windows_list = []
    cl2 = Client(ClientConfig("test/0", scope=Private(1, target, "Fixture")), mem_pair()[0], backends)
    ticks = iter(i * 0.5 for i in range(100))
    assert not first_frame(cl2, 1.0, lambda: next(ticks)), "gives up after the budget"
