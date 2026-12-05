# ats-boards-cli

CLI that searches the official public job-board APIs of **Greenhouse**, **Lever** and
**Ashby** across a curated, editable list of US hardware / electrical-engineering
employers (`../companies.json`, 102 verified boards, defense companies excluded).

**Data source**: `boards-api.greenhouse.io`, `api.lever.co/v0/postings`, `api.ashbyhq.com/posting-api/job-board`.
**Authentication**: None.
**Dependencies**: None (plain `bun` + `fetch`). `bun install` only pulls dev type defs.

## Installation

```bash
cd .agents/skills/ats-boards-search/cli
bun install   # optional — only installs TypeScript dev types
```

## Commands

| Command | Description |
|---------|-------------|
| `search` | Fetch every selected board, filter by keyword / intern / location / tags, merge newest-first |
| `detail <id\|url>` | Full description + compensation for one posting |
| `companies [--verify]` | List configured boards; `--verify` checks each one live |

All errors are written to **stderr** as `{ "error": "...", "code": "..." }` with exit code `1`.
Per-board failures during `search` are reported in `meta.errors` and do not abort the run.

## Quick examples

```bash
bun run src/cli.ts search --intern -l US --format table
bun run src/cli.ts search -q "firmware, embedded" --intern --year 2027 --format table
bun run src/cli.ts search -q pcb --in-description --intern -l US --format plain
bun run src/cli.ts search -q "electrical, power" --intern -t ev,energy --format table
bun run src/cli.ts detail ashby:helion:045d97eb-5efd-4e35-90f5-65eebe3363f4 --format plain
bun run src/cli.ts companies --verify --format table
```

See `../SKILL.md` for the full flag reference and `../url-reference.md` for endpoint
fields, quirks, the terms check, and the excluded / not-found company lists.

## Tests

```bash
bun run typecheck
bun run test   # offline parser/filter tests + a one-board live smoke test
```
