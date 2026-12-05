---
name: ats-boards-search
version: 1.0.0
description: >
  Use this skill to search live US job postings straight from company career boards
  hosted on Greenhouse, Lever and Ashby (official public job-board APIs) across a
  curated list of ~100 non-defense hardware / electrical-engineering employers: EV and
  autonomy (Lucid, Zoox, Waymo, Scout), robotics (Figure, Agility, 1X, Zipline),
  energy and fusion (Helion, Commonwealth Fusion, Base Power, Form Energy, Redwood),
  semiconductors / AI hardware (Cerebras, Etched, Tenstorrent, Lightmatter), consumer
  and health hardware (Oura, Whoop, Formlabs, Neuralink) and quant-trading FPGA teams.
  Best for internships and co-ops (--intern) in electrical, hardware, embedded,
  firmware, power, PCB, test/validation and controls engineering. Trigger phrases:
  hardware internships, electrical engineering internship, EE intern, embedded /
  firmware intern, PCB internship, summer 2027 internship, co-op, "who is hiring
  hardware interns", search Greenhouse / Lever / Ashby, company career pages, startup
  hardware jobs in the US, look up this Greenhouse/Lever/Ashby posting.
context: fork
enabled: true  # set to false to keep this portal installed but have /scrape skip it
allowed-tools: Bash(bun run .agents/skills/ats-boards-search/cli/src/cli.ts *)
---

# ATS Boards Search Skill (Greenhouse / Lever / Ashby)

Searches live postings directly from employers' own career boards through the
**official, public, unauthenticated job-board APIs** of Greenhouse, Lever and Ashby.
One request per company board, filtered client-side. No API key, **zero runtime
dependencies** (plain `bun` + `fetch`).

The company list lives in [`companies.json`](companies.json) — 102 verified boards
(63 Greenhouse, 24 Ashby, 15 Lever), each tagged (`ev`, `av`, `aerospace`, `robotics`,
`consumer`, `medtech`, `energy`, `climate`, `semis`, `quantum`, `quant`, `nj-ny`).
**Defense / military / national-security companies are deliberately excluded** (user
deal-breaker); the excluded list and the reason for each is in `url-reference.md`.

Terms: these are the ATS vendors' documented public job-board APIs, intended for
career-site integrations. No login, no scraping of HTML. The CLI rate-limits itself
(4 boards in parallel, 250 ms between Greenhouse/Ashby requests per worker, 1 s
between Lever requests per Lever's `Crawl-delay: 1`).

## When to use this skill

- Find hardware / EE / embedded / firmware / test internships and co-ops at US startups and
  tech companies that hire on Greenhouse, Lever or Ashby
- Narrow by sector (`--tags ev,energy`), by company (`-c zipline,helion`), or location (`-l US`)
- Read the full description, compensation and apply link of one posting (`detail`)

It does **not** cover companies on Workday, iCIMS, Oracle, SmartRecruiters or custom
career sites (Tesla, Apple, NVIDIA, GM, Rivian, Garmin, Sonos...). Use
`simplify-internships-search` and `linkedin-search` for those.

## Commands

### Search

```bash
bun run .agents/skills/ats-boards-search/cli/src/cli.ts search [flags]
```

| Flag | Meaning |
|------|---------|
| `--query`, `-q <terms>` | Keywords matched against the **title** (word-start match; comma or `\|` = OR). Omit to use the default EE set: electrical, hardware, embedded, firmware, power, analog, circuit, pcb, test, validation, controls, electronics, fpga, asic, rf, silicon, mixed-signal, signal integrity, board, ee |
| `--all` | No keyword filter (every title) |
| `--in-description` | Also match keywords in the description (needed for skills like `pcb`, `kicad`, `altium` that rarely appear in titles) |
| `--intern` | Only intern / internship / co-op titles |
| `--year <yyyy>` | Drop titles that name a *different* year (e.g. "Summer 2026 Intern"); year-less titles are kept |
| `--location`, `-l <text>` | `US` (US-location heuristic), `Remote`, or a substring (`"CA"`, `"New York"`); comma = OR |
| `--companies`, `-c <list>` | Company names or slugs from `companies.json` |
| `--tags`, `-t <list>` | Company tags (see above) |
| `--ats <name>` | `greenhouse` \| `lever` \| `ashby` |
| `--jobage <days>` | Posted within N days (first-published / created date) |
| `--page <n>` / `--page-size <n>` | Page through the merged newest-first list (default 100/page) |
| `--limit`, `-n <n>` | Cap results emitted |
| `--format json\|table\|plain` | Default `json` |

A full sweep of all 102 boards takes ~15-30 s.

### Detail

```bash
bun run .agents/skills/ats-boards-search/cli/src/cli.ts detail <id|url> [--format json|plain]
```

`id` is the `id` from search output (`<ats>:<slug>:<postingId>`, e.g.
`ashby:helion:045d97eb-5efd-4e35-90f5-65eebe3363f4`), or a `job-boards.greenhouse.io`,
`jobs.lever.co` or `jobs.ashbyhq.com` posting URL. Returns the full plain-text
description, department, employment type, workplace type and compensation (when published).

### Companies

```bash
bun run .agents/skills/ats-boards-search/cli/src/cli.ts companies [--verify] [--tags ...] [--format table]
```

Lists the configured boards; `--verify` hits every board and reports `ok` / `empty` /
`not_found` (exit 1 if any enabled board is broken). Run it after editing `companies.json`.

## Usage examples

```bash
# Every EE/hardware intern & co-op posting in the US (default keyword set)
bun run .agents/skills/ats-boards-search/cli/src/cli.ts search --intern -l US --format table

# Firmware / embedded internships for summer 2027
bun run .agents/skills/ats-boards-search/cli/src/cli.ts search -q "firmware, embedded" --intern --year 2027 -l US --format table

# PCB-design internships (skill appears in the description, not the title)
bun run .agents/skills/ats-boards-search/cli/src/cli.ts search -q "pcb, kicad, altium" --in-description --intern -l US --format table

# EV and energy companies only, electrical/power roles
bun run .agents/skills/ats-boards-search/cli/src/cli.ts search -q "electrical, power" --intern -t ev,energy --format table

# Near home (NJ / NYC): quant-firm FPGA / hardware internships
bun run .agents/skills/ats-boards-search/cli/src/cli.ts search -q "fpga, hardware" --intern -t nj-ny -l "New York, NJ" --format table

# Full detail for one posting
bun run .agents/skills/ats-boards-search/cli/src/cli.ts detail ashby:helion:045d97eb-5efd-4e35-90f5-65eebe3363f4 --format plain
```

## Output

`search --format json` returns `{ "meta": {...}, "results": [...] }`. `meta` has `count`,
`page`, `totalMatches`, `companiesQueried`, `keywords` and `errors` (per-board failures,
which never abort the run). Each result:

| Field | Notes |
|-------|-------|
| `id` | `<ats>:<slug>:<postingId>` — pass to `detail` |
| `title`, `company`, `location` | `location` joins multiple offices with `; ` |
| `date` | ISO first-published (Greenhouse, Ashby) or created (Lever) date; `null` if absent |
| `updated` | Greenhouse `updated_at`; `null` for Lever/Ashby |
| `url` | Absolute public posting URL (often the company's own careers page with `gh_jid`) |
| `applyUrl` | Direct application URL (Lever/Ashby) or `null` |
| `ats`, `department`, `employmentType`, `workplaceType`, `compensation`, `tags` | `null` when the board does not publish them |
| `snippet` | ~240 chars of description around the first keyword hit |

| Format | Best for |
|--------|----------|
| `json` | Default — `/scrape`, passing ids to `detail` |
| `table` | Quick scanning (company, title, location, date, URL) |
| `plain` | Reading results with snippets; `detail` full text |

Errors go to **stderr** as `{ "error": "...", "code": "..." }` with exit code `1`.

## Notes

- Location is free text per board; `-l US` is a heuristic (US state names/abbreviations,
  major US cities, "United States", "Remote - US"). Check borderline rows.
- `date` for Greenhouse is `first_published`; a long-open evergreen posting can be old
  even when it is still accepting applications. `--jobage` filters on this date.
- Some companies post the same role once per term (Zipline: "Summer 2027" and "Spring 2027").
- The `url` for many Greenhouse companies is their own careers page (`?gh_jid=...`), which
  is the canonical public link Greenhouse returns. Results never point at a portal host the
  way LinkedIn results do; `/scrape` health checks should expect greenhouse.io / lever.co /
  ashbyhq.com or company-domain URLs.
- Slugs change when a company switches ATS. `companies --verify` reports `not_found`; fix
  or remove the entry (see `url-reference.md` for how to find a new slug).
