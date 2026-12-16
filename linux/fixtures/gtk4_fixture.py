"""GTK 4 fixture app for the Wayland end-to-end test.

    python3 gtk4_fixture.py STATUS_FILE [--name NAME] [--busy]

One window with a "Press me" button and a counter. GTK 4 reports element
positions differently from GTK 3 (see wayland/portal.py). `--busy` redraws on
every frame, for the frame-rate cap."""

import argparse
import json
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("status")
p.add_argument("--name", default="freefall-fixture4")
p.add_argument("--busy", action="store_true")
a = p.parse_args()
GLib.set_prgname(a.name)
state = {"pid": os.getpid(), "pressed": 0}


def save():
    tmp = a.status + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, a.status)


def activate(app):
    win = Gtk.ApplicationWindow(application=app, title="Fixture 4", default_width=400, default_height=300)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=16, margin_start=16, margin_end=16)
    css = Gtk.CssProvider()
    css.load_from_string("button.mark { background: #20c050; border: none; }")
    Gtk.StyleContext.add_provider_for_display(win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    button, counter = Gtk.Button(label="Press me"), Gtk.Label(label="Pressed 0")
    button.add_css_class("mark")

    def pressed(_):
        state["pressed"] += 1
        counter.set_text(f"Pressed {state['pressed']}")
        save()

    button.connect("clicked", pressed)
    box.append(button)
    box.append(counter)
    if a.busy:
        n = [0]

        def tick(*_):
            n[0] += 1
            counter.set_text(str(n[0]) * 20)
            return True

        win.add_tick_callback(tick)
    win.set_child(box)
    win.present()
    GLib.timeout_add(300, lambda: save() or False)


app = Gtk.Application(application_id="ai.freefall.fixture4")
app.connect("activate", activate)
app.run([])
