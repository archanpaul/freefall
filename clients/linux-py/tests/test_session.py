"""A whole client session against a scripted brain in memory, with the fake
OS backends (port of clients/core/tests/session_fake.rs)."""

from __future__ import annotations

import time

from conftest import APP, T, Brain, command, make_session

from freefall_linux import fakes
from freefall_linux import protocol as P
from freefall_linux.backend import FOCUS, Frame
from freefall_linux.privacy import AxNode, CapturePlan, Private, TargetBinding, WindowInfo
from freefall_linux.safety import CONFIRM_DENY, IGNORE, INTERRUPT, KEY_DOWN, KILL_ALL, MOUSE_DOWN, UserEvent
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import mem_pair
from freefall_linux.x11.input import ElementsOnly


def button(title: str, rect, enabled: bool = True) -> AxNode:
    return AxNode(role="button", title=title, enabled=enabled, owner=APP, rect=rect)


def esc(t: float) -> UserEvent:
    return UserEvent(KEY_DOWN, t, escape=True)


CLICK = UserEvent(MOUSE_DOWN, 1.0)


def monitor(polls):
    """A monitor that hands out one batch of user events per poll, in order."""
    it = iter(polls)
    return lambda: next(it, [])


def test_frames_say_they_were_captured_after_the_inputs_before_them():
    c, brain, _ = make_session()
    assert c.capture_once()
    brain.expect("media")
    first = brain.expect("media.frame.meta")["captured"]
    r = command(brain, c, [{"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"}])
    at = r[0]["at"]
    assert first <= at
    time.sleep(0.002)
    assert c.capture_once()
    ts = brain.expect("media")["ts"]
    captured = brain.expect("media.frame.meta")["captured"]
    assert at < captured <= ts


def test_commands_inherit_the_batch_frame_unless_they_name_their_own():
    c, brain, h = make_session()
    assert c.capture_once()
    assert brain.expect("media")["seq"] == 1
    brain.expect(P.FRAME_META)

    def send(batch):
        brain.say(P.COMMANDS, batch)
        c.pump(T)
        return brain.expect(P.COMMAND_RESULTS)["results"]

    results = send(
        {
            "frame_seq": 1,
            "cmds": [
                {"cmd_id": "batch", "line": "click 10 20"},
                {"cmd_id": "legacy", "line": "click 10 20", "seq": 99},
                {"cmd_id": "own", "line": "click 10 20", "frame_seq": 0, "seq": 1},
            ],
        }
    )
    assert results[0]["ok"] is True, results
    assert results[0]["observed"]["planned"][0] == "mouse_move 10.5 20.5"
    assert results[1]["ok"] is True
    assert results[2]["error"] == "no_frame_mapping"

    results = send(
        {
            "frame_seq": 99,
            "cmds": [
                {"cmd_id": "override", "line": "click 10 20", "frame_seq": 1},
                {"cmd_id": "unavailable", "line": "click 10 20", "seq": 1},
            ],
        }
    )
    assert results[0]["ok"] is True
    assert results[1]["error"] == "no_frame_mapping"

    results = send(
        {"cmds": [{"cmd_id": "legacy", "line": "click 10 20", "seq": 1}, {"cmd_id": "missing", "line": "click 10 20"}]}
    )
    assert results[0]["ok"] is True
    assert results[1]["error"] == "no_frame_mapping"
    assert h.input.posted == []


def test_full_screen_dry_run_plans_and_posts_nothing():
    c, brain, h = make_session()
    assert c.capture_once()
    assert brain.expect("media")["seq"] == 1
    meta = brain.expect("media.frame.meta")
    assert meta["width"] == 1280 and "region" not in meta
    assert brain.idle(), "no element table without a bound target"
    r = command(
        brain,
        c,
        [
            {"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c2", "line": 'type "hello"', "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c3", "line": 'say "hi"', "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c4", "line": "click 640 360", "frame_seq": 99, "mode": "dry-run"},
            {"cmd_id": "c5", "line": "click 640 360", "frame_seq": 1, "mode": "drive"},
            {
                "cmd_id": "c6",
                "line": "press #1",
                "frame_seq": 1,
                "mode": "dry-run",
                "element": {"table": "t1", "n": 1},
            },
        ],
    )
    assert r[0]["observed"]["via"] == "dry-run"
    assert r[0]["observed"]["planned"] == ["mouse_move 640.5 360.5", "mouse_down left", "mouse_up left"]
    assert r[1]["observed"]["planned"] == ["unicode 5 chars"]
    assert r[2]["observed"]["via"] == "noop"
    assert r[3]["error"] == "no_frame_mapping"
    assert r[4]["error"].startswith("bad_command: mode drive")
    assert r[5]["error"] == "no_target_app"
    assert h.input.posted == [], "dry-run never posts"
    assert h.ax.reads == [], "no app is read without a target"


def test_confirmations_are_denied_and_queries_never_read_other_apps():
    c, brain, h = make_session()
    assert c.cfg.confirm == CONFIRM_DENY
    brain.say(
        "confirm.request",
        {"confirm_id": "k1", "cmd_id": "c1", "summary": "press return (send)", "countdown_s": 60},
    )
    c.pump(T)
    assert brain.expect("confirm.reply") == {"confirm_id": "k1", "approved": False}
    brain.say("ax.query", {"query_id": "q1"})
    c.pump(T)
    assert brain.expect("ax.result") == {"query_id": "q1", "app": None, "elements": []}
    assert h.ax.reads == []


def test_private_background_session_acts_on_the_target_without_the_pointer():
    c, brain, h = make_session(P.BACKGROUND, private=True)
    h.ax.nodes += [button("Search", (600, 300, 80, 30)), button("Later", (100, 100, 80, 30), False)]
    assert c.capture_once()
    brain.expect("media")
    meta = brain.expect("media.frame.meta")
    assert meta["region"] == [92.0, 92.0, 816.0, 516.0]
    assert meta["windows"] == 1
    table = brain.expect("ax.elements")
    assert table["table"] == "t1"
    assert table["elements"][0]["title"] == "Search"
    assert table["elements"][1]["enabled"] is False
    assert c.capture_once()
    brain.expect("media")
    brain.expect("media.frame.meta")
    assert brain.expect("ax.elements")["unchanged"] is True

    def el(n):
        return {"table": "t1", "n": n}

    r = command(
        brain,
        c,
        [
            {"cmd_id": "c1", "line": "press #1", "frame_seq": 2, "mode": "background", "element": el(1)},
            {"cmd_id": "c2", "line": 'type #1 "Jev"', "frame_seq": 2, "mode": "background", "element": el(1)},
            {"cmd_id": "c3", "line": "press #2", "frame_seq": 2, "mode": "background", "element": el(2)},
            {
                "cmd_id": "c4",
                "line": "press #1",
                "frame_seq": 2,
                "mode": "background",
                "element": {"table": "t9", "n": 1},
            },
            {"cmd_id": "c5", "line": "click 10 10", "frame_seq": 2, "mode": "background"},
        ],
    )
    assert r[0]["observed"]["via"] == "ax-press"
    assert r[1]["observed"]["via"] == "ax-insert"
    assert r[2]["error"] == "element_disabled"
    assert r[3]["error"] == "stale_target"
    assert r[4]["observed"]["via"] == "pid-events"
    assert len(h.ax.acted) == 2
    assert all(m == P.BACKGROUND for m, _ in h.input.posted)

    # The element moved: the old table no longer holds.
    h.ax.nodes[0].rect = (10, 10, 80, 30)
    r = command(
        brain, c, [{"cmd_id": "c6", "line": "press #1", "frame_seq": 2, "mode": "background", "element": el(1)}]
    )
    assert r[0]["error"] == "stale_target"
    # Queries answer with the target's elements only.
    brain.say("ax.query", {"query_id": "q1"})
    c.pump(T)
    res = brain.expect("ax.result")
    assert res["app"] == "FixtureApp"
    assert len(res["elements"]) == 2
    assert all(b == APP for b in h.ax.reads)


def _background(*nodes):
    c, brain, h = make_session(P.BACKGROUND, private=True)
    h.ax.nodes[:] = nodes
    c.b.input = ElementsOnly()
    assert c.capture_once()
    for kind in ("media", "media.frame.meta", "ax.elements"):
        brain.expect(kind)

    def run(*lines):
        cmds = [{"cmd_id": f"c{i}", "line": line, "frame_seq": 1, "mode": "background"} for i, line in enumerate(lines)]
        return command(brain, c, cmds)

    return run, h


def _field(title, rect, **kw):
    return AxNode(role="field", title=title, enabled=kw.pop("enabled", True), owner=APP, rect=rect, **kw)


def test_a_background_click_acts_on_the_control_under_it():
    run, h = _background(button("Search", (600, 300, 80, 30)), _field("Name", (300, 400, 200, 30)))
    r = run("click 400 415 left", 'type "Ada"', 'type " L"', "click 640 315", 'type "x"')
    assert [x["ok"] for x in r] == [True, True, True, True, False], r
    assert [x["observed"]["via"] for x in r[:4]] == ["noop", "ax-insert", "ax-insert", "ax-press"]
    assert r[0]["observed"]["element"]["title"] == "Name"
    assert len(h.ax.acted) == 3 and all(a != FOCUS for _, a in h.ax.acted)


def test_typing_without_a_field_uses_the_only_one_there_is():
    search, name = button("Search", (600, 300, 80, 30)), _field("Name", (300, 400, 200, 30))
    run, h = _background(search, name)
    r = run('type "Ada"', 'type " L"')
    assert [x["ok"] for x in r] == [True, True], r
    assert r[0]["observed"]["element"]["title"] == "Name" and len(h.ax.acted) == 2

    # Not when there are several, and not once the model has aimed elsewhere.
    for nodes, lines in (
        ((search, name, _field("Other", (300, 500, 200, 30))), ['type "Ada"']),
        ((search, name), ["click 640 315", 'type "Ada"']),
        ((search, name), ["click 10 10", 'type "Ada"']),
    ):
        run, h = _background(*nodes)
        r = run(*lines)
        assert not r[-1]["ok"] and r[-1]["error"].startswith("background_focus: "), "the brain can try again"
        assert not any(hasattr(a, "text") for _, a in h.ax.acted)


def test_a_background_click_is_refused_when_its_target_is_not_certain():
    run, h = _background(
        button("Under", (100, 100, 200, 100)),
        button("Over", (250, 150, 200, 100)),
        _field("Off", (100, 400, 200, 30), enabled=False),
        _field("Name", (500, 400, 200, 30)),
        AxNode(role="field", title="Password", secure=True, enabled=True, owner=APP, rect=(600, 400, 100, 30)),
    )
    for line, why in (
        ("click 10 10", "no single listed control"),
        ("click 270 170", "no single listed control"),
        ("click 150 415", "element_disabled"),
        ("click 650 415", "a password field is there"),
        ("click 520 415 right", "elements only"),
        ("double 520 415", "elements only"),
    ):
        # The field clicked first must not receive the text either.
        r = run("click 520 415", line, 'type "secret"')
        assert r[0]["ok"] and not r[1]["ok"] and not r[2]["ok"], (line, r)
        assert why in r[1]["error"], (line, r)
    assert h.ax.acted == []


def test_background_refuses_focus_stealing_element_lines_and_says_why():
    c, brain, h = make_session(P.BACKGROUND, private=True)
    field = AxNode(role="field", title="Name", enabled=True, owner=APP, rect=(300, 400, 200, 30))
    h.ax.nodes += [button("Search", (600, 300, 80, 30)), field]
    assert c.capture_once()
    brain.expect("media")
    brain.expect("media.frame.meta")
    table = brain.expect("ax.elements")
    assert table["elements"][0]["title"] == "Search"
    assert table["elements"][1]["role"] == "field"

    def el(n):
        return {"table": "t1", "n": n}

    r = command(
        brain,
        c,
        [
            {"cmd_id": "c1", "line": "focus #1", "frame_seq": 1, "mode": "background", "element": el(1)},
            {"cmd_id": "c2", "line": "press #2", "frame_seq": 1, "mode": "background", "element": el(2)},
            {"cmd_id": "c3", "line": "focus #2", "frame_seq": 1, "mode": "background", "element": el(2)},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 1, "mode": "background", "element": el(1)},
            {"cmd_id": "c5", "line": 'type #2 "Ada"', "frame_seq": 1, "mode": "background", "element": el(2)},
        ],
    )
    assert len(r) == 5, "every line gets a result"
    for i, id_ in enumerate(["c1", "c2", "c3"]):
        assert r[i]["cmd_id"] == id_
        assert r[i]["ok"] is False
        assert r[i]["error"].startswith("background_focus: ")
        assert "Drive mode" in r[i]["error"], "the reason says what to do instead"
    # Pressing a button and typing into a field still run in Background.
    assert r[3]["observed"]["via"] == "ax-press"
    assert r[4]["observed"]["via"] == "ax-insert"
    assert len(h.ax.acted) == 2, "the refused lines never reached the backend"
    assert all(a != FOCUS for _, a in h.ax.acted)


def test_private_capture_stops_for_good_when_the_pid_is_reused():
    c, brain, h = make_session(P.DRY_RUN, private=True)
    assert c.capture_once()
    brain.drain()
    h.probe.alive[APP.pid] = 999  # same pid, another process
    assert not c.capture_once()
    h.probe.alive[APP.pid] = APP.start_time
    assert not c.capture_once(), "latched"
    assert brain.idle(), "nothing sent after the guard tripped"
    assert h.capture.grabs == 2
    assert any("pid was reused" in line for line in c.log)


def test_escape_twice_nacks_and_stops_every_later_command():
    c, brain, h = make_session(P.BACKGROUND, private=True)
    c.capture_once()
    brain.drain()
    assert c.on_user_event(esc(1.0)) == IGNORE
    assert c.on_user_event(esc(1.4)) == KILL_ALL
    assert brain.expect("computer.input.nack") == {"scope": "escape", "cmd_ids": [], "released": []}
    assert c.stopped()
    r = command(brain, c, [{"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": "background"}])
    assert r[0]["ok"] is False
    assert h.input.posted == []
    assert not c.capture_once()


def test_guide_mode_refuses_every_acting_command_and_posts_nothing():
    c, brain, h = make_session(P.GUIDE, private=True)
    h.ax.nodes.append(button("Search", (600, 300, 80, 30)))
    assert c.capture_once()
    brain.drain()
    el = {"table": "t1", "n": 1}
    # A brain (buggy or compromised) sending acting lines in guide: every one refused here.
    r = command(
        brain,
        c,
        [
            {"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c2", "line": "press return", "frame_seq": 1},
            {"cmd_id": "c3", "line": 'type "hi"', "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 1, "mode": "guide", "element": el},
            {"cmd_id": "c5", "line": "focus #1", "frame_seq": 1, "mode": "guide", "element": el},
            {"cmd_id": "c6", "line": "scroll 10 10 0 3", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c7", "line": 'say "It is the blue button"', "frame_seq": 1, "mode": "guide"},
        ],
    )
    for res in r[:6]:
        assert res["ok"] is False, res
        assert res["error"] == "bad_command: guide mode never acts", res
    assert r[6]["observed"]["via"] == "noop", "say is not input"
    assert h.input.posted == [], "nothing posted in guide"
    assert h.ax.acted == [], "no accessibility action in guide"


class Screens(fakes.FakeCapture):
    def displays(self):
        def screen(id_, origin):
            return {**self.display, "id": id_, "origin": list(origin)}

        return [screen(1, (0.0, 0.0)), screen(3, (1280.0, 0.0)), screen(7, (-1280.0, -200.0))]

    def display_bounds(self, display):
        d = next((d for d in self.displays() if d["id"] == display), None)
        return None if d is None else (d["origin"][0], d["origin"][1], d["width_pt"], d["height_pt"])

    def windows(self):
        return [WindowInfo(APP, (-1280.0, -200.0, 1280.0, 800.0), True)]


def test_windows_private_session_announces_the_selected_display_before_the_first_frame():
    client_end, brain_end = mem_pair()
    brain = Brain(brain_end)
    brain.say("session.created", {"session": "s_1", "brain": "test"})
    backends, h = fakes.backends(APP)
    backends.capture = Screens(owner=APP)
    cfg = ClientConfig("freefall-windows/0.1", scope=Private(7, APP, "FixtureApp"))
    c = Client(cfg, client_end, backends)
    c.start(T)
    create = brain.expect("session.create")
    assert [d["id"] for d in create["displays"]] == [7, 1, 3]
    assert c.capture_once()
    brain.expect("media")
    meta = brain.expect("media.frame.meta")
    assert meta["display"] == 7
    assert meta["region"] == [-1280.0, -200.0, 1280.0, 800.0]
    brain.expect("ax.elements")
    r = command(brain, c, [{"cmd_id": "p", "line": "click 10 10", "frame_seq": 1, "mode": "dry-run"}])
    assert r[0]["observed"]["planned"][0] == "mouse_move -1269.5 -189.5"
    assert h.input.posted == []


class Moving(fakes.FakeCapture):
    """Where the OS has the monitor now (`os`); `live` catches up on refresh."""

    os_origin = (0.0, 0.0)
    live = (0.0, 0.0)

    def refresh(self):
        self.live = self.os_origin

    def displays(self):
        return [{**self.display, "origin": list(self.live)}]

    def display_bounds(self, display):
        return (self.live[0], self.live[1], self.display["width_pt"], self.display["height_pt"])

    def windows(self):
        # Windows are always read live.
        o = self.os_origin
        return [WindowInfo(APP, (o[0] + 10.0, o[1] + 10.0, 400.0, 300.0), True)]

    def grab(self, display: int, plan: CapturePlan) -> Frame:
        return super().grab(display, plan)


def test_each_capture_cycle_reads_the_live_display_layout():
    client_end, brain_end = mem_pair()
    brain = Brain(brain_end)
    brain.say("session.created", {"session": "s_1", "brain": "test"})
    backends, _ = fakes.backends(APP)
    moving = Moving(owner=APP)
    backends.capture = moving
    cfg = ClientConfig("freefall-windows/0.1", scope=Private(1, APP, "FixtureApp"))
    c = Client(cfg, client_end, backends)
    c.start(T)
    brain.expect("session.create")
    assert c.capture_once()
    brain.expect("media")
    assert brain.expect("media.frame.meta")["region"] == [2.0, 2.0, 416.0, 316.0]
    brain.expect("ax.elements")
    # The monitor moves 1280 points right and 200 down; the region follows.
    moving.os_origin = (1280.0, 200.0)
    assert c.capture_once()
    brain.expect("media")
    assert brain.expect("media.frame.meta")["region"] == [1282.0, 202.0, 416.0, 316.0]


def test_session_create_carries_the_platform():
    client_end, brain_end = mem_pair()
    brain = Brain(brain_end)
    brain.say("session.created", {"session": "s_1", "brain": "freefall/0.2"})
    c = Client(ClientConfig("freefall-linux-py/0.1"), client_end, fakes.backends()[0])
    c.start(1.0)
    assert brain.expect("session.create")["platform"] == "linux"
    client_end, brain_end = mem_pair()
    brain2 = Brain(brain_end)
    brain2.say("session.created", {"session": "s_2", "brain": "freefall/0.2"})
    Client(ClientConfig("freefall-test/0.1"), client_end, fakes.backends()[0]).start(1.0)
    assert "platform" not in brain2.expect("session.create"), "absent means the brain's own OS"


def drive_session():
    client_end, brain_end = mem_pair()
    backends, handles = fakes.backends()
    cfg = ClientConfig("freefall-test/0.1", mode=P.DRIVE, drive_consent=True)
    brain = Brain(brain_end)
    brain.say("session.created", {"session": "s_1", "brain": "freefall/0.2"})
    c = Client(cfg, client_end, backends)
    c.start(1.0)
    brain.expect("session.create")
    assert c.capture_once()
    brain.drain()
    return c, brain, handles


def cmd(id_: str, line: str) -> dict:
    return {"cmd_id": id_, "line": line, "frame_seq": 1, "mode": "drive"}


def posted(h) -> list[str]:
    return [str(e) for _, e in h.input.posted]


def test_escape_twice_releases_what_the_agent_holds():
    c, brain, h = drive_session()
    r = command(brain, c, [cmd("c1", "hold control"), cmd("c2", "hold mouse")])
    assert all(x["ok"] for x in r), r
    assert h.input.held_state.names() == ["control", "mouse_left"]
    c.on_user_event(esc(1.0))
    # The first Esc while the agent holds keys is already a takeover: it lets go.
    first = brain.expect("computer.input.nack")
    assert first["scope"] == "user-input"
    assert first["released"] == ["control", "mouse_left"]
    assert c.on_user_event(esc(1.3)) == KILL_ALL
    assert brain.expect("computer.input.nack")["scope"] == "escape"
    assert h.input.held_state.is_empty()
    assert posted(h)[-2:][::-1] == ["key_up control", "mouse_up left"], "button up, then the key"


def test_a_stop_mid_drag_lets_go_where_the_button_went_down():
    lines = ["move 10 72", "hold mouse", "move 640 360"]
    for stop in ["esc", "exit"]:
        c, brain, h = drive_session()
        r = command(brain, c, [cmd(f"c{i}", line) for i, line in enumerate(lines)])
        assert all(x["ok"] for x in r), r
        down = posted(h)[0]  # the move before the button went down
        if stop == "esc":
            c.on_user_event(esc(1.0))
        else:
            c.close()
        assert posted(h)[-2:] == [down, "mouse_up left"], stop
        assert h.input.held_state.is_empty()
    # The brain's own `release all` ends the drag where the pointer is.
    c, brain, h = drive_session()
    batch = [cmd(f"c{i}", line) for i, line in enumerate(lines)] + [cmd("c9", "release all")]
    command(brain, c, batch)
    assert len(posted(h)) == 4, posted(h)  # no move back
    assert posted(h)[3] == "mouse_up left"


def test_takeover_fires_while_a_batch_runs_and_the_rest_never_runs():
    c, brain, h = drive_session()
    # Nothing before c1; the user clicks before c2.
    c.set_user_monitor(monitor([[], [CLICK]]))
    brain.say("computer.commands", {"cmds": [cmd("c1", "hold shift"), cmd("c2", "press a"), cmd("c3", "press b")]})
    c.pump(T)
    assert brain.expect("computer.input.nack") == {
        "scope": "user-input",
        "cmd_ids": ["c2", "c3"],
        "released": ["shift"],
    }
    results = brain.expect("computer.command.results")["results"]
    assert results[0]["ok"] is True
    for r in results[1:]:
        assert r["error"] == "bad_command: interrupted by the user"
    assert posted(h) == ["key_down shift", "key_up shift"], "c2 and c3 never posted, shift let go"


def test_escape_twice_mid_batch_stops_before_the_next_command_in_any_mode():
    # Background: takeover is off, Esc twice still stops the batch at once.
    c, brain, h = make_session(P.BACKGROUND, private=True)
    c.capture_once()
    brain.drain()
    c.set_user_monitor(monitor([[], [esc(1.0), esc(1.2)]]))

    def bg(id_, n):
        return {"cmd_id": id_, "line": f"click {n} {n}", "frame_seq": 1, "mode": "background"}

    brain.say("computer.commands", {"cmds": [bg("c1", 10), bg("c2", 20), bg("c3", 30)]})
    c.pump(T)
    assert brain.expect("computer.input.nack") == {"scope": "escape", "cmd_ids": ["c2", "c3"], "released": []}
    results = brain.expect("computer.command.results")["results"]
    assert [r["ok"] for r in results] == [True, False, False]
    assert c.stopped()
    assert len(h.input.posted) == 3, "only c1's move, down and up"
    # Every later batch is refused.
    r = command(brain, c, [bg("c4", 40)])
    assert r[0]["error"] == "bad_command: stopped by the user"
    assert len(h.input.posted) == 3


def test_the_runner_loop_sees_takeover_while_the_agent_holds_a_key():
    # Between brain messages nothing is in flight; a held key still makes the agent busy.
    c, brain, h = drive_session()
    command(brain, c, [cmd("c1", "hold control")])
    c.set_user_monitor(monitor([[CLICK]]))
    assert c.poll_user() == INTERRUPT
    assert brain.expect("computer.input.nack")["released"] == ["control"]
    assert h.input.held_state.is_empty()
    # Nothing held, nothing in flight: a click is the user's own business.
    c.set_user_monitor(monitor([[CLICK]]))
    assert c.poll_user() == IGNORE


def test_background_mode_never_takes_over_but_esc_twice_still_stops():
    c, brain, h = make_session(P.BACKGROUND, private=True)
    c.capture_once()
    brain.drain()
    c.set_user_monitor(monitor([[], [CLICK], [CLICK]]))

    def bg(id_, line):
        return {"cmd_id": id_, "line": line, "frame_seq": 1, "mode": "background"}

    r = command(brain, c, [bg("c1", "click 10 10"), bg("c2", "click 20 20")])
    assert all(x["ok"] for x in r), "the user keeps working elsewhere"
    assert len(h.input.posted) == 6
    c.set_user_monitor(monitor([[esc(2.0), esc(2.2)]]))
    assert c.poll_user() == KILL_ALL
    assert c.stopped()


def test_a_failed_post_releases_and_so_do_release_all_and_exit():
    c, brain, h = drive_session()
    # The post is cut short after the first event of `press control+c`.
    h.input.fail_after = 1
    r = command(brain, c, [cmd("c1", "press control+c")])
    assert r[0]["ok"] is False
    assert h.input.held_state.is_empty(), "control was let go"
    assert ["control"] in h.input.released
    assert posted(h)[-1] == "key_up control"
    # `release all` lets go of everything.
    command(brain, c, [cmd("c2", "hold shift")])
    r = command(brain, c, [cmd("c3", "release all")])
    assert r[0]["observed"]["released"] == ["shift"]
    # Exit (or an error unwinding the client) lets go too.
    command(brain, c, [cmd("c4", "hold option")])
    c.close()
    assert h.input.released[-1] == ["option"]
    assert h.input.held_state.is_empty()


def test_open_is_planned_in_dry_run_and_never_leaves_the_target():
    def open_(name, mode):
        return [{"cmd_id": "c1", "line": f'open "{name}"', "frame_seq": 1, "mode": mode}]

    c, brain, _ = make_session()
    r = command(brain, c, open_("Notepad", "dry-run"))
    assert r[0]["observed"] == {"via": "dry-run", "planned": ["open"]}
    c, brain, h = make_session(P.BACKGROUND, private=True)
    assert command(brain, c, open_("Notepad", "background"))[0]["error"] == "off_target_app"
    assert (
        command(brain, c, open_("fixtureapp", "background"))[0]["error"]
        == "bad_command: this client cannot open apps or folders yet"
    )
    assert h.input.posted == []


def test_client_state_never_names_another_app():
    c, brain, _ = make_session(P.DRY_RUN, private=True)
    other = TargetBinding(7, 7)
    c.send_state([], (1.0, 2.0), other)
    assert brain.expect("client.state")["frontmost_app"] is None
    c.send_state([], (1.0, 2.0), APP)
    assert brain.expect("client.state")["frontmost_app"] == "FixtureApp"


def test_a_wait_holds_back_later_commands_and_the_session_stays_responsive():
    c, brain, _ = make_session()

    def ids(v):
        return [r["cmd_id"] for r in v["results"]]

    def line(id_, text):
        return {"cmd_id": id_, "line": text}

    start = time.monotonic()
    brain.say("computer.commands", {"cmds": [line("c1", 'say "a"'), line("c2", "wait 150"), line("c3", 'say "b"')]})
    c.pump(T)
    assert ids(brain.expect("computer.command.results")) == ["c1"]
    # Frames, queries and more commands are handled while it waits.
    assert c.capture_once()
    brain.expect("media")
    brain.expect("media.frame.meta")
    brain.say("ax.query", {"query_id": "q1"})
    c.pump(T)
    brain.expect("ax.result")
    brain.say("computer.commands", {"cmds": [line("c4", 'say "c"')]})
    c.pump(T)
    assert brain.idle(), "c4 keeps its place in the queue"
    while len(c.results) < 4:
        c.pump(5.0)  # returns when the wait is over, not after 5 s
    took = time.monotonic() - start
    assert 0.15 <= took < 3.0, took
    assert ids(brain.expect("computer.command.results")) == ["c2", "c3", "c4"]


def test_stop_cuts_a_wait_short_and_drops_what_follows():
    batch = {"cmds": [cmd("c1", "hold shift"), cmd("c2", "wait 60"), cmd("c3", "press a")]}
    c, brain, h = drive_session()
    brain.say("computer.commands", batch)
    c.pump(T)
    brain.expect("computer.command.results")
    assert c.on_user_event(CLICK) == INTERRUPT
    assert brain.expect("computer.input.nack") == {
        "scope": "user-input",
        "cmd_ids": ["c2", "c3"],
        "released": ["shift"],
    }
    refused = brain.expect("computer.command.results")["results"]
    assert refused[1]["error"] == "bad_command: interrupted by the user"

    # The brain ends the task: nothing is sent back, and Shift comes up.
    brain.say("computer.commands", batch)
    c.pump(T)
    brain.expect("computer.command.results")
    brain.say("computer.label.updated", {"label": "Paused"})
    time.sleep(0.08)  # the wait is over too, but the task ended first
    c.pump(T)
    c.pump(0)
    assert brain.idle()
    once = ["key_down shift", "key_up shift"]
    assert posted(h) == once + once, "never `press a`"


def test_a_failed_grab_or_tree_costs_that_frame_not_the_session():
    target = TargetBinding(4242, 1)
    backends, h = fakes.backends(target)
    client_end, _brain_end = mem_pair()
    cl = Client(ClientConfig("test/0", scope=Private(1, target, "Fixture")), client_end, backends)
    grab, tree = h.capture.grab, h.ax.tree

    def fails(*_):
        raise RuntimeError("a planned window is no longer the target's")

    h.capture.grab = fails
    assert not cl.capture_once(), "no frame this time"
    assert "no longer the target's" in cl.log[-1]
    h.capture.grab, h.ax.tree = grab, fails
    assert cl.capture_once(), "the next cycle sends one, without a table"
    assert not cl.tables
    h.ax.tree = tree
    assert cl.capture_once() and cl.tables
