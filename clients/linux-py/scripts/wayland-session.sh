# Sourced by e2e-wayland.sh: a headless GNOME compositor (mutter) with its own
# runtime directory, PipeWire and WirePlumber, on the test's private session
# bus. Nothing is shown on your screen and nothing of your session is used.
#
#   start_wayland SCRATCH_DIR   appends to PIDS, exports WAYLAND_DISPLAY and
#                               the private XDG_RUNTIME_DIR
start_wayland() {
  local scratch=$1 tool _
  for tool in mutter pipewire wireplumber gst-launch-1.0; do
    command -v "$tool" >/dev/null || { echo "$tool is not installed: see clients/linux-py/scripts/fedora-deps.sh" >&2; return 2; }
  done
  # After start_private_bus: dbus-broker-launch needs your real runtime dir.
  export XDG_RUNTIME_DIR="$scratch/run" XDG_CONFIG_HOME="$scratch/config" XDG_STATE_HOME="$scratch/state"
  export GSETTINGS_BACKEND=memory
  mkdir -p "$XDG_STATE_HOME" "$XDG_CONFIG_HOME/wireplumber/wireplumber.conf.d"
  mkdir -m 700 "$XDG_RUNTIME_DIR"
  unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET PIPEWIRE_REMOTE PIPEWIRE_RUNTIME_DIR AT_SPI_BUS_ADDRESS
  # Only link streams: keep away from this machine's sound cards and cameras.
  cat >"$XDG_CONFIG_HOME/wireplumber/wireplumber.conf.d/no-hardware.conf" <<'CONF'
wireplumber.profiles = {
  main = {
    hardware.audio = disabled
    hardware.bluetooth = disabled
    hardware.video-capture = disabled
  }
}
CONF
  pipewire >"$scratch/pipewire.log" 2>&1 &
  PIDS+=($!)
  _wait_socket "$XDG_RUNTIME_DIR/pipewire-0" || { cat "$scratch/pipewire.log" >&2; return 1; }
  wireplumber >"$scratch/wireplumber.log" 2>&1 &
  PIDS+=($!)
  mutter --headless --wayland --no-x11 --wayland-display freefall-test \
    --virtual-monitor "${WAYLAND_SIZE:-1280x800}" >"$scratch/mutter.log" 2>&1 &
  PIDS+=($!)
  _wait_socket "$XDG_RUNTIME_DIR/freefall-test" || { cat "$scratch/mutter.log" >&2; return 1; }
  export WAYLAND_DISPLAY=freefall-test XDG_SESSION_TYPE=wayland GDK_BACKEND=wayland QT_QPA_PLATFORM=wayland
  echo "headless mutter ready"
}

_wait_socket() {
  local _
  for _ in $(seq 200); do
    [ -S "$1" ] && return 0
    sleep 0.05
  done
  echo "no socket at $1" >&2
  return 1
}
