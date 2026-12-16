"""Frames of a portal ScreenCast stream, read by a `gst-launch-1.0` child
(GStreamer's PipeWire plugin) that writes PNGs to a pipe.

A child process needs no build step and no Python bindings. What was measured
on GNOME 51 and must stay:

- The compositor sends a frame only when something changes. `keepalive-time`
  repeats the last one, so a quiet window still gives frames.
- `max-framerate` in the caps makes the compositor do the rate limiting; it
  still sends the last change of a burst.
- RGBA: a window stream is padded to the monitor's size, and its transparency
  is what tells the window from the padding.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable

from .portal import PortalError

KEEPALIVE_MS = 100
MAX_FPS = 10
# A frame can be on its way through the child when a command runs. One that
# arrives this long after the question was captured after it.
SETTLE_S = 0.1
FRESH_TIMEOUT_S = 2.0
MAX_PNG = 256 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def read_png(read: Callable[[int], bytes]) -> bytes | None:
    """One PNG from a stream of them, or None at its end. Split by chunk
    length: pixel data may hold the bytes of any marker."""
    magic = read(8)
    if not magic:
        return None
    if magic != PNG_MAGIC:
        raise PortalError("the frame reader sent something that is not a PNG")
    parts, total = [magic], 8
    while True:
        head = read(8)
        if len(head) < 8:
            return None
        n = int.from_bytes(head[:4], "big") + 4  # the CRC too
        total += 8 + n
        if total > MAX_PNG:
            raise PortalError("the frame reader sent an oversized frame")
        body = read(n)
        if len(body) < n:
            return None
        parts += (head, body)
        if head[4:] == b"IEND":
            return b"".join(parts)


def dies_with_us(argv: list[str]) -> list[str]:
    """`argv` run so the kernel kills it when this process dies, however it
    dies (kill -9, a crash): a left-over reader would hold the screen-capture
    stream open. `setpriv` is util-linux, on every Fedora.

    The signal is tied to the thread that starts the child, so start it from
    the main thread (`real.build` does). A client that dies in the few
    milliseconds before setpriv arms it still leaves the reader behind."""
    setpriv = shutil.which("setpriv")
    return [setpriv, "--pdeathsig", "KILL", "--", *argv] if setpriv else argv


def command(fd: int | None, node: int) -> list[str]:
    gst = shutil.which("gst-launch-1.0")
    if gst is None:
        raise PortalError("gst-launch-1.0 is not installed: sudo dnf install gstreamer1 pipewire-gstreamer")
    remote = [f"fd={fd}"] if fd is not None else []
    return [
        gst, "-q",
        "pipewiresrc", *remote, f"path={node}", f"keepalive-time={KEEPALIVE_MS}",
        "!", f"video/x-raw,max-framerate={MAX_FPS}/1",
        "!", "videoconvert", "!", "video/x-raw,format=RGBA",
        "!", "pngenc", "compression-level=1", "snapshot=false",
        "!", "fdsink", "fd=1",
    ]  # fmt: skip


class PipeWireFrames:
    """The newest frame of one stream. Once the stream ends there is no
    frame: an old one is never handed out as the current screen."""

    def __init__(self, argv: list[str], fd: int | None = None, on_end: Callable[[], None] | None = None) -> None:
        self._cond = threading.Condition()
        self._latest: tuple[float, bytes] | None = None
        self._ended = False
        self._closing = False
        self._on_end = on_end
        self._err = tempfile.TemporaryFile()
        try:
            self._p = subprocess.Popen(
                dies_with_us(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=self._err,
                pass_fds=(fd,) if fd is not None else (),
            )
        except OSError as e:
            self._err.close()
            raise PortalError(f"cannot start the frame reader: {e}") from None
        self._t = threading.Thread(target=self._run, name="freefall-pipewire", daemon=True)
        self._t.start()

    @classmethod
    def start(cls, fd: int | None, node: int, on_end: Callable[[], None] | None = None) -> PipeWireFrames:
        """Read `node` of the PipeWire remote `fd` (taken over, and closed here
        once the child has it); None is this user's own PipeWire."""
        try:
            return cls(command(fd, node), fd, on_end)
        finally:
            if fd is not None:
                os.close(fd)

    def _run(self) -> None:
        try:
            while (png := read_png(self._p.stdout.read)) is not None:
                with self._cond:
                    self._latest = (time.monotonic(), png)
                    self._cond.notify_all()
        except (PortalError, OSError, ValueError):
            pass
        with self._cond:
            self._latest = None
            self._ended = True
            closing = self._closing
            self._cond.notify_all()
        if not closing and self._on_end is not None:
            self._on_end()

    def fresh(self, timeout: float = FRESH_TIMEOUT_S) -> bytes | None:
        """The first PNG captured after this call began, or None when the
        stream ended or sent nothing in time."""
        start = time.monotonic()
        with self._cond:
            while not self._ended:
                if self._latest is not None and self._latest[0] >= start + SETTLE_S:
                    return self._latest[1]
                left = start + timeout - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
        return None

    @property
    def ended(self) -> bool:
        with self._cond:
            return self._ended

    def error(self) -> str:
        """The last error line of the child, for a message."""
        try:
            size = self._err.seek(0, os.SEEK_END)
            self._err.seek(max(0, size - 4000))
            lines = self._err.read().decode(errors="replace").splitlines()
        except (OSError, ValueError):
            return ""
        return next((x.strip() for x in lines if "ERROR" in x), lines[-1].strip() if lines else "")

    def close(self) -> None:
        with self._cond:
            self._closing = True
        self._p.terminate()
        try:
            self._p.wait(2)
        except subprocess.TimeoutExpired:
            self._p.kill()
            self._p.wait()
        self._t.join(2)
        self._p.stdout.close()
        self._err.close()
