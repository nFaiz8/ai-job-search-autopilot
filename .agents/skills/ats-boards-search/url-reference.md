# ATS Job-Board APIs: URL Reference

Three applicant-tracking systems publish an official, public, unauthenticated JSON
"job board" API for every customer that has a public careers page. This skill fetches
one board per company listed in `companies.json` and filters client-side.

Investigated and verified live on 2026-10-10.

## Terms / access check

| ATS | Docs | Auth | robots.txt (API host) | Verdict |
|-----|------|------|-----------------------|---------|
| Greenhouse | Job Board API (`developers.greenhouse.io/job-board.html`): GET endpoints are public, no key | none | `boards-api.greenhouse.io/robots.txt`: only `/embed/` disallowed | OK |
| Lever | Postings API (`github.com/lever/postings-api`): public postings, no key | none | `api.lever.co/robots.txt`: `Allow: /`, `Crawl-delay: 1` (the CLI waits 1 s between Lever requests) | OK |
| Ashby | Public Job Posting API (`developers.ashbyhq.com/docs/public-job-posting-api`): no key | none | `api.ashbyhq.com/robots.txt` returns 401 (no rules published) | OK |

All three APIs exist for exactly this purpose (careers-site and job-aggregator
integrations). No HTML scraping, no login, no personal-use restriction needed. The CLI
uses the honest UA `Mozilla/5.0 (compatible; ats-boards-cli/1.0)`, 4 boards in parallel,
a per-worker delay (250 ms Greenhouse/Ashby, 1000 ms Lever), and exponential backoff with
jitter on 429/5xx (max 6 retries). Nothing is cached to disk.

## Greenhouse

```
GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true   # all postings + HTML content
GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}           # one posting (detail)
GET https://boards-api.greenhouse.io/v1/boards/{slug}                     # board name (used to verify a slug)
```

Response: `{ "jobs": [...], "meta": { "total": N } }`. Unknown slug: 404 `{"status":404,"error":"Job not found"}`.

| Field | Used as |
|-------|---------|
| `id` | posting id |
| `title` | title |
| `location.name` | location (free text) |
| `first_published` | `date` (fallback `updated_at`) |
| `updated_at` | `updated` |
| `absolute_url` | `url` — often the company's own careers page with `?gh_jid=<id>` |
| `departments[0].name` | department |
| `content` | description — **HTML that is itself entity-escaped** (`&lt;p&gt;`): decode entities once, then strip tags |
| `company_name` | display name in `detail` when the board is not in `companies.json` |

Quirks: some boards live on the EU instance and return `job-boards.eu.greenhouse.io`
URLs (IMC) — the same `boards-api.greenhouse.io` endpoint still serves them. No
compensation or employment-type fields in the public API.

## Lever

```
GET https://api.lever.co/v0/postings/{slug}?mode=json          # all postings (full content)
GET https://api.lever.co/v0/postings/{slug}/{postingId}        # one posting (detail)
```

Response: a JSON array. Unknown slug or posting: 404 `{"ok":false,"error":"Document not found"}`.
`&limit=N` is supported (used only by the slug prober). EU-hosted accounts use
`api.eu.lever.co` (none in the current list).

| Field | Used as |
|-------|---------|
| `id` (uuid) | posting id |
| `text` | title |
| `categories.allLocations[]` / `categories.location` | location (joined with `; `) |
| `categories.commitment` | employmentType ("Intern", "Internship", "Full Time"...) |
| `categories.department` / `.team` | department |
| `createdAt` (epoch ms) | `date` |
| `hostedUrl` / `applyUrl` | `url` / `applyUrl` |
| `workplaceType` | onsite / hybrid / remote |
| `salaryRange {min,max,currency,interval}` | compensation |
| `openingPlain`, `descriptionBodyPlain` (or `descriptionPlain`), `lists[{text,content(HTML)}]`, `additionalPlain` | description (concatenated) |

## Ashby

```
GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
```

Response: `{ "apiVersion": "1", "jobs": [...] }`. Unknown slug: 404 (`Not Found`). There is
**no single-posting endpoint** — `detail` fetches the board and selects the id.

| Field | Used as |
|-------|---------|
| `id` (uuid) | posting id |
| `title` | title |
| `location` + `secondaryLocations[].location` | location |
| `publishedAt` | `date` |
| `jobUrl` / `applyUrl` | `url` / `applyUrl` |
| `department` / `team` | department |
| `employmentType` | `FullTime`, `Intern`, ... |
| `workplaceType` | `OnSite`, `Hybrid`, `Remote` |
| `compensation.compensationTierSummary` | compensation (e.g. "$59 per hour") |
| `descriptionPlain` (fallback `descriptionHtml`) | description |
| `isListed` | `false` rows are skipped |

## Client-side filters

- Keywords: word-start, case-insensitive match on the title (and description with
  `--in-description`); terms of <= 3 characters (`pcb`, `rf`, `ee`) must match a whole word;
  spaces and hyphens are interchangeable.
- `--intern`: title matches `intern(s)`, `internship(s)`, `co-op(s)` as whole words
  (so "Internal" / "International" do not match).
- `--year`: keeps titles naming that year or no year at all.
- `-l US`: heuristic over US state names/abbreviations, major US cities, "United States",
  "USA", "Remote - US".

## How slugs were found and verified

For each target company, candidate slugs (company name, name without spaces/hyphenated,
"<name>inc", known variants) were tried against all three APIs, sequentially with a
120-250 ms delay. A slug counts as **verified** only when the API returned 200 **with at
least one posting** and the board belongs to the intended company (Greenhouse board
`name`, or sample titles/locations for Lever/Ashby). `bun run src/cli.ts companies --verify`
re-runs this check for the current config (all 102 returned `ok` on 2026-10-10).

To add a company: open its careers page and look for `boards.greenhouse.io/<slug>`,
`job-boards.greenhouse.io/<slug>`, `jobs.lever.co/<slug>` or `jobs.ashbyhq.com/<slug>`
in links or the page source; add `{ "name", "ats", "slug", "tags" }` to `companies.json`;
run `companies --verify`.

## Verified (in companies.json): 102 boards

63 Greenhouse, 24 Ashby, 15 Lever. See `companies.json` for the full list and tags.

## Excluded: defense / military / national-security ("defense": true)

The user will not work for defense contractors or military-focused companies (moral
grounds). These boards **were found and verified** but are deliberately **not** in
`companies.json`. Do not re-add them.

**Loosened 2026-11-15:** the user's line is weapons, not defense in general. SpaceX, Rocket
Lab, Relativity, Astranis, Varda, Northwood, Hadrian, Radiant, Valar, Skydio, CHAOS and
Vannevar Labs are now in `companies.json`; each posting still goes through the weapons veto
in `04-job-evaluation.md`. Only the weapons makers in this table stay out (Shield AI,
Anduril, Saronic, Hermeus, Epirus, Castelion, Mach Industries).

| Company | ATS:slug (verified 2026-10-10) | defense | Reason |
|---------|-------------------------------|---------|--------|
| SpaceX | greenhouse:spacex | true | National-security launch / Starshield |
| Shield AI | lever:shieldai | true | Military autonomy / drones |
| Anduril | greenhouse:andurilindustries | true | Defense prime |
| Saronic | ashby:saronic | true | Autonomous naval vessels for the military |
| Hermeus | lever:hermeus | true | Defense hypersonics |
| Epirus | greenhouse:epirus | true | Directed-energy weapons |
| Vannevar Labs | greenhouse:vannevarlabs | true | Defense intelligence software |
| Castelion | greenhouse:castelioncorporation | true | Hypersonic weapons |
| Mach Industries | greenhouse:machindustries | true | Defense strike systems |
| CHAOS Industries | greenhouse:chaosindustries | true | Defense radar / sensing |
| Hadrian | ashby:hadrian-automation | true | Defense / aerospace manufacturing |
| Northwood Space | ashby:northwoodspace | true | National-security space ground systems |
| Varda Space | greenhouse:vardaspace | true | National-security space (hypersonic test) |
| Rocket Lab | greenhouse:rocketlab | true | National-security space |
| Relativity Space | greenhouse:relativity | true | National-security launch |
| Astranis | greenhouse:astranis | true | National-security space |
| Radiant Industries | ashby:radiant-industries | true | Military microreactors |
| Valar Atomics | greenhouse:valaratomics | true | Military microreactors |
| Skydio | ashby:skydio | true | Defense / military drones |
| Blue Origin, Sierra Space, Firefly, Impulse Space, CesiumAstro, K2 Space, Muon Space | not found on these ATSs (or not probed) | true | National-security space — excluded regardless |

The Simplify skill keeps the matching deny-list in
`.agents/skills/simplify-internships-search/deny-companies.json`.

**Borderline, kept** (primary business is civil; review if your line is stricter):
Archer Aviation (civil air taxi; also runs a defense program with Anduril), Electra.aero
(civil hybrid-electric STOL; has military programs), Reliable Robotics (civil cargo
autonomy; Air Force contracts), Boom Supersonic, Aeva (automotive lidar; has a defense
sales team), Zipline (medical/retail delivery), Oklo (civil power; Air Force microreactor
pilot), Samsara / Verkada (government among many customers), PsiQuantum / Rigetti
(government research funding). Disable any of them with `"enabled": false`.

## Not found / failed slugs (not on Greenhouse, Lever or Ashby)

Candidate slugs returned 404, an empty board, or a different company:

- **Requested list:** Rivian, Joby Aviation, Boston Dynamics, Tesla, Sonos, Garmin, Citadel
  Securities, Groq, SiFive, Ayar Labs, Machina Labs (`ashby:machina-labs` exists but has 0
  postings). Apple / Google / Amazon / Meta / Microsoft were skipped (custom career sites).
  Hex skipped (data-software company, not relevant to hardware).
- **Expansion candidates:** Enphase, QuantumScape, Emporia, TAE, Zap Energy, Type One Energy,
  Thea Energy, X-energy, Framework, Aurora, Wisk, ZeroAvia, Skild AI, Monarch Tractor, Dusty
  Robotics, Symbotic, Bear Robotics, Synchron, Precision Neuroscience, Paradromics, iRhythm,
  Rivos, Ampere, Celestial AI, Enfabrica, Atomic Semi, Mythic, EnCharge AI, Positron,
  Untether AI, Recogni, Hailo, Two Sigma, Five Rings, SIG, XTX, Headlands, Radix, Wolverine,
  Wyze, Snap, Anker, Bambu Lab, Ultrahuman, Lilium, Boston Metal, Sublime Systems, Ascend
  Elements, Lyten, Wallbox, Gogoro, Fluence, Realta Fusion, Marathon Fusion, Camus, Electric
  Era, It's Electric, Xos, Einride, Amprius, Natron, Lime, Rad Power Bikes.
- **Empty boards (200 but 0 postings):** `lever:blueorigin`, `lever:whoop` (Whoop uses
  Ashby), `ashby:ouster`, `lever:beta` (Beta Technologies), `lever:owletcare`,
  `ashby:verkada` (Verkada uses Greenhouse), `lever:extropic` (Extropic uses Ashby).
- **Wrong company on that slug (rejected):** `greenhouse:archer` (a veterinary clinic; Archer
  Aviation is `archer56`), `greenhouse:figure` (Figure Lending; Figure AI is `figureai`),
  `ashby:radiant` (UK company), `ashby:impulse` (not Impulse Space), `ashby:levels`,
  `lever:slate` / `ashby:slate` (not Slate Auto), `ashby:kernel`, `greenhouse:daylight`
  (DeFi), `ashby:revel`, `ashby:sanctuary`, `ashby:arlo`, `greenhouse:onenergy`
  (ON.energy, not Our Next Energy), `ashby:jump`.
- **Duplicates not used:** `greenhouse:etchedai` (stale; Etched posts on Ashby),
  `greenhouse:carbonrobotics` (Carbon Robotics' current board is Ashby).
