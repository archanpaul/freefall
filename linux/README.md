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
| X11 backends: windows, capture, XTest, XInput2 (Esc twice) | next |
| AT-SPI backends over D-Bus | next |
| Xephyr / Xvfb end-to-end test | next |
| Wayland: ScreenCast, RemoteDesktop, GlobalShortcuts portals | later |

On a Wayland session (Fedora Workstation's default) the real backends are
refused with a pointer to a nested X server.

## Fedora setup

```bash
sudo dnf install xorg-x11-server-Xephyr xorg-x11-server-Xvfb dbus-daemon
make -C linux deps     # checks everything, prints the dnf line for what is missing
```

`dbus-daemon` provides `dbus-run-session`: the tests start a throwaway session
bus with it, so their accessibility bus and test apps never join your desktop's
real bus. Your desktop keeps using dbus-broker.

The client and the brain both use Python 3.12 (`uv`). Fedora's default
`python3` is newer than the pinned wheels target.

## Run and test

```bash
make -C linux venv          # linux/.venv
make -C linux test          # unit and session tests, offline, fakes only
make -C linux spec          # payloads against the protocol schema
make -C linux brain-venv    # the brain in ../.venv, for the next two
make -C linux fake-brain    # the real brain with a scripted model, no key; prints PORT n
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
tests/                                ports of the Rust tests, plus schema validation
scripts/fake_brain.py                 the real brain with the scripted fake model
scripts/fedora-deps.sh                Fedora package check
```
