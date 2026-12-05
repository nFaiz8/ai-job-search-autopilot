---
name: simplify-internships-search
version: 1.0.0
description: >
  Use this skill to find OPEN US tech internships from the SimplifyJobs / Pitt CSC
  "Summer 2027 Internships" list on GitHub — the most widely used community-maintained
  internship tracker — filterable by category (Hardware Engineering, Software
  Engineering, Data Science/AI/ML, Quantitative Finance, Product Management), keyword
  and location, with direct apply links. Also covers the Off-Season (spring/fall co-op)
  list. Closed (🔒) roles and weapons-maker rows are excluded. Trigger phrases:
  summer 2027 internships, hardware engineering internships, electrical engineering
  intern, EE internship, embedded / firmware internship, co-op, Simplify internship
  list, Pitt CSC list, "which hardware internships are still open", internships near
  New Jersey / New York, off-season internship, spring 2027 co-op.
context: fork
enabled: true  # set to false to keep this portal installed but have /scrape skip it
allowed-tools: Bash(bun run .agents/skills/simplify-internships-search/cli/src/cli.ts *)
---

# Simplify Internships Search Skill

Reads the [SimplifyJobs/Summer2027-Internships](https://github.com/SimplifyJobs/Summer2027-Internships)
README (one request to `raw.githubusercontent.com`, branch `dev`, falling back to `main`)
and returns **open** internship listings. No authentication, **zero runtime
dependencies**. The list is US-centric and updated daily by Simplify and the Pitt CSC.

- Closed roles (🔒) are always dropped (the active README mostly holds open roles; the
  Off-Season README still carries thousands of 🔒 rows).
- Rows from companies in [`deny-companies.json`](deny-companies.json) — weapons
  makers only (loosened 2026-11-15) — are **hidden by default**
  (user deal-breaker). Edit that file to add or remove companies; `--include-denied`
  shows them.
- Apply links have Simplify's tracking parameters (`utm_*`, `ref=Simplify`) stripped; all
  other parameters (e.g. `gh_jid`) are kept so the link still works.

Terms: GitHub raw content of a public repository, fetched once per command — public data,
no login, no rate-limit concern at this volume.

## When to use this skill

- See every open Hardware Engineering internship (or another section) in one call
- Find EE / embedded / firmware / test internships at large companies on Workday, iCIMS,
  Oracle, SmartRecruiters etc. that `ats-boards-search` cannot reach (NVIDIA, AMD, Marvell,
  Applied Materials, GM, Rivian, Garmin, Cirrus Logic, onsemi...)
- Check whether a role is still listed as open

## Commands

### Search

```bash
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts search [flags]
```

| Flag | Meaning |
|------|---------|
| `--section`, `-s <name>` | Section substring (comma = OR): `hardware`, `software`, `data science`, `quantitative`, `product` |
| `--query`, `-q <terms>` | Keywords matched against role title + company (word-start match; comma = OR) |
| `--ee` | Add the default EE keyword set: electrical, hardware, embedded, firmware, power, analog, circuit, pcb, test, validation, controls, electronics, fpga, asic, rf, silicon, mixed-signal, signal integrity, board, ee |
| `--location`, `-l <text>` | `US` (heuristic: "City, ST", NYC, SF, "Remote in USA"), `Remote`, or a substring (`NJ`, `New York`); comma = OR |
| `--jobage <days>` | Only rows whose Age column is <= N days (`/scrape` uses 14) |
| `--exclude-advanced-degree` | Drop 🎓 rows (Master's / PhD / MBA required) |
| `--include-denied` | Show rows from `deny-companies.json` companies |
| `--list summer\|offseason` | `README.md` (default) or `README-Off-Season.md` (spring/fall terms; adds `terms`) |
| `--repo <owner/name>` | Default `SimplifyJobs/Summer2027-Internships` (switch to `Summer2028-Internships` next cycle) |
| `--page <n>` / `--page-size <n>` | Page through matches in list order (newest first; default 100/page) |
| `--limit`, `-n <n>` | Cap results emitted |
| `--format json\|table\|plain` | Default `json` |

### Detail

```bash
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts detail <id|simplify-url> [--format json|plain]
```

`id` is the listing `id` from search output (Simplify's posting uuid) or a
`simplify.jobs/p/<uuid>` URL. Returns the row (section, flags, age, apply URL). When the
apply URL is a public Greenhouse / Lever / Ashby posting, the full description is fetched
from that ATS's public API; otherwise `description` is `null` — open the apply URL.

## Usage examples

```bash
# All open US hardware-engineering internships
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts search -s hardware -l US --format table

# Firmware / embedded roles in the hardware section
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts search -s hardware -q "firmware, embedded" -l US --format table

# EE-flavoured roles in ANY section near home (NJ / NYC), bachelor's-eligible only
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts search --ee -l "NJ, New York, NYC" --exclude-advanced-degree --format table

# Posted in the last 7 days
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts search -s hardware -l US --jobage 7 --format table

# Spring / fall 2027 co-ops
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts search -s hardware --list offseason -l US --format table

# Detail for one listing
bun run .agents/skills/simplify-internships-search/cli/src/cli.ts detail a2005a82-4241-4a44-8cc5-31c415670ba9 --format plain
```

## Output

`search --format json` returns `{ "meta": {...}, "results": [...] }`. `meta` has `count`,
`page`, `totalMatches`, `source` (the raw URL used), `sections`, `rowsParsed`,
`closedSkipped`, `deniedSkipped`. Each result:

| Field | Notes |
|-------|-------|
| `id` | Simplify posting uuid (or a stable hash when a row has no Simplify link) |
| `title`, `company`, `location` | `↳` rows inherit the company above; multi-location cells joined with `; ` |
| `date` | **Approximate** posting date (YYYY-MM-DD) computed from the Age column |
| `age` | Raw Age cell (`0d`, `12d`, `1mo`) |
| `url` | Direct employer apply URL, tracking params stripped (Simplify page if no direct link) |
| `simplifyUrl` | Simplify listing page |
| `section`, `terms` | Category; `terms` only on the Off-Season list (`Spring 2027`, ...) |
| `flags` | `advancedDegree` 🎓, `noSponsorship` 🛂, `usCitizenship` 🇺🇸, `hot` 🔥 |
| `closed` | Always `false` in search output (closed rows are dropped) |
| `snippet` | Always `null` (the list has no descriptions; use `detail`) |

Errors go to **stderr** as `{ "error": "...", "code": "..." }` with exit code `1`.

## Notes

- All rows are internships/co-ops already; there is no `--intern` flag.
- The Summer list includes some non-summer terms in titles; the Off-Season list is the
  dedicated source for spring/fall co-ops.
- The same role is sometimes listed twice with different apply URLs (two ATS
  requisitions); dedupe on company + title + location when merging with other portals.
- The deny-list matches exact normalized company names (case/punctuation ignored); if a
  defense company slips through under a new spelling, add it as an alias.
- If `rowsParsed` drops to 0 the README format changed: the command exits 1 with
  `PARSE_FAILED`; see `url-reference.md` for the parsing anchors.
