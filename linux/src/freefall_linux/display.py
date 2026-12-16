"""Which display server the session runs on, and which backends that means
(port of clients/linux/src/display.rs).

Wayland wins when both are set: XWayland sessions export DISPLAY too, but X11
capture there sees only X clients. This Python client has the X11 backends
only so far; on Wayland it refuses with a pointer to a nested X server.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass

X11 = "x11"
WAYLAND = "wayland"
NONE = "none"  # no graphical session: the client refuses to start


def detect(env: Callable[[str], str | None] = os.environ.get) -> str:
    kind = (env("XDG_SESSION_TYPE") or "").lower()
    if kind == "wayland" or env("WAYLAND_DISPLAY"):
        return WAYLAND
    if kind == "x11" or env("DISPLAY"):
        return X11
    return NONE


@dataclass(frozen=True)
class BackendPlan:
    capture_full: str
    capture_private: str
    accessibility: str
    background_input: str
    drive_input: str


def plan(server: str) -> BackendPlan | None:
    if server == X11:
        return BackendPlan("x11-root", "x11-composite-per-window", "at-spi", "at-spi-actions", "xtest")
    if server == WAYLAND:
        return BackendPlan(
            "portal-screencast-monitor", "portal-screencast-window", "at-spi", "at-spi-actions", "portal-remote-desktop"
        )
    return None


WAYLAND_NOT_YET = (
    "this is a Wayland session, and the Python Linux client has X11 backends only so far "
    "(the ScreenCast, RemoteDesktop and GlobalShortcuts portals come next). "
    "Try it in a nested X server: make -C linux xephyr"
)


def require_x11(env: Callable[[str], str | None] = os.environ.get) -> None:
    """Raise with a plain reason unless the session is X11."""
    server = detect(env)
    if server == WAYLAND:
        raise RuntimeError(WAYLAND_NOT_YET)
    if server == NONE:
        raise RuntimeError("no graphical session: set DISPLAY (X11)")
