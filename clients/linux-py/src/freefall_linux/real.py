"""The real Linux backends for a run (port of lib.rs), by display server:

- X11: root window capture (Composite for Private mode), XTest for drive mode
  and the XInput2 Esc-twice monitor.
- Wayland: the ScreenCast portal and the GlobalShortcuts stop shortcut.

Both read the bound target's elements over AT-SPI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from . import protocol as P
from .backend import Backends
from .display import WAYLAND, require
from .privacy import TargetBinding
from .runner import FAKE_TARGET, RunHooks
from .x11 import input as I
from .x11 import monitor as M
from .x11 import proc
from .x11 import target as T


@dataclass
class Real:
    backends: Backends
    target: TargetBinding | None
    monitor: M.ChannelMonitor | None
    closers: list[Callable[[], None]] = field(default_factory=list)
    how_to_stop: str = "Press Esc twice to stop everything."
    stopped_by: Callable[[], str] = lambda: "Esc pressed twice"
    notes: Callable[[], list[str]] = list

    def hooks(self, mode: str) -> RunHooks:
        """The run's hooks; acting modes refuse to start without a stop monitor."""
        return RunHooks(self.target or FAKE_TARGET, M.require_monitor(mode, self.monitor), self.stopped_by, self.notes)

    def close(self) -> None:
        for c in reversed(self.closers):
            try:
                c()
            except Exception:  # noqa: BLE001
                pass


def atspi_candidates(src, probe: proc.ProcProbe) -> list[T.Candidate]:
    out = []
    for pid, name in src.app_names():
        st = probe.start_time(pid)
        if st is not None:
            out.append(T.Candidate(TargetBinding(pid, st), [*proc.names(pid), name]))
    return out


def build(mode: str, private: str | None, say: Callable[[str], None] = lambda _line: None) -> Real:
    """Build the backends. Raises RuntimeError with a plain reason. `say`
    tells the user what a coming dialog is for."""
    if require() == WAYLAND:
        return _wayland(mode, private, say)
    return _x11(mode, private)


def _x11(mode: str, private: str | None) -> Real:
    # Imported here: xcffib needs libxcb, and --fake runs anywhere.
    from .atspi.ax import AtspiAx, NoAccessibility
    from .atspi.bus import AtspiError, DbusSource
    from .x11.server import X11, X11Capture, X11Error, XTestInput, start_monitor

    probe = proc.ProcProbe()
    closers: list[Callable[[], None]] = []
    try:
        atspi = None
        if private is not None:
            try:
                atspi = DbusSource.connect()
            except AtspiError as e:
                raise RuntimeError(f"Private mode needs the AT-SPI bus (at-spi2-core): {e}") from None
            closers.append(atspi.close)
        x = X11()
        closers.append(x.close)
        target = None
        if private is not None:
            candidates = x.candidates(probe) + atspi_candidates(atspi, probe)
            try:
                target = T.resolve(private, T.merge(candidates))
            except T.TargetError as e:
                raise RuntimeError(str(e)) from None
        capture = X11Capture(x, target, probe)
        closers.append(capture.close)
        if mode == P.DRIVE:
            xi = X11()
            closers.append(xi.close)
            inp = XTestInput(xi)
        else:
            inp = I.ElementsOnly()
        monitor = M.ChannelMonitor()
        try:
            start_monitor(monitor)
        except X11Error:
            monitor = None
        ax = AtspiAx(atspi, probe) if atspi is not None else NoAccessibility()
        return Real(Backends(capture, ax, inp, probe), target, monitor, closers)
    except (X11Error, AtspiError) as e:
        for c in reversed(closers):
            c()
        raise RuntimeError(str(e)) from None
    except BaseException:
        for c in reversed(closers):
            c()
        raise


# What ended a Wayland run, by the reason the portal side reports.
STOPPED_BY = {
    "shortcut": "the stop shortcut",
    "sharing": "screen sharing ended",
    "stream": "the shared window or screen is gone",
    "portal": "the desktop portal went away",
}
INSTALL_HINT = "make -C clients/linux-py install-desktop"


def _wayland(mode: str, private: str | None, say: Callable[[str], None]) -> Real:
    from .atspi.ax import AtspiAx, NoAccessibility
    from .atspi.bus import COORD_WINDOW, AtspiError, DbusSource
    from .wayland.calls import Portal
    from .wayland.capture import PortalCapture
    from .wayland.frames import PipeWireFrames
    from .wayland.portal import PortalError

    if mode == P.DRIVE:
        raise RuntimeError("drive mode is not available on Wayland yet")
    probe = proc.ProcProbe()
    closers: list[Callable[[], None]] = []
    monitor = M.ChannelMonitor()
    reasons: list[str] = []

    def stop(reason: str) -> None:
        reasons.append(reason)
        monitor.send(M.STOP)

    try:
        atspi = target = None
        if private is not None:
            try:
                atspi = DbusSource.connect(COORD_WINDOW)
            except AtspiError as e:
                raise RuntimeError(f"Private mode needs the AT-SPI bus (at-spi2-core): {e}") from None
            closers.append(atspi.close)
            target = T.resolve(private, T.merge(atspi_candidates(atspi, probe)))
        portal = Portal.connect()
        closers.append(portal.close)
        # The way to stop comes first: nothing is shared before it exists, and
        # an acting mode without one ends here.
        keys = None
        try:
            portal.register()
        except PortalError as e:
            if not P.posts_nothing(mode):
                raise RuntimeError(
                    f"{mode} mode needs a stop shortcut, and the desktop does not know this app yet: "
                    f"run `{INSTALL_HINT}` once, then try again ({e})"
                ) from None
        else:
            say("Your desktop may ask you to allow a shortcut that stops Freefall.")
            try:
                keys = portal.bind_stop()
            except PortalError as e:
                if not P.posts_nothing(mode):
                    raise RuntimeError(f"{mode} mode needs a stop shortcut: {e}") from None
        if private is not None:
            say(
                f"Your desktop now asks what to share: pick the window of {private}. "
                "Wayland does not say which app a window belongs to, so whichever window you pick is what the brain sees."
            )
        else:
            say("Your desktop now asks what to share: pick a screen. Everything on it is sent to the brain.")
        stream, fd = portal.start_cast(target is not None)
        frames = PipeWireFrames.start(fd, stream.node, lambda: stop("stream"))
        closers.append(frames.close)
        capture = PortalCapture(stream, frames, target)
        portal.watch(stop)
        capture.refresh()
        if capture.size is None:
            raise RuntimeError(f"no frames from the compositor: {frames.error() or 'the stream is silent'}")
        ax = AtspiAx(atspi, probe, capture.place) if atspi is not None else NoAccessibility()
        how = (
            f"To stop everything: {keys}, or stop sharing from the top bar."
            if keys
            else ("Stop it by ending the screen share from the top bar, or with Ctrl+C here.")
        )
        return Real(
            Backends(capture, ax, I.ElementsOnly(), probe),
            target,
            monitor,
            closers,
            how,
            lambda: STOPPED_BY[reasons[0]] if reasons else "the stop shortcut",
            lambda: [capture.mismatch] if capture.mismatch else [],
        )
    except BaseException as e:
        for c in reversed(closers):
            c()
        if isinstance(e, (PortalError, AtspiError, T.TargetError)):
            raise RuntimeError(str(e)) from None
        raise
