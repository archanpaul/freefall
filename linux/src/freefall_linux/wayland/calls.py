"""xdg-desktop-portal over jeepney (port of portal_dbus.rs): the app id, the
ScreenCast session and the stop shortcut, all on one connection. Closing the
connection ends every portal session on it."""

from __future__ import annotations

import os
import threading
from collections import deque
from collections.abc import Callable

from jeepney import DBusAddress, DBusErrorResponse, HeaderFields, MatchRule, MessageType, message_bus, new_method_call
from jeepney.io.blocking import DBusConnection, Proxy, open_dbus_connection

from . import portal as R
from .portal import PortalError

SCREENCAST = "org.freedesktop.portal.ScreenCast"
SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
REGISTRY = "org.freedesktop.host.portal.Registry"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"

CALL_TIMEOUT = 10.0  # a portal call itself, not the user's answer
RESPONSE_TIMEOUT = 120.0  # the user may be looking at a dialog
POLL_S = 0.25


class Portal:
    def __init__(self, conn: DBusConnection, response_timeout: float = RESPONSE_TIMEOUT) -> None:
        self.conn = conn
        self.response_timeout = response_timeout
        self.tokens = 0
        self.cast: str | None = None  # session handles
        self.shortcuts: str | None = None
        self.signals: deque = deque()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # From here on, whatever the portal says while a dialog is open is kept.
        for iface, member in ((SHORTCUTS, "Activated"), (SESSION, "Closed")):
            rule = MatchRule(type="signal", sender=R.DESTINATION, interface=iface, member=member)
            self._bus("AddMatch", rule)
            # Incoming signals carry the sender's unique name, so it is
            # compared separately (`_from_portal`).
            conn.filter(MatchRule(type="signal", interface=iface, member=member), queue=self.signals)
        # A portal that crashes or restarts forgets the shortcut and says nothing.
        gone = MatchRule(
            type="signal", sender="org.freedesktop.DBus", interface="org.freedesktop.DBus", member="NameOwnerChanged"
        )
        gone.add_arg_condition(0, R.DESTINATION)
        self._bus("AddMatch", gone)
        self.owner = self._name_owner()
        conn.filter(gone, queue=self.signals)

    @classmethod
    def connect(cls) -> Portal:
        try:
            conn = open_dbus_connection("SESSION", enable_fds=True)
        except Exception as e:  # noqa: BLE001
            raise PortalError(f"no session bus: {e}") from None
        try:
            return cls(conn)
        except Exception as e:  # noqa: BLE001
            conn.close()
            raise PortalError(f"no desktop portal: {e}") from None

    def _bus(self, method: str, *args):
        return getattr(Proxy(message_bus, self.conn, timeout=CALL_TIMEOUT), method)(*args)

    def _name_owner(self) -> str:
        try:
            return self._bus("GetNameOwner", R.DESTINATION)[0]
        except DBusErrorResponse:  # started on demand
            self._bus("StartServiceByName", R.DESTINATION)
            return self._bus("GetNameOwner", R.DESTINATION)[0]

    def _from_portal(self, msg) -> bool:
        return msg.header.fields.get(HeaderFields.sender) == self.owner

    def call(self, iface: str, method: str, sig: str | None = None, body: tuple = (), path: str = R.OBJECT) -> tuple:
        msg = new_method_call(DBusAddress(path, R.DESTINATION, iface), method, sig, body)
        try:
            r = self.conn.send_and_get_reply(msg, timeout=CALL_TIMEOUT)
        except TimeoutError:
            raise PortalError(f"the portal did not answer {method}") from None
        except Exception as e:  # noqa: BLE001 - a closed connection
            raise PortalError(f"portal: {e}") from None
        if r.header.message_type == MessageType.error:
            raise PortalError(
                f"portal {method}: {r.body[0] if r.body else r.header.fields.get(HeaderFields.error_name)}"
            )
        return r.body

    def token(self) -> str:
        self.tokens += 1
        return f"freefall_{os.getpid()}_{self.tokens}"

    def request(self, iface: str, method: str, sig: str, body: Callable[[dict], tuple], **options) -> dict:
        """A call that answers through a Request object: subscribe first, so
        the Response can not be missed, then wait for it (and the user)."""
        token = self.token()
        path = R.request_path(self.conn.unique_name, token)
        rule = MatchRule(type="signal", interface=REQUEST, member="Response", path=path)
        self._bus("AddMatch", rule)
        answers: deque = deque()
        try:
            with self.conn.filter(rule, queue=answers):
                self.call(iface, method, sig, body({"handle_token": ("s", token), **options}))
                try:
                    while not self._from_portal(
                        m := self.conn.recv_until_filtered(answers, timeout=self.response_timeout)
                    ):
                        pass
                except TimeoutError:
                    self._cancel(path)
                    raise PortalError(f"the portal dialog for {method} was not answered") from None
                except PortalError:
                    raise
                except Exception as e:  # noqa: BLE001
                    raise PortalError(f"portal: {e}") from None
        finally:
            try:
                self._bus("RemoveMatch", rule)
            except Exception:  # noqa: BLE001
                pass
        code, results = m.body
        R.check_response(code)
        return results

    def _cancel(self, path: str) -> None:
        """Take a dialog nobody answered off the user's screen."""
        try:
            self.call(REQUEST, "Close", path=path)
        except PortalError:
            pass

    def _session(self, iface: str) -> str:
        r = self.request(iface, "CreateSession", "a{sv}", lambda o: (o,), session_handle_token=("s", self.token()))
        if "session_handle" not in r:
            raise PortalError("the portal gave no session")
        return r["session_handle"][1]

    def register(self) -> None:
        """Say which app this is. GNOME binds no shortcut for a program it can
        not name, and the name must be an installed .desktop file."""
        self.call(REGISTRY, "Register", "sa{sv}", (R.APP_ID, {}))

    def bind_stop(self) -> str:
        """Bind the stop shortcut (the compositor asks the user the first
        time) and return its keys as the compositor names them."""
        session = self._session(SHORTCUTS)
        shortcut = (
            R.STOP_SHORTCUT_ID,
            {
                "description": ("s", "Stop Freefall (everything it is doing)"),
                "preferred_trigger": ("s", R.STOP_SHORTCUT_TRIGGER),
            },
        )
        r = self.request(SHORTCUTS, "BindShortcuts", "oa(sa{sv})sa{sv}", lambda o: (session, [shortcut], "", o))
        trigger = R.bound_trigger(r)
        self.shortcuts = session
        return trigger

    def start_cast(self, private: bool) -> tuple[R.Stream, int]:
        """Start the screencast; shows the compositor's picker. Returns the
        stream and the PipeWire remote's fd, which the caller owns."""
        session = self._session(SCREENCAST)
        want = {"types": ("u", R.source_type(private)), "multiple": ("b", False)}
        try:
            self.request(
                SCREENCAST,
                "SelectSources",
                "oa{sv}",
                lambda o: (session, o),
                cursor_mode=("u", R.CURSOR_EMBEDDED),
                **want,
            )
        except PortalError:
            # Some backends offer no embedded cursor: ask without it.
            self.request(SCREENCAST, "SelectSources", "oa{sv}", lambda o: (session, o), **want)
        r = self.request(SCREENCAST, "Start", "osa{sv}", lambda o: (session, "", o))
        stream = R.pick_stream(R.parse_streams(r), private)
        (fd,) = self.call(SCREENCAST, "OpenPipeWireRemote", "oa{sv}", (session, {}))
        self.cast = session
        return stream, fd.to_raw_fd()

    def watch(self, on_stop: Callable[[str], None]) -> None:
        """Report, from a thread, the stop shortcut ("shortcut"), the user
        ending the screen share ("sharing"), and a lost portal ("portal").
        The connection belongs to the thread from here on."""
        self._thread = threading.Thread(target=self._watch, args=(on_stop,), name="freefall-portal", daemon=True)
        self._thread.start()

    def _reason(self, msg) -> str | None:
        if msg.header.fields.get(HeaderFields.member) == "NameOwnerChanged":
            return "portal" if msg.body[1] == self.owner else None
        if not self._from_portal(msg):
            return None
        if msg.header.fields.get(HeaderFields.member) == "Activated":
            handle, sid = msg.body[0], msg.body[1]
            return "shortcut" if handle == self.shortcuts and sid == R.STOP_SHORTCUT_ID else None
        path = msg.header.fields.get(HeaderFields.path)
        if path == self.cast:
            return "sharing"
        return "portal" if path is not None and path == self.shortcuts else None

    def _watch(self, on_stop: Callable[[str], None]) -> None:
        try:
            while not self._stop.is_set():
                while self.signals:
                    why = self._reason(self.signals.popleft())
                    if why is not None:
                        on_stop(why)
                try:
                    self.conn.recv_messages(timeout=POLL_S)
                except TimeoutError:
                    pass
        except Exception:  # noqa: BLE001 - a lost portal is a stop: nothing else could stop the agent
            if not self._stop.is_set():
                on_stop("portal")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2)
        for session in (self.cast, self.shortcuts):
            if session is not None:
                try:
                    self.call(SESSION, "Close", path=session)
                except PortalError:
                    pass
        self.conn.close()
