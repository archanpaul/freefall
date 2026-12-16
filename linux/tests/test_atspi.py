"""The AT-SPI walk and accessibility backend over a scripted bus (ports of
the tests in atspi.rs and ax.rs)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from freefall_linux import fakes
from freefall_linux.atspi import walk as W
from freefall_linux.atspi.bus import insert_length
from freefall_linux.atspi.ax import AtspiAx, NoAccessibility
from freefall_linux.backend import FOCUS, PRESS, Insert
from freefall_linux.privacy import AxNode, TargetBinding, element_table

ROOT = "/org/a11y/atspi/accessible/root"


def obj(bus, path):
    return W.ObjRef(bus, path)


def showing():
    return [(1 << W.ENABLED) | (1 << W.SENSITIVE) | (1 << W.SHOWING) | (1 << W.VISIBLE), 0]


@dataclass
class FakeBus:
    pids: dict = field(default_factory=dict)
    nodes: dict = field(default_factory=dict)
    text_reads: list = field(default_factory=list)
    info_reads: list = field(default_factory=list)
    acted: list = field(default_factory=list)

    def add(self, o, role_name, role, name, ext, kids, text=None):
        interfaces = ["org.a11y.atspi.Accessible", "org.a11y.atspi.Component"]
        if text is not None:
            interfaces += ["org.a11y.atspi.Text", "org.a11y.atspi.EditableText"]
        states = [0, 0] if role_name == "application" else showing()
        if text is not None:
            states[0] |= 1 << W.EDITABLE
        info = W.NodeInfo(role, role_name, name, "", states, interfaces, ext)
        self.nodes[o] = (info, kids, text)

    def apps(self):
        return sorted((obj(b, ROOT) for b in self.pids if obj(b, ROOT) in self.nodes), key=lambda o: o.bus)

    def pid(self, bus):
        return self.pids.get(bus)

    def info(self, o):
        self.info_reads.append(o)
        if o not in self.nodes:
            raise RuntimeError("gone")
        return self.nodes[o][0]

    def children(self, o):
        return list(self.nodes[o][1])

    def text(self, o, max_chars):
        self.text_reads.append(o)
        return self.nodes[o][2]

    def do_action(self, o, preferred):
        self.acted.append(("press", o))

    def grab_focus(self, o):
        self.acted.append(("focus", o))

    def insert_text(self, o, text):
        self.acted.append((f"insert {text}", o))


def fixture() -> FakeBus:
    """Target app :1.5 (pid 10): window > [Name entry, password, Go button,
    hidden panel > secret button, a plug embedded from the other app, a plug
    on the target's second connection :1.7]. Other app :1.9 (pid 20): one button."""
    b = FakeBus(pids={":1.5": 10, ":1.7": 10, ":1.9": 20})
    b.add(obj(":1.5", ROOT), "application", 75, "gtk_fixture", (0, 0, 0, 0), [obj(":1.5", "/w")])
    kids = ["/name", "/pw", "/go", "/hidden"]
    b.add(
        obj(":1.5", "/w"),
        "frame",
        23,
        "Freefall Fixture",
        (100, 100, 400, 300),
        [obj(":1.5", k) for k in kids] + [obj(":1.9", "/b"), obj(":1.7", "/plug")],
    )
    b.add(obj(":1.7", "/plug"), "push button", 43, "Plug", (110, 210, 80, 30), [])
    b.add(obj(":1.5", "/name"), "text", 61, "Name", (110, 110, 200, 24), [], "Ada")
    b.add(
        obj(":1.5", "/pw"),
        "password text",
        W.ROLE_PASSWORD_TEXT,
        "Password",
        (110, 140, 200, 24),
        [obj(":1.5", "/pw/inner")],
        "hunter2",
    )
    b.add(obj(":1.5", "/pw/inner"), "label", 29, "inner", (110, 140, 10, 10), [])
    b.add(obj(":1.5", "/go"), "push button", 43, "Go", (110, 170, 80, 30), [])
    b.add(obj(":1.5", "/hidden"), "panel", 39, "Hidden", (0, 0, 10, 10), [obj(":1.5", "/secret")])
    b.nodes[obj(":1.5", "/hidden")][0].states = [1 << W.ENABLED, 0]
    b.add(obj(":1.5", "/secret"), "push button", 43, "Secret", (0, 0, 10, 10), [])
    b.add(obj(":1.9", ROOT), "application", 75, "other", (0, 0, 0, 0), [obj(":1.9", "/b")])
    b.add(obj(":1.9", "/b"), "push button", 43, "Other app", (0, 0, 50, 20), [])
    return b


TARGET = TargetBinding(10, 7)
PROBE = fakes.FakeProbe({10: 7, 20: 9})


def test_a_terminal_is_not_a_text_field_and_roles_map():
    assert W.role("terminal") == ("terminal", False)
    assert W.role("entry") == ("field", False)
    assert W.role("spin button") == ("slider", False)
    assert W.role("unknown thing") == ("group", False)
    assert W.role("password text") == ("field", True)


def test_walks_only_the_target_and_never_reads_password_text():
    bus = fixture()
    # The frame shows global [100,100,400,300] at 800x600 (scale 2).
    roots, listed = W.read_tree(bus, TARGET, PROBE, (100.0, 100.0, 400.0, 300.0), (800, 600))
    assert all(o.bus != ":1.9" for o in bus.info_reads), "the other app is never read, even embedded"
    assert obj(":1.7", "/plug") in bus.info_reads, "the target's own second connection is read"
    assert bus.text_reads == [obj(":1.5", "/name")], "password text is never read"
    assert obj(":1.5", "/pw/inner") not in bus.info_reads, "nothing under a password field is walked"
    assert obj(":1.5", "/secret") not in bus.info_reads, "hidden subtrees are skipped"
    table, _ = element_table(roots, TARGET, (800, 600))
    rows = [(e["role"], e["title"], e.get("value"), [e["x"], e["y"], e["w"], e["h"]]) for e in table]
    assert rows == [
        ("field", "Name", "Ada", [20, 20, 400, 48]),
        ("button", "Go", None, [20, 140, 160, 60]),
        ("button", "Plug", None, [20, 220, 160, 60]),
    ]
    go = W.find(listed, {"role": "button", "title": "Go", "x": 20, "y": 140, "w": 160, "h": 60})
    assert go.obj == obj(":1.5", "/go")
    assert W.find(listed, {"role": "field", "title": "Password", "x": 20, "y": 80, "w": 400, "h": 48}) is None
    assert "hunter2" not in repr(roots) + repr(table)
    # A reused pid (another start time) reads nothing at all.
    bus = fixture()
    roots, listed = W.read_tree(bus, TargetBinding(10, 99), PROBE, (0.0, 0.0, 10.0, 10.0), (10, 10))
    assert roots == [] and listed == [] and bus.info_reads == []


def test_read_only_text_is_not_a_field():
    b = fixture()
    b.nodes[obj(":1.5", "/name")][0].states = showing()
    roots, _ = W.read_tree(b, TARGET, PROBE, (100, 100, 400, 300), (400, 300))
    (name,) = [n for n in roots[0].children[0].children if n.title == "Name"]
    assert (name.role, name.value) == ("text", "Ada")


def test_protected_text_is_never_listed_even_with_a_translated_role_name():
    info = W.NodeInfo(role=W.ROLE_PASSWORD_TEXT, role_name="Passworttext")
    assert info.secure(), "the numeric role wins over a translated name"
    node = AxNode(role="window", owner=TARGET, rect=(0, 0, 300, 200))
    node.children = [AxNode(role="field", title="Password", secure=True, owner=TARGET, rect=(0, 30, 100, 20))]
    table, _ = element_table([node], TARGET, (300, 200))
    assert all(e.get("title") != "Password" for e in table)


def test_states_and_mapping():
    assert W.has_state(showing(), W.SHOWING)
    assert not W.has_state([0, 0], W.ENABLED)
    assert not W.has_state([], W.ENABLED)
    assert W.has_state([0, 1], 32)
    assert W.to_frame((150, 150, 10, 10), (100.0, 100.0, 200.0, 200.0), (400, 400)) == (100, 100, 20, 20)


def test_acts_on_the_listed_object_and_refuses_stale_ones():
    ax = AtspiAx(fixture(), fakes.FakeProbe({10: 7}))
    roots = ax.tree(TARGET, (100.0, 100.0, 400.0, 300.0), (400, 300))
    table, _ = element_table(roots, TARGET, (400, 300))
    go = next(e for e in table if e.get("title") == "Go")
    name = next(e for e in table if e.get("title") == "Name")
    assert ax.act(TARGET, go, PRESS) == "ax-press"
    assert ax.act(TARGET, name, FOCUS) == "ax-focus"
    assert ax.act(TARGET, name, Insert("hi")) == "ax-insert"
    assert ax.src.acted == [
        ("press", obj(":1.5", "/go")),
        ("focus", obj(":1.5", "/name")),
        ("insert hi", obj(":1.5", "/name")),
    ]
    with pytest.raises(RuntimeError, match="stale_target"):
        ax.act(TARGET, {**go, "x": go["x"] + 5}, PRESS)
    with pytest.raises(RuntimeError, match="stale_target"):
        ax.act(TargetBinding(20, 9), go, PRESS)
    pw = {"role": "field", "title": "Password", "x": 10, "y": 40, "w": 200, "h": 24}
    with pytest.raises(RuntimeError, match="stale_target"):
        ax.act(TARGET, pw, Insert("x"))
    with pytest.raises(RuntimeError, match="no_target_app"):
        NoAccessibility().act(TARGET, go, PRESS)
    assert NoAccessibility().tree(TARGET, (0, 0, 1, 1), (1, 1)) == []


def test_insert_length_is_what_each_toolkit_reads():
    text = "caf\u00e9 \U0001f600"
    assert insert_length("gtk", text) == len(text.encode()) == 10
    assert insert_length("", text) == 10, "ATK is the rule"
    assert insert_length("Qt", text) == 7, "UTF-16 units: the emoji is two"
    assert insert_length("gtk", "Ada") == insert_length("Qt", "Ada") == 3


def wide_tree(n: int) -> FakeBus:
    bus = FakeBus(pids={":1.5": TARGET.pid})
    kids = [obj(":1.5", f"/b{i}") for i in range(n)]
    bus.add(obj(":1.5", ROOT), "application", 75, "app", None, kids)
    for k in kids:
        bus.add(k, "push button", 43, k.path, (0, 0, 10, 10), [])
    return bus


def test_the_walk_stops_at_the_first_call_a_hung_app_does_not_answer():
    bus = wide_tree(200)
    answer = bus.info

    def info(o):
        n = answer(o)
        if o.path == "/b3":
            raise W.SourceTimeout
        return n

    bus.info = info
    roots, _ = W.read_tree(bus, TARGET, PROBE, (0.0, 0.0, 10.0, 10.0), (10, 10))
    assert [c.title for c in roots[0].children] == ["/b0", "/b1", "/b2"], "what was read is kept"
    assert len(bus.info_reads) == 5, "no further call waits for the hung app"


def test_the_walk_has_a_time_budget():
    bus = wide_tree(200)
    now = iter(i * 0.5 for i in range(1000))
    W.read_tree(bus, TARGET, PROBE, (0.0, 0.0, 10.0, 10.0), (10, 10), clock=lambda: next(now))
    assert len(bus.info_reads) < 10
