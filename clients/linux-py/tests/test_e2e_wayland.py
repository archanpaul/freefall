"""The Wayland backends for real, run by `clients/linux-py/scripts/e2e-wayland.sh` and
skipped otherwise: the portal calls against `fake_portal.py` on a private bus,
then frames and elements of GTK windows on a headless GNOME compositor."""

from __future__ import annotations

import io
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import Brain, command
from PIL import Image

from freefall_linux import protocol as P
from freefall_linux import real
from freefall_linux.backend import PRESS, Insert
from freefall_linux.privacy import FullScreen, Private, control_at, element_table, plan_capture
from freefall_linux.runner import parse_args, run
from freefall_linux.session import Client, ClientConfig
from freefall_linux.transport import mem_pair
from freefall_linux.wayland.calls import Portal
from freefall_linux.wayland.portal import SOURCE_WINDOW, PortalError

KIND = os.environ.get("FREEFALL_WAYLAND_E2E")
pytestmark = pytest.mark.skipif(KIND is None, reason="run clients/linux-py/scripts/e2e-wayland.sh")
compositor = pytest.mark.skipif(KIND != "full", reason="needs the headless compositor")

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "clients/linux-py/fixtures"
SYSTEM_PYTHON = os.environ.get("FIXTURE_PYTHON", "/usr/bin/python3")  # has PyGObject


def wait_for(what: str, ok, seconds: float = 10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if v := ok():
            return v
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class FakePortal:
    def __init__(self, *args: str) -> None:
        script = str(Path(__file__).with_name("fake_portal.py"))
        self.p = subprocess.Popen(
            [sys.executable, script, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        assert self.p.stdout.readline().strip() == "READY"

    def do(self, command: str) -> None:
        self.p.stdin.write(command + "\n")
        self.p.stdin.flush()

    def end(self) -> list[str]:
        """Stop it; the calls it answered."""
        out, _ = self.p.communicate(timeout=10)
        return out.split()


@pytest.fixture
def portal():
    started = []

    def start(*args):
        started.append(FakePortal(*args))
        return started[-1]

    yield start
    for p in started:
        if p.p.poll() is None:
            p.p.kill()
        p.p.wait()


# ------------------------------------------------------------------ the portal calls


def test_a_session_and_its_stop_shortcut(portal):
    fake = portal()
    p = Portal.connect()
    p.register()
    assert p.bind_stop() == "Press Super+Escape"
    stream, fd = p.start_cast(True)
    assert stream.source_type == SOURCE_WINDOW
    os.fstat(fd)
    os.close(fd)
    stops = []
    p.watch(stops.append)
    fake.do("forge")
    time.sleep(0.5)
    assert stops == [], "only the portal itself can report the shortcut"
    fake.do("activate")
    wait_for("the stop shortcut", lambda: stops == ["shortcut"])
    fake.do("close")
    wait_for("the end of the share", lambda: stops == ["shortcut", "sharing"])
    p.close()
    calls = fake.end()
    assert calls.index("GlobalShortcuts.BindShortcuts") < calls.index("ScreenCast.CreateSession")
    assert calls.count("Session.Close") == 2, "nothing is left shared or bound"


def test_the_shortcut_needs_an_app_id_and_keys(portal):
    portal("--behave", "no-app")
    p = Portal.connect()
    with pytest.raises(PortalError, match="App info not found"):
        p.register()
    with pytest.raises(PortalError, match="app id is required"):
        p.bind_stop()
    p.close()


def test_a_shortcut_without_keys_is_refused(portal):
    portal("--behave", "no-keys")
    p = Portal.connect()
    p.register()
    with pytest.raises(PortalError, match="no keys"):
        p.bind_stop()
    p.close()


def test_share_dialogs_that_go_wrong(portal):
    fake = portal("--behave", "cancel")
    p = Portal.connect()
    with pytest.raises(PortalError, match="cancelled"):
        p.start_cast(True)
    p.close()
    fake.end()

    fake = portal("--behave", "silent")
    p = Portal.connect()
    p.response_timeout = 0.5
    with pytest.raises(PortalError, match="not answered"):
        p.start_cast(True)
    p.close()
    assert "Request.Close" in fake.end(), "the dialog is taken off the screen"

    fake = portal("--behave", "no-type", "no-cursor")
    p = Portal.connect()
    with pytest.raises(PortalError, match="needs a window"):
        p.start_cast(True)
    stream, fd = p.start_cast(False)  # full screen needs no type, and works without the cursor
    os.close(fd)
    assert stream.node == 7
    p.close()


def test_a_portal_that_goes_away_is_a_stop(portal):
    fake = portal()
    p = Portal.connect()
    p.start_cast(False)
    stops = []
    p.watch(stops.append)
    fake.p.kill()
    wait_for("the stop", lambda: stops == ["portal"])
    p.close()


# ------------------------------------------------------------------ frames and elements


class App:
    """One GTK fixture window on the headless compositor (focused, as the
    newest window)."""

    def __init__(self, gtk: int, *args: str) -> None:
        self.name = f"freefall-fixture{gtk}"
        self.status = Path(os.environ["FREEFALL_E2E_SCRATCH"]) / f"{self.name}-{time.monotonic_ns()}.json"
        script = FIXTURES / ("gtk_fixture.py" if gtk == 3 else "gtk4_fixture.py")
        self.p = subprocess.Popen(
            [SYSTEM_PYTHON, str(script), str(self.status), "--name", self.name, *args], stdout=subprocess.DEVNULL
        )
        wait_for(f"GTK {gtk}", self.status.exists)
        time.sleep(0.7)  # mapped, focused, and listed on the accessibility bus

    def state(self) -> dict:
        return json.loads(self.status.read_text())


@pytest.fixture
def app():
    apps = []

    def start(gtk, *args):
        apps.append(App(gtk, *args))
        return apps[-1]

    yield start
    for a in apps:
        a.p.terminate()
        a.p.wait()


def capture(r, name):
    """One capture cycle as the session does it: frame, picture, elements."""
    cap = r.backends.capture
    cap.refresh()
    scope = Private(1, r.target, name) if r.target else FullScreen(1)
    plan = plan_capture(scope, cap.display_bounds(1), cap.windows())
    f = cap.grab(1, plan)
    size = (f.width, f.height)
    table = element_table(r.backends.ax.tree(r.target, plan.region, size), r.target, size)[0] if r.target else []
    return Image.open(io.BytesIO(f.jpeg)).convert("RGB"), table


def colour_box(im: Image.Image, want) -> tuple[int, int, int, int]:
    """The box of the pixels near a colour, as x, y, w, h."""
    px = im.load()
    hits = [
        (x, y)
        for y in range(im.height)
        for x in range(im.width)
        if all(abs(a - b) < 40 for a, b in zip(px[x, y], want, strict=True))
    ]
    xs, ys = [x for x, _ in hits], [y for _, y in hits]
    return (min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


@compositor
def test_gtk4_frames_and_elements_line_up(portal, app):
    portal("--window")
    a = app(4)
    r = real.build(P.BACKGROUND, a.name)
    try:
        im, table = capture(r, a.name)
        assert (im.width, im.height) == (416, 316), "cropped to the window, not the padded monitor"
        (button,) = [e for e in table if e["role"] == "button" and e.get("title") == "Press me"]
        x, y, w, h = colour_box(im, (0x20, 0xC0, 0x50))
        assert abs(button["x"] - x) <= 2 and abs(button["y"] - y) <= 2
        assert abs(button["w"] - w) <= 3 and abs(button["h"] - h) <= 3
        r.backends.ax.act(r.target, button, PRESS)
        wait_for("the click", lambda: a.state()["pressed"] == 1, 2.0)  # GTK 4 clicks after its press animation
        _, table = capture(r, a.name)
        assert any("Pressed 1" in (e.get("title") or "") for e in table)
    finally:
        r.close()


@compositor
def test_gtk4_controls_are_listed_and_secrets_are_not(portal, app):
    portal("--window")
    a = app(4, "--form")
    r = real.build(P.BACKGROUND, a.name)
    try:
        assert r.how_to_stop.startswith("To stop everything: Press Super+Escape")
        _, table = capture(r, a.name)
        assert "hunter2" not in json.dumps(table)
        roles = [e["role"] for e in table]
        # The document, the entry, the search field, and a hidden field that
        # does not say it is a password (GTK masks its text itself).
        fields = [e for e in table if e["role"] == "field"]
        assert len(fields) == 4, "neither of the two password fields"
        assert roles.count("checkbox") == 2 and "link" in roles and "combobox" in roles and "slider" in roles
        r.backends.ax.act(r.target, fields[0], Insert("Café née, from Freefall"))
        wait_for("the document", lambda: a.state().get("document") == "Café née, from Freefall", 2.0)
        _, table = capture(r, a.name)
        fields = [e for e in table if e["role"] == "field"]
        r.backends.ax.act(r.target, fields[1], Insert("Zoë"))
        wait_for("the entry", lambda: a.state().get("entry") == "Zoë", 2.0)
        for e in fields:
            assert control_at(table, (e["x"] + e["w"] // 2, e["y"] + e["h"] // 2)) == e
    finally:
        r.close()


def click_then_type(r, name, field_index, text):
    """What a model often writes instead of `type #N`, through the whole client."""
    ours, theirs = mem_pair()
    brain = Brain(theirs)
    cfg = ClientConfig("freefall-test/0.1", mode=P.BACKGROUND)
    cfg.scope = Private(1, r.target, name)
    brain.say(P.SESSION_CREATED, {"session": "s_1", "brain": "freefall/0.2"})
    c = Client(cfg, ours, r.backends)
    c.start(1.0)
    assert c.capture_once(), c.log
    for kind in (P.SESSION_CREATE, "media", P.FRAME_META):
        brain.expect(kind)
    table = brain.expect(P.AX_ELEMENTS)
    e = [e for e in table["elements"] if e["role"] == "field"][field_index]
    x, y = e["x"] + e["w"] // 2, e["y"] + e["h"] // 2
    lines = [f"click {x} {y} left", f"type {json.dumps(text, ensure_ascii=False)}"]
    seq = table["frame_seq"]
    return command(
        brain,
        c,
        [{"cmd_id": f"c{i}", "line": s, "frame_seq": seq, "mode": P.BACKGROUND} for i, s in enumerate(lines)],
    )


@compositor
def test_a_click_and_type_lands_in_the_field_under_it(portal, app):
    portal("--window")
    a = app(4, "--form")
    r = real.build(P.BACKGROUND, a.name)
    try:
        results = click_then_type(r, a.name, 0, "Hello from Freefall")
        assert [x["ok"] for x in results] == [True, True], results
        wait_for("the document", lambda: a.state().get("document") == "Hello from Freefall", 2.0)
        assert not a.state().get("entry")
    finally:
        r.close()


@compositor
def test_gtk3_frames_show_what_just_happened(portal, app):
    portal("--window")
    a = app(3)
    r = real.build(P.BACKGROUND, a.name)
    try:
        before, table = capture(r, a.name)
        (field,) = [e for e in table if e["role"] == "field"]
        assert not any("Password" in json.dumps(e) for e in table), "protected text is never listed"
        # The white entry starts where the element says it does.
        cx, cy = field["x"] + field["w"] // 2, field["y"] + field["h"] // 2
        assert min(before.getpixel((cx, cy))) > 230
        assert before.getpixel((field["x"] - 6, cy))[2] > 150 > before.getpixel((field["x"] - 6, cy))[0]
        r.backends.ax.act(r.target, field, Insert("Ada Lovelace"))
        after, _ = capture(r, a.name)
        assert a.state()["name"] == "Ada Lovelace"
        box = (field["x"], field["y"], field["x"] + field["w"], field["y"] + field["h"])
        dark = sum(1 for p in after.crop(box).convert("L").tobytes() if p < 100)
        assert dark > 50, "the very next frame shows the typed text"
    finally:
        r.close()


@compositor
def test_another_window_gives_no_positions(portal, app):
    portal("--window")
    target = app(4)
    app(3)  # opened last, so this is the one the user "picks"
    r = real.build(P.DRY_RUN, target.name)
    try:
        _, table = capture(r, target.name)
        (button,) = [e for e in table if e["role"] == "button" and e.get("title") == "Press me"]
        assert (button["x"], button["y"], button["w"], button["h"]) == (0, 0, 0, 0)
        (note,) = r.notes()
        assert "Was another window picked?" in note and "400x300" in note
    finally:
        r.close()


@compositor
def test_a_closed_window_ends_the_run(portal, app):
    portal("--window")
    a = app(4)
    r = real.build(P.BACKGROUND, a.name)
    try:
        capture(r, a.name)
        a.p.terminate()
        assert wait_for("the stop", r.monitor.drain)
        r.backends.capture.refresh()
        assert r.backends.capture.windows() == [], "the last frame is not shown again"
        assert r.stopped_by() in (real.STOPPED_BY["stream"], real.STOPPED_BY["sharing"])
    finally:
        r.close()


@compositor
def test_a_busy_window_is_capped_and_stays_fresh(portal, app):
    portal("--window")
    a = app(4, "--busy")
    r = real.build(P.DRY_RUN, a.name)
    try:
        frames = r.backends.capture.frames
        seen, end = set(), time.monotonic() + 2
        while time.monotonic() < end:
            with frames._cond:
                seen.add(frames._latest[0])
            time.sleep(0.005)
        assert 10 <= len(seen) <= 30, "about ten frames a second"
        first, second = frames.fresh(), frames.fresh()
        assert first != second
    finally:
        r.close()


@compositor
@pytest.mark.skipif(shutil.which("gdctl") is None, reason="gdctl (mutter) sets the scale")
@pytest.mark.parametrize("scale", ["1.25", "1.5", "2"])
@pytest.mark.parametrize("gtk", [3, 4])
def test_scaled_displays(portal, app, scale, gtk):
    def rescale(to):
        cmd = ["gdctl", "set", "--logical-monitor", "--primary", "--scale", to, "--monitor", "Meta-0"]
        return subprocess.run(cmd, capture_output=True).returncode == 0

    if not rescale(scale):
        pytest.skip("this display is too small for the scale (WAYLAND_SIZE=2560x1600 has them all)")
    try:
        portal("--window")
        a = app(gtk)
        r = real.build(P.DRY_RUN, a.name)
        try:
            im, table = capture(r, a.name)
            (button,) = [e for e in table if e["role"] == "button" and e.get("title") == "Press me"]
            if gtk == 4:
                x, y, w, h = colour_box(im, (0x20, 0xC0, 0x50))
                assert max(abs(button["x"] - x), abs(button["y"] - y)) <= 3
                assert max(abs(button["w"] - w), abs(button["h"] - h)) <= 4
            else:
                assert button["w"] >= 368 * float(scale) - 2
                middle = button["y"] + button["h"] // 2
                assert im.getpixel((button["x"] - 8, middle))[2] > 150 > im.getpixel((button["x"] - 8, middle))[0]
                assert min(im.getpixel((button["x"] + 12, middle))) > 200
        finally:
            r.close()
    finally:
        rescale("1")


@compositor
def test_full_screen(portal, app):
    portal("--monitor")
    app(3)
    r = real.build(P.DRY_RUN, None)
    try:
        im, _ = capture(r, None)
        assert im.size == (1280, 800)
        assert colour_box(im, (0x20, 0x50, 0xC0))[2] > 350, "the fixture is on the screen"
    finally:
        r.close()


@compositor
def test_background_mode_without_the_app_id_shares_nothing(portal, app):
    fake = portal("--window", "--behave", "no-app")
    a = app(4)
    with pytest.raises(RuntimeError, match="make -C clients/linux-py install-desktop"):
        real.build(P.BACKGROUND, a.name)
    assert not any(c.startswith("ScreenCast") for c in fake.end()), "refused before anything is shared"
    portal("--window", "--behave", "no-app")
    r = real.build(P.DRY_RUN, a.name)  # a dry run needs no shortcut
    r.close()


@compositor
@pytest.mark.skipif(not os.environ.get("FREEFALL_PYTHON"), reason="FREEFALL_PYTHON: a Python with the brain")
def test_the_whole_client_against_the_brain(portal, app, tmp_path):
    portal("--window")
    a = app(4)
    brain = subprocess.Popen(
        [
            os.environ["FREEFALL_PYTHON"],
            str(ROOT / "clients/linux-py/scripts/fake_brain.py"),
            "--data-dir",
            str(tmp_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=ROOT,
    )
    r = None
    try:
        port = int(brain.stdout.readline().split()[1])
        url = f"ws://127.0.0.1:{port}/v1/session"
        r = real.build(P.DRY_RUN, a.name)
        out = run(
            parse_args(["--brain", url, "--private", a.name, "--text", "show me a dry run"]),
            r.backends,
            r.hooks(P.DRY_RUN),
        )
        assert any(" ok=true" in line for line in out), out
        assert a.state()["pressed"] == 0, "a dry run touches nothing"
    finally:
        if r is not None:
            r.close()
        brain.stdin.close()
        brain.terminate()
        brain.wait()


TEN_LINES = "\n".join(["Hello from Freefall"] * 10)


@compositor
@pytest.mark.skipif(not os.environ.get("FREEFALL_PYTHON"), reason="FREEFALL_PYTHON: a Python with the brain")
@pytest.mark.parametrize("answer, document, code", [("y", TEN_LINES, 0), ("n", None, 1), ("stop", None, 0)])
def test_text_with_line_breaks_waits_for_the_users_yes(portal, app, tmp_path, answer, document, code):
    """The installed command, in a terminal of its own, against the brain."""
    fake = portal("--window")
    a = app(4, "--form")
    script = f'click 200 160\ntype {json.dumps(TEN_LINES)}\ndone "typed it"\n'
    brain = subprocess.Popen(
        [os.environ["FREEFALL_PYTHON"], str(ROOT / "clients/linux-py/scripts/fake_brain.py"), "--script", script]
        + ["--data-dir", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=ROOT,
    )
    pid = None
    screen = b""
    try:
        url = f"ws://127.0.0.1:{int(brain.stdout.readline().split()[1])}/v1/session"
        args = ["--brain", url, "--private", a.name, "--mode", "background", "--seconds", "8", "--text", "ten times"]
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(sys.executable, [sys.executable, "-m", "freefall_linux.cli", *args])

        def read(until: bytes | None, seconds: float = 20.0):
            nonlocal screen
            end = time.monotonic() + seconds
            while until is None or until not in screen:
                assert time.monotonic() < end, screen.decode()
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        screen += os.read(fd, 4096)
                    except OSError:  # the command ended
                        assert until is None, screen.decode()
                        return

        read(b"[y/N] ")
        time.sleep(0.5)
        assert not a.state().get("document"), "nothing before the answer"
        if answer == "stop":
            fake.do("activate")
        else:
            os.write(fd, answer.encode() + b"\n")
        read(None)
        _, status = os.waitpid(pid, 0)
        pid = None
        text = screen.decode()
        assert os.waitstatus_to_exitcode(status) == code, text
        assert ("declined: " in text) == (answer != "y"), text
        if document:
            wait_for("the document", lambda: a.state().get("document") == document, 2.0)
        else:
            time.sleep(0.3)
            assert not a.state().get("document"), text
    finally:
        if pid:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        brain.stdin.close()
        brain.terminate()
        brain.wait()
