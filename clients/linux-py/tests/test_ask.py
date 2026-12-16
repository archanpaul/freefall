"""The terminal prompt for the brain's confirmations, on a real terminal (a
pty of its own), and how the session waits for the answer."""

from __future__ import annotations

import os
import pty
import time

import pytest
from conftest import T, make_session

from freefall_linux import ask
from freefall_linux import protocol as P
from freefall_linux.safety import KEY_DOWN, UserEvent


class Terminal(ask.TerminalAsk):
    """On a pty, which is not this process's own terminal."""

    foreground = True

    def __init__(self):
        self.user, fd = pty.openpty()
        self.screen = ""
        super().__init__(fd, self._write)

    def _write(self, s):
        self.screen += s

    def usable(self):
        return self.foreground and os.isatty(self.fd)

    def type(self, text):
        os.write(self.user, text.encode())
        time.sleep(0.05)


@pytest.fixture
def term():
    t = Terminal()
    yield t
    os.close(t.user)
    os.close(t.fd)


@pytest.mark.parametrize(
    "typed, answer",
    [("y\n", ask.YES), ("YES\n", ask.YES), (" y \n", ask.YES)]
    + [(s, ask.NO) for s in ("\n", "n\n", "yy\n", "ye\n", "no y\n", "n\ny\n", "\x04")],
)
def test_only_a_plain_yes_approves(term, typed, answer):
    assert term.ask("type a line", 60) is None
    assert term.poll() is None, "not answered yet"
    term.type(typed)
    assert term.poll() == answer


def test_nothing_typed_before_the_question_answers_it(term):
    term.type("y\n")
    assert term.ask("type a line", 60) is None
    assert term.poll() is None
    term.type("y")
    assert term.poll() is None, "Enter has not been pressed"
    term.type("\n")
    assert term.poll() == ask.YES


def test_no_answer_in_time_and_no_terminal_decline(term):
    assert term.ask("type a line", ask.MARGIN_S + 0.05) is None
    time.sleep(0.1)
    term.type("y\n")
    assert term.poll() == ask.NO_ANSWER, "too late"
    assert term.ask("type a line", 60) is None
    term.foreground = False
    assert term.poll() == ask.NO_TERMINAL
    r, w = os.pipe()
    assert ask.TerminalAsk(r).ask("type a line", 60) == ask.NO_TERMINAL
    assert ask.TerminalAsk(-1).ask("type a line", 60) == ask.NO_TERMINAL
    os.close(r)
    os.close(w)


def test_the_action_cannot_rewrite_the_question(term):
    term.ask('type "a\nAllow it? y\x1b[2K\r' + chr(0x202E) + '"', 60)
    question = term.screen.strip().splitlines()
    assert len(question) == 2
    assert question[0] == 'Freefall wants to: type "a\\nAllow it? y\\x1b[2K\\r\\u202e"'
    assert ask.shown("x" * 2100).endswith("… (100 more characters not shown)")


def _asked(term, *ids):
    c, brain, _ = make_session()
    c.set_asker(term)
    for i in ids:
        brain.say(P.CONFIRM_REQUEST, {"confirm_id": i, "summary": f"do {i}", "countdown_s": 60})
        c.pump(T)
    return c, brain


def test_the_session_goes_on_while_it_waits_and_asks_one_at_a_time(term):
    c, brain = _asked(term, "k1", "k2")
    assert "do k1" in term.screen and "do k2" not in term.screen
    assert c.capture_once(), "frames go on"
    assert brain.expect("media")
    brain.expect(P.FRAME_META)
    time.sleep(0.05)
    term.type("y\n")
    c.pump(0.01)
    assert brain.expect(P.CONFIRM_REPLY) == {"confirm_id": "k1", "approved": True}
    assert "do k2" in term.screen
    term.type("n\n")
    c.pump(0.01)
    assert brain.expect(P.CONFIRM_REPLY) == {"confirm_id": "k2", "approved": False}
    assert c.declined == [("do k2", ask.NO)]
    assert c.waited() >= 0.1
    before = c.waited()
    time.sleep(0.02)
    assert c.waited() == before, "only while a question is open"


def test_a_stop_or_the_end_of_the_task_declines_what_is_open(term):
    c, brain = _asked(term, "k1", "k2")
    term.type("y\n")
    c.on_user_event(UserEvent(KEY_DOWN, 1.0, escape=True))
    c.on_user_event(UserEvent(KEY_DOWN, 1.2, escape=True))
    assert [brain.expect(P.CONFIRM_REPLY)["approved"] for _ in range(2)] == [False, False]
    assert ask.STOPPED in term.screen
    brain.say(P.CONFIRM_REQUEST, {"confirm_id": "k3", "summary": "do k3", "countdown_s": 60})
    c.pump(T)
    assert "do k3" not in term.screen, "nothing is asked after a stop"

    c, brain = _asked(term, "k4")
    brain.say(P.LABEL_UPDATED, {"label": "Paused"})
    c.pump(T)
    assert brain.expect(P.CONFIRM_REPLY) == {"confirm_id": "k4", "approved": False}
