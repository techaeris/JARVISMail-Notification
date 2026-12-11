# JARVISMail Notification

![JARVISMail Notification](assets/banner.jpg)

[![Omarchy Plugin Marketplace](https://img.shields.io/badge/Omarchy-Plugin_Marketplace-14b8a6?style=for-the-badge&logo=linux&logoColor=white)](https://plugins.omarchy.org)

> [!NOTE]
> **Unmaintained / Fork-Friendly Notice:** This project is shared **as-is** and is **not actively maintained**. Issues and pull requests may not be monitored or answered. Anyone is welcome to use, fork, or modify it however they wish.

Plays a JARVIS-style *"You've got mail... Sir"* audio alert whenever a desktop mail notification arrives. Ships as a first-class **Omarchy 4.5 / 4.6+** native shell service plugin (`omarchy plugin add`) and also includes a lightweight **standalone Linux D-Bus daemon** that works on any Linux desktop.

## Features

- **Multi-Client Email Support:** Matches common desktop and webmail clients case-insensitively out of the box—not tied to any single email provider (`Proton Mail`, `Thunderbird`, `Betterbird`, `Geary`, `Evolution`, `Mailspring`, `KMail`, `Claws Mail`, `Fastmail`, `Roundcube`, `Gmail`, `Outlook`), and fully extensible via `config.json`.
- **Omarchy 4.5 / 4.6+ Native Service Integration:** Runs directly inside `omarchy-shell` as a `"service"` plugin with zero extra Quickshell processes and zero idle polling.
- **Universal Linux Standalone Fallback:** Includes a standard-library Python D-Bus listener + `systemd --user` service for Arch, Fedora, Ubuntu, GNOME, KDE Plasma, Sway, Hyprland, and other Linux desktops.
- **Do Not Disturb, Lock Screen & Suspend Aware:** Automatically silences audio alerts while Do Not Disturb is active (`respectDnd: true`) or whenever the desktop session is locked or preparing to suspend (`silenceWhileLocked: true`). Checks Omarchy's DND and lock state (`omarchy-shell notifications isDnd`, `quiet.json`, `omarchy-shell lock status`, `omarchy-hyprland-session-locked`), `systemd-logind` (`LockedHint` and `PreparingForSleep` / `PrepareForSleep`), and common desktop DND/screensaver states in standalone mode (`gsettings`, KDE Plasma, `dunst`, `swaync`, `mako`, `xfce4-notifyd`).
- **Burst Cooldown:** Built-in 3-second cooldown prevents overlapping voices when multiple emails arrive at once.
- **Custom Audio & Volume:** Tuned default volume (`0.6`) with live overrides for volume, cooldown, mail client filters, DND behavior, or your own `.wav`/`.ogg` alert sound.

## Quick Install on Omarchy (4.5 / 4.6+)

Install and enable directly from GitHub:

```bash
omarchy plugin add https://github.com/techaeris/JARVISMail-Notification --enable
```

If you clone or fork the repository locally, you can validate the plugin manifest before installing:

```bash
omarchy plugin validate /path/to/JARVISMail-Notification
```

## Quick Install on Any Linux Desktop (Standalone)

Clone the repository and run the user-space installer (no `sudo` required):

```bash
git clone https://github.com/techaeris/JARVISMail-Notification.git
cd JARVISMail-Notification
./standalone/install.sh
```

The installer copies the daemon and audio clip to `~/.local/share/jarvismail/`, installs the user unit to `~/.config/systemd/user/jarvismail.service`, and runs:

```bash
systemctl --user enable --now jarvismail.service
```

### Standalone Requirements

- `python3` (standard library only — no `pip` packages required)
- `dbus-monitor` (provided by the `dbus` package on most Linux distributions)
- An audio player (auto-detected in order):
  1. `pw-play` (**PipeWire**, recommended)
  2. `paplay` (**PulseAudio** / `pipewire-pulse`)
  3. `ffplay` (**FFmpeg**)

## Uninstall / Removal

### Omarchy (4.5 / 4.6+)

Remove the plugin cleanly with the Omarchy CLI:

```bash
omarchy plugin remove io.github.techaeris.jarvismail-notification
```

If you created custom configuration or audio overrides, you can optionally remove them as well:

```bash
rm -rf ~/.config/jarvismail
```

### Standalone Linux

Run the uninstaller script from the cloned repository:

```bash
./standalone/install.sh --uninstall
```

Or remove the service and files manually:

```bash
systemctl --user disable --now jarvismail.service
rm -rf ~/.local/share/jarvismail ~/.config/systemd/user/jarvismail.service
systemctl --user daemon-reload
```

Optionally remove any user configuration or custom sound overrides:

```bash
rm -rf ~/.config/jarvismail
```

## Testing & Customization

### Test Notifications

Send a simulated desktop mail notification to verify playback:

```bash
notify-send -a "Proton Mail" "Proton Mail" "New message"
```

```bash
notify-send -a "Thunderbird" "Thunderbird" "New message"
```

Wait at least 3 seconds between back-to-back tests (or adjust `cooldownSeconds`) so the burst cooldown does not suppress the second alert.

### Custom Sound Drop-In

Drop any `.wav` file at `~/.config/jarvismail/custom.wav` to replace the bundled clip automatically—no config file required.

### Configuration (`~/.config/jarvismail/config.json`)

Both the Omarchy service plugin and the standalone daemon read `~/.config/jarvismail/config.json` automatically (changes apply live without restarting):

```json
{
  "volume": 0.6,
  "cooldownSeconds": 3,
  "respectDnd": true,
  "silenceWhileLocked": true,
  "soundPath": "~/.config/jarvismail/custom.ogg",
  "matchApps": [
    "Proton Mail",
    "Thunderbird",
    "Betterbird",
    "Geary",
    "Evolution",
    "Mailspring",
    "KMail",
    "Claws Mail",
    "Fastmail",
    "Roundcube",
    "Gmail",
    "Outlook",
    "HEY"
  ]
}
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `volume` | number (`0.0`–`2.0`) | `0.6` | Playback volume multiplier passed to `pw-play` (scaled for `paplay`/`ffplay`). |
| `cooldownSeconds` | number | `3` | Minimum seconds between consecutive alerts to prevent email burst overlap. |
| `respectDnd` | boolean | `true` | Suppress audio alerts while Do Not Disturb is enabled. |
| `silenceWhileLocked` | boolean | `true` | Suppress audio alerts whenever the screen/session is locked or preparing to suspend. |
| `soundPath` | string | `""` | Optional path to a custom `.wav`, `.ogg`, or `.mp3` alert file (`~/` supported). |
| `matchApps` | string[] | 12 common clients | Case-insensitive substrings matched against notification app name, origin, and summary. |

### Optional: Auto-DND on Lock & Suspend for Omarchy 4.6+ (`standalone/auto-dnd-lock/`)

By default, this plugin only silences its own audio alerts when your screen locks or suspends—installing the plugin never modifies your system settings. If you are on **Omarchy 4.6+** and also want all **visual desktop toast notifications** muted automatically while locked or suspending (while preserving manually enabled Do Not Disturb), you can opt in to the included user service:

```bash
mkdir -p ~/.local/bin ~/.config/systemd/user
install -m 0755 standalone/auto-dnd-lock/omarchy-auto-dnd-lock ~/.local/bin/omarchy-auto-dnd-lock
install -m 0644 standalone/auto-dnd-lock/omarchy-auto-dnd-lock.service ~/.config/systemd/user/omarchy-auto-dnd-lock.service
systemctl --user daemon-reload
systemctl --user enable --now omarchy-auto-dnd-lock.service
```

To remove the optional auto-DND helper later:

```bash
systemctl --user disable --now omarchy-auto-dnd-lock.service
rm -f ~/.local/bin/omarchy-auto-dnd-lock ~/.config/systemd/user/omarchy-auto-dnd-lock.service
systemctl --user daemon-reload
```

## License & Audio Attribution Notice

- **Code:** Licensed under the [MIT License](LICENSE).
- **Audio Asset (`assets/jarvis-mail.wav`):** The bundled JARVIS-style voice clip is provided strictly for **personal, non-commercial desktop use**. Please replace it with your own audio file if you intend to redistribute or use this project in any commercial setting.
