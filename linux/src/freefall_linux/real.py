"""The real Linux backends for a run (port of the X11 half of lib.rs):
X11 capture (Composite for Private mode), AT-SPI for the bound target's
elements, XTest for drive mode and the XInput2 Esc-twice monitor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from . import protocol as P
from .backend import Backends
from .display import require_x11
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

    def hooks(self, mode: str) -> RunHooks:
        """The run's hooks; acting modes refuse to start without a stop monitor."""
        return RunHooks(self.target or FAKE_TARGET, M.require_monitor(mode, self.monitor))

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


def build(mode: str, private: str | None) -> Real:
    """Build the backends. Raises RuntimeError with a plain reason."""
    require_x11()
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
