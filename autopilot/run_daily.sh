#!/bin/zsh
# launchd entry point for the internship autopilot. Extra args pass through (e.g. --dry-run).
set -u
REPO="${0:A:h:h}"   # the checkout this script lives in
export PATH="$HOME/Library/TinyTeX/bin/universal-darwin:/opt/homebrew/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
cd "$REPO" || exit 1
mkdir -p autopilot/logs
# One run_daily at a time: a second copy would rebuild the Chrome queue under a running Chrome session and
# two sessions would apply to the same jobs (2026-11-16: a duplicate Skydio application). lockf exits 75 if held.
if [[ -z "${AUTOPILOT_DAILY_LOCKED:-}" ]]; then
  AUTOPILOT_DAILY_LOCKED=1 exec /usr/bin/lockf -t 0 autopilot/.daily.lock "$0" "$@"
fi
LOG="autopilot/logs/$(date +%F).log"
# Greenhouse and Workday go to the real-Chrome stage (see routing.py; Workday 2026-11-17: 22 automated attempts,
# 0 submits - account creation/verification fails headless, while the extension in real Chrome handles it). Override with AUTOPILOT_CHROME_ATS= to submit it here.
export AUTOPILOT_CHROME_ATS="${AUTOPILOT_CHROME_ATS-greenhouse,workday}"
echo "=== $(date) start $*" >>"$LOG"
# review.faiz.pics (autopilot/review_page.py, only when review-page.json exists): first save the answers the candidate typed
# there, so this run's jobs already use them; a failure never blocks the run.
[[ "$*" != *--dry-run* ]] && { autopilot/.venv/bin/python -m autopilot.review_page pull >>"$LOG" 2>&1 || echo "review page pull failed" >>"$LOG"; }
caffeinate -i autopilot/.venv/bin/python -m autopilot.run "$@" >>"$LOG" 2>&1
rc=$?
echo "=== $(date) exit $rc" >>"$LOG"
busy=0
tail -3 "$LOG" | grep -q "another autopilot run is in progress" && busy=1

# Stage 8: a Claude session in the user's real Chrome works the jobs the windowless browser could not finish
# (Workday accounts, unsupported portals). Skipped on dry runs, when paused, with an empty queue, or when the
# main run could not start because another run holds the lock (that run's own chrome stage will follow).
# autopilot/CHROME_HOLD: skip only this stage (e.g. while unattended Submit clicks are being refused).
# AUTOPILOT_SEARCH_ONLY=1 (paths.SEARCH_ONLY, off by default): nothing is drafted or submitted, so no Chrome stage.
if [[ $busy == 0 && "${AUTOPILOT_SEARCH_ONLY:-0}" != 1 && "$*" != *--dry-run* && ! -e autopilot/PAUSE && ! -e autopilot/CHROME_HOLD && "${AUTOPILOT_CHROME:-1}" == 1 ]]; then
  QUEUE=$(autopilot/.venv/bin/python -m autopilot.chrome_queue build --cap 30 2>>"$LOG")
  if [[ -n "$QUEUE" && "$(cat "$QUEUE")" != "[]" ]]; then
    RESULTS="${QUEUE:h}/chrome-results.json"
    # The session may only Edit this file (Write allow-rules don't match file permissions), and Edit can't create
    # a file: start it as an empty list. An earlier pass's results are archived, already recorded.
    [[ -s "$RESULTS" ]] && mv "$RESULTS" "${RESULTS:r}-$(date +%H%M%S).json"
    print -r -- "[]" > "$RESULTS"
    PROMPT=$(sed -e "s|\$queue_path|$QUEUE|g" -e "s|\$results_path|$RESULTS|g" -e "s|\$python|autopilot/.venv/bin/python|g" autopilot/prompts/chrome.md)
    echo "=== $(date) chrome stage: $(grep -c '"company"' "$QUEUE") jobs" >>"$LOG"
    caffeinate -i claude -p --chrome --model sonnet "$PROMPT" \
      --allowedTools "mcp__claude-in-chrome__*" "Read" "Edit(/${RESULTS})" \
        "Bash(autopilot/.venv/bin/python -c *)" "Bash(autopilot/.venv/bin/python -m autopilot.chrome_queue verify-link *)" "Bash(autopilot/text_me.sh *)" "Bash(autopilot/.venv/bin/python -m autopilot.ask_user ask *)" \
      </dev/null >>"$LOG" 2>&1
    echo "=== $(date) chrome stage exit $?" >>"$LOG"
    [[ -s "$RESULTS" ]] && autopilot/.venv/bin/python -m autopilot.chrome_queue record "$RESULTS" >>"$LOG" 2>&1
  fi
fi
[[ "$*" != *--dry-run* ]] && { autopilot/.venv/bin/python -m autopilot.review_page push >>"$LOG" 2>&1 || echo "review page push failed" >>"$LOG"; }
exit $rc
