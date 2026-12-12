#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/jarvismail"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_NAME="jarvismail.service"

if [[ "${1:-}" == "--uninstall" ]]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now "$SERVICE_NAME" 2>/dev/null || true
  fi
  rm -f "$SYSTEMD_USER_DIR/$SERVICE_NAME"
  rm -rf "$INSTALL_DIR"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload 2>/dev/null || true
  fi
  echo "Uninstalled JARVISMail Notification standalone daemon."
  echo "Optional user config in ${XDG_CONFIG_HOME:-$HOME/.config}/jarvismail was left untouched."
  exit 0
fi

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  cat <<USAGE
Usage: ./standalone/install.sh [--uninstall]

Installs the JARVISMail Notification standalone D-Bus daemon into
~/.local/share/jarvismail/ and enables the systemd --user service.
No root/sudo privileges are required.
USAGE
  exit 0
fi

# Check required runtime dependencies.
for dep in python3 dbus-monitor; do
  if ! command -v "$dep" >/dev/null 2>&1; then
    echo "Warning: '$dep' was not found in PATH. Install it before starting the service." >&2
  fi
done

if ! command -v pw-play >/dev/null 2>&1 \
  && ! command -v paplay >/dev/null 2>&1 \
  && ! command -v ffplay >/dev/null 2>&1; then
  echo "Warning: no supported audio player found (pw-play, paplay, or ffplay)." >&2
  echo "Install pipewire, pulseaudio-utils, or ffmpeg for audio playback." >&2
fi

mkdir -p "$INSTALL_DIR" "$SYSTEMD_USER_DIR"

install -m 0755 "$SCRIPT_DIR/jarvismail-daemon.py" "$INSTALL_DIR/jarvismail-daemon.py"
install -m 0644 "$SCRIPT_DIR/jarvismail.service" "$SYSTEMD_USER_DIR/$SERVICE_NAME"

if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now "$SERVICE_NAME"
  echo "Installed and started $SERVICE_NAME."
else
  echo "Installed files to $INSTALL_DIR and $SYSTEMD_USER_DIR/$SERVICE_NAME."
  echo "Enable and start the service in a systemd user session with:"
  echo "  systemctl --user daemon-reload && systemctl --user enable --now $SERVICE_NAME"
fi

echo ""
echo "Audio setup:"
echo "  No proprietary voice clip is bundled. Drop any custom .wav/.ogg clip at"
echo "  ~/.local/share/sounds/jarvis-proton-mail.wav (or set soundPath in"
echo "  ~/.config/jarvismail/config.json), or rely on the automatic freedesktop"
echo "  system sound fallback."
echo ""
echo "Test it with:"
echo '  notify-send -a "Proton Mail" "Proton Mail" "New message"'
echo '  notify-send -a "Thunderbird" "Thunderbird" "New message"'
