#!/usr/bin/env bash
# Check the Fedora packages the Linux client and its tests need. Prints the
# dnf line for what is missing; never runs sudo itself.
set -euo pipefail

if ! command -v rpm >/dev/null 2>&1; then
  echo "fedora-deps.sh checks Fedora (rpm) packages; this system has no rpm" >&2
  exit 2
fi

# name: why
PACKAGES=(
  "xorg-x11-server-Xephyr: nested X server for the end-to-end test on your desktop"
  "xorg-x11-server-Xvfb: headless X server (CI, SSH)"
  "dbus-broker: a throwaway session bus for the tests (Fedora's default bus)"
  "systemd: systemd-socket-activate, which hands the test bus its socket"
  "at-spi2-core: the accessibility bus"
  "python3-gobject: the GTK fixture app"
  "gobject-introspection: the GTK fixture app (cairo typelib)"
  "gtk3: the GTK fixture app"
  "libxcb: X11 for xcffib"
  "gstreamer1: gst-launch-1.0, which reads screen frames on Wayland"
  "gstreamer1-plugins-base: video conversion for those frames"
  "gstreamer1-plugins-good: PNG for those frames"
  "pipewire-gstreamer: PipeWire for those frames"
  "pipewire: the Wayland end-to-end test"
  "wireplumber: the Wayland end-to-end test"
  "mutter: the headless compositor of the Wayland end-to-end test"
  "gtk4: the GTK 4 fixture app"
)

missing=()
for entry in "${PACKAGES[@]}"; do
  name=${entry%%:*}
  if rpm -q "$name" >/dev/null 2>&1; then
    printf 'ok       %s\n' "$name"
  else
    printf 'missing  %s (%s)\n' "$name" "${entry#*: }"
    missing+=("$name")
  fi
done
for tool in uv python3.12; do
  if command -v "$tool" >/dev/null 2>&1; then
    printf 'ok       %s\n' "$tool"
  else
    printf 'missing  %s\n' "$tool"
    missing+=("$tool")
  fi
done

if [ ${#missing[@]} -gt 0 ]; then
  echo
  echo "Install with:"
  echo "  sudo dnf install ${missing[*]}"
  exit 1
fi
