# Freefall Linux client (Python)

A standalone Python client of the Freefall brain for Linux, Fedora first. It
speaks protocol v1 (`../../protocol/freefall-protocol.v1.json`) to a brain on this
machine over a loopback WebSocket, and imports nothing from the brain package
(`freefall`) or the Rust clients (`../`). The Rust Linux client in
`../linux/` is separate and unchanged.

The rules follow the Rust client one for one, and its tests are ported here:

- Dry-run is the default: every event is planned, nothing is posted. Guide mode
  never acts: the client refuses every input line itself.
- Full-screen capture is the default. Private mode (`--private NAME`) binds one
  app instance (pid plus start time) and fails closed: no window, no frame; a
  frame from anything else, or a reused pid, stops capture for good.
- Accessibility reads only the bound target. Password fields and everything
  under them are never read.
- Background mode acts only on the target's elements, never the pointer. A click
  by position acts on the one listed control there, or is refused. Text with
  no field chosen goes into the window's only text field, if it has just one. Drive
  mode is refused: this headless client has no consent flow.
- On X11, Esc twice stops everything; on Wayland, a stop shortcut does (see below).
- The brain asks before risky actions, such as text with a line break (it may
  send a message). The client asks you in its terminal, and only `y` approves.
  No answer in time, or no terminal to ask in, declines.

## Status

| Part | State |
|---|---|
| Core: protocol, session, command lines, planning, safety, privacy, fakes | done, tested (`make test`) |
| Against the real brain with the fake model | done, tested (`FREEFALL_PYTHON=... make test`) |
| X11 backends: windows, capture, XTest, XInput2 (Esc twice) | done, tested (`make e2e`) |
| AT-SPI backends over D-Bus | done, tested (`make e2e`) |
| Xephyr / Xvfb end-to-end test | done (`make e2e`, `FREEFALL_XSERVER=xvfb make e2e`) |
| Wayland: frames, elements and the whole client on a headless GNOME compositor | done, tested (`make e2e-wayland`) |
| Wayland: GNOME's own dialogs | by hand, see the checklist below |
| Wayland: drive mode (RemoteDesktop portal) | later; the client refuses drive mode on X11 too |

## Wayland

Fedora Workstation's default. The client asks for a screen (or, in Private
mode, a window) through the desktop's own share dialog, on every run.

```bash
make -C clients/linux-py install-desktop   # once, for background mode; uninstall-desktop removes it
clients/linux-py/.venv/bin/freefall-linux --private gnome-text-editor --text "..."
```

- **Pick the right window.** Wayland does not say which app a window belongs
  to, so in Private mode the brain sees whichever window you pick. Elements
  still come only from the app you named. If the picked window matches none of
  its windows, the brain gets no elements to act on, and the client says so.
- **Stopping.** Apps can not see keys typed elsewhere, so there is no Esc
  twice, and your own typing or clicking does not pause the agent. Use the stop
  shortcut the client prints at the start, or "stop sharing" in the top bar.
- **Background mode needs the stop shortcut**, and GNOME only gives one to an
  app with a `.desktop` file. `install-desktop` writes that one file to
  `~/.local/share/applications`. Dry runs work without it.
- Frames come through `gst-launch-1.0` and its PipeWire plugin. When the window
  closes or the share ends, the run stops and no old frame is sent again.

Checked on GNOME 51 with GTK 3 and GTK 4 windows, at display scales 1, 1.25
and 2. Not checked: Qt apps, other desktops.

The automated test replaces the dialogs with a fake portal. By hand, after a
change to `wayland/calls.py`:

1. A dry run full screen, then one with `--private`, through the real dialogs.
2. Cancel the share dialog: the client says so and ends.
3. `install-desktop`, then `--mode background`: GNOME asks about the shortcut.
4. During a run, press the shortcut; in another, stop sharing. Both end it.

## Fedora setup

```bash
sudo dnf install xorg-x11-server-Xephyr xorg-x11-server-Xvfb
make -C clients/linux-py deps     # checks everything, prints the dnf line for what is missing
```

The end-to-end test runs on a throwaway session bus, so its accessibility bus
and test apps never join your desktop's real bus. On Fedora that bus is
dbus-broker, started by `systemd-socket-activate` with a config that lists no
services, so it never asks your systemd to start anything; the test starts
the AT-SPI registry itself for the same reason. Without a desktop session
(CI containers) it falls back to `dbus-daemon`.

Everything in the test runs on its own X server: Xephyr (a window titled
"Freefall test" on your desktop) or Xvfb. Toolkits are forced to X11
(`GDK_BACKEND=x11`): unsetting `WAYLAND_DISPLAY` alone is not enough, as
libwayland falls back to the default `wayland-0` socket. Don't type or click
in the Xephyr window during `make e2e`: real input there counts as the user
taking over.

The client and the brain both use Python 3.12 (`uv`). Fedora's default
`python3` is newer than the pinned wheels target.

## Run and test

```bash
make -C clients/linux-py venv          # clients/linux-py/.venv
make -C clients/linux-py test          # unit and session tests, offline, fakes only
make -C clients/linux-py spec          # payloads against the protocol schema
make -C clients/linux-py brain-venv    # the brain in ../../.venv, for the next two
make -C clients/linux-py fake-brain    # the real brain with a scripted model, no key; prints PORT n
make -C clients/linux-py e2e           # the real backends in Xephyr (headless: FREEFALL_XSERVER=xvfb)
make -C clients/linux-py e2e-wayland   # the Wayland backends on a headless compositor
make -C clients/linux-py xephyr        # a Xephyr playground with the fixtures and a shell on it
```

With the fake brain running, in another terminal:

```bash
clients/linux-py/.venv/bin/freefall-linux --fake --brain ws://127.0.0.1:PORT/v1/session --text "show me a dry run"
```

`--fake` uses the fake backends: nothing on this machine is captured or
touched. To include the real-brain tests in `make test`, set
`FREEFALL_PYTHON=$PWD/.venv/bin/python` (from the repository root).

## Layout

```
src/freefall_linux/
  protocol.py media.py transport.py   the wire: envelopes, media header, loopback WebSocket
  lines.py plan.py                    command lines and the events they plan
  safety.py privacy.py                Esc twice, takeover, mode gate; capture and AX rules
  session.py runner.py cli.py         one brain session, the run loop, `freefall-linux`
  backend.py fakes.py display.py      the OS seams, their fakes, X11 vs Wayland
  real.py                             the real backends for a run
  x11/                                X11: proc, target, windows, keysyms, input, monitor,
                                      pixels (pure rules) and server (xcffib)
  wayland/                            Wayland: portal (pure rules), calls (D-Bus), frames, capture
  atspi/                              AT-SPI: walk, ax (pure) and bus (jeepney)
tests/                                ports of the Rust tests, plus schema validation
scripts/fake_brain.py                 the real brain with the scripted fake model
scripts/fedora-deps.sh                Fedora package check
scripts/e2e.sh xephyr-session.sh      the end-to-end test and the playground
scripts/xserver.sh                    Xephyr or Xvfb, the throwaway bus, AT-SPI
scripts/e2e-wayland.sh wayland-session.sh  the Wayland test and its headless compositor
scripts/desktop-entry.sh              install-desktop and uninstall-desktop
tests/fake_portal.py                  the desktop portal without its dialogs
fixtures/gtk_fixture.py gtk4_fixture.py    the GTK apps the end-to-end tests drive
```
