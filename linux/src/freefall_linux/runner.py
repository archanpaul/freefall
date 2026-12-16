"""The command line (port of clients/core/src/runner.rs).

    freefall-linux [--fake] [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
                   [--mode dry-run|background|guide] [--private NAME] [--seconds N]

Dry-run is the default. `--fake` uses the fake backends (fixture frame,
scripted accessibility tree, input recorder): nothing on this machine is
captured or touched. The brain's confirmations are asked in the terminal; with
no terminal to ask in, every one is declined.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import CLIENT_NAME, fakes
from . import protocol as P
from .ask import TerminalAsk, printable
from .backend import Backends
from .privacy import Private, TargetBinding, private_display
from .safety import UserEvent
from .session import Client, ClientConfig, UserMonitor
from .transport import WsTransport

USAGE = (
    "usage: freefall-linux [--fake] [--brain URL] [--text TEXT] [--mode dry-run|background|guide] "
    "[--private NAME|pid:N] [--seconds N]"
)
# The fake app instance `--private` binds to in fake runs.
FAKE_TARGET = TargetBinding(pid=4242, start_time=1)
TASK_TIMEOUT = "timed out before the task ended"
# How long a run waits for its first frame before it sends the task. Private
# mode sends no frame until the target has repainted since it was redirected.
FIRST_FRAME_S = 3.0


class UsageError(ValueError):
    pass


class RunError(RuntimeError):
    pass


@dataclass
class Args:
    brain: str = P.DEFAULT_BRAIN_URL
    text: str | None = None
    mode: str = P.DRY_RUN
    private: str | None = None
    fake: bool = False
    seconds: int = 30


def parse_args(argv: list[str]) -> Args:
    a = Args()
    it = iter(argv)
    for flag in it:

        def value(flag: str = flag) -> str:
            try:
                return next(it)
            except StopIteration:
                raise UsageError(f"{flag} needs a value") from None

        if flag == "--brain":
            a.brain = value()
        elif flag == "--text":
            a.text = value()
        elif flag == "--mode":
            mode = value()
            if mode not in P.MODES:
                raise UsageError("mode is dry-run, background, guide or drive")
            a.mode = mode
        elif flag == "--private":
            a.private = value()
        elif flag == "--seconds":
            v = value()
            if not v.isdigit():
                raise UsageError("seconds must be a number")
            a.seconds = int(v)
        elif flag == "--fake":
            a.fake = True
        elif flag in ("--help", "-h"):
            raise UsageError(USAGE)
        else:
            raise UsageError(f"unknown argument {flag}\n{USAGE}")
    # Drive stays refused until a consent flow exists: a headless client has
    # no way to ask the user before it posts system input.
    if a.mode == P.DRIVE:
        raise UsageError("drive mode needs the app's consent flow, which this headless client does not have")
    if a.text is not None and not a.text.strip():
        raise UsageError("--text needs a non-empty request")
    return a


def _no_user_input() -> list[UserEvent]:
    return []


@dataclass
class RunHooks:
    """What a real run adds: the Private-mode target `--private NAME` binds to
    and the user-input monitor (Esc twice stops everything, other input takes
    over). The session polls it between brain messages and before every command."""

    target: TargetBinding = FAKE_TARGET
    user_events: UserMonitor = field(default=_no_user_input)
    # What stopped the run, for its "stopped:" line.
    stopped_by: Callable[[], str] = lambda: "Esc pressed twice"
    # What the user should know once the first frame is out.
    notes: Callable[[], list[str]] = list
    # Puts the brain's confirmations to the user. Without one, all are declined.
    asker: TerminalAsk | None = None


def disclosure(a: Args, how_to_stop: str = "Press Esc twice to stop everything.") -> str:
    """Shown before the first frame: what is shared, with whom, and how to stop."""
    what = f"only the windows of {a.private} (Private mode)" if a.private else "your full screen (display 1)"
    return f"Freefall is sharing {what} with the brain at {a.brain} until this run ends. {how_to_stop}"


def run(a: Args, backends: Backends, hooks: RunHooks | None = None, client_name: str = CLIENT_NAME) -> list[str]:
    """Connect, send one request, answer the brain until the task ends or time
    is up. A timeout or a task the brain stopped raises RunError."""
    out: list[str] = []
    run_with_output(a, backends, hooks or RunHooks(), out.append, client_name)
    return out


def run_with_output(
    a: Args,
    backends: Backends,
    hooks: RunHooks,
    output: Callable[[str], None],
    client_name: str = CLIENT_NAME,
) -> None:
    """`run` that hands each line to `output` as it comes, so command results
    and replies stay visible even when the task fails."""
    # Don't submit a task the client would abandon at once.
    if a.text is not None and a.seconds == 0:
        raise RunError(TASK_TIMEOUT)
    cfg = ClientConfig(client_name, mode=a.mode, platform="linux")
    if a.private:
        # Select once. Capture still checks the bound instance on every frame.
        displays = backends.capture.displays()
        if not displays:
            raise RunError("no display")
        display = displays[0]["id"]
        if len(displays) > 1:
            display = private_display(hooks.target, displays, backends.capture.windows())
            if display is None:
                raise RunError(f"no visible window of {a.private!r} on any display")
        cfg.scope = Private(display, hooks.target, a.private)
    t = WsTransport.connect(a.brain, 5.0)
    c = Client(cfg, t, backends)
    try:
        c.set_user_monitor(hooks.user_events)
        if hooks.asker is not None:
            c.set_asker(hooks.asker)
        created = c.start(5.0)
        output(f"session {created['session']} with {created['brain']}")
        error: str | None = None
        if not first_frame(c, FIRST_FRAME_S):
            output("note: no frame yet; the brain starts without seeing the app")
        for note in hooks.notes():
            output(f"note: {note}")
        if a.text is not None:
            c.send_text(a.text)
            start = time.monotonic()
            error = wait_for_task(c, float(a.seconds), lambda: time.monotonic() - start - c.waited())
        # Exit: let go of anything the agent still holds.
        released = c.release_input()
        for r in c.results:
            line = printable(" ".join(c.lines.get(r["cmd_id"], "").split()))[:100]
            output(f"{r['cmd_id']} ok={'true' if r['ok'] else 'false'} {line}")
            if not r["ok"]:
                output(f"  {r.get('error', '')}")
        for s in c.said:
            output(f"say: {s}")
        for summary, why in c.declined:
            output(f"declined: {printable(summary)[:100]} ({why})")
        if c.stopped():
            output(f"stopped: {hooks.stopped_by()}")
        if released:
            output(f"released: {', '.join(released)}")
        if error is not None:
            raise RunError(error)
    finally:
        c.close()
        t.close()


def first_frame(c: Client, budget: float, clock: Callable[[], float] = time.monotonic) -> bool:
    """Send the first frame, and its element table, before the task.

    The brain starts the first turn on the first frame after the task, and
    waits briefly for that frame's element table only once it has had a table.
    A task sent before any frame would plan from the screenshot alone:
    coordinates, which background mode on Linux refuses."""
    end = clock() + budget
    while True:
        if c.capture_once():
            return True
        if c.stopped() or c.guard.tripped is not None or clock() >= end:
            return False
        c.pump(min(0.1, max(0.0, end - clock())))


def wait_for_task(c: Client, budget: float, elapsed: Callable[[], float]) -> str | None:
    """Answer the brain until the task ends. None when it is done or the user
    pressed Esc twice (their own stop); the reason when the brain stopped it
    or `budget` ran out."""
    last_frame = 0.0
    while True:
        remaining = budget - elapsed()
        if remaining <= 0:
            break
        c.poll_user()
        if c.stopped():
            return None
        event = c.pump(min(remaining, 0.1))
        if c.stopped():
            return None  # Esc twice while a batch ran
        if event is not None and event.kind == P.TASK_UPDATED:
            if event.data["state"] == "done":
                return None
            if event.data["state"] == "stopped":
                return "task stopped"
        # A read can cross both the refresh interval and the task timeout.
        now = elapsed()
        if now >= budget:
            break
        if now - last_frame >= 1.0:
            c.capture_once()
            last_frame = elapsed()
    return TASK_TIMEOUT


def fake_backends(a: Args) -> Backends:
    return fakes.backends(FAKE_TARGET if a.private else None)[0]
