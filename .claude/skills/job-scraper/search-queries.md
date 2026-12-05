# Search Queries for Job Scraper

<!-- Default: U.S. electrical engineering internship queries. /setup customizes them; update the term (e.g. "Summer 2027") and market to match your search. -->

## Installed portal CLIs (primary for `/scrape`)

`/scrape` discovers every portal skill under `.agents/skills/*/SKILL.md` and runs its CLI first. Shipped country-agnostic CLIs include `linkedin-search` and `freehire-search`; Danish demos and any skill you add with `/add-portal` are included the same way. You do **not** need a matching `site:` line below for those CLIs to run.

The `site:` query templates in this file are the **WebSearch fallback** — for portals without a CLI, company career pages, or when a CLI fails.

**Language scope:** write every query category in every language listed in your CLAUDE.md Languages table (typically 1-2, sometimes more). A posting requiring a language you have *not* declared, as a job condition, is excluded before scoring; a posting requiring a *higher level* than you declared in a language you *do* work in is flagged for your own judgment, not excluded — see `04-job-evaluation.md`'s Language Gate, the single source of truth for this rule. Translate each category's keywords rather than machine-translating word-for-word (e.g. "Frontend Developer" -> "Desarrollador Frontend", not a literal word-for-word translation) if you work in more than one language.

## Search Sites

Market: **United States** (plus remote; abroad only with verified work authorization). Search language: **English** by default; add queries in every language from your Languages table.

Primary:
- **indeed.com** - largest general U.S. job board
- **linkedin.com/jobs** - LinkedIn job listings (filter: United States, Internship); also covered by `linkedin-search` CLI
- **joinhandshake.com** - student/intern-focused board (mostly login-gated; use the CLI/WebSearch result only as a lead and confirm on the employer's site)
- **Applicant-tracking boards** (company career pages): `boards.greenhouse.io`, `jobs.lever.co`, `myworkdayjobs.com`, `jobs.ashbyhq.com` - where most internship postings live

Secondary (company career pages via Google):
- Direct Google searches with `site:` filters for known target companies

Danish portal skills (Jobindex, Jobbank, Jobdanmark, Jobnet) stay **disabled** (`enabled: false`) - not relevant to a U.S. search.

**Hard exclusions for every query and result (default deal-breakers; edit to match your values):**
- **Weapons makers and weapons work only** (e.g. Anduril, Shield AI, Lockheed Martin, Northrop Grumman, RTX/Raytheon, General Dynamics, L3Harris, BAE Systems, Saronic). Space, government IT, national labs, microreactors and other non-weapons defense-adjacent employers are searched and judged per posting by the weapons veto in `04-job-evaluation.md`. Do not write queries that target weapons keywords ("missile", "munitions").
- Unpaid / credit-only internships.
- Wire-harness-specific roles (harness designer/technician/drafter) are not a target.

## Query Categories

Queries are grouped by priority. All queries are in English. Every query targets **Summer 2027 internships**; add `"Summer 2027"` or `intern` as shown. Location is "United States" or "Remote" unless a priority says otherwise.

**Organize by function, not job title.** The same underlying work carries different titles across companies and markets (a "Data Scientist" role at one employer may be posted as "Insights Analyst" or "Data Consultant" at another). Name each priority category after the function it covers, and list several plausible job titles as query variants within that category rather than betting an entire priority tier on one exact title string.

### Priority 1: Board-level hardware / electrical engineering internships

Strongest direction: PCB design, schematic capture, board bring-up, power and mixed-signal circuits.

```
site:linkedin.com/jobs "Hardware Engineering Intern" "Summer 2027" United States
site:linkedin.com/jobs "Electrical Engineering Intern" "Summer 2027" United States
site:indeed.com "Hardware Engineer Intern" "Summer 2027"
site:indeed.com "PCB Design Intern" OR "PCB Layout Intern"
site:boards.greenhouse.io "Electrical Engineering Intern" 2027
site:jobs.lever.co "Hardware Engineering Intern" 2027
site:myworkdayjobs.com "Electrical Engineering Intern" "Summer 2027"
site:jobs.ashbyhq.com "Hardware" "Intern" 2027
```

### Priority 2: Embedded systems / firmware internships

Embedded C/C++, microcontrollers (ESP32, STM32), RTOS, CAN bus, low-power firmware.

```
site:linkedin.com/jobs "Embedded Systems Intern" "Summer 2027" United States
site:linkedin.com/jobs "Firmware Engineering Intern" "Summer 2027"
site:indeed.com "Embedded Software Intern" "C/C++" "Summer 2027"
site:boards.greenhouse.io "Firmware Intern" 2027
site:jobs.lever.co "Embedded" "Intern" 2027
site:linkedin.com/jobs "CAN bus" intern "Summer 2027"
```

### Priority 3: Power, analog/circuit, test/validation, and controls internships

Adjacent EE functions (USB-C PD, buck regulators, automotive 12 V front ends, SPICE, pre-production audits, scripted validation).

```
site:linkedin.com/jobs "Power Electronics Intern" "Summer 2027" United States
site:indeed.com "Analog Design Intern" OR "Circuit Design Intern" "Summer 2027"
site:linkedin.com/jobs "Test Engineering Intern" OR "Validation Engineering Intern" "Summer 2027"
site:boards.greenhouse.io "Hardware Test" "Intern" 2027
site:linkedin.com/jobs "Controls Engineering Intern" "Summer 2027"
site:linkedin.com/jobs "Product Design Engineering Intern" electronics "Summer 2027"
```

### Priority 4: Broader EE internships in target industries

Wider net by industry: EV/automotive, civil/commercial aerospace and space, consumer electronics/audio, robotics, semiconductors (no weapons).

```
site:linkedin.com/jobs "Electrical Engineering Intern" EV OR "electric vehicle" "Summer 2027"
site:linkedin.com/jobs "Electrical Engineering Intern" automotive "Summer 2027"
site:linkedin.com/jobs "Hardware Intern" "consumer electronics" OR audio "Summer 2027"
site:linkedin.com/jobs "Electrical Engineering Intern" robotics "Summer 2027"
site:linkedin.com/jobs "Electrical Engineering Intern" semiconductor "Summer 2027"
site:linkedin.com/jobs "Avionics Intern" OR "Spacecraft Electrical Intern" commercial "Summer 2027"
site:indeed.com "electrical engineering intern" "2027" remote
```

## Location Filter

The candidate is based in **[YOUR_CITY]** (see `01-candidate-profile.md` for relocation willingness). Distance is not a filter by itself; work authorization and the deal-breakers are.
- **Ideal:** [YOUR_CITY] and the surrounding metro area (commutable from home)
- **Acceptable:** anywhere in the United States if you are willing to relocate (note housing/relocation stipend if offered), and remote
- **Borderline:** outside the United States - include only if the posting or employer indicates the candidate can be authorized to work there (flag for the user)
- **Too far:** none on distance alone

## Language Filter

Your working languages and levels are in CLAUDE.md's Languages table. When filtering scraped results, apply `04-job-evaluation.md`'s Language Gate: a posting requiring a language you haven't declared at all is excluded; a posting requiring a higher level than you declared in a language you do work in is not excluded, flag it clearly instead (see `job-scraper/SKILL.md`'s Step 3 "Quick Fit Assessment" for how the flag surfaces in `/scrape` output). Postings simply *written* in a language you don't work in, that don't require it on the job, are fine.

## Date Filter

Only include jobs posted within the last 14 days, or with an application deadline that has not yet passed. If a posting date cannot be determined, include it but flag as "date unknown".

## Adapting Queries

If the user specifies a focus area, select queries from the matching category and also generate 2-3 custom queries for that focus. For example:
- "/scrape [focus_area]" -> relevant category queries + custom focus-specific queries
