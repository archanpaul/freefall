"""Pure X11 rules (ports of the tests in proc.rs, target.rs, keysyms.rs,
input.rs, windows.rs and monitor.rs). No X server needed."""

from __future__ import annotations

import pytest

from freefall_linux import fakes
from freefall_linux import protocol as P
from freefall_linux.plan import KeyDown, KeyUp, MouseDown, MouseMove, MouseUp, ScrollBy, Sleep, Unicode
from freefall_linux.privacy import Private, TargetBinding
from freefall_linux.safety import EVENT_TAG, KEY_DOWN, KILL_ALL, MOUSE_DOWN, MOUSE_MOVE, SCROLL, InputArbiter, UserEvent
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import mem_pair
from freefall_linux.x11 import input as I
from freefall_linux.x11 import keysyms as K
from freefall_linux.x11 import monitor as M
from freefall_linux.x11 import proc, target
from freefall_linux.x11.windows import (
    PaintTracker,
    SourceError,
    X11Window,
    infos,
    owned,
    private_infos,
    private_sources,
)


def test_exe_names_and_start_time():
    assert proc.exe_name("/usr/bin/gedit") == "gedit"
    assert proc.exe_name("/opt/app/bin/app (deleted)") == "app"
    assert proc.exe_name("/") is None
    stat = "4242 (my app) (x)) S 1 4242 4242 0 -1 4194560 1000 0 0 0 12 3 0 0 20 0 4 0 987654 123456789 2000"
    assert proc.start_time_from_stat(stat) == 987654
    assert proc.start_time_from_stat("garbage") is None
    assert proc.start_time_from_stat("1 (x) S 1 2") is None


def test_this_process_has_a_start_time_and_names():
    import os

    assert proc.ProcProbe().start_time(os.getpid()) is not None
    assert proc.ProcProbe().start_time(2**31 - 1) is None
    assert proc.names(os.getpid())


def c(pid, names):
    return target.Candidate(TargetBinding(pid, pid * 10), list(names))


def test_resolves_one_instance_and_refuses_ambiguity():
    lst = target.merge([c(10, ["gedit"]), c(10, ["org.gnome.gedit", "gedit"]), c(20, ["firefox"]), c(30, ["firefox"])])
    assert len(lst) == 3
    assert lst[0].names == ["gedit", "org.gnome.gedit"]
    assert target.resolve("GEdit", lst) == TargetBinding(10, 100)
    assert target.resolve("org.gnome.gedit", lst).pid == 10
    with pytest.raises(target.TargetError, match="2 running instances"):
        target.resolve("firefox", lst)
    assert target.resolve("pid:30", lst).pid == 30
    for bad in ("pid:99", "pid:x", "vim", " "):
        with pytest.raises(target.TargetError):
            target.resolve(bad, lst)


def test_names_chars_and_buttons():
    assert K.keysym("Return") == 0xFF0D
    assert K.keysym("delete") == 0xFF08, "macOS delete is backspace"
    assert K.keysym("forwarddelete") == 0xFFFF
    assert K.keysym("cmd") == 0xFFEB
    assert K.keysym("f12") == 0xFFC9
    assert K.keysym("a") == 0x61
    assert K.keysym("/") == 0x2F
    for bad in ("f13", "hyper"):
        with pytest.raises(K.KeysymError):
            K.keysym(bad)
    assert K.char_keysym("é") == 0xE9
    assert K.char_keysym("€") == 0x0100_20AC
    assert K.char_keysym("\x07") is None
    assert K.scroll_buttons(0, -3) == [(4, 3)]
    assert K.scroll_buttons(2, 1) == [(5, 1), (7, 2)]
    assert K.x_button("right") == 3
    assert K.keysym("ctrl") in K.MODIFIERS


def test_events_to_ops():
    ev = [
        MouseMove(10.5, 20.5),
        MouseDown("left"),
        MouseUp("left"),
        ScrollBy(0, 2),
        KeyDown("ctrl"),
        KeyUp("ctrl"),
        Unicode("é\n"),
        Sleep(5),
    ]
    o = I.ops(ev)
    assert o[0] == I.Motion(10.5, 20.5)
    assert o[3] == I.Scroll(5, 2)
    assert o[4] == I.Key(0xFFE3, True)
    assert o[6:10] == [I.Key(0xE9, True), I.Key(0xE9, False), I.Key(0xFF0D, True), I.Key(0xFF0D, False)]
    assert o[10] == I.Pause(5)
    for bad in ([KeyDown("hyper")], [Unicode("\x07")]):
        with pytest.raises(I.InputError):
            I.ops(bad)


def test_background_never_posts_coordinates():
    i = I.ElementsOnly()
    with pytest.raises(I.InputError) as e:
        i.post([MouseMove(1.0, 1.0)], P.BACKGROUND, None)
    assert str(e.value) == I.BACKGROUND_REFUSAL
    with pytest.raises(I.InputError):
        i.post([], P.GUIDE, None)
    assert i.held() == i.release_all() == i.let_go() == []


def test_a_window_counts_only_after_damage_covers_it_and_again_after_map_or_resize():
    t = PaintTracker()
    assert not t.painted(7), "untracked is never painted"
    t.on_damage(7, (0, 0, 100, 100))
    assert not t.painted(7), "damage before tracking does not count"
    t.track(7, (0, 20, 400, 300))
    t.set_size(7, (400, 320))
    assert not t.painted(7), "freshly redirected: seeded from the screen"
    t.on_damage(7, (0, 0, 400, 320))
    assert not t.painted(7), "the report of Damage.Create itself does not count"
    assert t.unarmed() == [7]
    t.arm(7)
    assert not t.painted(7) and t.unarmed() == []
    t.on_damage(7, (0, 20, 400, 150))
    assert not t.painted(7), "half the client area drawn"
    t.on_damage(7, (0, 170, 400, 150))
    assert t.painted(7), "the whole client area drawn"
    t.on_configure(7, 400, 320)
    t.on_configure(7, 400, 320)
    assert t.painted(7), "a move or a repeated size keeps it"
    t.on_configure(7, 500, 320)
    assert not t.painted(7), "resized: new pixmap"
    t.on_damage(7, (0, 0, 500, 320))
    assert not t.painted(7), "pixels the resize copied do not count"
    t.arm(7)
    t.on_damage(7, (0, 0, 500, 320))
    assert t.painted(7)
    t.on_map_change(7)
    assert not t.painted(7), "remapped after a minimize"
    t.arm(7)
    t.on_damage(7, (0, 0, 500, 320))
    t.update_client(7, (0, 20, 400, 300))
    assert t.painted(7), "same client area"
    t.update_client(7, (0, 20, 410, 300))
    assert not t.painted(7), "client area changed"
    t.forget(7)
    assert not t.tracked(7)


def test_updates_in_opposite_corners_do_not_vouch_for_the_middle():
    t = PaintTracker()
    t.track(7, (0, 0, 300, 200))
    t.arm(7)
    t.on_damage(7, (0, 0, 20, 20))
    t.on_damage(7, (280, 180, 20, 20))
    assert not t.painted(7), "their bounding box covers the window, they do not"
    t.on_damage(7, (0, 0, 300, 150))
    t.on_damage(7, (0, 150, 280, 50))
    assert not t.painted(7), "a strip is still missing"
    t.on_damage(7, (270, 140, 30, 45))
    assert t.painted(7)


def test_a_resize_right_after_tracking_unpaints_and_drops_what_was_read():
    t = PaintTracker()
    t.track(7, (0, 20, 400, 300))
    t.track(8, (0, 0, 200, 100))
    t.set_size(7, (400, 320))
    t.set_size(8, (200, 100))
    t.arm(7)
    t.arm(8)
    t.on_damage(7, (0, 0, 400, 320))
    t.on_damage(8, (0, 0, 200, 100))
    assert t.painted(7) and t.painted(8)
    t.on_configure(7, 500, 320)
    assert not t.painted(7), "resized right after tracking: new pixmap"
    assert t.keep_painted([(7, "seven"), (8, "eight")]) == ["eight"]


def win(id_, pid, rect, hidden=False):
    return X11Window(id_, id_ + 1000, pid, rect, hidden=hidden)


def test_no_frame_is_sent_after_a_resize_right_after_tracking():
    tgt = TargetBinding(10, 100)
    own = owned([win(1, 10, (100, 100, 400, 300))], fakes.FakeProbe({10: 100}))
    frame = own[0].win.frame
    paint = PaintTracker()
    paint.track(frame, (0, 0, 400, 300))
    paint.set_size(frame, (400, 300))
    paint.arm(frame)
    paint.on_damage(frame, (0, 0, 400, 300))
    paint.on_configure(frame, 500, 300)
    backends, h = fakes.backends(tgt)
    h.capture.windows_list = private_infos(own, tgt, paint.painted)
    client_end, brain_end = mem_pair()
    from conftest import Brain

    Brain(brain_end).say("session.created", {"session": "s_1", "brain": "freefall/0.2"})
    cl = Client(ClientConfig("freefall-linux-py/0.1", scope=Private(1, tgt, "app")), client_end, backends)
    cl.start(1.0)
    assert not cl.capture_once(), "the resized window is not painted: no frame"
    assert h.capture.grabs == 0, "nothing was grabbed or sent"
    paint.arm(frame)
    paint.on_damage(frame, (0, 0, 500, 300))
    assert private_infos(own, tgt, paint.painted)[0].on_screen


def test_owners_need_a_live_process_and_private_sources_are_the_targets_only():
    probe = fakes.FakeProbe({10: 100, 20: 200})
    lst = [
        win(1, 10, (100, 100, 400, 300)),
        win(2, 20, (100, 100, 400, 300)),  # another app, same rect, above
        win(3, None, (0, 0, 1920, 1080)),  # no pid: never an owner
        win(5, 30, (0, 0, 10, 10)),  # process gone
        win(4, 10, (0, 0, 50, 50), hidden=True),
        win(6, 10, (1800, 0, 400, 300)),  # crosses the display edge
    ]
    own = owned(lst, probe)
    assert [o.win.id for o in own] == [1, 2, 4, 6]
    assert not infos(own)[2].on_screen
    tgt = TargetBinding(10, 100)
    display = (0.0, 0.0, 1920.0, 1080.0)
    keep = ((100.0, 100.0, 400.0, 300.0), (1800.0, 0.0, 120.0, 300.0))
    assert [w.id for w in private_sources(own, tgt, keep, display)] == [1, 6]
    with pytest.raises(SourceError):
        private_sources(own, tgt, ((0.0, 0.0, 50.0, 50.0),), display)
    with pytest.raises(SourceError):
        private_sources(own, TargetBinding(10, 999), keep[:1], display)
    with pytest.raises(SourceError):
        private_sources(own, tgt, (), display)


def test_raw_events_map_and_xtest_is_tagged():
    esc = [9]
    key = M.from_raw(M.XI_RAW_KEY_PRESS, 9, 3, esc, [4, 5], 1.0)
    assert (key.kind, key.escape, key.tag) == (KEY_DOWN, True, 0)
    assert M.from_raw(M.XI_RAW_KEY_PRESS, 9, 5, esc, [4, 5], 1.0).tag == EVENT_TAG
    assert M.from_raw(M.XI_RAW_KEY_PRESS, 38, 3, esc, [], 1.0).escape is False
    assert M.from_raw(M.XI_RAW_BUTTON_PRESS, 4, 3, esc, [], 1.0).kind == SCROLL
    assert M.from_raw(M.XI_RAW_BUTTON_RELEASE, 5, 3, esc, [], 1.0) is None
    assert M.from_raw(M.XI_RAW_BUTTON_PRESS, 1, 3, esc, [], 1.0).kind == MOUSE_DOWN
    assert M.from_raw(M.XI_RAW_MOTION, 0, 3, esc, [], 1.0).kind == MOUSE_MOVE
    assert M.from_raw(2, 0, 3, esc, [], 1.0) is None
    assert M.is_xtest_device("Virtual core XTEST keyboard")
    assert not M.is_xtest_device("AT Translated Set 2 keyboard")


def kills(events, arbiter):
    return any(arbiter.observe(e, True) == KILL_ALL for e in events)


def test_a_stop_or_a_dead_thread_is_esc_twice_to_the_session():
    m = M.ChannelMonitor()
    assert m.drain() == []
    user = M.from_raw(M.XI_RAW_KEY_PRESS, 38, 3, [9], [], 0.1)
    m.send(user)
    assert m.drain() == [user]
    a = InputArbiter()
    assert not kills([UserEvent(KEY_DOWN, 99.0, escape=True)], a)
    m.send(M.STOP)
    assert kills(m.drain(), a), "a stop stops everything"
    m.send(M.DEAD)
    assert kills(m.drain(), InputArbiter()), "a dead monitor stops everything"
    m.send(M.DEAD)
    assert m.drain() == [], "reported once"


def test_an_idle_monitor_never_reports_a_stop_and_acting_modes_need_one():
    m = M.require_monitor(P.DRY_RUN, None)
    m.send(M.DEAD)
    assert m.drain() == []
    assert M.require_monitor(P.GUIDE, None).idle
    with pytest.raises(M.MonitorRequired, match="stop the agent"):
        M.require_monitor(P.BACKGROUND, None)
    real = M.ChannelMonitor()
    assert M.require_monitor(P.BACKGROUND, real) is real
