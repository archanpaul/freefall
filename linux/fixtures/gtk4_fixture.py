"""GTK 4 fixture app for the Wayland end-to-end test.

    python3 gtk4_fixture.py STATUS_FILE [--name NAME] [--busy] [--form] [--size W H]

One window with a "Press me" button and a counter. GTK 4 reports element
positions differently from GTK 3 (see wayland/portal.py). `--busy` redraws on
every frame, for the frame-rate cap. `--form` adds one of each control, with
secrets in three kinds of hidden field. The secrets are never written out."""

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
p.add_argument("--form", action="store_true")
p.add_argument("--size", nargs=2, type=int, default=[400, 300])
a = p.parse_args()
GLib.set_prgname(a.name)
state = {"pid": os.getpid(), "pressed": 0}
SECRET = "hunter2-not-for-the-model"


def save():
    tmp = a.status + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, a.status)


def activate(app):
    win = Gtk.ApplicationWindow(application=app, title="Fixture 4", default_width=a.size[0], default_height=a.size[1])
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
    if a.form:
        doc, name = Gtk.TextView(height_request=60), Gtk.Entry()
        for key, buffer in (("document", doc.get_buffer()), ("entry", name.get_buffer())):

            def changed(b, *_, key=key):
                state[key] = b.get_property("text")
                save()

            buffer.connect("notify::text", changed)
        password, hidden, purpose = Gtk.PasswordEntry(show_peek_icon=True), Gtk.Entry(), Gtk.Entry()
        hidden.set_visibility(False)
        purpose.set_visibility(False)
        purpose.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        for w in (password, hidden, purpose):
            w.set_text(SECRET)
        controls = [doc, name, Gtk.SearchEntry(), password, hidden, purpose]
        controls += [Gtk.CheckButton(label="Check"), Gtk.Switch(), Gtk.SpinButton.new_with_range(0, 9, 1)]
        controls += [Gtk.DropDown.new_from_strings(["One", "Two"]), Gtk.LinkButton(uri="https://example.com")]
        controls += [Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 9, 1)]
        for w in controls:
            box.append(w)
        box.append(Gtk.TextView(buffer=doc.get_buffer(), editable=False, height_request=30))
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
