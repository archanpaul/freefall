#!/usr/bin/env bash
# A playground: a Xephyr window with the two GTK fixtures and the AT-SPI bus,
# on a throwaway session bus (dbus-broker), and a shell pointed at it. Run the fake brain
# (make -C clients/linux-py fake-brain) in another terminal, then in this shell:
#
#   clients/linux-py/.venv/bin/freefall-linux --brain ws://127.0.0.1:PORT/v1/session \
#     --mode background --private freefall-fixture --text "show me a dry run"
#
# Exit the shell to close everything.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
LINUX=$(cd "$HERE/.." && pwd)
ROOT=$(cd "$LINUX/../.." && pwd)
FIXTURE_PYTHON=${FIXTURE_PYTHON:-/usr/bin/python3}

. "$HERE/xserver.sh"

mkdir -p "$ROOT/.scratch"
SCRATCH=$(mktemp -d "$ROOT/.scratch/linux-py-xephyr.XXXXXXXX")
PIDS=()
cleanup() {
  for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
  for p in "${PIDS[@]}"; do wait "$p" 2>/dev/null || true; done
  rm -rf -- "$SCRATCH"
}
trap cleanup EXIT

start_private_bus "$SCRATCH"
PIDS+=("$BUS_PID")
FREEFALL_XSERVER=${FREEFALL_XSERVER:-xephyr} start_xserver "$SCRATCH"
PIDS+=("$XSERVER_PID")
start_atspi "$SCRATCH"
PIDS+=("$ATSPI_PID" "$REGISTRYD_PID")
"$FIXTURE_PYTHON" "$LINUX/fixtures/gtk_fixture.py" "$SCRATCH/target.json" --name freefall-fixture --color '#2050c0' --at 100 100 >/dev/null 2>&1 &
PIDS+=($!)
"$FIXTURE_PYTHON" "$LINUX/fixtures/gtk_fixture.py" "$SCRATCH/other.json" --name freefall-other --color '#e02020' --at 300 200 >/dev/null 2>&1 &
PIDS+=($!)

echo "Shell on $DISPLAY with a private session bus. Fixture state: $SCRATCH/target.json. Exit to close."
cd "$ROOT"
PS1='(freefall xephyr) \w \$ ' bash --norc -i || true
