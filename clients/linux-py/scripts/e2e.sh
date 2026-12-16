#!/usr/bin/env bash
# End-to-end test of the real X11 and AT-SPI backends: a nested X server
# (Xephyr on a desktop, Xvfb headless), a private session bus, at-spi2-core
# and two GTK fixture windows (the target, and another app stacked over it).
# Nothing on your real screen is captured or touched: the test owns its own
# display. Don't type or click in the Xephyr window while it runs: real
# input there counts as the user taking over.
#
# Fedora: sudo dnf install xorg-x11-server-Xephyr xorg-x11-server-Xvfb
#
# Set FREEFALL_PYTHON to a Python with the brain installed to also run the
# whole client against the brain with the scripted fake model.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
LINUX=$(cd "$HERE/.." && pwd)
ROOT=$(cd "$LINUX/../.." && pwd)
PY=${PY:-$LINUX/.venv/bin/python}
# The fixture needs PyGObject, which the distribution's Python has.
FIXTURE_PYTHON=${FIXTURE_PYTHON:-/usr/bin/python3}

# shellcheck source=xserver.sh
. "$HERE/xserver.sh"

mkdir -p "$ROOT/.scratch"
SCRATCH=$(mktemp -d "$ROOT/.scratch/linux-py-e2e.XXXXXXXX")
PIDS=()
cleanup() {
  local result=$?
  for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
  for p in "${PIDS[@]}"; do wait "$p" 2>/dev/null || true; done
  if [ "$result" -eq 0 ]; then rm -rf -- "$SCRATCH"; else printf 'e2e logs kept in %s\n' "$SCRATCH" >&2; fi
}
trap cleanup EXIT

start_private_bus "$SCRATCH"
PIDS+=("$BUS_PID")
start_xserver "$SCRATCH"
PIDS+=("$XSERVER_PID")
start_atspi "$SCRATCH"
PIDS+=("$ATSPI_PID" "$REGISTRYD_PID")

start_fixture() { # status name color x y
  rm -f "$1"
  "$FIXTURE_PYTHON" "$LINUX/fixtures/gtk_fixture.py" "$1" --name "$2" --color "$3" --at "$4" "$5" >"$1.log" 2>&1 &
  PIDS+=($!)
  for _ in $(seq 200); do
    [ -s "$1" ] && return 0
    sleep 0.05
  done
  echo "fixture $2 did not start:" >&2
  cat "$1.log" >&2
  exit 1
}

start_fixture "$SCRATCH/target.json" freefall-fixture '#2050c0' 100 100
start_fixture "$SCRATCH/other.json" freefall-other '#e02020' 300 200
sleep 0.5

export FREEFALL_LINUX_E2E=1 FREEFALL_E2E_SCRATCH="$SCRATCH"
export FREEFALL_FIXTURE_STATUS="$SCRATCH/target.json" FREEFALL_OTHER_STATUS="$SCRATCH/other.json"
cd "$LINUX"
"$PY" -m pytest -p no:cacheprovider tests/test_e2e_x11.py -v "$@"
