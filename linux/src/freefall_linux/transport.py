"""The WebSocket to the brain, and an in-memory pair for tests
(port of clients/core/src/transport.rs).

Plain `ws://` to a brain on this machine only (127.0.0.1, ::1 or localhost).
The socket is opened here, to an address checked to be loopback, and handed to
the WebSocket client, so no proxy or other resolution can send the session
anywhere else. A remote brain over `wss://` is a later, opt-in step.
"""

from __future__ import annotations

import ipaddress
import queue
import socket
from dataclasses import dataclass
from typing import Protocol, Union

from .protocol import SESSION_PATH


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Binary:
    data: bytes


@dataclass(frozen=True)
class Closed:
    """The connection ended: `why` says who closed it, with the code and reason."""

    why: str = "the connection closed"


Incoming = Union[Text, Binary, Closed]


class TransportError(RuntimeError):
    pass


class Transport(Protocol):
    def send_text(self, text: str) -> None: ...
    def send_binary(self, data: bytes) -> None: ...
    def recv(self, timeout: float) -> Incoming | None:
        """None when nothing arrived within `timeout` seconds."""
        ...


def loopback_addr(url: str) -> tuple[str, int, int]:
    """Parse `ws://HOST:PORT/v1/session` and refuse anything that is not
    loopback. Returns (ip, port, address family)."""
    if not url.startswith("ws://"):
        raise TransportError("only ws:// to a local brain is supported")
    rest = url[len("ws://") :]
    authority, slash, path = rest.partition("/")
    if slash + path != SESSION_PATH:
        raise TransportError(f"brain URL must end in {SESSION_PATH}")
    if "@" in authority:
        raise TransportError("no credentials in the brain URL")
    if authority.startswith("["):
        host, close, tail = authority[1:].partition("]")
        if not close or not tail.startswith(":"):
            raise TransportError("bad brain address: needs [host]:port")
        port_text = tail[1:]
    else:
        host, colon, port_text = authority.rpartition(":")
        if not colon or ":" in host:
            raise TransportError("bad brain address: needs host:port")
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        raise TransportError("bad brain address: bad port")
    port = int(port_text)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise TransportError(f"bad brain address: {e}") from None
    if not infos:
        raise TransportError("bad brain address")
    if not all(ipaddress.ip_address(info[4][0].split("%")[0]).is_loopback for info in infos):
        raise TransportError("the brain must be on this machine (loopback)")
    family, _, _, _, sockaddr = infos[0]
    return sockaddr[0], port, family


def _close_reason(e) -> str:
    """Who closed the WebSocket, with the code and reason when there is one."""
    if e.rcvd is not None:
        why = f"brain closed the session (code {e.rcvd.code}{': ' + e.rcvd.reason if e.rcvd.reason else ''})"
    elif e.sent is not None:
        why = f"this client closed the session (code {e.sent.code}{': ' + e.sent.reason if e.sent.reason else ''})"
    else:
        why = "the connection to the brain was lost"
    cause = e.__cause__ or e.__context__
    return f"{why}: {cause}" if cause is not None and str(cause) else why


class WsTransport:
    def __init__(self, ws) -> None:
        self._ws = ws

    @classmethod
    def connect(cls, url: str, timeout: float) -> WsTransport:
        from websockets.sync.client import connect

        ip, port, family = loopback_addr(url)
        try:
            sock = socket.create_connection((ip, port), timeout=timeout)
        except OSError as e:
            raise TransportError(f"cannot reach the brain: {e}") from None
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # websockets keeps the timeout of a socket it is handed, and its reader
        # thread would end the session after that long without a message, as
        # while a model plans. `open_timeout` bounds the handshake instead.
        sock.settimeout(None)
        try:
            # max_size=None: the brain's messages are small, but a refusal of
            # a large one would end the session for no good reason.
            ws = connect(url, sock=sock, open_timeout=timeout, max_size=None, compression=None)
        except Exception as e:  # noqa: BLE001 - any handshake failure is the same to the user
            sock.close()
            raise TransportError(f"handshake failed: {e}") from None
        return cls(ws)

    def send_text(self, text: str) -> None:
        try:
            self._ws.send(text)
        except Exception as e:  # noqa: BLE001
            raise TransportError(str(e)) from None

    def send_binary(self, data: bytes) -> None:
        try:
            self._ws.send(data)
        except Exception as e:  # noqa: BLE001
            raise TransportError(str(e)) from None

    def recv(self, timeout: float) -> Incoming | None:
        from websockets.exceptions import ConnectionClosed

        try:
            msg = self._ws.recv(timeout=max(timeout, 0.001))
        except TimeoutError:
            return None
        except ConnectionClosed as e:
            return Closed(_close_reason(e))
        return Text(msg) if isinstance(msg, str) else Binary(bytes(msg))

    def close(self) -> None:
        self._ws.close()


class MemTransport:
    """One end of an in-memory connection."""

    def __init__(self, tx: queue.Queue, rx: queue.Queue) -> None:
        self._tx = tx
        self._rx = rx

    def send_text(self, text: str) -> None:
        self._tx.put(Text(text))

    def send_binary(self, data: bytes) -> None:
        self._tx.put(Binary(bytes(data)))

    def recv(self, timeout: float) -> Incoming | None:
        try:
            return self._rx.get(timeout=max(timeout, 0)) if timeout > 0 else self._rx.get_nowait()
        except queue.Empty:
            return None


def mem_pair() -> tuple[MemTransport, MemTransport]:
    """(client end, brain end)."""
    a: queue.Queue = queue.Queue()
    b: queue.Queue = queue.Queue()
    return MemTransport(a, b), MemTransport(b, a)
