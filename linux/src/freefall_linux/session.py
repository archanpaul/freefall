"""One client session with the brain (port of clients/core/src/session.rs):
send frames and element tables, run the brain's commands through the mode
gate, answer confirmations and queries.

Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
capture unless the user picks Private mode, confirmations denied by a client
without UI, Esc twice stops everything.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from . import ask
from . import lines as L
from . import media, privacy, protocol as P
from .ask import TerminalAsk
from .backend import FOCUS, PRESS, AxAction, Backends, Insert
from .plan import Mapping, PlanError
from .plan import plan as plan_events
from .privacy import FullScreen, Private, TargetBinding
from .safety import (
    CONFIRM_APPROVE,
    CONFIRM_ASK,
    CONFIRM_DENY,
    IGNORE,
    INTERRUPT,
    KILL_ALL,
    InputArbiter,
    ModeRefused,
    UserEvent,
    check_mode,
    stronger,
)
from .transport import Binary, Closed, Transport


class SessionError(RuntimeError):
    """The session cannot go on (the brain closed it, a frame failed, ...)."""


class CommandError(Exception):
    """A command fails with this reason (sent back as its `error`)."""


@dataclass
class ClientConfig:
    client_name: str  # `client` in session.create, e.g. "freefall-linux-py/0.1"
    mode: str = P.DRY_RUN
    scope: privacy.CaptureScope = field(default_factory=FullScreen)
    drive_consent: bool = False
    confirm: str = CONFIRM_DENY
    # `platform` in session.create: the brain plans ctrl shortcuts on Linux.
    platform: str | None = None

    def __post_init__(self) -> None:
        if self.platform is None:
            self.platform = P.platform_of(self.client_name)


# Drains the user's input since the last call (the OS monitor).
UserMonitor = Callable[[], list[UserEvent]]

KEEP_FRAMES = 16
KEEP_TABLES = 8


def _frame_of(c: dict) -> int:
    """The frame a command's coordinates are in."""
    seq = c.get("frame_seq")
    if seq is None:
        seq = c.get("seq")
    if seq is None:
        raise CommandError("no_frame_mapping")
    return seq


def _result(cmd_id: str, at: float, *, observed: dict | None = None, error: str | None = None) -> dict:
    return P.strip_none({"cmd_id": cmd_id, "ok": error is None, "at": at, "error": error, "observed": observed})


class Client:
    def __init__(self, cfg: ClientConfig, transport: Transport, backends: Backends) -> None:
        self.cfg = cfg
        self.t = transport
        self.b = backends
        self.started = time.monotonic()
        self.ids = 0
        self.session: str | None = None
        self.seq = 0
        self.frames: deque[tuple[int, Mapping]] = deque()
        self.guard = privacy.FrameGuard(cfg.scope)
        self.tables: deque[tuple[str, list[dict]]] = deque()
        self.last_table: tuple[list[dict], tuple[int, int]] | None = None
        self.table_serial = 0
        self.frame_tables: deque[tuple[int, list[dict]]] = deque(maxlen=KEEP_FRAMES)  # what each frame listed
        self.aim: dict | None = None  # background mode: the text field the last click landed on
        self.aimed = False  # whether this task has sent any other input yet
        self.arbiter = InputArbiter()
        self.queue: deque[dict] = deque()  # commands not finished yet, the running one first
        self.wake: float | None = None  # when the `wait` at the front of the queue is over (monotonic)
        self.finished: list[dict] = []  # results not sent yet
        self._stopped = False
        self.monitor: UserMonitor | None = None
        self.closed = False
        self.asker: TerminalAsk | None = None
        self.asks: deque[dict] = deque()  # confirmations the user has not answered, the one on screen first
        self.asked_at: float | None = None  # since when one is on screen (monotonic)
        self.asked_s = 0.0
        self.declined: list[tuple[str, str]] = []  # what was declined, and why
        # Local-only notes (never sent to the brain or a model).
        self.log: list[str] = []
        self.said: list[str] = []
        self.labels: list[str] = []
        self.results: list[dict] = []
        self.lines: dict[str, str] = {}  # what each command said, for the run's output

    # ------------------------------------------------------------------ basics

    def now(self) -> float:
        return time.monotonic() - self.started

    def stopped(self) -> bool:
        return self._stopped

    def send(self, kind: str, data: dict) -> None:
        self.ids += 1
        self.t.send_text(P.encode(kind, self.session, self.now(), self.ids, data))

    def binding(self) -> TargetBinding | None:
        return self.cfg.scope.binding

    def _target_app(self) -> str | None:
        return self.cfg.scope.name if isinstance(self.cfg.scope, Private) else None

    def start(self, timeout: float) -> dict:
        """Send `session.create` and wait for `session.created`."""
        modes = [P.DRY_RUN]
        if self.cfg.mode != P.DRY_RUN:
            modes.append(self.cfg.mode)
        target_app = self._target_app()
        capabilities = [P.CAPABILITIES[0]]
        if target_app is not None:
            capabilities.append(P.CAPABILITIES[1])  # element tables need a bound target
        # The brain uses the first display until the frame metadata arrives.
        displays = self.b.capture.displays()
        if self.cfg.platform == "windows" and isinstance(self.cfg.scope, Private):
            ids = [d["id"] for d in displays]
            if self.cfg.scope.display in ids:
                i = ids.index(self.cfg.scope.display)
                displays = [displays[i], *displays[:i], *displays[i + 1 :]]
        create = P.strip_none(
            {
                "client": self.cfg.client_name,
                "displays": displays,
                "modes": modes,
                "mode": self.cfg.mode,
                "input_backend": "dry-run" if P.posts_nothing(self.cfg.mode) else self.b.input.name(),
                "target_app": target_app,
                "capabilities": capabilities,
                "drive_consent": self.cfg.drive_consent if self.cfg.mode == P.DRIVE else None,
                "platform": self.cfg.platform,
            }
        )
        self.send(P.SESSION_CREATE, create)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            event = self.pump(deadline - time.monotonic())
            if event is not None and event.kind == P.SESSION_CREATED:
                return event.data
        raise SessionError("no session.created from the brain")

    def send_text(self, text: str) -> None:
        self.send(P.INPUT_TEXT_APPEND, {"text": text})

    # ------------------------------------------------------------------ frames

    def capture_once(self) -> bool:
        """Capture and send one frame if the scope allows it, then the target's
        element table (Private mode). Returns whether a frame was sent."""
        if self._stopped or self.guard.tripped is not None:
            return False
        # Live layout first: bounds, windows and input must agree with the
        # OS right now, not with startup coordinates.
        self.b.capture.refresh()
        display = self.cfg.scope.display
        bounds = self.b.capture.display_bounds(display)
        if bounds is None:
            raise SessionError("unknown display")
        windows = self.b.capture.windows()
        try:
            plan = privacy.plan_capture(self.cfg.scope, bounds, windows)
        except privacy.NoTargetWindow as why:
            self.log.append(f"no frame: {why}")
            return False
        # Commands run in this same loop, so every input acknowledged so far
        # was posted before this instant and none during the grab.
        captured = self.now()
        try:
            frame = self.b.capture.grab(display, plan)
        except Exception as e:  # noqa: BLE001 - a window closed or resized meanwhile
            # No frame this time (never another scope); the next cycle tries again.
            self.log.append(f"no frame: {e or type(e).__name__}")
            return False
        if not self.guard.allow(frame.owner, self.b.probe):
            self.log.append(f"capture stopped: {self.guard.tripped or 'guard'}")
            return False
        self.seq += 1
        seq = self.seq
        size = (frame.width, frame.height)
        self.t.send_binary(media.encode(media.SCREEN_FRAME, self.now(), seq, frame.jpeg))
        private = plan.keep is not None
        meta = P.strip_none(
            {
                "seq": seq,
                "width": frame.width,
                "height": frame.height,
                "display": display,
                "scale": frame.width / plan.region[2],
                "region": list(plan.region) if private else None,
                "windows": plan.windows,
                "captured": captured,
            }
        )
        self.send(P.FRAME_META, meta)
        self.frames.append((seq, Mapping(tuple(plan.region), size)))
        while len(self.frames) > KEEP_FRAMES:
            self.frames.popleft()
        target = self.binding()
        if target is not None:
            self._send_table(target, seq, plan.region, size)
        return True

    def _send_table(self, target: TargetBinding, seq: int, region, size: tuple[int, int]) -> None:
        try:
            tree = self.b.ax.tree(target, tuple(region), size)
        except Exception as e:  # noqa: BLE001 - the app or its bus did not answer
            self.log.append(f"no element table: {e or type(e).__name__}")
            return
        elements, truncated = privacy.element_table(tree, target, size)
        self.frame_tables.append((seq, elements))
        if self.last_table == (elements, size) and self.tables:
            self.send(
                P.AX_ELEMENTS,
                {"table": self.tables[-1][0], "frame_seq": seq, "frame": list(size), "unchanged": True},
            )
            return
        self.table_serial += 1
        table = f"t{self.table_serial}"
        self.tables.append((table, elements))
        while len(self.tables) > KEEP_TABLES:
            self.tables.popleft()
        self.last_table = (elements, size)
        self.send(
            P.AX_ELEMENTS,
            P.strip_none(
                {
                    "table": table,
                    "frame_seq": seq,
                    "frame": list(size),
                    "elements": elements,
                    "truncated": True if truncated else None,
                }
            ),
        )

    # ------------------------------------------------------------------ brain messages

    def pump(self, timeout: float) -> P.BrainEvent | None:
        """Receive and handle at most one message, and carry on after a `wait`
        that is over. Returns early when a `wait` ends before `timeout`."""
        self._poll_ask()
        if self.wake is not None:
            timeout = min(timeout, max(0.0, self.wake - time.monotonic()))
        msg = self.t.recv(timeout)
        if msg is None:
            # Only when nothing has arrived: a stop already sent comes first.
            self._run_queue()
            return None
        if isinstance(msg, Binary):
            return None  # agent voice: not in this client
        if isinstance(msg, Closed):
            raise SessionError(msg.why)
        try:
            event = P.parse_event(msg.text)
        except P.ProtocolError as e:
            raise SessionError(str(e)) from None
        self._handle(event)
        return event

    def _handle(self, event: P.BrainEvent) -> None:
        d = event.data
        if event.kind == P.SESSION_CREATED:
            self.session = d["session"]
        elif event.kind == P.LABEL_UPDATED:
            if d["label"] in ("Paused", "Listening"):
                # The task ended. What is left never runs and nothing stays
                # held; the brain forgets its holds here too.
                self.queue.clear()
                self.wake = None
                self.aim, self.aimed = None, False
                self._drop_asks()
                self.release_input()
            self.labels.append(d["label"])
        elif event.kind == P.SAY:
            self.said.append(d["text"])
        elif event.kind == P.ERROR:
            self.log.append(f"brain error {d['code']}: {d['message']}")
        elif event.kind == P.COMMANDS:
            self.queue.extend(d["cmds"])
            self._run_queue()
        elif event.kind == P.CONFIRM_REQUEST:
            if self.cfg.confirm == CONFIRM_ASK and self.asker is not None and not self._stopped:
                self.asks.append(d | {"until": time.monotonic() + d["countdown_s"]})
                self._next_ask()
            else:
                approved = self.cfg.confirm == CONFIRM_APPROVE and not self._stopped
                self._answer(d, ask.YES if approved else ask.STOPPED if self._stopped else ask.NO_TERMINAL)
        elif event.kind == P.AX_QUERY:
            # Only the bound target's elements; without one, nothing (no other app is read).
            target = self.binding()
            elements: list[dict] = []
            frame = None
            if target is not None and self.frames:
                m = self.frames[-1][1]
                try:
                    tree = self.b.ax.tree(target, m.region, m.frame)
                except Exception as e:  # noqa: BLE001 - answer the query anyway, with nothing
                    self.log.append(f"no elements: {e or type(e).__name__}")
                    tree = []
                elements = privacy.element_table(tree, target, m.frame)[0]
                frame = list(m.frame)
            self.send(
                P.AX_RESULT,
                P.strip_none({"query_id": d["query_id"], "elements": elements, "frame": frame})
                | {"app": self._target_app()},
            )

    # ------------------------------------------------------------------ confirmations

    def set_asker(self, asker: TerminalAsk) -> None:
        """Put the brain's confirmations to the user instead of declining them."""
        self.asker = asker
        self.cfg.confirm = CONFIRM_ASK

    def waited(self) -> float:
        """Seconds spent waiting for the user's answers."""
        return self.asked_s + (time.monotonic() - self.asked_at if self.asked_at is not None else 0.0)

    def _answer(self, d: dict, answer: str) -> None:
        approved = answer == ask.YES
        self.log.append(f"confirm {approved}: {d['summary']}")
        if not approved:
            self.declined.append((d["summary"], answer))
        self.send(P.CONFIRM_REPLY, {"confirm_id": d["confirm_id"], "approved": approved})

    def _next_ask(self) -> None:
        while self.asks and self.asked_at is None:
            d = self.asks[0]
            answer = self.asker.ask(d["summary"], d["until"] - time.monotonic())
            if answer is None:
                self.asked_at = time.monotonic()
            else:
                self.asks.popleft()
                self._answer(d, answer)

    def _poll_ask(self) -> None:
        if self.asked_at is None:
            return
        answer = self.asker.poll()
        if answer is None:
            return
        self._asked()
        self._answer(self.asks.popleft(), answer)
        self._next_ask()

    def _asked(self) -> None:
        self.asked_s = self.waited()
        self.asked_at = None

    def _drop_asks(self) -> None:
        """The task ended or the user stopped it: nothing is approved any more."""
        if self.asked_at is not None:
            self._asked()
            self.asker.cancel()
        while self.asks:
            self._answer(self.asks.popleft(), ask.STOPPED)

    # ------------------------------------------------------------------ commands

    def _run_queue(self) -> None:
        """Run queued commands up to a `wait` that is not over, and send their
        results. It never sleeps: frames, queries and stop go on meanwhile."""
        while self.queue:
            c = self.queue[0]
            # The user moves first: a takeover or Esc twice since the last
            # command NACKs the rest, which then never run.
            if self.poll_user() != IGNORE:
                break
            try:
                line = L.parse(c["line"])
            except L.LineError:
                line = None
            if isinstance(line, L.Wait) and not self._stopped:
                now = time.monotonic()
                if self.wake is None:
                    self.wake = now + line.ms / 1000
                if now < self.wake:
                    break
                self.wake = None
            self.finished.append(self._execute(c))
            self.queue.popleft()
        self._send_results()

    def _send_results(self) -> None:
        if not self.finished:
            return
        results, self.finished = self.finished, []
        self.results.extend(results)
        self.send(P.COMMAND_RESULTS, {"results": results})

    def _execute(self, c: dict) -> dict:
        self.lines[c["cmd_id"]] = c["line"]
        try:
            observed = self._run(c)
        except (CommandError, ModeRefused, L.LineError, PlanError) as e:
            return _result(c["cmd_id"], self.now(), error=str(e))
        except Exception as e:  # noqa: BLE001 - a backend failure fails this command only
            return _result(c["cmd_id"], self.now(), error=str(e) or type(e).__name__)
        return _result(c["cmd_id"], self.now(), observed=observed)

    def _run(self, c: dict) -> dict:
        if self._stopped:
            raise CommandError("bad_command: stopped by the user")
        try:
            line = L.parse(c["line"])
        except L.LineError as e:
            raise CommandError(f"bad_command: {e}") from None
        if not L.posts_input(line):
            return {"via": "noop"}
        target = self.binding()
        check_mode(self.cfg.mode, c.get("mode"), self.cfg.drive_consent, target is not None)
        aim, self.aim = self.aim, None  # only `type` right after the click uses it
        aimed, self.aimed = self.aimed, True
        if self.cfg.mode == P.BACKGROUND and target is not None and getattr(self.b.input, "elements_only", False):
            if isinstance(line, L.Click) and line.button == L.LEFT and line.count == 1:
                return self._click_element(c, line, target)
            if isinstance(line, L.Type):
                if aim is None and not aimed:
                    aim = self._only_field(c)
                if aim is None:
                    # The brain may try again after this one.
                    raise CommandError(
                        "background_focus: no text field was chosen; background mode on Linux has no keyboard, "
                        "use type #N"
                    )
                observed = self._act_element(target, aim, Insert(line.text))
                self.aim = aim
                return observed
        if L.is_element(line):
            return self._run_element(c, line)
        if isinstance(line, L.Release) and line.key == "all":
            if self.cfg.mode == P.DRY_RUN:
                return {"via": "dry-run", "planned": ["release all"]}
            # The brain's own `release all` ends a drag where the pointer is.
            return {"via": "hid-events", "released": self._release(back=False)}
        if isinstance(line, L.Open):
            return self._open(line.target)
        seq = _frame_of(c)
        mapping = next((m for s, m in self.frames if s == seq), None)
        if mapping is None:
            raise CommandError("no_frame_mapping")
        events = plan_events(line, mapping)
        if self.cfg.mode == P.DRY_RUN:
            return {"via": "dry-run", "planned": [str(e) for e in events]}
        try:
            via = self.b.input.post(events, self.cfg.mode, target)
        except Exception:
            # Part of the events may have gone out: let go of anything the
            # agent still holds before reporting the failure.
            released = self.release_input()
            if released:
                self.log.append(f"released after a failed post: {released}")
            raise
        return {"via": via}

    def release_input(self) -> list[str]:
        """Let go of every key and button the agent holds, as a stop does: a
        held mouse button goes back to where it went down first. Returns the
        names released; a failure is logged, never fatal."""
        return self._release(back=True)

    def _release(self, back: bool) -> list[str]:
        if P.posts_nothing(self.cfg.mode):
            return []
        try:
            return self.b.input.let_go() if back else self.b.input.release_all()
        except Exception as e:  # noqa: BLE001
            self.log.append(f"release failed: {e}")
            return []

    def _open(self, name: str) -> dict:
        """`open "name"`: no input events. A session with a target app opens
        only that app. Dry-run plans it; this client has no launcher yet, so
        acting says so instead of acknowledging it."""

        def app(s: str) -> str:
            s = s.strip().lower()
            return s[: -len(".exe")] if s.endswith(".exe") else s

        if isinstance(self.cfg.scope, Private) and app(name) != app(self.cfg.scope.name):
            raise CommandError("off_target_app")
        if self.cfg.mode == P.DRY_RUN:
            return {"via": "dry-run", "planned": ["open"]}
        raise CommandError("bad_command: this client cannot open apps or folders yet")

    def _click_element(self, c: dict, line: L.Click, target: TargetBinding) -> dict:
        """This backend has no background pointer, so a click acts on the one control
        the frame listed at that point: a text field takes the `type` lines
        that follow, anything else is pressed."""
        table = self._table_of(c)
        at = (line.x, line.y)
        el = privacy.control_at(table, at)
        if el is None:
            raise CommandError(
                f"bad_command: no single listed control at {line.x},{line.y}; background mode on Linux "
                "acts on elements only (press #N, type #N)"
            )
        if el["role"] not in ("field", "document"):
            return self._act_element(target, el, PRESS, at=at)
        observed = self._act_element(target, el, None, at=at)
        self.aim = el
        return observed

    def _table_of(self, c: dict) -> list[dict]:
        seq = _frame_of(c)
        table = next((els for s, els in self.frame_tables if s == seq), None)
        if table is None:
            raise CommandError("no_frame_mapping")
        return table

    def _only_field(self, c: dict) -> dict | None:
        """Where a task's first `type` goes when the model named no field: the
        one text field the frame listed. With several there is no telling."""
        fields = [e for e in self._table_of(c) if e["role"] in ("field", "document", "terminal")]
        return fields[0] if len(fields) == 1 and fields[0]["role"] == "field" else None

    def _run_element(self, c: dict, line: L.Line) -> dict:
        target = self.binding()
        if target is None:
            raise CommandError("no_target_app")
        ref = c.get("element")
        if ref is None:
            raise CommandError("bad_command: element line without a table")
        n = line.n
        if n != ref["n"]:
            raise CommandError("bad_command: element id differs from the table reference")
        table = next((els for t, els in self.tables if t == ref["table"]), None)
        if table is None:
            raise CommandError("stale_target")
        el = next((e for e in table if e.get("n") == n), None)
        if el is None:
            raise CommandError("stale_target")
        if isinstance(line, L.PressElement):
            action = PRESS
        elif isinstance(line, L.FocusElement):
            action = FOCUS
        else:
            action = Insert(line.text)
        return self._act_element(target, el, action)

    def _act_element(
        self, target: TargetBinding, el: dict, action: AxAction | None, at: tuple[int, int] | None = None
    ) -> dict:
        """Act on an element of a table that was sent. No action only checks
        that it could be acted on; `at` is the point of the click it came from."""
        # Re-read: the element must still be there with the same role, name and frame.
        if not self.frames:
            raise CommandError("no_frame_mapping")
        m = self.frames[-1][1]
        tree = self.b.ax.tree(target, m.region, m.frame)
        now, _ = privacy.element_table(tree, target, m.frame)

        def same(e: dict) -> bool:
            return (
                e["role"] == el["role"]
                and all(e.get(k) == el.get(k) for k in ("title", "label", "placeholder", "id"))
                and all(abs(e[k] - el[k]) <= 1 for k in ("x", "y", "w", "h"))
            )

        current = next((e for e in now if same(e)), None)
        if current is None:
            raise CommandError("stale_target")
        if at is not None and privacy.secure_at(tree, at):
            raise CommandError("bad_command: a password field is there; the agent never acts on those")
        if current.get("enabled") is False and action != FOCUS:
            raise CommandError("element_disabled")
        # Background mode must not steal foreground focus: a Focus action (or
        # Press on a text field, which focuses) is refused recoverably so the
        # planner can use coordinates or ask for Drive.
        if self.cfg.mode == P.BACKGROUND and (
            action == FOCUS or (action == PRESS and current["role"] in ("field", "combobox", "document"))
        ):
            raise CommandError(
                "background_focus: focusing would steal the foreground in Background mode; "
                "use coordinates or Drive mode"
            )
        read_back = {"role": current["role"], "title": current.get("title"), "label": current.get("label")}
        if self.cfg.mode == P.DRY_RUN:
            verb = "insert" if isinstance(action, Insert) else action
            return {"via": "dry-run", "planned": [f"ax {verb} #{el['n']}"], "element": read_back}
        if action is None:
            return {"via": "noop", "element": read_back}
        via = self.b.ax.act(target, current, action)
        return {"via": via, "element": read_back}

    # ------------------------------------------------------------------ the user

    def set_user_monitor(self, monitor: UserMonitor) -> None:
        """The OS user-input monitor, polled between brain messages and before
        every command."""
        self.monitor = monitor

    def poll_user(self) -> str:
        """Feed everything the user did since the last poll to the session.
        Returns the strongest decision (KILL_ALL over INTERRUPT over IGNORE)."""
        if self.monitor is None:
            return IGNORE
        strongest = IGNORE
        for e in self.monitor():
            strongest = stronger(strongest, self.on_user_event(e))
        return strongest

    def on_user_event(self, e: UserEvent) -> str:
        """Feed one user input event from the OS monitor. Esc twice stops the
        session for good; other user input NACKs what is in flight.

        Takeover applies while commands are in flight or the agent holds a
        key or button, and not in background or guide mode (the user keeps
        working elsewhere there). Esc twice applies in every mode. Both let go
        of whatever the agent holds."""
        interrupts = self.cfg.mode not in (P.BACKGROUND, P.GUIDE)
        busy = interrupts and (bool(self.queue) or bool(self.b.input.held()))
        d = self.arbiter.observe(e, busy)
        if d == IGNORE:
            return d
        if d == KILL_ALL:
            self._stopped = True
            self._drop_asks()
            scope = P.NACK_ESCAPE
        else:
            assert d == INTERRUPT
            scope = P.NACK_USER_INPUT
        released = self.release_input()
        self.wake = None
        cmd_ids = [c["cmd_id"] for c in self.queue]
        self.queue.clear()
        at = self.now()
        self.finished.extend(_result(i, at, error="bad_command: interrupted by the user") for i in cmd_ids)
        self.send(P.INPUT_NACK, {"scope": scope, "cmd_ids": cmd_ids, "released": released})
        self._send_results()
        return d

    def send_state(self, held: list[str], pointer: tuple[float, float], frontmost: TargetBinding | None) -> None:
        """`client.state` with the pointer and held keys. Only the target's
        name is ever sent as the frontmost app."""
        state = P.strip_none(
            {
                "held": held,
                "pointer": {"x": pointer[0], "y": pointer[1]},
                "drive_consent": self.cfg.drive_consent if self.cfg.mode == P.DRIVE else None,
            }
        )
        state["frontmost_app"] = privacy.frontmost_for_wire(frontmost, self.cfg.scope)
        self.send(P.CLIENT_STATE, state)

    def close(self) -> list[str]:
        """Exit, an error or a crash path: never leave a key or button down."""
        if self.closed:
            return []
        self.closed = True
        return self.release_input()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
