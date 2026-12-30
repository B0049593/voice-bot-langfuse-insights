#!/bin/zsh
# Manage Airtel Wi-Fi Voice Bot macOS launchd schedules: status | load | unload
set -euo pipefail

AGENTS_DIR="$HOME/Library/LaunchAgents"
LABELS=(
  "com.airtel.wifibot.hourly-digest"
  "com.airtel.wifibot.p0-alerts"
  "com.airtel.wifibot.eod-summary"
)

mkdir -p /Users/B0049593/voice-bot-langfuse-insights/logs

case "${1:-status}" in
  load)
    for lbl in "${LABELS[@]}"; do
      launchctl bootout "gui/$(id -u)/$lbl" 2>/dev/null || true
      launchctl bootstrap "gui/$(id -u)" "$AGENTS_DIR/$lbl.plist"
      echo "[LOADED] $lbl"
    done
    ;;
  unload)
    for lbl in "${LABELS[@]}"; do
      launchctl bootout "gui/$(id -u)/$lbl" 2>/dev/null || true
      echo "[UNLOADED] $lbl"
    done
    ;;
  status)
    launchctl list | grep "com.airtel.wifibot" || echo "No wifibot launchd agents currently loaded."
    ;;
  *)
    echo "Usage: $0 {status|load|unload}"
    exit 1
    ;;
esac
