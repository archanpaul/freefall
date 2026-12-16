"""A fake xdg-desktop-portal for the tests, on the test's own session bus.
It answers as GNOME does, without dialogs.

    python fake_portal.py [--window | --monitor] [--behave WORD ...]

With --window or --monitor, Start opens a real screencast of the headless
Mutter on the same bus (its own API needs no dialog) and hands out the test's
PipeWire. Without, the stream is made up. `--behave`:

    no-app      Register fails: no such .desktop file
    no-keys     the stop shortcut is bound to no keys
    cancel      the user cancels the share dialog
    silent      the share dialog is never answered
    no-type     the stream does not say what it is
    no-cursor   an embedded cursor is refused

Prints READY, then one line per call. Reads commands on stdin: `activate` (the
stop shortcut), `forge` (the same signal from another connection) and `close`
(the user ends the share).
"""

from __future__ import annotations

import argparse
import os
import select
import socket
import sys
import tempfile

from jeepney import (
    DBusAddress,
    HeaderFields,
    MatchRule,
    message_bus,
    new_error,
    new_method_call,
    new_method_return,
    new_signal,
)
from jeepney.io.blocking import Proxy, open_dbus_connection

NAME = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SC, GS = "org.freedesktop.portal.ScreenCast", "org.freedesktop.portal.GlobalShortcuts"
MUTTER = "org.gnome.Mutter.ScreenCast"
MONITOR, WINDOW = 1, 2


def mutter_cast(conn, window: bool) -> int:
    """A screencast of the focused window or the screen; its PipeWire node."""

    def call(path, iface, method, sig=None, body=()):
        r = conn.send_and_get_reply(new_method_call(DBusAddress(path, MUTTER, iface), method, sig, body), timeout=10)
        if r.header.message_type.name == "error":
            raise RuntimeError(f"{method}: {r.body}")
        return r.body

    (session,) = call("/org/gnome/Mutter/ScreenCast", MUTTER, "CreateSession", "a{sv}", ({},))
    cursor = {"cursor-mode": ("u", 1)}
    if window:
        (stream,) = call(session, MUTTER + ".Session", "RecordWindow", "a{sv}", (cursor,))
    else:
        (stream,) = call(session, MUTTER + ".Session", "RecordMonitor", "sa{sv}", ("", cursor))
    rule = MatchRule(type="signal", interface=MUTTER + ".Stream", member="PipeWireStreamAdded", path=stream)
    Proxy(message_bus, conn).AddMatch(rule)
    with conn.filter(rule) as added:
        call(session, MUTTER + ".Session", "Start")
        return conn.recv_until_filtered(added, timeout=10).body[0]


class Portal:
    def __init__(self, a) -> None:
        self.a = a
        self.conn = open_dbus_connection("SESSION", enable_fds=True)
        self.cast_conn = None
        self.registered: set[str] = set()
        self.sessions: dict[str, tuple[str, str]] = {}  # handle -> (interface, client)
        Proxy(message_bus, self.conn).RequestName(NAME)

    def signal(self, path, iface, member, sig, body, to):
        msg = new_signal(DBusAddress(path, interface=iface), member, sig, body)
        msg.header.fields[HeaderFields.destination] = to
        self.conn.send(msg)

    def handle(self, msg) -> None:
        f = msg.header.fields
        iface, method, sender = f.get(HeaderFields.interface), f.get(HeaderFields.member), f[HeaderFields.sender]
        short = iface.rsplit(".", 1)[-1]
        print(f"{short}.{method}", flush=True)
        behave = self.a.behave

        def error(text):
            self.conn.send(new_error(msg, "org.freedesktop.portal.Error.Failed", "s", (text,)))

        def respond(options, code, results):
            path = f"{PATH}/request/{sender[1:].replace('.', '_')}/{options['handle_token'][1]}"
            self.conn.send(new_method_return(msg, "o", (path,)))
            if code is not None:
                self.signal(path, "org.freedesktop.portal.Request", "Response", "ua{sv}", (code, results), sender)

        if method == "Register":
            if "no-app" in behave:
                return error("Could not register app ID: App info not found")
            self.registered.add(sender)
            self.conn.send(new_method_return(msg))
        elif method == "CreateSession":
            if iface == GS and sender not in self.registered:
                return error("An app id is required")
            (o,) = msg.body
            handle = f"{PATH}/session/{sender[1:].replace('.', '_')}/{o['session_handle_token'][1]}"
            self.sessions[handle] = (iface, sender)
            respond(o, 0, {"session_handle": ("s", handle)})
        elif method == "BindShortcuts":
            _, shortcuts, _, o = msg.body
            keys = "" if "no-keys" in behave else "Press <Super>Escape"  # as GNOME 51 words it
            bound = [(sid, {"trigger_description": ("s", keys)}) for sid, _ in shortcuts]
            respond(o, 0, {"shortcuts": ("a(sa{sv})", bound)})
        elif method == "SelectSources":
            _, o = msg.body
            if "no-cursor" in behave and "cursor_mode" in o:
                return error("Unavailable cursor mode")
            self.types = o["types"][1]
            respond(o, 0, {})
        elif method == "Start":
            o = msg.body[2]
            if "cancel" in behave:
                return respond(o, 1, {})
            if "silent" in behave:
                return respond(o, None, {})
            node, kind = 7, self.types
            if self.a.window or self.a.monitor:
                kind = WINDOW if self.a.window else MONITOR
                self.cast_conn = open_dbus_connection("SESSION")
                node = mutter_cast(self.cast_conn, self.a.window)
            props = {} if "no-type" in behave else {"source_type": ("u", kind)}
            if kind == MONITOR:
                props |= {"position": ("(ii)", (0, 0)), "size": ("(ii)", (1280, 800))}
            respond(o, 0, {"streams": ("a(ua{sv})", [(node, props)])})
        elif method == "OpenPipeWireRemote":
            if self.cast_conn is not None:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], "pipewire-0"))
                    self.conn.send(new_method_return(msg, "h", (s,)))
            else:
                with tempfile.TemporaryFile() as t:
                    self.conn.send(new_method_return(msg, "h", (t,)))
        else:  # Session.Close, Request.Close
            self.conn.send(new_method_return(msg))

    def command(self, line: str) -> None:
        for handle, (iface, client) in self.sessions.items():
            if iface == GS and line in ("activate", "forge"):
                body = (handle, "freefall-stop", 1, {})
                if line == "activate":
                    self.signal(PATH, GS, "Activated", "osta{sv}", body, client)
                else:
                    other = open_dbus_connection("SESSION")
                    msg = new_signal(DBusAddress(PATH, interface=GS), "Activated", "osta{sv}", body)
                    msg.header.fields[HeaderFields.destination] = client
                    other.send(msg)
            elif iface == SC and line == "close":
                self.signal(handle, "org.freedesktop.portal.Session", "Closed", None, (), client)

    def run(self) -> None:
        print("READY", flush=True)
        while True:
            try:
                msg = self.conn.receive(timeout=0.05)
                if msg.header.message_type.name == "method_call":
                    self.handle(msg)
            except TimeoutError:
                pass
            if select.select([sys.stdin], [], [], 0)[0]:
                line = sys.stdin.readline()
                if not line:
                    return
                self.command(line.strip())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", action="store_true")
    ap.add_argument("--monitor", action="store_true")
    ap.add_argument("--behave", nargs="*", default=[])
    Portal(ap.parse_args()).run()
