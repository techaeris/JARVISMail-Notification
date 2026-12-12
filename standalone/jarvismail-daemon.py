#!/usr/bin/env python3
"""Standalone Linux D-Bus mail notification audio daemon for JARVISMail Notification.

Watches org.freedesktop.Notifications Notify calls on the user session bus using
standard preinstalled Linux tooling (dbus-monitor) and plays a user-configured
alert sound (or a standard freedesktop system fallback) via pw-play, paplay, or
ffplay.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_VOLUME = 0.6
DEFAULT_COOLDOWN_SECONDS = 3.0
DEFAULT_RESPECT_DND = True
DEFAULT_SILENCE_WHILE_LOCKED = True
PLAYBACK_TIMEOUT_SECONDS = 15.0
SYSTEM_FALLBACK_SOUNDS = (
    Path("/usr/share/sounds/freedesktop/stereo/message-new-instant.oga"),
    Path("/usr/share/sounds/freedesktop/stereo/message.oga"),
    Path("/usr/share/sounds/freedesktop/stereo/bell.oga"),
)
DEFAULT_MATCH_APPS = [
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
]

ORIGIN_RE = re.compile(
    r'^\s*<a\s+href="https?://([^/"\'>\s]+)[^"]*"[^>]*>',
    re.IGNORECASE,
)
COMPACT_RE = re.compile(r"[\s_-]+")


def config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "jarvismail"


def state_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base


def data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    return Path(xdg) if xdg else Path.home() / ".local" / "share"


def default_user_sound_path() -> Path:
    return data_dir() / "sounds" / "jarvis-proton-mail.wav"


def expand_path(raw: str) -> Path:
    return Path(os.path.expanduser(raw.strip()))


class ConfigLoader:
    """Loads ~/.config/jarvismail/config.json and hot-reloads on file mtime changes."""

    def __init__(self) -> None:
        self.path = config_dir() / "config.json"
        self._mtime: float | None = None
        self._config: dict[str, Any] = self._defaults()
        self.reload(force=True)

    @staticmethod
    def _defaults() -> dict[str, Any]:
        return {
            "volume": DEFAULT_VOLUME,
            "cooldownSeconds": DEFAULT_COOLDOWN_SECONDS,
            "soundPath": "",
            "matchApps": list(DEFAULT_MATCH_APPS),
            "respectDnd": DEFAULT_RESPECT_DND,
            "silenceWhileLocked": DEFAULT_SILENCE_WHILE_LOCKED,
        }

    def get(self) -> dict[str, Any]:
        self.reload(force=False)
        return self._config

    def reload(self, force: bool = False) -> None:
        try:
            st = self.path.stat()
            mtime = st.st_mtime
        except OSError:
            if force or self._mtime is not None:
                self._mtime = None
                self._config = self._defaults()
            return

        if not force and self._mtime == mtime:
            return

        self._mtime = mtime
        cfg = self._defaults()
        try:
            raw = self.path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
        except (OSError, ValueError):
            self._config = cfg
            return

        if not isinstance(parsed, dict):
            self._config = cfg
            return

        vol = parsed.get("volume")
        if isinstance(vol, (int, float)) and not isinstance(vol, bool):
            cfg["volume"] = max(0.0, min(2.0, float(vol)))

        cooldown = parsed.get("cooldownSeconds")
        if isinstance(cooldown, (int, float)) and not isinstance(cooldown, bool):
            cfg["cooldownSeconds"] = max(0.0, min(3600.0, float(cooldown)))

        sound = parsed.get("soundPath")
        if isinstance(sound, str) and sound.strip():
            cfg["soundPath"] = str(expand_path(sound))

        respect_dnd = parsed.get("respectDnd")
        if isinstance(respect_dnd, bool):
            cfg["respectDnd"] = respect_dnd

        silence_locked = parsed.get("silenceWhileLocked")
        if isinstance(silence_locked, bool):
            cfg["silenceWhileLocked"] = silence_locked
        elif isinstance(parsed.get("respectLock"), bool):
            cfg["silenceWhileLocked"] = parsed["respectLock"]

        apps = parsed.get("matchApps")
        if isinstance(apps, list):
            cleaned = [str(item).strip() for item in apps if str(item).strip()]
            if cleaned:
                cfg["matchApps"] = cleaned

        self._config = cfg


def resolve_sound_file(cfg: dict[str, Any]) -> Path | None:
    configured = cfg.get("soundPath", "")
    if configured:
        candidate = Path(configured)
        if candidate.is_file():
            return candidate

    user_sound = default_user_sound_path()
    if user_sound.is_file():
        return user_sound

    legacy_custom = config_dir() / "custom.wav"
    if legacy_custom.is_file():
        return legacy_custom

    for fallback in SYSTEM_FALLBACK_SOUNDS:
        if fallback.is_file():
            return fallback

    return None


def _run_quick(
    cmd: list[str], timeout: float = 1.0, extra_env: dict[str, str] | None = None
) -> str | None:
    try:
        env = None
        if extra_env:
            env = os.environ.copy()
            env.update(extra_env)
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _check_omarchy_dnd() -> bool | None:
    if shutil.which("omarchy-shell"):
        out = _run_quick(
            ["omarchy-shell", "notifications", "isDnd"],
            timeout=0.6,
            extra_env={"OMARCHY_SHELL_IPC_TIMEOUT": "0.5"},
        )
        if out == "on":
            return True
        if out == "off":
            return False

    for rel in ("omarchy/notifications/quiet.json", "omarchy/notifications.json"):
        path = state_dir() / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("dnd"), bool):
                    return data["dnd"]
                if isinstance(data.get("doNotDisturb"), bool):
                    return data["doNotDisturb"]
        except (OSError, ValueError):
            continue
    return None


def is_session_locked() -> bool:
    # 1. Omarchy lock service IPC (Wayland ext-session-lock / lock-explorer).
    if shutil.which("omarchy-shell"):
        out = _run_quick(
            ["omarchy-shell", "lock", "status"],
            timeout=0.6,
            extra_env={"OMARCHY_SHELL_IPC_TIMEOUT": "0.5"},
        )
        if out:
            try:
                data = json.loads(out)
                if isinstance(data, dict) and any(
                    bool(data.get(k))
                    for k in ("locked", "requested", "sessionLocked", "secure")
                ):
                    return True
            except ValueError:
                pass

    # 2. Hyprland compositor session lock check.
    if shutil.which("omarchy-hyprland-session-locked"):
        try:
            proc = subprocess.run(
                ["omarchy-hyprland-session-locked"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.6,
                check=False,
            )
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    # 3. systemd-logind LockedHint on the active session.
    if shutil.which("loginctl"):
        sid = os.environ.get("XDG_SESSION_ID") or "auto"
        out = _run_quick(
            ["loginctl", "show-session", sid, "-p", "LockedHint", "--value"],
            timeout=0.6,
        )
        if out == "yes":
            return True
    elif shutil.which("gdbus"):
        out = _run_quick(
            [
                "gdbus",
                "call",
                "--system",
                "--dest",
                "org.freedesktop.login1",
                "--object-path",
                "/org/freedesktop/login1/session/auto",
                "--method",
                "org.freedesktop.DBus.Properties.Get",
                "org.freedesktop.login1.Session",
                "LockedHint",
            ],
            timeout=0.6,
        )
        if out and "true" in out.lower():
            return True

    # 4. Freedesktop / GNOME / Cinnamon ScreenSaver GetActive.
    if shutil.which("gdbus"):
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        targets: list[tuple[str, str, str]] = [
            ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver.GetActive"),
        ]
        if "gnome" in desktop:
            targets.insert(0, ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver.GetActive"))
        elif "cinnamon" in desktop:
            targets.insert(0, ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver", "org.cinnamon.ScreenSaver.GetActive"))
        for dest, obj_path, method in targets:
            out = _run_quick(
                ["gdbus", "call", "--session", "--dest", dest, "--object-path", obj_path, "--method", method],
                timeout=0.5,
            )
            if out and "true" in out.lower():
                return True

    # 5. systemd-logind PreparingForSleep property.
    if shutil.which("busctl"):
        out = _run_quick(
            [
                "busctl",
                "get-property",
                "org.freedesktop.login1",
                "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager",
                "PreparingForSleep",
            ],
            timeout=0.5,
        )
        if out and "true" in out.lower():
            return True
    elif shutil.which("gdbus"):
        out = _run_quick(
            [
                "gdbus",
                "call",
                "--system",
                "--dest",
                "org.freedesktop.login1",
                "--object-path",
                "/org/freedesktop/login1",
                "--method",
                "org.freedesktop.DBus.Properties.Get",
                "org.freedesktop.login1.Manager",
                "PreparingForSleep",
            ],
            timeout=0.5,
        )
        if out and "true" in out.lower():
            return True

    return False


class Login1StateTracker:
    """Tracks org.freedesktop.login1 PrepareForSleep and LockedHint on the system bus."""

    _RE_SLEEP = re.compile(
        r"org\.freedesktop\.login1\.Manager\.PrepareForSleep\s*\(\s*(true|false)\s*,?\s*\)",
        re.IGNORECASE,
    )
    _RE_LOCKED_HINT = re.compile(
        r"'LockedHint'\s*:\s*<\s*(true|false)\s*>",
        re.IGNORECASE,
    )
    _RE_SESSION_LOCK = re.compile(
        r"org\.freedesktop\.login1\.Session\.(Lock|Unlock)\s*\(\s*\)"
    )

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sleeping = False
        self._locked_hint = False
        self._stop = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._session_path = self._resolve_session_path()

    @staticmethod
    def _resolve_session_path() -> str | None:
        if not shutil.which("gdbus"):
            return None
        for sid in (os.environ.get("XDG_SESSION_ID", "").strip(), "auto"):
            if not sid:
                continue
            out = _run_quick(
                [
                    "gdbus",
                    "call",
                    "--system",
                    "--dest",
                    "org.freedesktop.login1",
                    "--object-path",
                    "/org/freedesktop/login1",
                    "--method",
                    "org.freedesktop.login1.Manager.GetSession",
                    sid,
                ],
                timeout=1.0,
            )
            if out:
                match = re.search(r"'(/org/freedesktop/login1/session/[^']+)'", out)
                if match:
                    return match.group(1)
        return None

    @property
    def is_silenced(self) -> bool:
        with self._lock:
            return self._sleeping or self._locked_hint

    def start(self) -> None:
        if not shutil.which("gdbus"):
            return
        self._thread = threading.Thread(
            target=self._run, name="login1-tracker", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        cmd = ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1"]
        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
            except OSError:
                self._stop.wait(5)
                continue

            self._proc = proc
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if self._stop.is_set():
                    break
                line = raw_line.strip()
                if not line:
                    continue

                m_sleep = self._RE_SLEEP.search(line)
                if m_sleep:
                    with self._lock:
                        self._sleeping = m_sleep.group(1).lower() == "true"
                    continue

                if self._session_path and not line.startswith(self._session_path + ":"):
                    continue

                m_hint = self._RE_LOCKED_HINT.search(line)
                if m_hint:
                    with self._lock:
                        self._locked_hint = m_hint.group(1).lower() == "true"
                    continue

                m_sig = self._RE_SESSION_LOCK.search(line)
                if m_sig:
                    with self._lock:
                        self._locked_hint = m_sig.group(1) == "Lock"

            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if not self._stop.is_set():
                self._stop.wait(3)


def _check_kde_dnd() -> bool:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    cfg_path = (Path(xdg) if xdg else Path.home() / ".config") / "plasmanotifyrc"
    if not cfg_path.is_file():
        return False
    try:
        in_section = False
        for line in cfg_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped.startswith("["):
                in_section = stripped == "[DoNotDisturb]"
                continue
            if not in_section or "=" not in stripped:
                continue
            key, val = (part.strip() for part in stripped.split("=", 1))
            if key == "Until" and val:
                # ISO timestamp in UTC/local; fallback check via datetime
                from datetime import datetime, timezone

                try:
                    until = datetime.fromisoformat(val.replace("Z", "+00:00"))
                    now = datetime.now(timezone.utc if until.tzinfo else None)
                    if until > now:
                        return True
                except ValueError:
                    pass
    except OSError:
        return False
    return False


def is_dnd_active() -> bool:
    # 1. Omarchy notification state files.
    omarchy_dnd = _check_omarchy_dnd()
    if omarchy_dnd is not None:
        return omarchy_dnd

    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()

    # 2. GNOME / Ubuntu / Cinnamon.
    if "gnome" in desktop and shutil.which("gsettings"):
        out = _run_quick(
            ["gsettings", "get", "org.gnome.desktop.notifications", "show-banners"]
        )
        if out == "false":
            return True

    # 3. KDE Plasma.
    if "kde" in desktop or "plasma" in desktop:
        if _check_kde_dnd():
            return True

    # 4. XFCE.
    if "xfce" in desktop and shutil.which("xfconf-query"):
        out = _run_quick(
            ["xfconf-query", "-c", "xfce4-notifyd", "-p", "/do-not-disturb"]
        )
        if out == "true":
            return True

    # 5. Standalone Wayland/X11 daemons (dunst, swaync, mako).
    if shutil.which("dunstctl"):
        out = _run_quick(["dunstctl", "is-paused"])
        if out == "true":
            return True

    if shutil.which("swaync-client"):
        out = _run_quick(["swaync-client", "-D"])
        if out == "true":
            return True

    if shutil.which("makoctl"):
        out = _run_quick(["makoctl", "mode"])
        if out and "do-not-disturb" in out.splitlines():
            return True

    return False


def extract_origin_host(body: str) -> str:
    match = ORIGIN_RE.match(body or "")
    return match.group(1) if match else ""


def matches_mail_client(
    app_name: str, summary: str, body: str, match_apps: list[str]
) -> bool:
    fields = [app_name or "", summary or "", extract_origin_host(body)]
    lower_fields = [f.lower() for f in fields if f]
    compact_fields = [COMPACT_RE.sub("", f) for f in lower_fields]

    for app in match_apps:
        needle = app.strip().lower()
        if not needle:
            continue
        compact_needle = COMPACT_RE.sub("", needle)
        for idx, hay in enumerate(lower_fields):
            if needle in hay:
                return True
            if len(compact_needle) >= 4 and compact_needle in compact_fields[idx]:
                return True
    return False


def play_sound(
    sound_path: Path,
    volume: float,
    verbose: bool = False,
    timeout: float = PLAYBACK_TIMEOUT_SECONDS,
) -> bool:
    clamped = max(0.0, min(2.0, volume))
    vol_str = f"{round(clamped, 3):g}"
    cmd: list[str] | None = None

    if shutil.which("pw-play"):
        cmd = ["pw-play", f"--volume={vol_str}", str(sound_path)]
    elif shutil.which("paplay"):
        pa_vol = int(max(0.0, min(clamped, 1.5)) * 65536)
        cmd = ["paplay", f"--volume={pa_vol}", str(sound_path)]
    elif shutil.which("ffplay"):
        ff_vol = int(max(0.0, min(clamped, 1.0)) * 100)
        cmd = [
            "ffplay",
            "-nodisp",
            "-autoexit",
            "-loglevel",
            "quiet",
            "-volume",
            str(ff_vol),
            str(sound_path),
        ]

    if not cmd:
        print(
            "jarvismail-daemon: no supported audio player found "
            "(install pipewire, pulseaudio, or ffmpeg).",
            file=sys.stderr,
        )
        return False

    if verbose:
        print(f"jarvismail-daemon: running {' '.join(cmd)}", file=sys.stderr)

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0 and verbose:
            print(
                f"jarvismail-daemon: audio player exited with code {proc.returncode}",
                file=sys.stderr,
            )
        return proc.returncode == 0
    except subprocess.TimeoutExpired:
        print(
            f"jarvismail-daemon: audio playback timed out after {timeout:g}s and was terminated",
            file=sys.stderr,
        )
        return False
    except OSError as exc:
        print(f"jarvismail-daemon: failed to play sound: {exc}", file=sys.stderr)
        return False


class AlertRunner:
    """Single-instance in-flight guard for alert playback with hard timeouts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight = False

    @property
    def in_flight(self) -> bool:
        with self._lock:
            return self._in_flight

    def try_play_async(
        self, sound_path: Path, volume: float, verbose: bool = False
    ) -> bool:
        with self._lock:
            if self._in_flight:
                return False
            self._in_flight = True

        def _worker() -> None:
            try:
                play_sound(
                    sound_path,
                    volume,
                    verbose=verbose,
                    timeout=PLAYBACK_TIMEOUT_SECONDS,
                )
            finally:
                with self._lock:
                    self._in_flight = False

        try:
            thread = threading.Thread(
                target=_worker, name="alert-player", daemon=True
            )
            thread.start()
        except RuntimeError:
            with self._lock:
                self._in_flight = False
            return False
        return True


class NotifyParser:
    """Incremental parser for dbus-monitor org.freedesktop.Notifications.Notify calls."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._active = False
        self._arg_index = 0
        self._in_string = False
        self._buf: list[str] = []
        self._app_name = ""
        self._summary = ""
        self._body = ""

    def feed(self, raw_line: str) -> tuple[str, str, str] | None:
        line = raw_line.rstrip("\r\n")

        if line.startswith(("method call ", "method return ", "signal ", "error ")):
            result = self._finish_if_ready()
            self.reset()
            if (
                line.startswith("method call ")
                and "interface=org.freedesktop.Notifications" in line
                and "member=Notify" in line
            ):
                self._active = True
            return result

        if not self._active:
            return None

        if self._in_string:
            if line.endswith('"'):
                self._buf.append(line[:-1])
                self._store_string("\n".join(self._buf))
                self._buf = []
                self._in_string = False
                if self._arg_index >= 5:
                    return self._complete()
            else:
                self._buf.append(line)
            return None

        # Top-level arguments in dbus-monitor are indented by exactly 3 spaces.
        if not line.startswith("   ") or line.startswith("    "):
            return None

        stripped = line[3:]
        if stripped.startswith('string "'):
            rest = stripped[8:]
            if rest.endswith('"'):
                self._store_string(rest[:-1])
                if self._arg_index >= 5:
                    return self._complete()
            else:
                self._in_string = True
                self._buf = [rest]
        elif stripped.startswith(("uint32 ", "int32 ", "array ", "boolean ")):
            self._arg_index += 1
            if self._arg_index >= 5:
                return self._complete()

        return None

    def _store_string(self, value: str) -> None:
        if self._arg_index == 0:
            self._app_name = value
        elif self._arg_index == 3:
            self._summary = value
        elif self._arg_index == 4:
            self._body = value
        self._arg_index += 1

    def _finish_if_ready(self) -> tuple[str, str, str] | None:
        if self._active and self._arg_index >= 4:
            return (self._app_name, self._summary, self._body)
        return None

    def _complete(self) -> tuple[str, str, str]:
        result = (self._app_name, self._summary, self._body)
        self.reset()
        return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="JARVISMail Notification standalone D-Bus audio alert daemon"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Log matched events to stderr"
    )
    parser.add_argument(
        "--test", action="store_true", help="Play the configured alert sound once and exit"
    )
    args = parser.parse_args()

    config_loader = ConfigLoader()

    if args.test:
        cfg = config_loader.get()
        sound = resolve_sound_file(cfg)
        if not sound:
            print(
                "jarvismail-daemon: no alert sound file found "
                "(checked config soundPath, ~/.local/share/sounds/jarvis-proton-mail.wav, "
                "and freedesktop system sounds).",
                file=sys.stderr,
            )
            return 1
        return 0 if play_sound(sound, cfg["volume"], verbose=True) else 1

    if not shutil.which("dbus-monitor"):
        print(
            "jarvismail-daemon: 'dbus-monitor' not found in PATH. "
            "Please install the 'dbus' package.",
            file=sys.stderr,
        )
        return 1

    stop_requested = False
    monitor_proc: subprocess.Popen[str] | None = None
    login1_tracker = Login1StateTracker()
    login1_tracker.start()

    def handle_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True
        login1_tracker.stop()
        if monitor_proc and monitor_proc.poll() is None:
            monitor_proc.terminate()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    last_played = 0.0
    alert_runner = AlertRunner()
    match_rule = (
        "type='method_call',interface='org.freedesktop.Notifications',member='Notify'"
    )

    while not stop_requested:
        notify_parser = NotifyParser()
        try:
            monitor_proc = subprocess.Popen(
                ["dbus-monitor", "--session", match_rule],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            print(f"jarvismail-daemon: failed to start dbus-monitor: {exc}", file=sys.stderr)
            time.sleep(3)
            continue

        assert monitor_proc.stdout is not None
        for line in monitor_proc.stdout:
            if stop_requested:
                break
            parsed = notify_parser.feed(line)
            if not parsed:
                continue

            app_name, summary, body = parsed
            cfg = config_loader.get()
            if not matches_mail_client(app_name, summary, body, cfg["matchApps"]):
                continue

            if alert_runner.in_flight:
                if args.verbose:
                    print(
                        f"jarvismail-daemon: alert already in flight, skipping alert for {app_name!r}",
                        file=sys.stderr,
                    )
                continue

            if cfg["silenceWhileLocked"] and (
                login1_tracker.is_silenced or is_session_locked()
            ):
                if args.verbose:
                    print(
                        f"jarvismail-daemon: session locked or suspending, suppressing alert for {app_name!r}",
                        file=sys.stderr,
                    )
                continue

            if cfg["respectDnd"] and is_dnd_active():
                if args.verbose:
                    print(
                        f"jarvismail-daemon: DND active, suppressing alert for {app_name!r}",
                        file=sys.stderr,
                    )
                continue

            now = time.monotonic()
            if cfg["cooldownSeconds"] > 0 and (now - last_played) < cfg["cooldownSeconds"]:
                if args.verbose:
                    print(
                        f"jarvismail-daemon: cooldown active, skipping alert for {app_name!r}",
                        file=sys.stderr,
                    )
                continue

            sound = resolve_sound_file(cfg)
            if not sound:
                print(
                    "jarvismail-daemon: no alert sound file found "
                    "(checked config soundPath, ~/.local/share/sounds/jarvis-proton-mail.wav, "
                    "and freedesktop system sounds).",
                    file=sys.stderr,
                )
                continue

            if alert_runner.try_play_async(sound, cfg["volume"], verbose=args.verbose):
                last_played = now
                if args.verbose:
                    print(
                        f"jarvismail-daemon: matched mail notification app={app_name!r} summary={summary!r}",
                        file=sys.stderr,
                    )

        if monitor_proc.poll() is None:
            monitor_proc.terminate()
            try:
                monitor_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                monitor_proc.kill()

        if not stop_requested:
            time.sleep(2)

    login1_tracker.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
