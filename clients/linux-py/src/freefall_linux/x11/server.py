"""The X11 backends over xcffib (port of x11.rs): the window list, full-screen
capture from the root window, Private-mode capture from the target's own
window pixmaps (Composite, gated by Damage), XTest input for drive mode and
the XInput2 monitor.

Exercised by `clients/linux-py/scripts/e2e.sh` against Xephyr (or Xvfb), two GTK fixture
windows and at-spi2-core. Nothing here runs in the offline unit tests."""

from __future__ import annotations

import threading
import time

import xcffib
import xcffib.composite as composite
import xcffib.damage as damage
import xcffib.randr as randr
import xcffib.xinput as xinput
import xcffib.xproto as xp
import xcffib.xtest as xtest
from PIL import Image

from .. import protocol as P
from ..backend import Frame
from ..plan import Held, PlannedEvent
from ..privacy import CapturePlan, Rect, TargetBinding, WindowInfo
from . import input as I
from . import keysyms, monitor, pixels, windows
from .pixels import Canvas, PixelFormat
from .proc import ProcProbe, names
from .target import Candidate
from .windows import Owned, PaintTracker, X11Window

# Core event codes for XTest FakeInput.
KEY_PRESS, KEY_RELEASE, BUTTON_PRESS, BUTTON_RELEASE, MOTION_NOTIFY = 2, 3, 4, 5, 6
VIEWABLE = xp.MapState.Viewable
ALL_PLANES = 0xFFFFFFFF
KEYMAP_GRACE_S = 0.1  # before a borrowed keycode is unmapped
MAX_EXPOSED = 256  # windows inside one target window asked to repaint


class X11Error(RuntimeError):
    pass


def _x(err: Exception) -> X11Error:
    return X11Error(f"x11: {type(err).__name__} {err}".strip())


def _u32(reply) -> list[int]:
    if reply is None or reply.format != 32 or not reply.value_len:
        return []
    return list(reply.value.to_atoms())


class X11:
    """One X connection with what every backend needs from it."""

    def __init__(self, display: str | None = None) -> None:
        try:
            self.conn = xcffib.connect(display=display)
        except Exception as e:  # noqa: BLE001
            raise _x(e) from None
        self.setup = self.conn.get_setup()
        self.screen = self.setup.roots[self.conn.pref_screen]
        self.root = self.screen.root
        self.core = self.conn.core
        self.client_list_stacking = self._atom("_NET_CLIENT_LIST_STACKING")
        self.client_list = self._atom("_NET_CLIENT_LIST")
        self.wm_pid = self._atom("_NET_WM_PID")
        self.wm_state = self._atom("_NET_WM_STATE")
        self.wm_state_hidden = self._atom("_NET_WM_STATE_HIDDEN")

    def _atom(self, name: str) -> int:
        return self.core.InternAtom(False, len(name), name).reply().atom

    def close(self) -> None:
        try:
            self.conn.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def prop32(self, w: int, prop: int, kind: int, n: int) -> list[int]:
        try:
            return _u32(self.core.GetProperty(False, w, prop, kind, 0, n).reply())
        except Exception:  # noqa: BLE001 - a window that went away has no properties
            return []

    def frame_of(self, w: int) -> int | None:
        """Top-level ancestor (child of the root) of `w`."""
        for _ in range(32):
            tree = self.core.QueryTree(w).reply()
            if tree.parent in (self.root, 0):
                return w
            w = tree.parent
        return None

    def describe(self, wid: int) -> X11Window | None:
        try:
            attrs = self.core.GetWindowAttributes(wid).reply()
            geo = self.core.GetGeometry(wid).reply()
            at = self.core.TranslateCoordinates(wid, self.root, 0, 0).reply()
            frame = self.frame_of(wid)
            if frame is None:
                return None
            offset = (0, 0)
            if frame != wid:
                o = self.core.TranslateCoordinates(wid, frame, 0, 0).reply()
                offset = (o.dst_x, o.dst_y)
        except Exception:  # noqa: BLE001 - gone between the listing and the query
            return None
        pids = self.prop32(wid, self.wm_pid, xp.Atom.CARDINAL, 1)
        hidden = self.wm_state_hidden in self.prop32(wid, self.wm_state, xp.Atom.ATOM, 64)
        return X11Window(
            id=wid,
            frame=frame,
            pid=pids[0] if pids else None,
            rect=(at.dst_x, at.dst_y, geo.width, geo.height),
            offset=offset,
            viewable=attrs.map_state == VIEWABLE,
            hidden=hidden,
        )

    def list(self) -> list[X11Window]:
        """Managed windows bottom to top (`_NET_CLIENT_LIST_STACKING`, else
        `_NET_CLIENT_LIST`), plus override-redirect top-levels (menus, tooltips)
        that carry a pid. Without a window manager: the root's children that
        carry a pid."""
        ids = self.prop32(self.root, self.client_list_stacking, xp.Atom.WINDOW, 4096)
        if not ids:
            ids = self.prop32(self.root, self.client_list, xp.Atom.WINDOW, 4096)
        managed = bool(ids)
        try:
            children = list(self.core.QueryTree(self.root).reply().children)
        except Exception:  # noqa: BLE001
            children = []
        seen = set(ids)
        for ch in children:
            if ch in seen:
                continue
            extra = True
            if managed:
                try:
                    extra = bool(self.core.GetWindowAttributes(ch).reply().override_redirect)
                except Exception:  # noqa: BLE001
                    extra = False
            if extra:
                ids.append(ch)
                seen.add(ch)
        out = [self.describe(w) for w in ids]
        return [w for w in out if w is not None and w.pid is not None]

    def monitors(self) -> list[Rect]:
        """Monitors from RandR, primary first; the whole screen without RandR."""
        mons: list[tuple[bool, Rect]] = []
        try:
            reply = self.conn(randr.key).GetMonitors(self.root, True).reply()
            mons = [
                (bool(m.primary), (float(m.x), float(m.y), float(m.width), float(m.height))) for m in reply.monitors
            ]
        except Exception:  # noqa: BLE001
            pass
        mons.sort(key=lambda m: not m[0])
        if not mons:
            mons = [(True, (0.0, 0.0, float(self.screen.width_in_pixels), float(self.screen.height_in_pixels)))]
        return [r for _, r in mons]

    def pixel_format(self, depth: int, visual: int) -> tuple[PixelFormat, int]:
        pf = next((f for f in self.setup.pixmap_formats if f.depth == depth), None)
        if pf is None:
            raise X11Error("no pixmap format for the depth")
        for s in self.setup.roots:
            for d in s.allowed_depths:
                for v in d.visuals:
                    if v.visual_id == visual:
                        lsb = self.setup.image_byte_order == xp.ImageOrder.LSBFirst
                        f = PixelFormat(pf.bits_per_pixel, v.red_mask, v.green_mask, v.blue_mask, lsb)
                        return f, pf.scanline_pad
        raise X11Error("unknown visual")

    def image(self, drawable: int, visual: int, x: int, y: int, w: int, h: int) -> Image.Image:
        """One rectangle of a drawable as RGB."""
        r = self.core.GetImage(xp.ImageFormat.ZPixmap, drawable, x, y, w, h, ALL_PLANES).reply()
        f, pad = self.pixel_format(r.depth, r.visual or visual)
        stride = pixels.x11_stride(w, f.bits_per_pixel, pad)
        return pixels.to_rgb(r.data.buf(), w, h, stride, f)

    def keyboard_map(self) -> tuple[int, int, list[int]]:
        lo, hi = self.setup.min_keycode, self.setup.max_keycode
        r = self.core.GetKeyboardMapping(lo, hi - lo + 1).reply()
        return lo, r.keysyms_per_keycode, list(r.keysyms)

    def keycodes_for(self, keysym: int) -> list[tuple[int, bool]]:
        """Keycodes whose first two columns hold `keysym`, with whether Shift is needed."""
        lo, per, syms = self.keyboard_map()
        per = max(per, 1)
        out = []
        for i in range(len(syms) // per):
            col = syms[i * per : i * per + per]
            if col[0] == keysym:
                out.append((lo + i, False))
            elif len(col) > 1 and col[1] == keysym:
                out.append((lo + i, True))
        return out

    def pointer(self) -> tuple[int, int]:
        p = self.core.QueryPointer(self.root).reply()
        return p.root_x, p.root_y

    def candidates(self, probe: ProcProbe) -> list[Candidate]:
        """Candidates for `--private`: every process that owns a window, by
        /proc name, executable and WM_CLASS."""
        out = []
        for w in self.list():
            st = probe.start_time(w.pid)
            if st is None:
                continue
            ns = names(w.pid)
            try:
                raw = self.core.GetProperty(False, w.id, xp.Atom.WM_CLASS, xp.Atom.STRING, 0, 256).reply()
                ns += [s.decode("utf-8", "replace") for s in raw.value.buf().split(b"\0") if s]
            except Exception:  # noqa: BLE001
                pass
            out.append(Candidate(TargetBinding(w.pid, st), ns))
        return out


# ------------------------------------------------------------------ capture


class X11Capture:
    def __init__(self, x: X11, target: TargetBinding | None, probe: ProcProbe | None = None) -> None:
        self.x = x
        self.probe = probe or ProcProbe()
        self.target = target  # Private mode: the only app instance frames may be built from
        self.redirected: dict[int, tuple[int, int]] = {}  # frame -> Damage object, client window; undone on close
        self.paint = PaintTracker()
        self.private_ok = self._has_private_extensions()
        if target is not None and not self.private_ok:
            raise X11Error("Private mode needs the X Composite and Damage extensions, which this X server lacks")

    def _has_private_extensions(self) -> bool:
        try:
            self.comp = self.x.conn(composite.key)
            self.dmg = self.x.conn(damage.key)
            self.comp.QueryVersion(0, 4).reply()
            self.dmg.QueryVersion(1, 1).reply()
            return True
        except Exception:  # noqa: BLE001
            return False

    def owned(self) -> list[Owned]:
        return windows.owned(self.x.list(), self.probe)

    def track_target(self, owned: list[Owned], target: TargetBinding) -> None:
        """Redirect each of the target's frames once and watch it for drawing
        (Damage) and for map and size changes (StructureNotify). Nothing counts
        as drawn until `pump` arms the frame. Frames seen before keep their state."""
        for o in owned:
            if o.owner != target or not o.win.viewable or o.win.hidden:
                continue
            w = o.win
            client = (w.offset[0], w.offset[1], w.rect[2], w.rect[3])
            if self.paint.tracked(w.frame):
                self.paint.update_client(w.frame, client)
                continue
            self.comp.RedirectWindow(w.frame, composite.Redirect.Automatic, is_checked=True).check()
            self.x.core.ChangeWindowAttributes(w.frame, xp.CW.EventMask, [xp.EventMask.StructureNotify])
            dmg_id = self.x.conn.generate_id()
            # Delta rectangles: each newly drawn area once, exactly, and
            # nothing more once the whole window is drawn.
            self.dmg.Create(dmg_id, w.frame, damage.ReportLevel.DeltaRectangles)
            self.redirected[w.frame] = (dmg_id, w.id)
            self.paint.track(w.frame, client)

    def _arm(self, frame: int) -> None:
        """Start counting what the app draws into a new or resized pixmap.

        The order matters. After the geometry reply, everything the server
        reported before it is in the queue, the full-window report of
        Damage.Create included; it is applied while the frame is not armed, so
        none of it counts. Then the Damage object is emptied and the app is
        asked to repaint it all. A resize after the reply resets the frame."""
        dmg_id, client = self.redirected[frame]
        try:
            geo = self.x.core.GetGeometry(frame).reply()
        except xcffib.Error:
            return  # gone: its DestroyNotify is on the way
        self.paint.set_size(frame, (geo.width, geo.height))
        self._drain()
        if not self.paint.tracked(frame):
            return
        self.paint.arm(frame)
        self.dmg.Subtract(dmg_id, 0, 0)
        self._expose(client)

    def _expose(self, window: int) -> None:
        """Ask the app to repaint a window and every window inside it (an
        Expose of the parent does not reach its children)."""
        todo, seen = [window], 0
        while todo and seen < MAX_EXPOSED:
            w = todo.pop()
            seen += 1
            self.x.core.ClearArea(True, w, 0, 0, 0, 0)
            try:
                todo.extend(self.x.core.QueryTree(w).reply().children)
            except xcffib.Error:
                pass

    def _drain(self) -> None:
        """Apply every event received so far."""
        while True:
            try:
                e = self.x.conn.poll_for_event()
            except xcffib.Error:
                continue  # an unchecked request on a window that just closed
            if e is None:
                return
            if isinstance(e, damage.NotifyEvent):
                a = e.area
                self.paint.on_damage(e.drawable, (a.x, a.y, a.width, a.height))
            elif isinstance(e, xp.MapNotifyEvent | xp.UnmapNotifyEvent):
                self.paint.on_map_change(e.window)
            elif isinstance(e, xp.ConfigureNotifyEvent):
                self.paint.on_configure(e.window, e.width, e.height)
            elif isinstance(e, xp.DestroyNotifyEvent):
                self.paint.forget(e.window)
                self.redirected.pop(e.window, None)

    def pump(self) -> None:
        """Apply every pending Damage, map and configure event, and arm the
        frames that are new or got a new pixmap."""
        self.x.core.GetInputFocus().reply()  # a round trip: every earlier event is queued
        self._drain()
        for frame in self.paint.unarmed():
            if frame in self.redirected:
                self._arm(frame)
        self.x.conn.flush()

    def _full(self, plan: CapturePlan) -> Canvas:
        x, y, w, h = (round(v) for v in plan.region)
        return Canvas(self.x.image(self.x.root, self.x.screen.root_visual, x, y, w, h))

    def _private(self, target: TargetBinding, plan: CapturePlan, display: Rect) -> Canvas:
        """Paste only the target's own window pixmaps onto a black canvas."""
        if not self.private_ok:
            raise X11Error("no Composite or Damage")
        if plan.keep is None:
            raise X11Error("Private mode without a window list")
        owned = self.owned()
        self.track_target(owned, target)
        self.pump()
        sources = windows.private_sources(owned, target, plan.keep, display)
        size = (round(plan.region[2]), round(plan.region[3]))
        canvas = Canvas.black(*size)
        reads = []
        for w in sources:
            # Not repainted since its pixmap was (re)made: its pixels may be
            # another window's. Leave it black.
            if not self.paint.painted(w.frame):
                continue
            visual = self.x.core.GetWindowAttributes(w.frame).reply().visual
            pixmap = self.x.conn.generate_id()
            self.comp.NameWindowPixmap(w.frame, pixmap, is_checked=True).check()
            try:
                cw, ch = max(1, min(w.rect[2], 65535)), max(1, min(w.rect[3], 65535))
                img = self.x.image(pixmap, visual, w.offset[0], w.offset[1], cw, ch)
            finally:
                self.x.core.FreePixmap(pixmap)
            # Its own planned rect (private_sources matched it), not just any
            # planned rect that fits inside it: that could be a smaller window's.
            kept = windows.clip(tuple(float(v) for v in w.rect), display)
            if kept is None or kept not in plan.keep:
                raise X11Error("window outside the plan")
            clip = pixels.to_canvas(kept, plan.region, size)
            dx, dy = round(w.rect[0] - plan.region[0]), round(w.rect[1] - plan.region[1])
            reads.append((w.frame, (img, dx, dy, clip)))
        # A resize or remap between the pump above and a read makes that read a
        # seed copy. Apply what arrived meanwhile; drop those windows.
        self.pump()
        written = sum(canvas.paste(img, dx, dy, clip) for img, dx, dy, clip in self.paint.keep_painted(reads))
        if written == 0:
            raise X11Error("no target pixels")
        return canvas

    def grab_canvas(self, display: int, plan: CapturePlan) -> tuple[Canvas, TargetBinding | None]:
        """The frame before scaling and JPEG, with the owner it reports."""
        bounds = self.display_bounds(display)
        if bounds is None:
            raise X11Error("unknown display")
        if plan.keep is None:
            return self._full(plan), None
        # Private mode: built only from the target's windows. Any failure means
        # no frame, never a fallback to the full screen.
        if self.target is None:
            raise X11Error("Private mode without a bound target")
        return self._private(self.target, plan, bounds), self.target

    def close(self) -> None:
        for w, (dmg_id, _) in self.redirected.items():
            try:
                self.dmg.Destroy(dmg_id)
                self.comp.UnredirectWindow(w, composite.Redirect.Automatic)
            except Exception:  # noqa: BLE001
                pass
        self.redirected.clear()
        try:
            self.x.conn.flush()
        except Exception:  # noqa: BLE001
            pass

    # The Capture protocol.

    def refresh(self) -> None:
        pass  # monitors are read live on every call

    def displays(self) -> list[dict]:
        return [P.display_info(i + 1, m[2], m[3], 1.0, (m[0], m[1])) for i, m in enumerate(self.x.monitors())]

    def display_bounds(self, display: int) -> Rect | None:
        mons = self.x.monitors()
        return mons[display - 1] if 1 <= display <= len(mons) else None

    def windows(self) -> list[WindowInfo]:
        owned = self.owned()
        # A target window counts as on screen only once the app has drawn over
        # its whole pixmap after the redirect. On any X error, none at all.
        tracked = False
        if self.target is not None and self.private_ok:
            try:
                self.track_target(owned, self.target)
                self.pump()
                tracked = True
            except Exception:  # noqa: BLE001
                tracked = False
        return windows.private_infos(owned, self.target, lambda f: tracked and self.paint.painted(f))

    def grab(self, display: int, plan: CapturePlan) -> Frame:
        try:
            canvas, owner = self.grab_canvas(display, plan)
        except xcffib.XcffibException as e:
            raise _x(e) from None
        canvas = canvas.fit_width(pixels.MAX_FRAME_WIDTH)
        return Frame(canvas.jpeg(pixels.JPEG_QUALITY), canvas.width, canvas.height, owner)


# ------------------------------------------------------------------ drive-mode input


class XTestInput:
    """XTest input for drive mode only: it moves the user's pointer and goes to
    the focused window. Refuses while the user holds a modifier."""

    def __init__(self, x: X11) -> None:
        self.x = x
        try:
            self.xt = x.conn(xtest.key)
            self.xt.GetVersion(2, 2).reply()
        except Exception:  # noqa: BLE001
            raise X11Error("the X server lacks XTest") from None
        self.held_state = Held()
        # Spare keycodes mapped to a character the layout lacks: keysym -> keycode.
        self.borrowed: dict[int, int] = {}

    def name(self) -> str:
        return "xtest"

    def _user_holds_modifier(self) -> bool:
        keys = list(self.x.core.QueryKeymap().reply().keys)
        # The agent's own `hold shift` is not the user's.
        mine = {self._keycode(keysyms.keysym(k))[0] for k in self.held_state.keys}
        for sym in keysyms.MODIFIERS:
            for code, _ in self.x.keycodes_for(sym):
                if code not in mine and keys[code // 8] & (1 << (code % 8)):
                    return True
        return False

    def _fake(self, kind: int, detail: int, x: int = 0, y: int = 0) -> None:
        self.xt.FakeInput(kind, detail, 0, self.x.root, x, y, 0)

    def _sync(self) -> None:
        self.x.core.GetInputFocus().reply()

    def _keycode(self, sym: int) -> tuple[int | None, bool]:
        """The keycode to press for `sym`, and whether it needs Shift."""
        if sym in self.borrowed:
            return self.borrowed[sym], False
        codes = sorted(self.x.keycodes_for(sym), key=lambda c: c[1])
        return codes[0] if codes else (None, False)

    def _key(self, sym: int, press: bool) -> None:
        code, shift = self._keycode(sym)
        if code is None:
            if not press:
                return  # never went down
            code = self._borrow(sym)
        shift_code = None
        if shift and "shift" not in self.held_state.keys:
            sc = self.x.keycodes_for(keysyms.SHIFT)
            shift_code = sc[0][0] if sc else None
        if shift_code is not None and press:
            self._fake(KEY_PRESS, shift_code)
        self._fake(KEY_PRESS if press else KEY_RELEASE, code)
        if shift_code is not None and not press:
            self._fake(KEY_RELEASE, shift_code)

    def _borrow(self, sym: int) -> int:
        """Map an unused keycode to a keysym that is not on the keyboard, as
        xdotool does. `_give_back` unmaps it."""
        code = self._spare()
        if code is None:
            self._give_back()  # a long text: reuse the keycodes already typed with
            code = self._spare()
        if code is None:
            raise I.InputError("bad_command: no free keycode for this character")
        self._map(code, sym)
        self.borrowed[sym] = code
        self._sync()
        return code

    def _spare(self) -> int | None:
        lo, per, syms = self.x.keyboard_map()
        per = max(per, 1)
        rows = range(len(syms) // per)
        return next((lo + i for i in reversed(rows) if not any(syms[i * per : i * per + per])), None)

    def _map(self, code: int, sym: int) -> None:
        per = max(self.x.keyboard_map()[1], 1)
        self.x.core.ChangeKeyboardMapping(1, code, per, [sym] * per, is_checked=True).check()

    def _give_back(self) -> None:
        """Unmap the borrowed keycodes that are not held down. Apps look a key
        up after they receive it, so they get a moment to do that first."""
        held = {keysyms.keysym(k) for k in self.held_state.keys}
        done = [sym for sym in self.borrowed if sym not in held]
        if not done:
            return
        self._sync()
        time.sleep(KEYMAP_GRACE_S)
        for sym in done:
            self._map(self.borrowed.pop(sym), 0)

    def _post_ops(self, events: list[PlannedEvent]) -> None:
        for op in I.ops(events):
            match op:
                case I.Motion(x, y):
                    self._fake(MOTION_NOTIFY, 0, int(x // 1), int(y // 1))
                case I.Button(b, press):
                    self._fake(BUTTON_PRESS if press else BUTTON_RELEASE, keysyms.x_button(b))
                case I.Scroll(b, n):
                    for _ in range(n):
                        self._fake(BUTTON_PRESS, b)
                        self._fake(BUTTON_RELEASE, b)
                case I.Key(sym, press):
                    self._key(sym, press)
                case I.Pause(ms):
                    self.x.conn.flush()
                    time.sleep(ms / 1000)
        self._sync()

    def post(self, events: list[PlannedEvent], mode: str, target: TargetBinding | None) -> str:
        if mode != P.DRIVE:
            raise I.refuse(mode)
        if self._user_holds_modifier():
            raise I.InputError("bad_command: the user holds a modifier key")
        try:
            for e in events:
                self._post_ops([e])
                self.held_state.apply(e)
            self._give_back()
        except Exception:
            self.release_all()
            raise
        return "hid-events"

    def held(self) -> list[str]:
        return self.held_state.names()

    def _release_with(self, ups: list[PlannedEvent]) -> list[str]:
        names_ = self.held_state.names()
        self.held_state.clear()
        try:
            self._post_ops(ups)
            self._give_back()
        except Exception:  # noqa: BLE001 - letting go is best effort
            pass
        return names_

    def release_all(self) -> list[str]:
        return self._release_with(self.held_state.release_events())

    def let_go(self) -> list[str]:
        return self._release_with(self.held_state.let_go_events())


# ------------------------------------------------------------------ monitor

RAW_MASK = (
    xinput.XIEventMask.RawKeyPress
    | xinput.XIEventMask.RawKeyRelease
    | xinput.XIEventMask.RawButtonPress
    | xinput.XIEventMask.RawButtonRelease
    | xinput.XIEventMask.RawMotion
)
RAW_TYPES = {
    xinput.RawKeyPressEvent: monitor.XI_RAW_KEY_PRESS,
    xinput.RawKeyReleaseEvent: monitor.XI_RAW_KEY_RELEASE,
    xinput.RawButtonPressEvent: monitor.XI_RAW_BUTTON_PRESS,
    xinput.RawButtonReleaseEvent: monitor.XI_RAW_BUTTON_RELEASE,
    xinput.RawMotionEvent: monitor.XI_RAW_MOTION,
}


def start_monitor(m: monitor.ChannelMonitor, display: str | None = None) -> threading.Thread:
    """Start the XInput2 raw-event monitor on its own connection and thread."""
    x = X11(display)
    try:
        return _start_monitor(m, x)
    except xcffib.XcffibException as e:
        x.close()
        raise _x(e) from None


def _start_monitor(m: monitor.ChannelMonitor, x: X11) -> threading.Thread:
    xi = x.conn(xinput.key)
    try:
        v = xi.XIQueryVersion(2, 2).reply()
    except Exception:  # noqa: BLE001
        raise X11Error("the X server lacks XInput 2") from None
    if v.major_version < 2:
        raise X11Error("the X server lacks XInput 2")
    escape = {code for code, _ in x.keycodes_for(keysyms.ESCAPE)}
    devices = xi.XIQueryDevice(0).reply().infos
    xtest_ids = {d.deviceid for d in devices if monitor.is_xtest_device(d.name.to_string())}
    # Raw events are selected on the root for all master devices (id 1).
    xi.XISelectEvents(x.root, 1, [xinput.EventMask.synthetic(1, 1, [RAW_MASK])], is_checked=True).check()
    x.conn.flush()

    def run() -> None:
        start = time.monotonic()
        try:
            while True:
                e = x.conn.wait_for_event()
                kind = RAW_TYPES.get(type(e))
                if kind is None:
                    continue
                u = monitor.from_raw(kind, e.detail, e.sourceid, escape, xtest_ids, time.monotonic() - start)
                if u is not None:
                    m.send(u)
        except Exception:  # noqa: BLE001 - a lost connection is a stop
            m.send(monitor.DEAD)

    t = threading.Thread(target=run, name="freefall-xi2-monitor", daemon=True)
    t.start()
    return t
