"""Freefall client for Linux, in Python.

A standalone client of the Freefall brain: it speaks protocol v1
(`protocol/freefall-protocol.v1.json`) over a loopback WebSocket and imports
nothing from the brain package or the Rust clients. The rules follow the Rust
client (`clients/core`, `clients/linux`) one for one:

- Dry-run is the default: plan every event, post nothing. Guide mode never acts.
- Full-screen capture is the default; Private mode binds one app instance (pid
  plus start time) and fails closed.
- Accessibility reads only the bound target; password fields are never read.
- Esc twice stops everything; a client without UI denies every confirmation.
"""

__version__ = "0.1.0"
CLIENT_NAME = f"freefall-linux-py/{'.'.join(__version__.split('.')[:2])}"
