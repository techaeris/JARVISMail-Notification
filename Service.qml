import QtQuick
import Quickshell
import Quickshell.Io

// Native Omarchy 4.5 / 4.6+ background service plugin for JARVISMail Notification.
// Watches Omarchy's notification state files inside the running omarchy-shell
// process (no second Quickshell instance) and plays a PipeWire audio alert when
// a matching desktop mail notification arrives.
Item {
  id: root

  // Injected by omarchy-shell's service plugin loader.
  property var shell: null
  property string omarchyPath: Quickshell.env("OMARCHY_PATH")

  // Tuned defaults (overridable via ~/.config/jarvismail/config.json).
  readonly property real defaultVolume: 0.6
  readonly property real defaultCooldownSeconds: 3.0
  readonly property bool defaultRespectDnd: true
  readonly property bool defaultSilenceWhileLocked: true
  readonly property var defaultMatchApps: [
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
    "Outlook"
  ]

  readonly property string homeDir: Quickshell.env("HOME")
  readonly property string configDir: {
    const xdg = Quickshell.env("XDG_CONFIG_HOME")
    return (xdg ? xdg : root.homeDir + "/.config") + "/jarvismail"
  }
  readonly property string dataDir: {
    const xdg = Quickshell.env("XDG_DATA_HOME")
    return xdg ? xdg : root.homeDir + "/.local/share"
  }
  readonly property string configPath: root.configDir + "/config.json"
  readonly property string defaultUserSoundPath: root.dataDir + "/sounds/jarvis-proton-mail.wav"
  readonly property string legacyCustomSoundPath: root.configDir + "/custom.wav"
  readonly property var systemFallbackSoundPaths: [
    "/usr/share/sounds/freedesktop/stereo/message-new-instant.oga",
    "/usr/share/sounds/freedesktop/stereo/message.oga",
    "/usr/share/sounds/freedesktop/stereo/bell.oga"
  ]

  readonly property string omarchyStateDir: {
    const xdg = Quickshell.env("XDG_STATE_HOME")
    return (xdg ? xdg : root.homeDir + "/.local/state") + "/omarchy"
  }
  readonly property string notificationsDir: root.omarchyStateDir + "/notifications"
  readonly property string livePath: root.notificationsDir + "/live.json"
  readonly property string historyPath: root.notificationsDir + "/history.json"
  readonly property string quietPath: root.notificationsDir + "/quiet.json"
  readonly property string legacyStatePath: root.omarchyStateDir + "/notifications.json"

  // Effective runtime settings.
  property real volume: root.defaultVolume
  property int cooldownMs: Math.round(root.defaultCooldownSeconds * 1000)
  property string configuredSoundPath: ""
  property var matchApps: root.defaultMatchApps
  property bool respectDnd: root.defaultRespectDnd
  property bool silenceWhileLocked: root.defaultSilenceWhileLocked

  // Runtime state.
  property bool doNotDisturb: false
  property bool quietFileHasValue: false
  property bool liveInitialized: false
  property bool historyInitialized: false
  property double startedAtSec: Date.now() / 1000.0
  property double lastPlayedMs: 0
  property bool alertInFlight: false
  property var seenKeys: ({})
  property var seenOrder: []

  function expandHome(path) {
    const text = String(path || "").trim()
    if (!text) return ""
    if (text === "~") return root.homeDir
    if (text.indexOf("~/") === 0) return root.homeDir + text.slice(1)
    return text
  }

  function formatVolume(value) {
    let clamped = Math.max(0.0, Math.min(2.0, Number(value)))
    if (!isFinite(clamped)) clamped = root.defaultVolume
    return String(Math.round(clamped * 1000) / 1000)
  }

  function applyConfig(text) {
    let nextVolume = root.defaultVolume
    let nextCooldownSec = root.defaultCooldownSeconds
    let nextSoundPath = ""
    let nextMatchApps = root.defaultMatchApps
    let nextRespectDnd = root.defaultRespectDnd
    let nextSilenceWhileLocked = root.defaultSilenceWhileLocked

    const raw = String(text || "").trim()
    if (raw.length > 0 && raw.length <= 262144) {
      try {
        const parsed = JSON.parse(raw)
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          if (typeof parsed.volume === "number" && isFinite(parsed.volume))
            nextVolume = Math.max(0.0, Math.min(2.0, parsed.volume))
          if (typeof parsed.cooldownSeconds === "number" && isFinite(parsed.cooldownSeconds))
            nextCooldownSec = Math.max(0.0, Math.min(3600.0, parsed.cooldownSeconds))
          if (typeof parsed.soundPath === "string")
            nextSoundPath = root.expandHome(parsed.soundPath)
          if (typeof parsed.respectDnd === "boolean")
            nextRespectDnd = parsed.respectDnd
          if (typeof parsed.silenceWhileLocked === "boolean")
            nextSilenceWhileLocked = parsed.silenceWhileLocked
          else if (typeof parsed.respectLock === "boolean")
            nextSilenceWhileLocked = parsed.respectLock
          if (Array.isArray(parsed.matchApps)) {
            const cleaned = []
            for (let i = 0; i < parsed.matchApps.length; i++) {
              const item = String(parsed.matchApps[i] || "").trim()
              if (item.length > 0) cleaned.push(item)
            }
            if (cleaned.length > 0) nextMatchApps = cleaned
          }
        }
      } catch (e) {
        // Keep defaults on malformed user config.
      }
    }

    root.volume = nextVolume
    root.cooldownMs = Math.round(nextCooldownSec * 1000)
    root.configuredSoundPath = nextSoundPath
    root.matchApps = nextMatchApps
    root.respectDnd = nextRespectDnd
    root.silenceWhileLocked = nextSilenceWhileLocked
  }

  function parseDndFromJson(text) {
    const raw = String(text || "").trim()
    if (!raw || raw.length > 262144) return null
    try {
      const parsed = JSON.parse(raw)
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null
      if (typeof parsed.dnd === "boolean") return parsed.dnd
      if (typeof parsed.doNotDisturb === "boolean") return parsed.doNotDisturb
    } catch (e) {
      return null
    }
    return null
  }

  function refreshDnd() {
    const primary = root.parseDndFromJson(quietReader.text())
    if (primary !== null) {
      root.quietFileHasValue = true
      root.doNotDisturb = primary
      return
    }
    root.quietFileHasValue = false
    const fallback = root.parseDndFromJson(legacyReader.text())
    if (fallback !== null) root.doNotDisturb = fallback
  }

  function rememberKey(key) {
    if (!key) return
    if (root.seenKeys[key]) return
    root.seenKeys[key] = true
    root.seenOrder.push(key)
    if (root.seenOrder.length > 500) {
      const dropCount = root.seenOrder.length - 400
      for (let i = 0; i < dropCount; i++) {
        delete root.seenKeys[root.seenOrder[i]]
      }
      root.seenOrder = root.seenOrder.slice(dropCount)
    }
  }

  function extractOriginHost(body) {
    const text = String(body || "")
    const match = text.match(/^\s*<a\s+href="https?:\/\/([^/"'>\s]+)[^"]*"[^>]*>/i)
    return match ? String(match[1] || "") : ""
  }

  function matchesMailClient(entry) {
    if (!entry || typeof entry !== "object") return false
    const fields = [
      String(entry.app || ""),
      String(entry.source || ""),
      String(entry.summary || ""),
      root.extractOriginHost(entry.rawBody || entry.body || "")
    ]
    const apps = root.matchApps || root.defaultMatchApps
    for (let i = 0; i < apps.length; i++) {
      const needle = String(apps[i] || "").trim().toLowerCase()
      if (!needle) continue
      const compactNeedle = needle.replace(/[\s_-]+/g, "")
      for (let j = 0; j < fields.length; j++) {
        const hay = fields[j].toLowerCase()
        if (!hay) continue
        if (hay.indexOf(needle) !== -1) return true
        if (compactNeedle.length >= 4 && hay.replace(/[\s_-]+/g, "").indexOf(compactNeedle) !== -1)
          return true
      }
    }
    return false
  }

  function playAlert() {
    if (root.alertInFlight || alertProcess.running) return
    root.alertInFlight = true
    try {
      const script =
        'sound=""; ' +
        'for candidate in "$1" "$2" "$3" "$4" "$5" "$6"; do ' +
        '  if [ -n "$candidate" ] && [ -f "$candidate" ]; then sound="$candidate"; break; fi; ' +
        'done; ' +
        'if [ -z "$sound" ]; then ' +
        '  echo "no alert sound file found (checked config soundPath, ~/.local/share/sounds/jarvis-proton-mail.wav, and freedesktop system sounds)" >&2; ' +
        '  exit 0; ' +
        'fi; ' +
        'if [ "$8" = "1" ] && command -v omarchy-shell >/dev/null 2>&1; then ' +
        '  dnd=$(OMARCHY_SHELL_IPC_TIMEOUT=0.5 timeout -k 2 5 omarchy-shell notifications isDnd 2>/dev/null || true); ' +
        '  [ "$dnd" = "on" ] && exit 0; ' +
        'fi; ' +
        'if [ "$9" = "1" ]; then ' +
        '  if command -v omarchy-shell >/dev/null 2>&1; then ' +
        '    lock_json=$(OMARCHY_SHELL_IPC_TIMEOUT=0.5 timeout -k 2 5 omarchy-shell lock status 2>/dev/null || true); ' +
        '    case "$lock_json" in *\\"locked\\":true*|*\\"requested\\":true*|*\\"sessionLocked\\":true*|*\\"secure\\":true*) exit 0 ;; esac; ' +
        '  fi; ' +
        '  if command -v omarchy-hyprland-session-locked >/dev/null 2>&1; then ' +
        '    timeout -k 2 5 omarchy-hyprland-session-locked >/dev/null 2>&1 && exit 0; ' +
        '  fi; ' +
        '  if command -v loginctl >/dev/null 2>&1; then ' +
        '    lh=$(timeout -k 2 5 loginctl show-session "${XDG_SESSION_ID:-auto}" -p LockedHint --value 2>/dev/null || true); ' +
        '    [ "$lh" = "yes" ] && exit 0; ' +
        '  elif command -v gdbus >/dev/null 2>&1; then ' +
        '    lh=$(timeout -k 2 5 gdbus call --system --dest org.freedesktop.login1 --object-path /org/freedesktop/login1/session/auto ' +
        '      --method org.freedesktop.DBus.Properties.Get org.freedesktop.login1.Session LockedHint 2>/dev/null || true); ' +
        '    case "$lh" in *true*) exit 0 ;; esac; ' +
        '  fi; ' +
        '  if command -v busctl >/dev/null 2>&1; then ' +
        '    slp=$(timeout -k 2 5 busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager PreparingForSleep 2>/dev/null || true); ' +
        '    case "$slp" in *true*) exit 0 ;; esac; ' +
        '  elif command -v gdbus >/dev/null 2>&1; then ' +
        '    slp=$(timeout -k 2 5 gdbus call --system --dest org.freedesktop.login1 --object-path /org/freedesktop/login1 ' +
        '      --method org.freedesktop.DBus.Properties.Get org.freedesktop.login1.Manager PreparingForSleep 2>/dev/null || true); ' +
        '    case "$slp" in *true*) exit 0 ;; esac; ' +
        '  fi; ' +
        'fi; ' +
        'if command -v pw-play >/dev/null 2>&1; then exec timeout -k 2 15 pw-play "--volume=$7" "$sound"; ' +
        'elif command -v paplay >/dev/null 2>&1; then exec timeout -k 2 15 paplay "$sound"; ' +
        'elif command -v ffplay >/dev/null 2>&1; then exec timeout -k 2 15 ffplay -nodisp -autoexit -loglevel quiet "$sound"; ' +
        'else echo "no supported audio player found (pw-play, paplay, or ffplay)" >&2; fi'

      alertProcess.command = [
        "sh", "-c", script, "_",
        root.configuredSoundPath,
        root.defaultUserSoundPath,
        root.legacyCustomSoundPath,
        root.systemFallbackSoundPaths[0],
        root.systemFallbackSoundPaths[1],
        root.systemFallbackSoundPaths[2],
        root.formatVolume(root.volume),
        root.respectDnd ? "1" : "0",
        root.silenceWhileLocked ? "1" : "0"
      ]
      alertWatchdog.restart()
      alertProcess.running = true
      if (!alertProcess.running) {
        alertWatchdog.stop()
        root.alertInFlight = false
      }
    } catch (e) {
      alertWatchdog.stop()
      root.alertInFlight = false
    }
  }

  function maybePlayForEntry(entry) {
    if (root.alertInFlight || alertProcess.running) return
    quietReader.reload()
    if (!root.quietFileHasValue) legacyReader.reload()
    root.refreshDnd()
    if (root.respectDnd && root.doNotDisturb) return
    if (root.silenceWhileLocked && root.shell && root.shell.sessionLocked === true) return
    if (!root.matchesMailClient(entry)) return
    const now = Date.now()
    if (root.cooldownMs > 0 && (now - root.lastPlayedMs) < root.cooldownMs) return
    root.lastPlayedMs = now
    root.playAlert()
  }

  function parseEntries(text) {
    const raw = String(text || "").trim()
    if (!raw || raw.length > 4194304) return []
    try {
      const parsed = JSON.parse(raw)
      return Array.isArray(parsed) ? parsed : []
    } catch (e) {
      return []
    }
  }

  function processLive(text, seedOnly) {
    const entries = root.parseEntries(text)
    for (let i = 0; i < entries.length; i++) {
      const entry = entries[i]
      if (!entry || typeof entry !== "object") continue
      const key = String(entry.key || "")
      if (!key) continue
      if (root.seenKeys[key]) continue
      root.rememberKey(key)
      if (seedOnly) continue
      const ts = Number(entry.ts || 0)
      if (ts > 0 && ts < root.startedAtSec - 2.0) continue
      root.maybePlayForEntry(entry)
    }
    root.liveInitialized = true
  }

  function processHistory(text, seedOnly) {
    const entries = root.parseEntries(text)
    for (let i = 0; i < entries.length; i++) {
      const entry = entries[i]
      if (!entry || typeof entry !== "object") continue
      const key = String(entry.key || "")
      if (!key) continue
      if (root.seenKeys[key]) continue
      root.rememberKey(key)
      if (seedOnly || root.respectDnd) continue
      const ts = Number(entry.ts || 0)
      if (ts > 0 && ts < root.startedAtSec - 2.0) continue
      root.maybePlayForEntry(entry)
    }
    root.historyInitialized = true
  }

  // Single-instance alert playback process with lifecycle tracking.
  Process {
    id: alertProcess
    running: false

    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        const msg = String(text || "").trim()
        if (msg !== "") console.warn("jarvismail:", msg)
      }
    }

    onExited: {
      alertWatchdog.stop()
      root.alertInFlight = false
    }

    onRunningChanged: {
      if (!running) {
        alertWatchdog.stop()
        root.alertInFlight = false
      }
    }
  }

  Timer {
    id: alertWatchdog
    interval: 45000
    repeat: false
    onTriggered: {
      if (alertProcess.running) {
        console.warn("jarvismail: alert process exceeded watchdog deadline; terminating")
        alertProcess.running = false
      }
      root.alertInFlight = false
    }
  }

  // User config watcher (~/.config/jarvismail/config.json).
  FileView {
    id: configReader
    path: root.configPath
    printErrors: false
    preload: false
    blockAllReads: true
  }
  FileView {
    id: configWatcher
    path: root.configPath
    watchChanges: true
    printErrors: false
    preload: false
    onFileChanged: {
      configWatcher.reload()
      configReader.reload()
      root.applyConfig(configReader.text())
    }
  }

  // Omarchy Do Not Disturb watcher (quiet.json + legacy notifications.json).
  FileView {
    id: quietReader
    path: root.quietPath
    printErrors: false
    preload: false
    blockAllReads: true
  }
  FileView {
    id: quietWatcher
    path: root.quietPath
    watchChanges: true
    printErrors: false
    preload: false
    onFileChanged: {
      quietWatcher.reload()
      quietReader.reload()
      root.refreshDnd()
    }
  }
  FileView {
    id: legacyReader
    path: root.legacyStatePath
    printErrors: false
    preload: false
    blockAllReads: true
  }
  FileView {
    id: legacyWatcher
    path: root.legacyStatePath
    watchChanges: true
    printErrors: false
    preload: false
    onFileChanged: {
      legacyWatcher.reload()
      legacyReader.reload()
      if (!root.quietFileHasValue) root.refreshDnd()
    }
  }

  // Omarchy live notifications store watcher.
  FileView {
    id: liveReader
    path: root.livePath
    printErrors: false
    preload: false
    blockAllReads: true
  }
  FileView {
    id: liveWatcher
    path: root.livePath
    watchChanges: true
    printErrors: false
    preload: false
    onFileChanged: {
      liveWatcher.reload()
      liveReader.reload()
      root.processLive(liveReader.text(), !root.liveInitialized)
    }
  }

  // Omarchy history store watcher (used to keep seen keys synchronized and to
  // allow alerts while DND is active if the user sets respectDnd: false).
  FileView {
    id: historyReader
    path: root.historyPath
    printErrors: false
    preload: false
    blockAllReads: true
  }
  FileView {
    id: historyWatcher
    path: root.historyPath
    watchChanges: true
    printErrors: false
    preload: false
    onFileChanged: {
      historyWatcher.reload()
      historyReader.reload()
      root.processHistory(historyReader.text(), !root.historyInitialized)
    }
  }

  Component.onCompleted: {
    root.applyConfig(configReader.text())
    root.refreshDnd()
    root.processLive(liveReader.text(), true)
    root.processHistory(historyReader.text(), true)
  }
}
