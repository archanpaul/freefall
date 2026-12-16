"""Ports of the tests in clients/core/src/{plan,safety,privacy,media,transport}.rs
and clients/linux/src/display.rs."""

import pytest

from freefall_linux import display, media
from freefall_linux import protocol as P
from freefall_linux.lines import LEFT, parse
from freefall_linux.plan import Held, KeyUp, Mapping, MouseMove, MouseUp, PlanError, plan
from freefall_linux.privacy import (
    MAX_ELEMENTS,
    AxNode,
    CapturePlan,
    FrameGuard,
    FullScreen,
    NoTargetWindow,
    Private,
    TargetBinding,
    WindowInfo,
    element_table,
    frontmost_for_wire,
    plan_capture,
    private_display,
)
from freefall_linux.safety import (
    CONFIRM_DENY,
    EVENT_TAG,
    IGNORE,
    INTERRUPT,
    KEY_DOWN,
    KILL_ALL,
    MOUSE_DOWN,
    MOUSE_MOVE,
    InputArbiter,
    ModeRefused,
    UserEvent,
    check_mode,
)
from freefall_linux.session import ClientConfig
from freefall_linux.transport import TransportError, loopback_addr

MAP = Mapping((100.0, 50.0, 640.0, 400.0), (1280, 800))


# ------------------------------------------------------------------ plan


def test_maps_frame_pixels_into_the_region():
    assert MAP.to_global(0, 0) == (100.25, 50.25)
    assert MAP.to_global(1279, 799) == (739.75, 449.75)
    for x, y in [(1280, 0), (-1, 0)]:
        with pytest.raises(PlanError):
            MAP.to_global(x, y)


def test_a_stop_lets_go_where_the_button_went_down():
    h = Held()
    for line in ["move 10 72", "hold mouse", "move 70 74"]:
        for e in plan(parse(line), MAP):
            h.apply(e)
    back = MAP.to_global(10, 72)
    assert h.let_go_events() == [MouseMove(*back), MouseUp(LEFT)]
    # A `release all` line ends the drag where the pointer is.
    assert h.release_events() == [MouseUp(LEFT)]
    h.apply(MouseUp(LEFT))
    assert h.let_go_events() == []


def test_plans_clicks_combos_and_text():
    assert [str(e) for e in plan(parse("click 640 360"), MAP)] == [
        "mouse_move 420.2 230.2",
        "mouse_down left",
        "mouse_up left",
    ]
    assert [str(e) for e in plan(parse("press cmd+shift+t"), MAP)] == [
        "key_down cmd",
        "key_down shift",
        "key_down t",
        "key_up t",
        "key_up shift",
        "key_up cmd",
    ]
    # The plan never carries typed text into logs, only its length.
    assert str(plan(parse('type "secret words"'), MAP)[0]) == "unicode 12 chars"
    with pytest.raises(PlanError):
        plan(parse("click 5000 5"), MAP)


def test_held_tracks_holds_and_releases_in_reverse():
    h = Held()
    for line in ["hold control", "hold shift", "press a", "hold mouse", "hold mouse right", "release mouse right"]:
        for e in plan(parse(line), MAP):
            h.apply(e)
    assert h.names() == ["control", "shift", "mouse_left"]
    assert plan(parse("release all"), MAP) == [], "the session releases all"
    assert h.release_events() == [MouseUp(LEFT), KeyUp("shift"), KeyUp("control")]
    h.apply(KeyUp("control"))
    assert h.keys == ["shift"]
    h.clear()
    assert h.is_empty() and h.release_events() == []


# ------------------------------------------------------------------ safety


def key(escape: bool, t: float) -> UserEvent:
    return UserEvent(KEY_DOWN, t, escape=escape)


def test_escape_twice_within_a_second_kills():
    a = InputArbiter()
    assert a.observe(key(True, 0.0), False) == IGNORE
    assert a.observe(key(True, 1.5), False) == IGNORE  # too slow: starts again
    assert a.observe(key(True, 2.2), True) == KILL_ALL
    assert a.kill.stopped()


def test_agent_input_is_ignored_and_user_input_interrupts():
    a = InputArbiter()
    assert a.observe(UserEvent(MOUSE_DOWN, 0.0, tag=EVENT_TAG), True) == IGNORE
    assert a.observe(UserEvent(MOUSE_DOWN, 0.1), True) == INTERRUPT
    assert a.observe(key(False, 0.2), False) == IGNORE
    assert a.observe(UserEvent(MOUSE_MOVE, 1.0), True) == IGNORE
    assert a.observe(UserEvent(MOUSE_MOVE, 1.1), True) == IGNORE
    assert a.observe(UserEvent(MOUSE_MOVE, 1.2), True) == INTERRUPT


def test_modes_gate_commands():
    check_mode(P.DRY_RUN, P.DRY_RUN, False, False)
    with pytest.raises(ModeRefused):
        check_mode(P.DRY_RUN, P.DRIVE, True, True)
    with pytest.raises(ModeRefused, match="^no_target_app$"):
        check_mode(P.BACKGROUND, None, False, False)
    with pytest.raises(ModeRefused):
        check_mode(P.DRIVE, None, False, True)
    check_mode(P.DRIVE, None, True, False)
    with pytest.raises(ModeRefused):  # guide never acts, even bound and consented
        check_mode(P.GUIDE, None, True, True)
    with pytest.raises(ModeRefused):
        check_mode(P.GUIDE, P.GUIDE, True, True)
    assert ClientConfig("x").confirm == CONFIRM_DENY


# ------------------------------------------------------------------ privacy

APP = TargetBinding(42, 1000)
OTHER = TargetBinding(7, 5)
REUSED = TargetBinding(42, 2000)


def private() -> Private:
    return Private(1, APP, "FixtureApp")


class Probe:
    def __init__(self, t):
        self.t = t

    def start_time(self, pid):
        return self.t


def test_full_screen_is_the_default_scope_and_captures_the_display():
    assert ClientConfig("x").scope == FullScreen(1)
    assert plan_capture(FullScreen(1), (0.0, 0.0, 1920.0, 1080.0), []) == CapturePlan((0.0, 0.0, 1920.0, 1080.0))


def test_private_display_follows_the_top_window_of_the_bound_instance():
    def disp(id_, origin):
        return P.display_info(id_, 1280.0, 800.0, 1.0, origin)

    displays = [disp(1, (0.0, 0.0)), disp(7, (-1280.0, -200.0))]
    primary = (50.0, 50.0, 800.0, 500.0)
    windows = [
        WindowInfo(OTHER, primary, True),
        WindowInfo(REUSED, primary, True),
        WindowInfo(APP, primary, False),
        WindowInfo(APP, (10.0, -150.0, 100.0, 50.0), True),  # gap between displays
        WindowInfo(APP, (-320.0, 50.0, 400.0, 200.0), True),
        WindowInfo(APP, primary, True),
    ]
    assert private_display(APP, displays, windows) == 7
    assert private_display(APP, displays, windows[:4]) is None
    tie = WindowInfo(APP, (-100.0, 10.0, 200.0, 50.0), True)
    assert private_display(APP, displays, [tie]) == 1


def test_private_mode_crops_to_the_target_and_fails_closed():
    windows = [
        WindowInfo(APP, (100.0, 100.0, 400.0, 300.0), True),
        WindowInfo(APP, (600.0, 120.0, 100.0, 100.0), True),
        WindowInfo(OTHER, (0.0, 0.0, 1920.0, 1080.0), True),
        WindowInfo(REUSED, (50.0, 50.0, 10.0, 10.0), True),
        WindowInfo(APP, (900.0, 900.0, 50.0, 50.0), False),
    ]
    p = plan_capture(private(), (0.0, 0.0, 1920.0, 1080.0), windows)
    assert p.region == (92.0, 92.0, 616.0, 316.0)
    assert p.windows == 2
    assert len(p.keep) == 2
    # Only other apps' windows, or the target minimized: nothing at all.
    with pytest.raises(NoTargetWindow):
        plan_capture(private(), (0.0, 0.0, 1920.0, 1080.0), windows[2:])


def test_frame_guard_latches_on_a_foreign_frame_or_pid_reuse():
    alive = Probe(1000)
    g = FrameGuard(private())
    assert g.allow(APP, alive)
    assert not g.allow(OTHER, alive)
    assert not g.allow(APP, alive), "stays stopped for good"
    assert not FrameGuard(private()).allow(APP, Probe(2000)), "pid reused"
    assert not FrameGuard(private()).allow(None, alive), "unknown owner"
    assert FrameGuard(FullScreen(1)).allow(None, Probe(None))


def node(role, title, owner, rect, **kw) -> AxNode:
    return AxNode(role=role, title=title, enabled=True, owner=owner, rect=rect, **kw)


def test_element_table_holds_only_the_target_and_skips_secure_fields():
    password = node("field", "Password", APP, (10, 50, 200, 20), secure=True)
    password.children.append(node("text", "inner", APP, (12, 52, 10, 10)))
    disabled = node("button", "Later", APP, (10, 10, 50, 20))
    disabled.enabled = False
    login = node("group", "login", APP, (0, 0, 400, 300))
    login.children = [
        node("text", "Welcome", APP, (10, 0, 80, 10)),
        password,
        node("button", "Sign in", APP, (100, 100, 60, 20)),
        disabled,
        node("field", "User", APP, (10, 20, 200, 20)),
        node("button", "Other app", OTHER, (10, 200, 60, 20)),
        node("button", "Offscreen", APP, (5000, 5000, 10, 10)),
    ]
    table, truncated = element_table([login], APP, (400, 300))
    assert [(e["n"], e["title"], e.get("enabled")) for e in table] == [
        (1, "User", None),
        (2, "Sign in", None),
        (3, "Later", False),
        (4, "Welcome", None),
    ]
    assert not truncated
    many = [node("button", "b", APP, (i, 0, 1, 1)) for i in range(200)]
    table, truncated = element_table(many, APP, (400, 300))
    assert (len(table), truncated) == (MAX_ELEMENTS, True)


def test_other_apps_names_never_reach_the_wire():
    assert frontmost_for_wire(APP, private()) == "FixtureApp"
    assert frontmost_for_wire(OTHER, private()) is None
    assert frontmost_for_wire(OTHER, FullScreen(1)) is None


# ------------------------------------------------------------------ media, transport, protocol


def test_media_round_trip_matches_the_python_struct_layout():
    f = media.encode(media.SCREEN_FRAME, 0.5, 17, b"jpeg")
    assert f[:13] == bytes([1, 0x3F, 0xE0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 17])
    assert media.decode(f) == (media.SCREEN_FRAME, 0.5, 17, b"jpeg")
    with pytest.raises(ValueError):
        media.decode(f[:5])
    with pytest.raises(ValueError):
        media.decode(media.encode(media.VOICE_OUT, float("nan"), 1, b""))


def test_only_loopback_brains():
    assert loopback_addr("ws://127.0.0.1:8765/v1/session")[1] == 8765
    assert loopback_addr("ws://[::1]:8765/v1/session")[0] == "::1"
    for bad in [
        "ws://10.0.0.2:8765/v1/session",
        "ws://8.8.8.8:80/v1/session",
        "wss://127.0.0.1:8765/v1/session",
        "ws://127.0.0.1:8765/other",
        "ws://127.0.0.1/v1/session",
        "ws://user@127.0.0.1:8765/v1/session",
    ]:
        with pytest.raises(TransportError):
            loopback_addr(bad)


def test_modes_use_wire_names_and_platform_comes_from_the_client_name():
    assert P.DEFAULT_MODE == P.DRY_RUN == "dry-run"
    assert P.posts_nothing(P.GUIDE) and P.posts_nothing(P.DRY_RUN) and not P.posts_nothing(P.BACKGROUND)
    assert P.platform_of("freefall-windows/0.1") == "windows"
    assert P.platform_of("freefall-linux/0.1") == "linux"
    assert P.platform_of("freefall-linux-py/0.1") == "linux"
    assert P.platform_of("freefall-test/0.1") is None
    assert P.platform_of("freefall-windows-evil/0.1") is None


def test_parses_commands_and_rejects_unknown_events():
    text = (
        '{"type":"computer.commands","id":"e","session":"s","ts":1,'
        '"data":{"cmds":[{"cmd_id":"c1","line":"click 10 20","seq":3,"frame_seq":3,"mode":"dry-run",'
        '"target":{"x":10,"y":20,"display":1}}]}}'
    )
    ev = P.parse_event(text)
    assert ev.kind == P.COMMANDS
    assert ev.data["cmds"][0]["mode"] == P.DRY_RUN
    assert ev.data["cmds"][0]["target"]["display"] == 1
    with pytest.raises(P.ProtocolError):
        P.parse_event('{"type":"nope","data":{}}')
    assert P.parse_event('{"type":"clock.report","data":{"cmd_id":"c"}}').kind == P.CLOCK_REPORT
    for bad in [
        '{"type":"computer.commands","data":{"cmds":[{"cmd_id":"c"}]}}',
        '{"type":"computer.commands","data":{"cmds":[{"cmd_id":"c","line":"x","mode":"fly"}]}}',
        '{"type":"computer.commands","data":{"cmds":[{"cmd_id":"c","line":"x","frame_seq":-1}]}}',
        '{"type":"session.created","data":{"session":"s"}}',
        "not json",
    ]:
        with pytest.raises(P.ProtocolError):
            P.parse_event(bad)


# ------------------------------------------------------------------ display


def env(**kv):
    return lambda k: kv.get(k)


def test_display_server_detection_prefers_wayland():
    assert display.detect(env(XDG_SESSION_TYPE="wayland", DISPLAY=":0")) == display.WAYLAND
    assert display.detect(env(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0")) == display.WAYLAND
    assert display.detect(env(XDG_SESSION_TYPE="x11")) == display.X11
    assert display.detect(env(DISPLAY=":3")) == display.X11
    assert display.detect(env()) == display.NONE
    assert display.plan(display.X11).drive_input == "xtest"
    assert display.plan(display.NONE) is None


def test_wayland_is_refused_with_a_pointer_to_xephyr():
    with pytest.raises(RuntimeError, match="xephyr"):
        display.require_x11(env(XDG_SESSION_TYPE="wayland", DISPLAY=":0"))
    with pytest.raises(RuntimeError, match="no graphical session"):
        display.require_x11(env())
    display.require_x11(env(XDG_SESSION_TYPE="x11", DISPLAY=":5"))
