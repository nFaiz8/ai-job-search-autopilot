#!/bin/zsh
# Text a short message through macOS Messages (iMessage, falling back to SMS via the paired iPhone).
# Usage: autopilot/text_me.sh "message"     Number: $AUTOPILOT_TEXT_TO, default the profile phone.
set -u
TO="${AUTOPILOT_TEXT_TO:-}"
if [ -z "$TO" ]; then
  PROFILE="${AUTOPILOT_PROFILE:-${0:A:h}/profile.json}"
  TO="$(/usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("candidate", {}).get("phone", ""))' "$PROFILE" 2>/dev/null)"
fi
if [ -z "$TO" ]; then
  echo "text_me.sh: no number: set AUTOPILOT_TEXT_TO or candidate.phone in autopilot/profile.json" >&2
  exit 1
fi
MSG="${1:?message}"
MSG="${MSG[1,600]}"
osascript - "$TO" "$MSG" <<'OSA'
on run argv
  set toNum to item 1 of argv
  set msg to item 2 of argv
  tell application "Messages"
    try
      set svc to 1st account whose service type = iMessage
      send msg to participant toNum of svc
    on error
      set svc to 1st account whose service type = SMS
      send msg to participant toNum of svc
    end try
  end tell
end run
OSA
