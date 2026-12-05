# Internship autopilot - one-time setup and daily controls

## One-time setup
1. Python env: `python3 -m venv autopilot/.venv && autopilot/.venv/bin/pip install -r autopilot/requirements.txt && autopilot/.venv/bin/python -m playwright install chromium`
2. Fill `autopilot/profile.json` (candidate name, email, phone, school, GPA answer, street address, degrees; see `profile.example.json`). Workday applications stay paused until it is complete.
3. Gmail (read-only, for Workday verification emails to your email address):
   1. console.cloud.google.com, signed in as <your-email>: create a project, enable the Gmail API.
   2. OAuth consent screen: External; add <your-email> as a test user; then **Publish app** (In production).
      An app left in Testing gets refresh tokens that expire after 7 days. The unverified-app warning at consent is
      expected for a personal app; continue past it.
   3. Credentials -> Create OAuth client ID -> Desktop app -> download JSON to `autopilot/gmail_client_secret.json` (gitignored).
   4. `autopilot/.venv/bin/python -m autopilot.gmail authorize autopilot/gmail_client_secret.json` and approve the
      read-only scope. The token goes to Keychain item `autopilot-gmail`.
4. Poppler (`brew install poppler`): every résumé / cover letter is checked with `pdftotext` before upload (a real PDF
   whose text carries your email address); without it every job parks. The draft stage compiles only through
   `autopilot/tools/compile_tex.py`, which runs TeX under macOS `sandbox-exec` (no network, no reads outside TinyTeX and
   the document's folder) and copies nothing into `submit/` - the autopilot itself copies the compiled PDFs there.
5. Schedule: `autopilot/install.sh` (run from `<repo>`, e.g. `~/ai-job-search`; it installs the LaunchAgents `com.autopilot.daily`, `com.autopilot.decisions` and, only if `autopilot/review-page.json` exists, `com.autopilot.review-sync`, filling in this checkout's path from `autopilot/launchd/*.plist.template`), then `sudo pmset repeat wakeorpoweron MTWRFSU 08:55:00`.
   The Mac must be plugged in and logged in (the screen may be locked).

## Windows
The same pipeline runs on Windows 10/11. What differs from the macOS steps above:
- Requirements: [PowerShell 7](https://aka.ms/powershell) (`pwsh`), [Docker Desktop](https://www.docker.com/products/docker-desktop/), Python 3.10+, Bun, Chrome with the Claude in Chrome extension, and Poppler's `pdftotext` on `PATH` (`scoop install poppler` or `choco install poppler`). No local TeX install is needed.
- Python env: `py -3 -m venv autopilot/.venv; autopilot/.venv/Scripts/python -m pip install -r autopilot/requirements.txt; autopilot/.venv/Scripts/python -m playwright install chromium`. Use `autopilot/.venv/Scripts/python` wherever this file says `autopilot/.venv/bin/python`.
- TeX sandbox: `compile_tex.py` runs TeX in the `texlive/texlive` container with no network, a read-only root, and only the document's folder (read-only) and a private output directory mounted. Docker Desktop must be running at run time; without Docker every compile is refused and the job parks. `AUTOPILOT_TEX_IMAGE` overrides the image.
- Secrets: `keyring` stores them in Windows Credential Manager under the same item names this file gives for the Keychain.
- Schedule: from the repo, run `pwsh -File autopilot/install.ps1`. It registers the Task Scheduler tasks `\Autopilot\daily` (09:00, wakes the PC), `\Autopilot\decisions` and, when `review-page.json` exists, `\Autopilot\review-sync`, and pulls the TeX Live image (several GB, once). Waking needs "Allow wake timers" enabled in the power plan. The tasks run only while you are logged in; a locked screen is fine.
- Manual runs: `pwsh -File autopilot/run_daily.ps1 --dry-run --cap 3`. Pause and hold files work as on macOS (`New-Item autopilot/PAUSE`).
- Stop the schedule: `Unregister-ScheduledTask -TaskPath '\Autopilot\' -TaskName daily -Confirm:$false` (likewise `decisions`, `review-sync`).
- macOS only: texting (`AUTOPILOT_ASK_MODE=text`, `text_me.sh`) goes through Messages, and `chrome_accounts.py` drives Chrome through AppleScript. Use the review page for questions.
- Tests: `$env:PYTHONUTF8 = '1'; autopilot/.venv/Scripts/python -m unittest discover -s tests -t .` (some fixtures are UTF-8 and Python's default encoding on Windows is the ANSI code page).

## Daily controls
- Results: macOS notification at the end of each run; full digest at `autopilot/runs/<date>/digest.md`; log at `autopilot/logs/<date>.log`.
- Pause submitting (everything else still runs): `touch autopilot/PAUSE`. Resume: `rm autopilot/PAUSE`.
- Manual runs: `autopilot/run_daily.sh --dry-run`, `autopilot/run_daily.sh --cap 3`. The browser runs with no window;
  add `--headed` to watch it.
- One posting: `autopilot/.venv/bin/python -m autopilot.run --only <url> --company "<name>" --title "<title>" --dry-run`
- "Verify manually" items: check your email or the portal. If it went through, run `/outcome <company>` to mark it applied.
  Either way clear the block: `autopilot/.venv/bin/python -c "from autopilot.markers import Markers; Markers(__import__('pathlib').Path('autopilot/markers')).clear('<job key>')"`
  (the job key is the marker's file name in `autopilot/markers/` without its `.submitting` extension). Each submit also
  writes a posting marker named `<ats>.<board>.<job id>.submitting`, which blocks the same posting under any other title
  or URL form; clearing either name clears both.
- Workday accounts: `autopilot/accounts.csv`; passwords are in Keychain under `autopilot-workday-<tenant>` (Keychain Access app).
  A tenant with status `exists-manual` (an account already existed for the email) or `locked` (two failed sign-ins)
  is never signed in to: fix the account by hand, put the real password in its Keychain item, then change the
  status in `accounts.csv` to `active`.
- New per-company limits: add to `autopilot/company-caps.json`. Stated limits are also recorded there automatically (evaluation `caps_found` with scope "company", the Chrome stage, rejection emails), always keeping the stricter rule; there is no default cap, so a company that states no maximum is not limited. New defense companies: add to `.agents/skills/simplify-internships-search/deny-companies.json`.
- Stop the schedule: `launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.autopilot.daily.plist` (likewise `com.autopilot.decisions` and `com.autopilot.review-sync`).
- Search-only mode (off by default): `AUTOPILOT_SEARCH_ONLY=1 autopilot/run_daily.sh` (or `export` it in the launchd
  environment) scrapes and scores postings, records the ones that pass the veto, eligibility and fit gates in
  `autopilot/found.json` (plus `runs/<date>/stats.json`) and stops: nothing is drafted, filled or submitted, and the
  Chrome stage is skipped. Unset the variable to go back to the normal draft-and-submit flow.
- Optional job sources (the default run is unchanged without them): USAJobs (federal Pathways / student trainee
  engineering postings) reads `autopilot/usajobs.json` (copy `usajobs.example.json`, fill in the registered email and API
  key; the file is gitignored) or else the Keychain items `autopilot-usajobs` / `api_key` and `email`; with neither it is
  skipped with one log line. `AUTOPILOT_USAJOBS=0` turns it off. Curated Workday sites go in
  `autopilot/workday-companies.json` (`[{"name": ..., "url": "https://<tenant>.wdN.myworkdayjobs.com/<Site>"}]`, empty by
  default); they are searched by engineering keyword and read through the Workday API. `AUTOPILOT_WORKDAY=0` turns it off.

## Review page (review.faiz.pics)
Questions the pipeline cannot answer are pushed to the hosted review page right away, and your answers are pulled back every 15 minutes by the `com.autopilot.review-sync` agent, so you can answer from a phone or any browser.
1. Access: open a GitHub issue on this repository asking for a review-page account. You will receive, privately, a person id, a sync key, and the Cloudflare Access service token id and secret.
2. Store the credentials in the macOS Keychain (account `review`): items `autopilot-review-sync-key-<person>`, `autopilot-review-cf-id` and `autopilot-review-cf-secret`. Alternatively set the environment variables `AUTOPILOT_REVIEW_SYNC_KEY`, `AUTOPILOT_REVIEW_CF_ID` and `AUTOPILOT_REVIEW_CF_SECRET`.
3. Copy `autopilot/review-page.example.json` to `autopilot/review-page.json` and set `person` to your person id.
4. Run `autopilot/install.sh` again so the `com.autopilot.review-sync` agent is installed (it is skipped while `review-page.json` is missing).
5. Open https://review.faiz.pics and sign in with the Google account you gave in the issue.

Texting is an optional alternative: set `AUTOPILOT_ASK_MODE=text` and unanswerable questions are sent by `autopilot/text_me.sh` to the phone number in `profile.json` `candidate.phone`.

## Responsible use
Auto-applying must respect each site's terms of use. You are responsible for everything submitted in your name; review the digest after every run and use `touch autopilot/PAUSE` whenever you want it to stop submitting.
