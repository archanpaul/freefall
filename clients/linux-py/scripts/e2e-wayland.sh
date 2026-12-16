#!/usr/bin/env bash
# End-to-end test of the Wayland backends on a throwaway session bus: the
# portal calls against a fake portal, then real frames from a headless GNOME
# compositor (mutter) with GTK 3 and GTK 4 windows. Nothing on your real
# screen is captured or touched, and no dialog is shown.
#
#   FREEFALL_WAYLAND_E2E=portal  only the portal calls (no mutter or PipeWire)
#
# Set FREEFALL_PYTHON to a Python with the brain installed to also run the
# whole client against the brain with the scripted fake model.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
LINUX=$(cd "$HERE/.." && pwd)
ROOT=$(cd "$LINUX/../.." && pwd)
PY=${PY:-$LINUX/.venv/bin/python}

# shellcheck source=xserver.sh
. "$HERE/xserver.sh"
# shellcheck source=wayland-session.sh
. "$HERE/wayland-session.sh"

mkdir -p "$ROOT/.scratch"
SCRATCH=$(mktemp -d "$ROOT/.scratch/wl.XXXXXX") # short: socket paths have a length limit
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
export FREEFALL_WAYLAND_E2E=${FREEFALL_WAYLAND_E2E:-full} FREEFALL_E2E_SCRATCH="$SCRATCH"
if [ "$FREEFALL_WAYLAND_E2E" = full ]; then
  start_wayland "$SCRATCH"
  start_atspi "$SCRATCH"
  PIDS+=("$ATSPI_PID" "$REGISTRYD_PID")
fi
cd "$LINUX"
"$PY" -m pytest -p no:cacheprovider tests/test_e2e_wayland.py -v "$@"
