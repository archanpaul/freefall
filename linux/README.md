# Freefall Linux client (Python)

A standalone Python client of the Freefall brain for Linux, Fedora first. It
speaks protocol v1 (`../protocol/freefall-protocol.v1.json`) to a brain on this
machine over a loopback WebSocket, and imports nothing from the brain package
(`freefall`) or the Rust clients (`../clients/`). The Rust Linux client in
`../clients/linux/` is separate and unchanged.

The rules follow the Rust client one for one, and its tests are ported here:

- Dry-run is the default: every event is planned, nothing is posted. Guide mode
  never acts: the client refuses every input line itself.
- Full-screen capture is the default. Private mode (`--private NAME`) binds one
  app instance (pid plus start time) and fails closed: no window, no frame; a
  frame from anything else, or a reused pid, stops capture for good.
- Accessibility reads only the bound target. Password fields and everything
  under them are never read.
- Background mode acts only on the target's elements, never the pointer. Drive
  mode is refused: this headless client has no consent flow.
- Esc twice stops everything. With no UI, every confirmation is denied.

## Status

| Part | State |
|---|---|
| Core: protocol, session, command lines, planning, safety, privacy, fakes | done, tested (`make test`) |
| Against the real brain with the fake model | done, tested (`FREEFALL_PYTHON=... make test`) |
| X11 backends: windows, capture, XTest, XInput2 (Esc twice) | done, tested (`make e2e`) |
| AT-SPI backends over D-Bus | done, tested (`make e2e`) |
| Xephyr / Xvfb end-to-end test | done (`make e2e`, `FREEFALL_XSERVER=xvfb make e2e`) |
| Wayland: ScreenCast, RemoteDesktop, GlobalShortcuts portals | later |

On a Wayland session (Fedora Workstation's default) the real backends are
refused with a pointer to a nested X server.

## Fedora setup

```bash
sudo dnf install xorg-x11-server-Xephyr xorg-x11-server-Xvfb
make -C linux deps     # checks everything, prints the dnf line for what is missing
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
make -C linux venv          # linux/.venv
make -C linux test          # unit and session tests, offline, fakes only
make -C linux spec          # payloads against the protocol schema
make -C linux brain-venv    # the brain in ../.venv, for the next two
make -C linux fake-brain    # the real brain with a scripted model, no key; prints PORT n
make -C linux e2e           # the real backends in Xephyr (headless: FREEFALL_XSERVER=xvfb)
make -C linux xephyr        # a Xephyr playground with the fixtures and a shell on it
```

With the fake brain running, in another terminal:

```bash
linux/.venv/bin/freefall-linux --fake --brain ws://127.0.0.1:PORT/v1/session --text "show me a dry run"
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
  atspi/                              AT-SPI: walk, ax (pure) and bus (jeepney)
tests/                                ports of the Rust tests, plus schema validation
scripts/fake_brain.py                 the real brain with the scripted fake model
scripts/fedora-deps.sh                Fedora package check
scripts/e2e.sh xephyr-session.sh      the end-to-end test and the playground
scripts/xserver.sh                    Xephyr or Xvfb, the throwaway bus, AT-SPI
fixtures/gtk_fixture.py               the GTK app the end-to-end test drives
```
