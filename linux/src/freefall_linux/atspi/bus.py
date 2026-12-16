"""The AT-SPI bus over jeepney (port of atspi_dbus.rs): the registry's
applications, the pid behind each connection, and per-object Accessible,
Component, Text, Action and EditableText calls. The walk rules live in `walk`."""

from __future__ import annotations

from jeepney import DBusAddress, MessageType, Properties, new_method_call
from jeepney.io.blocking import DBusConnection, open_dbus_connection

from .walk import NodeInfo, ObjRef, SourceTimeout

REGISTRY = "org.a11y.atspi.Registry"
ROOT = "/org/a11y/atspi/accessible/root"
ACCESSIBLE = "org.a11y.atspi.Accessible"
COMPONENT = "org.a11y.atspi.Component"
TEXT = "org.a11y.atspi.Text"
EDITABLE = "org.a11y.atspi.EditableText"
ACTION = "org.a11y.atspi.Action"
APPLICATION = "org.a11y.atspi.Application"
COORD_SCREEN = 0  # ATSPI_COORD_TYPE_SCREEN
# ATSPI_COORD_TYPE_WINDOW: on Wayland an app does not know where its windows
# are, and GTK 4 reports every element at 0,0 in screen coordinates.
COORD_WINDOW = 1
CALL_TIMEOUT = 1.5  # a busy application must not stall the client


class AtspiError(RuntimeError):
    pass


class AtspiTimeout(AtspiError, SourceTimeout):
    """No answer in time: the application hangs. The walk stops on it."""


def insert_length(toolkit: str, text: str) -> int:
    """`InsertText`'s length argument. GTK, and everything else that goes
    through ATK, reads it as UTF-8 bytes and cuts the text there; Qt resizes
    the string to it, in UTF-16 units."""
    if toolkit.strip().lower().startswith("qt"):
        return len(text.encode("utf-16-le")) // 2
    return len(text.encode())


def _reply(conn: DBusConnection, msg) -> tuple:
    try:
        r = conn.send_and_get_reply(msg, timeout=CALL_TIMEOUT)
    except TimeoutError:
        raise AtspiTimeout("at-spi: the application does not answer") from None
    except Exception as e:  # noqa: BLE001 - a closed connection
        raise AtspiError(f"at-spi: {e}") from None
    if r.header.message_type == MessageType.error:
        raise AtspiError(f"at-spi: {r.header.fields.get(4, 'error')} {r.body}")
    return r.body


def _addr(dest: str, path: str, iface: str) -> DBusAddress:
    return DBusAddress(path, bus_name=dest, interface=iface)


class DbusSource:
    """Connect to the accessibility bus (its address comes from the session
    bus), turning toolkit accessibility on for apps that wait for it. Used only
    for Private mode: full-screen sessions never connect, so they never switch
    it on."""

    def __init__(self, conn: DBusConnection, coords: int = COORD_SCREEN) -> None:
        self.conn = conn
        self.coords = coords

    @classmethod
    def connect(cls, coords: int = COORD_SCREEN) -> DbusSource:
        try:
            session = open_dbus_connection("SESSION")
        except Exception as e:  # noqa: BLE001
            raise AtspiError(f"at-spi: no session bus: {e}") from None
        try:
            bus = _addr("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status")
            # IsEnabled = true: GTK4 and Qt only expose their trees once an
            # assistive technology is announced. Best effort.
            try:
                _reply(session, Properties(bus).set("IsEnabled", "b", True))
            except AtspiError:
                pass
            (address,) = _reply(
                session, new_method_call(_addr("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus"), "GetAddress")
            )
        finally:
            session.close()
        try:
            return cls(open_dbus_connection(address), coords)
        except Exception as e:  # noqa: BLE001
            raise AtspiError(f"at-spi: cannot open the accessibility bus: {e}") from None

    def close(self) -> None:
        self.conn.close()

    def call(self, dest: str, path: str, iface: str, method: str, sig: str | None = None, body: tuple = ()) -> tuple:
        return _reply(self.conn, new_method_call(_addr(dest, path, iface), method, sig, body))

    def prop(self, dest: str, path: str, iface: str, name: str):
        (variant,) = _reply(self.conn, Properties(_addr(dest, path, iface)).get(name))
        return variant[1]

    def app_names(self) -> list[tuple[int, str]]:
        """Application names for `--private`, with each application's pid."""
        out = []
        try:
            apps = self.apps()
        except AtspiError:
            return out
        for app in apps:
            pid = self.pid(app.bus)
            try:
                name = self.prop(app.bus, app.path, ACCESSIBLE, "Name")
            except AtspiError:
                continue
            if pid is not None:
                out.append((pid, name))
        return out

    # The walk's Source.

    def apps(self) -> list[ObjRef]:
        (kids,) = self.call(REGISTRY, ROOT, ACCESSIBLE, "GetChildren")
        return [ObjRef(b, p) for b, p in kids]

    def pid(self, bus: str) -> int | None:
        try:
            (pid,) = self.call(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetConnectionUnixProcessID",
                "s",
                (bus,),
            )
            return int(pid)
        except AtspiError:
            return None

    def info(self, o: ObjRef) -> NodeInfo:
        b, p = o.bus, o.path
        (interfaces,) = self.call(b, p, ACCESSIBLE, "GetInterfaces")
        extents = None
        if COMPONENT in interfaces:
            try:
                extents = tuple(self.call(b, p, COMPONENT, "GetExtents", "u", (self.coords,))[0])
            except AtspiTimeout:
                raise
            except AtspiError:
                extents = None

        def text_prop(name: str) -> str:
            try:
                return self.prop(b, p, ACCESSIBLE, name)
            except AtspiTimeout:
                raise
            except AtspiError:
                return ""

        return NodeInfo(
            role=self.call(b, p, ACCESSIBLE, "GetRole")[0],
            role_name=self.call(b, p, ACCESSIBLE, "GetRoleName")[0],
            name=text_prop("Name"),
            description=text_prop("Description"),
            states=list(self.call(b, p, ACCESSIBLE, "GetState")[0]),
            interfaces=list(interfaces),
            extents=extents,
        )

    def children(self, o: ObjRef) -> list[ObjRef]:
        (kids,) = self.call(o.bus, o.path, ACCESSIBLE, "GetChildren")
        return [ObjRef(b, p) for b, p in kids]

    def text(self, o: ObjRef, max_chars: int) -> str | None:
        try:
            return self.call(o.bus, o.path, TEXT, "GetText", "ii", (0, max_chars))[0]
        except AtspiTimeout:
            raise
        except AtspiError:
            return None

    def do_action(self, o: ObjRef, preferred: tuple[str, ...]) -> None:
        (actions,) = self.call(o.bus, o.path, ACTION, "GetActions")
        if not actions:
            raise AtspiError("bad_command: the element has no action")
        index = {a[0].lower(): i for i, a in reversed(list(enumerate(actions)))}
        # Only a known press-like action: the first action of an unknown element
        # could do anything (delete, expand, open a menu).
        found = next((index[p] for p in preferred if p in index), None)
        if found is None:
            raise AtspiError(
                "bad_command: the element has no press action (click, press, activate, toggle, jump or open)"
            )
        if not self.call(o.bus, o.path, ACTION, "DoAction", "i", (found,))[0]:
            raise AtspiError("bad_command: the action was refused")

    def grab_focus(self, o: ObjRef) -> None:
        if not self.call(o.bus, o.path, COMPONENT, "GrabFocus")[0]:
            raise AtspiError("bad_command: focus was refused")

    def insert_text(self, o: ObjRef, text: str) -> None:
        try:
            caret = int(self.prop(o.bus, o.path, TEXT, "CaretOffset"))
        except AtspiError:
            caret = -1
        if caret < 0:
            try:
                caret = int(self.prop(o.bus, o.path, TEXT, "CharacterCount"))
            except AtspiError:
                caret = 0
        try:
            toolkit = str(self.prop(o.bus, ROOT, APPLICATION, "ToolkitName"))
        except AtspiError:
            toolkit = ""
        length = insert_length(toolkit, text)
        if not self.call(o.bus, o.path, EDITABLE, "InsertText", "isi", (caret, text, length))[0]:
            raise AtspiError("bad_command: the field refused the text")
