"""The client against the real brain with the scripted fake model (port of
clients/core/tests/brain_e2e.rs). Runs when FREEFALL_PYTHON points at a Python
with the brain installed (`make -C clients/linux-py brain-venv`); no key, loopback only."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from conftest import APP

from freefall_linux import fakes
from freefall_linux import protocol as P
from freefall_linux.privacy import AxNode, Private
from freefall_linux.runner import FAKE_TARGET, TASK_TIMEOUT, RunError, RunHooks, parse_args, run
from freefall_linux.safety import CONFIRM_DENY, KEY_DOWN, UserEvent
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import WsTransport

ROOT = Path(__file__).resolve().parents[3]
KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")


@pytest.fixture(scope="module")
def brain_url():
    python = os.environ.get("FREEFALL_PYTHON")
    if not python:
        pytest.skip("set FREEFALL_PYTHON to a Python with the brain installed (make -C clients/linux-py brain-venv)")
    data = ROOT / ".scratch" / "fake-brain"
    data.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in KEYS}
    child = subprocess.Popen(
        [python, str(ROOT / "clients" / "linux-py" / "scripts" / "fake_brain.py"), "--data-dir", str(data)],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        line = child.stdout.readline().strip()
        assert line.startswith("PORT "), f"fake brain said {line!r}"
        yield f"ws://127.0.0.1:{line[5:]}/v1/session"
    finally:
        child.stdin.close()
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def run_demo(c: Client) -> None:
    c.capture_once()
    c.send_text("show me a dry run")
    deadline = time.monotonic() + 20
    last = time.monotonic()
    while time.monotonic() < deadline:
        event = c.pump(0.1)
        if event is not None and event.kind == P.TASK_UPDATED and event.data["state"] == "done":
            return
        if time.monotonic() - last > 0.5:
            c.capture_once()
            last = time.monotonic()
    raise AssertionError(f"task did not finish: results {c.results} log {c.log}")


def test_dry_run_demo_with_the_real_brain_posts_nothing(brain_url):
    backends, h = fakes.backends()
    c = Client(ClientConfig("freefall-test/0.1"), WsTransport.connect(brain_url, 5), backends)
    created = c.start(5)
    assert created["brain"] == "freefall/0.2"
    run_demo(c)
    assert len(c.results) >= 4, c.results
    assert all(r["ok"] for r in c.results), c.results
    assert any("mouse_down" in str(r.get("observed", {}).get("planned")) for r in c.results), "the demo click"
    assert any("dry run" in s for s in c.said), c.said
    assert h.input.posted == [], "dry-run posts nothing"


def test_runner_distinguishes_a_connection_check_from_an_unfinished_request(brain_url):
    a = parse_args(["--fake", "--brain", brain_url])
    a.seconds = 0
    run(a, fakes.backends()[0])  # a connection check
    a.text = "show me a dry run"
    with pytest.raises(RunError, match=TASK_TIMEOUT):
        run(a, fakes.backends()[0])
    # A typed click has no pointer. The brain stops this instant task before it can act.
    a.text = "click"
    a.seconds = 5
    with pytest.raises(RunError, match="task stopped"):
        run(a, fakes.backends()[0])


def test_the_runner_finishes_the_demo_as_linux(brain_url):
    a = parse_args(["--fake", "--brain", brain_url, "--text", "show me a dry run", "--seconds", "20"])
    out = run(a, fakes.backends()[0])
    assert out[0].startswith("session s_"), out
    assert any(line.startswith("say: ") for line in out), out
    assert not any("ok=false" in line or "timed out" in line for line in out), out


def test_the_runner_stops_on_escape_twice_from_the_monitor(brain_url):
    a = parse_args(["--fake", "--brain", brain_url, "--text", "show me a dry run", "--seconds", "20"])
    polls = 0

    def user_events():
        nonlocal polls
        polls += 1
        return [UserEvent(KEY_DOWN, 1.0, escape=True), UserEvent(KEY_DOWN, 1.3, escape=True)] if polls == 2 else []

    out = run(a, fakes.backends()[0], RunHooks(FAKE_TARGET, user_events))
    assert "stopped: Esc pressed twice" in out, out
    assert not any("timed out" in line for line in out), out


def test_private_background_demo_with_the_real_brain_stays_on_the_target(brain_url):
    backends, h = fakes.backends(APP)
    h.ax.nodes.append(AxNode(role="button", title="Search", owner=APP, rect=(600, 300, 80, 30)))
    # The text field the demo clicks before it types.
    h.ax.nodes.append(AxNode(role="field", title="Message", owner=APP, rect=(540, 340, 200, 40)))
    cfg = ClientConfig("freefall-linux-py/0.1", mode=P.BACKGROUND, scope=Private(1, APP, "FixtureApp"))
    assert cfg.confirm == CONFIRM_DENY and cfg.platform == "linux"
    c = Client(cfg, WsTransport.connect(brain_url, 5), backends)
    c.start(5)
    run_demo(c)
    assert not any(line.startswith("confirm ") for line in c.log), c.log
    assert all(r["ok"] for r in c.results), c.results
    assert h.input.posted, "background input went to the fake target"
    assert all(m == P.BACKGROUND for m, _ in h.input.posted)
    assert all(r == APP for r in h.ax.reads)
    assert not any(line.startswith("brain error") for line in c.log), c.log
