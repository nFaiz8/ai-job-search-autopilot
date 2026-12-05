#!/bin/zsh
# Install (or reinstall) the autopilot LaunchAgents, filling in this checkout's path.
#   com.autopilot.daily        run_daily.sh at 09:00
#   com.autopilot.decisions    decision-email watcher, every 30 min
#   com.autopilot.review-sync  review page: pull answers / push questions, every 15 min (only if review-page.json exists)
# Uninstall one: launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/<label>.plist
set -eu
REPO="${0:A:h:h}"
AGENTS="$HOME/Library/LaunchAgents"
mkdir -p "$REPO/autopilot/logs" "$AGENTS"
for old in "$AGENTS"/com.*.autopilot{,-decisions}.plist(N); do      # labels used before the templates
  launchctl bootout "gui/$(id -u)" "$old" 2>/dev/null || true; rm -f "$old"
done
for tpl in "$REPO"/autopilot/launchd/*.plist.template; do
  label="${${tpl:t}%.plist.template}"
  [[ $label == com.autopilot.review-sync && ! -f "$REPO/autopilot/review-page.json" ]] && { echo "skip $label (no review-page.json)"; continue; }
  dest="$AGENTS/$label.plist"
  sed "s#__REPO__#$REPO#g" "$tpl" > "$dest"
  plutil -lint "$dest" >/dev/null
  launchctl bootout "gui/$(id -u)" "$dest" 2>/dev/null || true
  sleep 1                                 # bootout is asynchronous; an immediate bootstrap can fail with EIO
  launchctl bootstrap "gui/$(id -u)" "$dest"
  echo "installed $label"
done
echo "To wake the Mac before each run, run once:  sudo pmset repeat wakeorpoweron MTWRFSU 08:55:00"
