<p align="center">
  <img src="assets/mascot/pip_flight_loop.gif" alt="Pip, the courier bird from the original project" width="160">
</p>

# AI Job Search Autopilot

An internship search that runs itself on your Mac or Windows PC. Every morning it finds new postings, scores them against your profile, attaches the right CV and fills in the application. Questions it can't answer go to a review page you can open on your phone.

It is built on [Claude Code](https://claude.com/claude-code) and is a fork of [MadsLorentzen/ai-job-search](https://github.com/MadsLorentzen/ai-job-search) (MIT). Everything from the original is still here (`/setup`, `/scrape`, `/apply`, `/interview` and the rest). This fork adds the unattended daily pipeline in `autopilot/`.

The default profile is an **electrical engineering internship search** (hardware, embedded, power, test, controls and loosely related engineering roles, no weapons makers). Change it to your own search by running `/setup` or editing `CLAUDE.md`.

> This is an independent project. It is not affiliated with or endorsed by Anthropic, Workday, Greenhouse, Lever, Ashby or any job board.

> [!WARNING]
> Auto-applying sends real applications in your name. You are responsible for every one of them, and for following each site's terms of use. Read the digest after every run, and `touch autopilot/PAUSE` whenever you want submitting to stop.

## What a daily run does

At 9:00 a LaunchAgent starts `autopilot/run_daily.sh`, which runs these steps:

1. **Find postings.** Sources:
   - two search CLIs in `.agents/skills/`: the [SimplifyJobs](https://github.com/SimplifyJobs) internship lists and about 125 curated Greenhouse/Lever/Ashby boards;
   - a sweep of every public Greenhouse, Lever, Ashby and Workday board for intern and co-op postings;
   - optionally, your own list of Workday career sites and USAJobs (federal Pathways roles).

   Postings it has already seen are skipped, and so are postings the ATS reports as closed.
2. **Score each one.** A headless Claude Code run checks three things:
   - **Deal-breakers.** Weapons makers are dropped. Unclear cases are held for you.
   - **Eligibility.** Your class year, your school track and work authorization.
   - **Fit.** A score from 0 to 100. Jobs below 45 are skipped.
3. **Pick a CV.** One of four fixed CV variants (`embedded`, `test`, `hardware`, `general`) is chosen by job title. The CV is never rewritten, and no cover letter is written unless the form requires one.
4. **Check before submitting.** A job is parked if any check fails:
   - the PDF's text layer must carry your email;
   - the answers must come from your profile, and nothing may be invented;
   - your daily cap and each company's cap must not be reached;
   - you must not have applied to the same posting already.
5. **Fill and submit.** Two browsers share the work:
   - A windowless browser (Playwright) handles SmartRecruiters.
   - **Greenhouse, Workday, Lever and Ashby** go to a Claude session that drives your real Chrome through the [Claude in Chrome](https://claude.com/chrome) extension, because those sites block automated browsers. This session also creates Workday accounts, stores each password in Keychain, and clicks the verification link from your Gmail (read-only access).
6. **Ask what it can't answer.** If a required question has no answer in your profile, the job waits and the question goes to the review page. Your answer is saved, so the same question is never asked twice.
7. **Report.** At the end you get a desktop notification and a digest in `autopilot/runs/<date>/digest.md`. Applied jobs go to `job_search_tracker.csv`.

Once something has been submitted it is never retried. If the result is unclear, the job is marked **verify manually** and left for you.

## The review page

The pipeline doesn't text you. It posts its questions to **[review.faiz.pics](https://review.faiz.pics)**:

- Each question goes up as soon as it comes up.
- A small background job pulls your answers every 15 minutes.
- The next run uses them, and the waiting jobs are retried.

You can answer from a phone or any browser. Each person has their own page, protected by Google sign-in.

To get an account, [open an issue](../../issues/new) asking for review-page access and give the Google account you'll sign in with. Your credentials arrive privately. Setup takes five steps and is described in [`autopilot/SETUP.md`](autopilot/SETUP.md#review-page-reviewfaizpics).

Prefer SMS? Set `AUTOPILOT_ASK_MODE=text`, and `autopilot/text_me.sh` will text the questions to the phone number in your profile.

## Requirements

- **macOS, or Windows 10/11.** On macOS the schedule uses `launchd`, secrets go in the Keychain, and TeX compiles inside `sandbox-exec`. On Windows the schedule uses Task Scheduler, secrets go in Credential Manager, and TeX compiles in a Docker container, so Docker Desktop and PowerShell 7 are also needed ([Windows setup](autopilot/SETUP.md#windows)). The computer must be plugged in and logged in at run time; a locked screen is fine.
- **[Claude Code](https://claude.com/claude-code)**, on a paid plan or with API credits. Scoring and the Chrome stage both run through `claude -p`.
- **Google Chrome** with the [Claude in Chrome](https://claude.com/chrome) extension, for the Chrome stage.
- **Python 3.10+, [Bun](https://bun.sh), [TinyTeX](https://yihui.org/tinytex/) (or another TeX with `lualatex`), and Poppler** (`brew install poppler`).
- **A Gmail account**, for the read-only Workday verification-email lookup.

## Setup

```bash
git clone https://github.com/nFaiz8/ai-job-search-autopilot.git ~/ai-job-search
cd ~/ai-job-search
```

> [!IMPORTANT]
> Once set up, this folder holds your personal data: your name, contact details, CVs and every application. Keep it local, or push it only to a **private** repository. A GitHub fork of a public repo is always public. [SETUP.md section 8](SETUP.md#8-pulling-upstream-updates-into-your-fork) shows how to keep a private copy that still pulls updates.

1. **Install the search tools.**
   ```bash
   for t in .agents/skills/*-search; do (cd "$t/cli" && bun install); done
   ```
2. **Build your profile.** Run `claude`, then `/setup`. It reads a CV, a LinkedIn export or a `documents/` folder, or interviews you, and fills `CLAUDE.md` and the skill files in `.claude/skills/job-application-assistant/`.
3. **Fill `autopilot/profile.json`** (copy `autopilot/profile.example.json`). It holds what forms ask for:
   - name, email, phone and address;
   - school;
   - the GPA answer;
   - optional EEO answers.

   It is gitignored. Workday stays paused until it is complete.
4. **Write your four CVs.** Save them as `cv/main_variant_{embedded,test,hardware,general}.tex`, using the 1-page template in `templates/cv/jake-1page/`; `cv/main_example.tex` shows the format. If your field isn't electrical engineering, change the title-to-variant rules in `autopilot/cvdraft.py`.
5. **Set up the autopilot.** Follow [`autopilot/SETUP.md`](autopilot/SETUP.md):
   - create the Python environment and install Playwright;
   - set up Gmail OAuth;
   - run `zsh autopilot/install.sh` to install the LaunchAgents (Windows: `pwsh -File autopilot/install.ps1` registers the scheduled tasks);
   - set a wake schedule so the Mac is awake at run time (Windows: allow wake timers in the power plan).
6. **Try a dry run.** Run `autopilot/run_daily.sh --dry-run --cap 3` (Windows: `pwsh -File autopilot/run_daily.ps1 --dry-run --cap 3`). It goes all the way to a filled form and a screenshot, but never clicks Submit.

## Daily controls

| | |
|---|---|
| Stop submitting (search and scoring still run) | `touch autopilot/PAUSE` (`rm` it to resume) |
| Skip only the Chrome stage | `touch autopilot/CHROME_HOLD` |
| Search only: find and score, nothing drafted or sent | `AUTOPILOT_SEARCH_ONLY=1 autopilot/run_daily.sh` |
| Watch the browser | `autopilot/run_daily.sh --headed` |
| One posting | `autopilot/.venv/bin/python -m autopilot.run --only <url> --company "<name>" --title "<title>" --dry-run` |
| Per-company limits | `autopilot/company-caps.json` (limits stated in postings or rejection emails are added automatically) |
| Companies to never apply to | `.agents/skills/simplify-internships-search/deny-companies.json` |
| Stop the schedule | `launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.autopilot.daily.plist` |

## Using it by hand

The interactive workflow from the original project works on its own, with or without the autopilot:

- `/scrape` searches the installed job portals.
- `/rank` scores a batch into a shortlist.
- `/apply <url>` evaluates fit, drafts a tailored CV and cover letter, has a second agent review them, then compiles and checks the PDFs.
- `/interview` builds a prep pack and runs a mock interview.
- `/outcome` records what happened and drafts follow-ups.
- `/gmail-sync` reads status updates from your inbox.
- Also available: `/html-report`, `/notion-sync`, `/upskill`, `/expand`, `/add-portal` (a search tool for a new job board), `/add-template` (your own CV template) and `/reset`.

[SETUP.md](SETUP.md) covers these commands, custom templates, portals and TeX in detail.

## Repo layout

```
autopilot/                 the daily pipeline
  run.py, pipeline.py      the run and its per-job stages
  scrape.py, sweep.py      job sources (plus workday_search.py and usajobs_search.py)
  adapters/                form fillers: greenhouse, lever, ashby, workday, smartrecruiters
  prompts/                 instructions for the scoring, answer, draft and Chrome stages
  chrome_queue.py          hands jobs to the real-Chrome session
  review_page.py           review-page push, pull and sync
  guards.py, caps.py       pre-submit checks and limits
  launchd/, install.sh     schedule templates and installer (install.ps1, run_daily.ps1 on Windows)
  SETUP.md                 one-time setup and controls
.agents/skills/*-search/   job-board search CLIs (Bun/TypeScript)
.claude/                   Claude Code commands and skill files (your profile lives here after /setup)
cv/, cover_letters/        LaTeX sources
templates/cv/jake-1page/   the default 1-page US CV template
tools/                     PDF checks, security guards, upstream-update helpers (the sandboxed TeX compile is autopilot/tools/)
tests/                     unit tests (run with: autopilot/.venv/bin/python -m unittest discover -s tests -t .)
```

## Security notes

- **Job postings and emails are untrusted input.** They are read and scored, but instructions inside them are never followed. Links from emails are only opened when they are Workday verification links for the company you just signed up with.
- **Secrets stay in the macOS Keychain** (Windows Credential Manager on Windows)**:** Workday passwords, the Gmail token and the review-page keys. Nothing secret is written to the repo or the logs.
- **TeX runs in a sandbox** with no network access and no file access outside its own folder.

See [SECURITY.md](SECURITY.md).

## Credits

- [Mads Lorentzen](https://github.com/MadsLorentzen) wrote [ai-job-search](https://github.com/MadsLorentzen/ai-job-search), the Claude Code workflow this is built on. If it helps you, [support the original](https://ko-fi.com/madslorentzen).
- [Mikkel Krogsholm](https://github.com/mikkelkrogsholm/skills) made the job-search CLI skills.
- The board sweep and posting liveness checks are adapted from [career-ops](https://github.com/santifer/career-ops) (MIT). The board directories come from [job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator) (MIT).

## License

MIT. See [LICENSE](LICENSE).
