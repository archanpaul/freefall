# Sourced by e2e.sh and xephyr-session.sh: start a nested or headless X
# server and point this shell at it. Never touches the host display beyond
# opening one Xephyr window on it.
#
#   start_xserver SCRATCH_DIR   sets DISPLAY_NUM and XSERVER_PID, exports DISPLAY
#                               and FREEFALL_XSERVER_KIND (xephyr or xvfb)
#
# Xephyr when the host has a display (DISPLAY, Xwayland on GNOME) and Xephyr
# is installed; Xvfb otherwise (CI, SSH). FREEFALL_XSERVER=xephyr|xvfb forces one.

XSERVER_SIZE=${XSERVER_SIZE:-1280x800}

pick_xserver() {
  case "${FREEFALL_XSERVER:-}" in
    xephyr | xvfb) echo "$FREEFALL_XSERVER" ;;
    "") if [ -n "${DISPLAY:-}" ] && command -v Xephyr >/dev/null; then echo xephyr; else echo xvfb; fi ;;
    *) echo "FREEFALL_XSERVER must be xephyr or xvfb" >&2; return 2 ;;
  esac
}

start_xserver() {
  local scratch=$1 kind
  kind=$(pick_xserver) || return 2
  rm -f "$scratch/display"
  case "$kind" in
    xephyr)
      command -v Xephyr >/dev/null || { echo "Xephyr is not installed: sudo dnf install xorg-x11-server-Xephyr" >&2; return 2; }
      [ -n "${DISPLAY:-}" ] || { echo "Xephyr needs a host display (DISPLAY); use FREEFALL_XSERVER=xvfb" >&2; return 2; }
      # -no-host-grab: the Xephyr window never grabs your keyboard or pointer.
      Xephyr -displayfd 3 -screen "$XSERVER_SIZE" -nolisten tcp -no-host-grab -title "Freefall test" \
        +extension COMPOSITE +extension RANDR 3>"$scratch/display" >"$scratch/xserver.log" 2>&1 &
      ;;
    xvfb)
      command -v Xvfb >/dev/null || { echo "Xvfb is not installed: sudo dnf install xorg-x11-server-Xvfb" >&2; return 2; }
      Xvfb -displayfd 3 -screen 0 "${XSERVER_SIZE}x24" -nolisten tcp \
        +extension COMPOSITE +extension RANDR 3>"$scratch/display" >"$scratch/xserver.log" 2>&1 &
      ;;
  esac
  XSERVER_PID=$!
  local _
  for _ in $(seq 200); do
    [ -s "$scratch/display" ] && break
    kill -0 "$XSERVER_PID" 2>/dev/null || break
    sleep 0.05
  done
  if ! read -r DISPLAY_NUM <"$scratch/display" || [[ ! "$DISPLAY_NUM" =~ ^[0-9]+$ ]]; then
    echo "$kind did not report a display" >&2
    cat "$scratch/xserver.log" >&2
    return 1
  fi
  printf '%s ready on display :%s\n' "$kind" "$DISPLAY_NUM"
  # Everything from here on uses the nested server, as an X11 session.
  # Unsetting WAYLAND_DISPLAY is not enough: libwayland falls back to the
  # default wayland-0 socket, so toolkits must be told to use X11.
  export FREEFALL_XSERVER_KIND="$kind"
  export DISPLAY=":$DISPLAY_NUM" XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb
  unset WAYLAND_DISPLAY WAYLAND_SOCKET AT_SPI_BUS_ADDRESS
}

# A throwaway session bus for the test: nothing the test starts joins your
# desktop's bus. dbus-broker (Fedora's bus) when this is a desktop session:
# systemd-socket-activate hands it the listening socket, and a config with no
# service directories means it never asks systemd to start anything. Without
# a user session (CI containers), dbus-daemon. FREEFALL_TEST_BUS=broker|daemon
# forces one.
#
#   start_private_bus SCRATCH_DIR   sets BUS_PID, exports DBUS_SESSION_BUS_ADDRESS
start_private_bus() {
  local scratch=$1 kind=${FREEFALL_TEST_BUS:-}
  if [ -z "$kind" ]; then
    if command -v dbus-broker-launch >/dev/null && command -v systemd-socket-activate >/dev/null \
      && [ -S "${XDG_RUNTIME_DIR:-/nonexistent}/bus" ]; then
      kind=broker
    else
      kind=daemon
    fi
  fi
  cat >"$scratch/bus.conf" <<'CONF'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <policy context="default">
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
    <allow own="*"/>
  </policy>
</busconfig>
CONF
  local sock="$scratch/bus.sock"
  case "$kind" in
    broker)
      # dbus-broker-launch talks to your systemd user manager (for activation,
      # which this config never asks for), so it gets your runtime dir.
      systemd-socket-activate -E XDG_RUNTIME_DIR -E DBUS_SESSION_BUS_ADDRESS -l "$sock" \
        dbus-broker-launch --scope user --config-file "$scratch/bus.conf" >"$scratch/bus.log" 2>&1 &
      ;;
    daemon)
      command -v dbus-daemon >/dev/null || {
        echo "no bus for the test: need dbus-broker in a desktop session, or dbus-daemon" >&2
        return 2
      }
      sed -i "s|<type>session</type>|<type>session</type><listen>unix:path=$sock</listen>|" "$scratch/bus.conf"
      dbus-daemon --nofork --config-file="$scratch/bus.conf" >"$scratch/bus.log" 2>&1 &
      ;;
    *) echo "FREEFALL_TEST_BUS must be broker or daemon" >&2; return 2 ;;
  esac
  BUS_PID=$!
  local _
  for _ in $(seq 100); do
    [ -S "$sock" ] && break
    sleep 0.05
  done
  [ -S "$sock" ] || { echo "the test bus ($kind) did not start" >&2; cat "$scratch/bus.log" >&2; return 1; }
  export DBUS_SESSION_BUS_ADDRESS="unix:path=$sock"
  printf 'private session bus (%s) at %s\n' "$kind" "$sock"
}

# The accessibility bus (at-spi2-core) on the current session bus.
start_atspi() {
  local scratch=$1 launcher=""
  for c in /usr/libexec/at-spi-bus-launcher /usr/lib/at-spi2-core/at-spi-bus-launcher /usr/lib/at-spi-bus-launcher; do
    [ -x "$c" ] && launcher="$c" && break
  done
  [ -n "$launcher" ] || { echo "at-spi-bus-launcher not found: sudo dnf install at-spi2-core" >&2; return 2; }
  # Its socket is named after the display number, so in the shared runtime
  # directory a second test session on the same number would replace it.
  mkdir -p -m 700 "$scratch/a11y"
  XDG_RUNTIME_DIR="$scratch/a11y" "$launcher" --launch-immediately >"$scratch/atspi.log" 2>&1 &
  ATSPI_PID=$!
  export NO_AT_BRIDGE=0 GTK_A11Y=atspi
  sleep 0.5
  # Start the registry ourselves: left to D-Bus activation, a dbus-broker
  # accessibility bus asks your systemd user manager to start it.
  local registryd=""
  for c in /usr/libexec/at-spi2-registryd /usr/lib/at-spi2-core/at-spi2-registryd /usr/lib/at-spi2-registryd; do
    [ -x "$c" ] && registryd="$c" && break
  done
  [ -n "$registryd" ] || { echo "at-spi2-registryd not found: sudo dnf install at-spi2-core" >&2; return 2; }
  "$registryd" --use-gnome-session=false >"$scratch/registryd.log" 2>&1 &
  REGISTRYD_PID=$!
  sleep 0.3
}
