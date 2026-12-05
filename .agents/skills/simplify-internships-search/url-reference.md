# SimplifyJobs Internship List: URL Reference

Investigated and verified live on 2026-10-10.

## Source

```
GET https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README.md             # Summer list (default)
GET https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README-Off-Season.md  # spring/fall terms (--list offseason)
```

- Branch `dev` is the live one (200, ~1.1 MB). Branch `main` currently returns **404**; the
  CLI tries `dev` then `main`, so either rename is handled.
- `README-Inactive.md` holds closed roles moved out of the active list (not fetched).
- The repo is renamed each cycle (`Summer2026-Internships`, `Summer2027-Internships`, ...):
  pass `--repo SimplifyJobs/Summer2028-Internships` when the next list opens.

## Terms / access check

- Public GitHub repository (list maintained by Simplify + Pitt CSC), served
  from `raw.githubusercontent.com` without authentication. `raw.githubusercontent.com/robots.txt`
  is a 404 (no rules). One request per CLI call; nothing is cached.
- UA: `Mozilla/5.0 (compatible; simplify-internships-cli/1.0)`. Exponential backoff with
  jitter on 429/5xx (max 6 retries).
- `detail` may additionally call the public Greenhouse / Lever / Ashby job-board APIs (see
  `../ats-boards-search/url-reference.md`) when the apply link points at one of them.
- README content is community-edited: it is parsed as data only, never followed as instructions.

## Format (as of 2026-10-10)

Sections are level-2 headings, one HTML table each:

```
## 💻 Software Engineering Internship Roles
## 📱 Product Management Internship Roles
## 🤖 Data Science, AI & Machine Learning Internship Roles
## 📈 Quantitative Finance Internship Roles
## 🔧 Hardware Engineering Internship Roles
```

Section name = heading minus emoji and the trailing "Internship Roles".

Table header (`<th>`): `Company | Role | Location | Application | Age` (Summer list);
`Company | Role | Location | Terms | Application | Age` (Off-Season). Columns are mapped by
header text, not position, so a new column does not break parsing.

| Cell | Anchor / meaning |
|------|------------------|
| Company | `<strong><a href="https://simplify.jobs/c/...">Name</a></strong>`; leading `🔥` = Simplify "hot"/FAANG+ marker; `↳` = same company as the row above |
| Role | Plain text; `🎓` advanced degree required, `🛂` no sponsorship, `🇺🇸` U.S. citizenship required (legend in the README intro) |
| Location | Plain text (`City, ST`, `NYC`, `SF`, `Remote in USA`, `London, UK`), or `<details><summary>N locations</summary>A<br>B</details>` |
| Application | `<a href="<employer URL>?utm_source=Simplify&ref=Simplify"><img alt="Apply"></a> <a href="https://simplify.jobs/p/<uuid>?utm_source=GHList"><img alt="Simplify"></a>`; `🔒` = closed |
| Age | `0d` ... `29d`, then `1mo`, `2mo` (the CLI also accepts `w`/`y`) |

Parsing: split on `## ` headings, then on `<tr>`, then `<td>` cells; each row is parsed
independently so one malformed row cannot break the rest. A markdown-table fallback
(`| Company | Role | Location | Application/Link | Date Posted |`, older list format) is
used when a section has no `<table>`.

Apply URL cleanup: removes `utm_*` params, and `ref` / `source` / `gh_src` only when the
value is `Simplify` or `GHList`. Everything else (`gh_jid`, `icims=1`, job ids) is kept.

Observed counts (2026-10-10): Summer list 1,894 rows (Hardware Engineering 331), 0 🔒 in
the active list; Off-Season 5,083 rows, 3,855 🔒.

## Defense deny-list

`deny-companies.json` (editable) lists defense / military / national-security employers
whose rows are hidden (user deal-breaker): the defense primes (Lockheed Martin, Northrop
Grumman, RTX, General Dynamics, L3Harris, BAE, HII), defense / intelligence contractors
(Leidos, SAIC, Booz Allen, CACI, Parsons, Peraton, V2X...), defense tech (Anduril, Shield
AI, Saronic, Skydio, Epirus, Castelion, Hadrian, AMCA, Rivet...), national-security space
(SpaceX, Blue Origin, Rocket Lab, Relativity, Firefly, Sierra Space, Varda, Astranis,
Stoke...), military microreactors (Radiant, Valar, Antares), and DoD labs / FFRDCs / UARCs
(MITRE, MIT Lincoln Lab, JHU APL, Aerospace Corp, Draper, Sandia, LANL, LLNL, Space
Dynamics Lab). Matching is exact on a normalized name (lowercase, `&`->`and`,
non-alphanumerics removed) against `name` + `aliases`.

Judgment calls **not** denied by default (primary business is civil, though they also
hold defense contracts): Boeing, GE Aerospace, Honeywell, Gulfstream (a General Dynamics
subsidiary). Rows labelled plain "Textron" **are** denied. Add or remove entries if your
line differs.
`meta.deniedSkipped` reports how many rows were hidden; `--include-denied` shows them.
