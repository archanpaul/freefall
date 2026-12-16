"""The real WebSocket transport against a loopback server (no network)."""

from __future__ import annotations

import threading
import time

from websockets.sync.server import serve

from freefall_linux.protocol import SESSION_PATH
from freefall_linux.transport import Closed, Text, WsTransport


def server(handler):
    srv = serve(handler, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"ws://127.0.0.1:{srv.socket.getsockname()[1]}{SESSION_PATH}"


def test_a_quiet_brain_does_not_end_the_session():
    """The connect timeout must not outlive the handshake: a model may plan
    for longer than that without the brain sending anything."""

    def slow(ws):
        time.sleep(1.0)
        ws.send("planned")
        ws.recv()

    srv, url = server(slow)
    try:
        t = WsTransport.connect(url, 0.3)
        assert t.recv(3.0) == Text("planned")
        t.close()
    finally:
        srv.shutdown()


def test_the_close_code_and_reason_are_reported():
    srv, url = server(lambda ws: ws.close(1011, "model failed"))
    try:
        t = WsTransport.connect(url, 2.0)
        msg = t.recv(3.0)
        assert isinstance(msg, Closed)
        assert msg.why == "brain closed the session (code 1011: model failed)"
    finally:
        srv.shutdown()
