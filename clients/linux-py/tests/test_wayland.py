"""The Wayland rules: portal parsing, where a window sits in its stream, the
frame reader and capture, on made-up input (nothing is captured)."""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import threading
import time

import pytest
from PIL import Image

from freefall_linux.atspi import walk as W
from freefall_linux.privacy import FullScreen, NoTargetWindow, Private, TargetBinding, element_table, plan_capture
from freefall_linux.wayland import portal as R
from freefall_linux.wayland.capture import PortalCapture, visible_part
from freefall_linux.wayland.frames import PipeWireFrames, command, read_png

T = TargetBinding(5, 6)


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def test_paths_codes_and_streams():
    assert R.request_path(":1.42", "ff_1") == "/org/freedesktop/portal/desktop/request/1_42/ff_1"
    R.check_response(0)
    with pytest.raises(R.PortalError, match="cancelled"):
        R.check_response(1)
    with pytest.raises(R.PortalError):
        R.check_response(2)
    assert (R.source_type(True), R.source_type(False)) == (R.SOURCE_WINDOW, R.SOURCE_MONITOR)
    props = {"position": ("(ii)", (1920, 0)), "size": ("(ii)", (2560, 1440)), "source_type": ("u", 1)}
    (s,) = R.parse_streams({"streams": ("a(ua{sv})", [(40, props)])})
    assert s == R.Stream(40, (1920, 0), (2560, 1440), R.SOURCE_MONITOR)
    assert R.parse_streams({}) == []


def test_private_mode_takes_only_a_window():
    window, screen, unnamed = R.Stream(1, source_type=2), R.Stream(1, source_type=1), R.Stream(1)
    assert R.pick_stream([window], True) is window
    for bad in (screen, unnamed):
        with pytest.raises(R.PortalError, match="needs a window"):
            R.pick_stream([bad], True)
    assert R.pick_stream([unnamed], False) is unnamed
    with pytest.raises(R.PortalError, match="no stream"):
        R.pick_stream([], False)


def test_the_stop_shortcut_needs_keys_the_compositor_bound():
    def bound(sid, **props):
        return {"shortcuts": ("a(sa{sv})", [(sid, {k: ("s", v) for k, v in props.items()})])}

    assert R.bound_trigger(bound("freefall-stop", trigger_description=" Super+Escape ")) == "Super+Escape"
    assert R.bound_trigger(bound("freefall-stop", trigger_description="Press <Super>Escape")) == "Press Super+Escape"
    for bad in (
        bound("freefall-stop", trigger_description=" "),
        bound("freefall-stop"),
        bound("x", trigger_description="F1"),
        {},
    ):
        with pytest.raises(R.PortalError, match="no keys"):
            R.bound_trigger(bad)


def test_where_a_window_sits_in_its_stream():
    # Measured on GNOME 51: the same 400 wide window in GTK 3 and GTK 4.
    gtk3, gtk3_visible = (0, 0, 452, 389), (26, 23, 400, 337)
    gtk4, gtk4_visible = (0, 0, 400, 300), (14, 12, 400, 300)
    assert R.placements([gtk3], gtk3_visible) == [R.Placement(0, 0, 1)]
    assert R.placements([gtk4], gtk4_visible) == [R.Placement(14, 12, 1)]
    assert R.placements([gtk4], gtk4_visible)[0].apply((16, 97, 368, 34)) == (30, 109, 368, 34)
    # A display at 200%.
    assert R.placements([gtk3], (52, 46, 800, 674)) == [R.Placement(0, 0, 2)]
    assert R.placements([gtk4], (28, 24, 800, 600)) == [R.Placement(28, 24, 2)]
    # Maximized: no shadow, both agree.
    assert R.placements([(0, 0, 1280, 768)], (0, 0, 1280, 768)) == [R.Placement(0, 0, 1)]


def test_a_window_is_not_placed_by_guesswork():
    visible = (14, 12, 400, 300)
    assert R.placements([(0, 0, 400, 300), (0, 0, 640, 480)], visible) == [R.Placement(14, 12, 1), None]
    assert R.placements([(0, 0, 400, 300)] * 2, visible) == [None, None], "either could be the picked one"
    assert R.placements([(0, 0, 640, 480), None], visible) == [None, None], "another window was picked"
    assert R.placements([(0, 0, 400, 300)], None) == [None]
    assert R.placements([(0, 0, 0, 0)], visible) == [None]
    # Nearly as tall as the screen: its bottom is cut off the stream.
    assert R.placements([(0, 0, 1040, 1070)], (14, 12, 1040, 1068), (1920, 1080)) == [R.Placement(14, 12, 1)]
    assert R.placements([(0, 0, 1040, 1200)], (14, 12, 1040, 1068), (1920, 1080)) == [None]
    # A square GTK 3 window: the shadow must not pass for a scale.
    assert R.placements([(0, 0, 452, 452)], (26, 23, 400, 400)) == [R.Placement(0, 0, 1)]


def test_pngs_are_split_by_length_not_by_marker():
    a, b = png(Image.new("RGBA", (3, 2), "red")), png(Image.new("RGBA", (4, 5), "blue"))
    tricky = a[:33] + (10).to_bytes(4, "big") + b"tEXt" + b"IEND\x89PNG\r\n" + bytes(4) + a[33:]
    f = io.BytesIO(a + tricky + b + a[:20])
    assert [read_png(f.read) for _ in range(5)] == [a, tricky, b, None, None]
    with pytest.raises(R.PortalError):
        read_png(io.BytesIO(b"not a png at all").read)


def child(code: str) -> list[str]:
    return [sys.executable, "-c", "import sys,time,io\nfrom PIL import Image\nw=sys.stdout.buffer\n" + code]


def test_a_frame_from_before_the_question_is_not_an_answer():
    """The reader's frames count up; `fresh` must skip the ones already there."""
    f = PipeWireFrames(
        child(
            "for i in range(1, 400):\n o=io.BytesIO(); Image.new('L',(i,1)).save(o,'PNG'); w.write(o.getvalue()); "
            "w.flush(); time.sleep(0.02)"
        )
    )
    try:
        first = Image.open(io.BytesIO(f.fresh(5.0))).width
        second = Image.open(io.BytesIO(f.fresh(5.0))).width
        assert second >= first + 3, "at least the settle time later"
    finally:
        f.close()


def test_the_last_frame_goes_away_with_the_stream():
    ended = threading.Event()
    code = "o=io.BytesIO(); Image.new('L',(2,2)).save(o,'PNG'); w.write(o.getvalue()); w.flush(); time.sleep(0.3); sys.exit('ERROR: target not found')"
    f = PipeWireFrames(child(code), on_end=ended.set)
    assert ended.wait(5)
    start = time.monotonic()
    assert f.fresh(5.0) is None and f.ended
    assert time.monotonic() - start < 1, "an ended stream is not waited for"
    assert "target not found" in f.error()
    f.close()


def test_a_silent_stream_times_out_and_closing_is_not_an_end():
    ended = threading.Event()
    f = PipeWireFrames(child("time.sleep(60)"), on_end=ended.set)
    start = time.monotonic()
    assert f.fresh(0.3) is None and time.monotonic() - start < 2
    f.close()
    assert not ended.is_set(), "our own close is not the user's stop"


def test_the_reader_command(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/gst-launch-1.0")
    argv = command(9, 41)
    assert "fd=9" in argv and "path=41" in argv
    assert any(a.startswith("keepalive-time=") for a in argv), "a quiet window sends nothing by itself"
    assert "videorate" not in argv, "it holds back the only frame of a quiet window"
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(R.PortalError, match="dnf install"):
        command(9, 41)


class Frames:
    def __init__(self, *images) -> None:
        self.images = [png(i) if i is not None else None for i in images]

    def fresh(self):
        return self.images.pop(0)


def window_stream(box=(26, 23, 426, 360)) -> Image.Image:
    im = Image.new("RGBA", (1280, 800), (0, 0, 0, 0))
    im.paste((0, 0, 0, 90), (4, 4, 448, 385))  # the shadow
    im.paste((32, 80, 192, 255), box)
    return im


def test_a_private_frame_is_cropped_to_the_window():
    cap = PortalCapture(R.Stream(1, source_type=2), Frames(window_stream(), None), T)
    cap.refresh()
    assert cap.visible == (26, 23, 400, 337)
    plan = plan_capture(Private(1, T, "x"), cap.display_bounds(1), cap.windows())
    f = cap.grab(1, plan)
    assert (f.width, f.height, f.owner) == (416, 353, T)
    im = Image.open(io.BytesIO(f.jpeg))
    assert im.getpixel((200, 200))[2] > 150 and max(im.getpixel((2, 2))) < 20, "the window, and black around it"
    cap.refresh()  # the stream went quiet or ended
    assert cap.windows() == [] and cap.display_bounds(1) is not None
    with pytest.raises(NoTargetWindow):
        plan_capture(Private(1, T, "x"), cap.display_bounds(1), cap.windows())
    with pytest.raises(R.PortalError):
        cap.grab(1, plan)


def test_a_full_screen_frame_and_hidpi():
    cap = PortalCapture(R.Stream(1, (1920, 0), (1280, 720), 1), Frames(Image.new("RGB", (2560, 1440), "red")), None)
    assert cap.displays() == []
    cap.refresh()
    assert cap.windows() == []
    (d,) = cap.displays()
    assert (d["width_pt"], d["height_pt"], d["scale"], list(d["origin"])) == (1280.0, 720.0, 2.0, [1920.0, 0.0])
    f = cap.grab(1, plan_capture(FullScreen(1), cap.display_bounds(1), []))
    assert (f.width, f.height, f.owner) == (1280, 720, None), "2560 is over the frame width limit"
    with pytest.raises(R.PortalError):
        cap.grab(1, plan_capture(Private(1, T, "x"), (0, 0, 10, 10), [_window()]))


def _window():
    from freefall_linux.privacy import WindowInfo

    return WindowInfo(T, (0.0, 0.0, 5.0, 5.0), True)


def test_the_visible_part():
    assert visible_part(Image.new("RGB", (5, 4))) == (0, 0, 5, 4)
    assert visible_part(Image.new("RGBA", (5, 4), (0, 0, 0, 0))) is None
    glass = Image.new("RGBA", (9, 9), (0, 0, 0, 0))
    glass.paste((9, 9, 9, 128), (2, 2, 6, 6))
    assert visible_part(glass) == (2, 2, 4, 4), "a translucent terminal still has a window"


class OneWindow:
    """A GTK 4 app over AT-SPI: window > two buttons of the same name."""

    def __init__(self) -> None:
        on = [(1 << W.ENABLED) | (1 << W.SHOWING), 0]
        ifaces = ["org.a11y.atspi.Component"]
        self.nodes = {
            "app": (W.NodeInfo(states=[0, 0]), ["win"]),
            "win": (W.NodeInfo(role_name="window", states=on, interfaces=ifaces, extents=(0, 0, 400, 300)), ["a", "b"]),
            "a": (
                W.NodeInfo(role_name="button", name="Delete", states=on, interfaces=ifaces, extents=(16, 55, 100, 30)),
                [],
            ),
            "b": (
                W.NodeInfo(role_name="button", name="Delete", states=on, interfaces=ifaces, extents=(16, 97, 100, 30)),
                [],
            ),
        }

    def apps(self):
        return [W.ObjRef(":1.1", "app")]

    def pid(self, _bus):
        return T.pid

    def info(self, o):
        return self.nodes[o.path][0]

    def children(self, o):
        return [W.ObjRef(o.bus, p) for p in self.nodes[o.path][1]]


class Alive:
    def start_time(self, _pid):
        return T.start_time


def test_element_positions_follow_the_window_in_the_stream():
    region, frame = (6.0, 4.0, 416.0, 316.0), (416, 316)

    def table(visible):
        place = lambda windows: R.placements(windows, visible)  # noqa: E731
        roots, listed = W.read_tree(OneWindow(), T, Alive(), region, frame, place=place)
        return element_table(roots, T, frame)[0], listed

    elements, listed = table((14, 12, 400, 300))
    buttons = [e for e in elements if e["role"] == "button"]
    assert [(b["x"], b["y"], b["w"], b["h"]) for b in buttons] == [(24, 63, 100, 30), (24, 105, 100, 30)]
    assert W.find(listed, buttons[1]).obj.path == "b"

    # Another window was picked: no positions, and no guess between two
    # buttons of the same name.
    elements, listed = table((14, 12, 640, 480))
    buttons = [e for e in elements if e["role"] == "button"]
    assert [(b["x"], b["y"], b["w"], b["h"]) for b in buttons] == [(0, 0, 0, 0)] * 2
    assert W.find(listed, buttons[0]) is None


def _gone(pid: int, within: float) -> bool:
    """The process ended (or is a zombie waiting for its new parent)."""
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except FileNotFoundError:
            return True
        time.sleep(0.05)
    return False


# A client that starts a frame reader, prints the reader's pid, then waits.
_CLIENT = """
import signal, sys, time
from freefall_linux.cli import exit_on_signals
from freefall_linux.wayland.frames import PipeWireFrames
exit_on_signals()
f = PipeWireFrames([sys.executable, "-c", "import time; time.sleep(60)"])
try:
    print(f._p.pid, flush=True)
    time.sleep(60)
finally:
    f.close()
"""


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM, signal.SIGHUP])
def test_the_frame_reader_never_outlives_the_client(sig):
    """However the client ends, its screen-capture child ends with it: a
    left-over reader would hold the PipeWire stream open."""
    client = subprocess.Popen([sys.executable, "-c", _CLIENT], stdout=subprocess.PIPE, text=True)
    reader = int(client.stdout.readline())
    # setpriv arms the signal, then becomes the reader: wait for that.
    end = time.monotonic() + 5
    while "setpriv" in open(f"/proc/{reader}/cmdline").read() and time.monotonic() < end:
        time.sleep(0.01)
    try:
        client.send_signal(sig)
        client.wait(5)
        assert _gone(reader, 3), f"the frame reader outlived a client ended by {sig.name}"
        if sig != signal.SIGKILL:
            assert client.returncode == 128 + sig, "SIGTERM and SIGHUP end the client through its cleanup"
    finally:
        client.kill()
        if not _gone(reader, 0.1):
            os.kill(reader, signal.SIGKILL)
