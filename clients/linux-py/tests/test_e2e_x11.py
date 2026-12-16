"""The real X11 and AT-SPI backends against a nested X server (Xephyr or
Xvfb), at-spi2-core and two GTK fixture windows: the target, and another app
stacked over it. Port of clients/linux/tests/xvfb_e2e.rs.

Run by `clients/linux-py/scripts/e2e.sh`, which starts all of that on a throwaway
display and session bus; skipped otherwise. Nothing on your real screen is
captured, and XTest only types into the nested server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from freefall_linux import CLIENT_NAME, real
from freefall_linux import protocol as P
from freefall_linux.backend import FOCUS, PRESS, Insert
from freefall_linux.plan import KeyDown, KeyUp, Unicode
from freefall_linux.privacy import FullScreen, Private, TargetBinding, element_table, plan_capture
from freefall_linux.runner import parse_args, run
from freefall_linux.safety import EVENT_TAG, KEY_DOWN
from freefall_linux.x11 import monitor as M
from freefall_linux.x11.proc import ProcProbe

pytestmark = pytest.mark.skipif(
    os.environ.get("FREEFALL_LINUX_E2E") != "1",
    reason="run clients/linux-py/scripts/e2e.sh (sets FREEFALL_LINUX_E2E=1)",
)

if os.environ.get("FREEFALL_LINUX_E2E") == "1":
    import xcffib.xproto as xp

    from freefall_linux.atspi.ax import AtspiAx
    from freefall_linux.atspi.bus import DbusSource
    from freefall_linux.x11.server import X11, X11Capture, XTestInput, start_monitor

ROOT = Path(__file__).resolve().parents[3]


def status(var: str) -> dict:
    return json.loads(Path(os.environ[var]).read_text())


def wait_for(what: str, ok, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ok():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def binding(var: str) -> TargetBinding:
    pid = status(var)["pid"]
    st = ProcProbe().start_time(pid)
    assert st is not None, "fixture is running"
    return TargetBinding(pid, st)


def red(p) -> bool:
    return p[0] > 150 and p[1] < 100 and p[2] < 100


def blue(p) -> bool:
    return p[2] > 150 and p[0] < 100


def spare_keycodes(x) -> int:
    _, per, syms = x.keyboard_map()
    return sum(not any(syms[i : i + per]) for i in range(0, len(syms), per))


class RawApp:
    """One `fixtures/x11_fixture.py` process."""

    def __init__(self, kind: str) -> None:
        script = str(ROOT / "clients/linux-py/fixtures/x11_fixture.py")
        self.p = subprocess.Popen(
            [sys.executable, script, kind], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        pid = int(self.p.stdout.readline())
        self.target = TargetBinding(pid, ProcProbe().start_time(pid))

    def do(self, command: str) -> None:
        self.p.stdin.write(command + "\n")
        self.p.stdin.flush()
        assert self.p.stdout.readline() == "ok\n"

    def close(self) -> None:
        self.p.stdin.close()
        self.p.wait(5)


@pytest.fixture
def raw_app():
    """Start raw X11 apps, each stacked over the ones before."""
    started = []

    def start(kind: str) -> RawApp:
        started.append(RawApp(kind))
        return started[-1]

    yield start
    for a in started:
        a.close()


def shown(cap, target) -> bool:
    return any(w.owner == target and w.on_screen for w in cap.windows())


def private_pixels(cap, target):
    plan = plan_capture(Private(1, target, "raw"), cap.display_bounds(1), cap.windows())
    return plan, list(cap.grab_canvas(1, plan)[0].image.get_flattened_data())


@pytest.fixture(scope="module")
def apps():
    return binding("FREEFALL_FIXTURE_STATUS"), binding("FREEFALL_OTHER_STATUS")


@pytest.fixture(scope="module")
def shared():
    """State handed from one step to the next (the steps run in file order)."""
    return {}


def test_1_the_display_is_nested_not_the_desktop():
    assert os.environ["DISPLAY"] != ":0" or os.environ["FREEFALL_XSERVER_KIND"] == "xvfb"
    assert os.environ["XDG_SESSION_TYPE"] == "x11" and "WAYLAND_DISPLAY" not in os.environ


def test_2_window_list_and_full_screen_frame(apps, shared):
    target, other = apps
    x = X11()
    shared["pointer_before"] = x.pointer()
    full = X11Capture(X11(), None)
    wins = full.windows()
    assert any(w.owner == target and w.on_screen for w in wins), wins
    assert any(w.owner == other and w.on_screen for w in wins), "other window listed"
    assert len(full.displays()) == 1
    bounds = full.display_bounds(1)
    assert bounds == (0.0, 0.0, 1280.0, 800.0)
    shared["bounds"] = bounds
    # Full screen (the default): the whole display, other apps included.
    plan = plan_capture(FullScreen(1), bounds, wins)
    canvas, owner = full.grab_canvas(1, plan)
    assert (canvas.width, canvas.height, owner) == (1280, 800, None)
    assert any(red(p) for p in canvas.image.get_flattened_data()), "the other app shows in a full-screen frame"
    frame = full.grab(1, plan)
    assert frame.jpeg[:2] == b"\xff\xd8"
    full.close()


def test_3_private_frame_has_only_the_target(apps, shared):
    target, _ = apps
    private = X11Capture(X11(), target)
    # The target's window counts only once Damage reports the app redrew it
    # after the redirect; until then there is no Private frame at all.
    wait_for("the target's first paint", lambda: any(w.owner == target and w.on_screen for w in private.windows()))
    scope = Private(1, target, "freefall-fixture")
    plan = plan_capture(scope, shared["bounds"], private.windows())
    assert plan.windows == 1
    canvas, owner = private.grab_canvas(1, plan)
    assert owner == target
    px = list(canvas.image.get_flattened_data())
    assert not any(red(p) for p in px), "no pixel of the other app in a Private frame"
    assert px[0] == (0, 0, 0), "the padding around the window is black"
    assert sum(1 for p in px if blue(p)) > 1000, "the target's blue shows"
    shared["plan"], shared["size"] = plan, (canvas.width, canvas.height)
    private.close()


def test_4_accessibility_reads_the_target_only_and_acts_without_the_pointer(apps, shared):
    target, _ = apps
    ax = AtspiAx(DbusSource.connect(), ProcProbe())
    tree = ax.tree(target, shared["plan"].region, shared["size"])
    table, _ = element_table(tree, target, shared["size"])
    titles = [e.get("title") for e in table]
    assert "Press me" in titles and "Name" in titles, titles
    assert "Password" not in titles, f"password field listed: {titles}"
    assert "hunter2" not in json.dumps(table), "the password text leaked"

    def el(t):
        return next(e for e in table if e.get("title") == t)

    # Background mode acts through AT-SPI without the pointer.
    assert ax.act(target, el("Press me"), PRESS) == "ax-press"
    wait_for("the press", lambda: status("FREEFALL_FIXTURE_STATUS")["pressed"] == 1)
    assert ax.act(target, el("Name"), FOCUS) == "ax-focus"
    assert ax.act(target, el("Name"), Insert("Ada Café née")) == "ax-insert"
    wait_for("the whole text", lambda: "Ada Café née" in status("FREEFALL_FIXTURE_STATUS")["name"])
    assert status("FREEFALL_OTHER_STATUS")["pressed"] == 0, "the other app was not touched"
    assert X11().pointer() == shared["pointer_before"], "the pointer did not move"
    ax.src.close()


def test_5_xtest_types_into_the_nested_server_and_the_monitor_tags_it(apps):
    target, _ = apps
    m = M.ChannelMonitor()
    start_monitor(m)
    time.sleep(0.2)
    xtest = XTestInput(X11())
    # Typing lands in the focused field of the nested server. Without a window
    # manager, keyboard focus follows the pointer: give the target's window focus.
    x = X11()
    win = next(w for w in x.list() if w.pid == target.pid and w.viewable)
    x.core.SetInputFocus(xp.InputFocus.Parent, win.id, xp.Time.CurrentTime, is_checked=True).check()
    before = status("FREEFALL_FIXTURE_STATUS")["name"]
    xtest.post([Unicode("x1")], P.DRIVE, None)
    wait_for("XTest typing", lambda: status("FREEFALL_FIXTURE_STATUS")["name"] == before + "x1")
    xtest.post([KeyDown("escape"), KeyUp("escape")], P.DRIVE, None)
    seen = []

    def escape_seen():
        seen.extend(m.drain())
        return any(u.kind == KEY_DOWN and u.escape for u in seen)

    wait_for("the raw Escape", escape_seen)
    assert all(u.tag == EVENT_TAG for u in seen), f"XTest input is tagged as the agent's: {seen}"
    assert xtest.held() == []
    # Characters the layout lacks are typed on spare keycodes, more of them
    # than there are, and every one is given back.
    free = spare_keycodes(x)
    before = status("FREEFALL_FIXTURE_STATUS")["name"]
    text = "".join(chr(0x3042 + i) for i in range(free + 5))
    xtest.post([Unicode(text)], P.DRIVE, None)
    wait_for("the Japanese text", lambda: status("FREEFALL_FIXTURE_STATUS")["name"] == before + text)
    assert spare_keycodes(x) == free, "the borrowed keycodes are unmapped again"
    # The agent's own held Shift is not the user holding a modifier.
    xtest.post([KeyDown("shift")], P.DRIVE, None)
    xtest.post([KeyDown("b"), KeyUp("b")], P.DRIVE, None)
    assert xtest.held() == ["shift"]
    wait_for("the shifted key", lambda: status("FREEFALL_FIXTURE_STATUS")["name"] == before + text + "B")
    assert xtest.release_all() == ["shift"]
    with pytest.raises(Exception, match="background mode"):
        xtest.post([KeyDown("a")], P.BACKGROUND, None)


def test_6_private_mode_resolves_the_fixture_by_name(apps):
    target, _ = apps
    r = real.build(P.DRY_RUN, "freefall-fixture")
    try:
        assert r.target == target, "--private resolved to the fixture"
        assert r.monitor is not None, "the XInput2 monitor started"
    finally:
        r.close()
    with pytest.raises(RuntimeError, match="no app"):
        real.build(P.DRY_RUN, "no-such-app")


@pytest.mark.skipif(not os.environ.get("FREEFALL_PYTHON"), reason="set FREEFALL_PYTHON to run against the brain")
def test_7_the_whole_client_against_the_brain(apps):
    data = Path(os.environ["FREEFALL_E2E_SCRATCH"]) / "brain"
    data.mkdir(parents=True, exist_ok=True)
    keys = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
    env = {k: v for k, v in os.environ.items() if k not in keys}
    brain = subprocess.Popen(
        [os.environ["FREEFALL_PYTHON"], str(ROOT / "clients/linux-py/scripts/fake_brain.py"), "--data-dir", str(data)],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        port = brain.stdout.readline().strip().removeprefix("PORT ")
        url = f"ws://127.0.0.1:{port}/v1/session"
        for mode in (P.DRY_RUN, P.BACKGROUND):
            a = parse_args(["--brain", url, "--mode", mode, "--private", "freefall-fixture", "--seconds", "20"])
            a.text = "show me a dry run"
            r = real.build(a.mode, a.private)
            try:
                out = run(a, r.backends, r.hooks(a.mode), CLIENT_NAME)
            except Exception as e:  # noqa: BLE001 - background ends in a denied confirmation
                out = [str(e)]
            finally:
                r.close()
            assert not any("timed out" in line for line in out), (mode, out)
            if mode == P.DRY_RUN:
                assert out[0].startswith("session "), out
                assert any(line.startswith("say: ") for line in out), out
        assert status("FREEFALL_OTHER_STATUS")["pressed"] == 0, "the other app was never touched"
    finally:
        brain.stdin.close()
        brain.wait(10)


@pytest.mark.parametrize("kind", ["undrawn", "child", "corners"])
def test_8_a_window_not_fully_drawn_is_never_in_a_private_frame(raw_app, kind):
    """Its pixmap still holds what was on the screen: the other app's red."""
    app = raw_app(kind)
    raw_app("other")
    cap = X11Capture(X11(), app.target)
    try:
        for _ in range(5):
            assert not shown(cap, app.target), "the server's own damage report is not the app drawing"
            time.sleep(0.05)
        app.do("draw")
        if kind == "corners":
            assert not shown(cap, app.target), "two drawn corners are not a drawn window"
            return
        wait_for("the drawn window", lambda: shown(cap, app.target))
        _, px = private_pixels(cap, app.target)
        assert sum(map(blue, px)) == 300 * 200 and not any(map(red, px))
        # A resize makes a new pixmap, seeded from the screen again.
        app.do("resize")
        for _ in range(5):
            assert not shown(cap, app.target), "resized and not redrawn"
            time.sleep(0.05)
    finally:
        cap.close()


def test_9_a_large_window_over_a_small_one_is_shown_whole_and_a_closing_one_costs_a_frame(raw_app):
    app = raw_app("two")
    cap = X11Capture(X11(), app.target)
    try:
        wait_for("both windows", lambda: sum(w.owner == app.target and w.on_screen for w in cap.windows()) == 2)
        plan, px = private_pixels(cap, app.target)
        assert plan.windows == 2
        assert sum(map(blue, px)) == 300 * 200, "not clipped to the small window's rect"
        # The small window closes between the plan and the grab.
        app.do("destroy")
        with pytest.raises(RuntimeError):
            cap.grab(1, plan)
        wait_for("the window that is left", lambda: shown(cap, app.target))
        assert cap.grab(1, private_pixels(cap, app.target)[0]).owner == app.target
    finally:
        cap.close()
