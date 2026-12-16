"""Which display server the session runs on, and which backends that means
(port of clients/linux/src/display.rs).

Wayland wins when both are set: XWayland sessions export DISPLAY too, but X11
capture there sees only X clients.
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


def require(env: Callable[[str], str | None] = os.environ.get) -> str:
    """The display server, or an error with a plain reason."""
    server = detect(env)
    if server == NONE:
        raise RuntimeError("no graphical session: neither DISPLAY nor WAYLAND_DISPLAY is set")
    return server
