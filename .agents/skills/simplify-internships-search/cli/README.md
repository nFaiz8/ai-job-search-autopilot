# simplify-internships-cli

CLI that returns **open** internships from the SimplifyJobs / Pitt CSC Summer 2027
internship list on GitHub, filterable by section, keyword and location.

**Data source**: `raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/{dev|main}/README.md` (and `README-Off-Season.md`).
**Authentication**: None.
**Dependencies**: None (plain `bun` + `fetch`). `bun install` only pulls dev type defs.

## Installation

```bash
cd .agents/skills/simplify-internships-search/cli
bun install   # optional — only installs TypeScript dev types
```

## Commands

| Command | Description |
|---------|-------------|
| `search` | Parse the list, drop 🔒 and deny-listed rows, filter by section / keyword / location |
| `detail <id\|simplify-url>` | One listing; full description when the apply link is Greenhouse/Lever/Ashby |

All errors are written to **stderr** as `{ "error": "...", "code": "..." }` with exit code `1`.

## Quick examples

```bash
bun run src/cli.ts search -s hardware -l US --format table
bun run src/cli.ts search -s hardware -q "firmware, embedded" --format table
bun run src/cli.ts search --ee -l "NJ, New York, NYC" --exclude-advanced-degree --format table
bun run src/cli.ts search -s hardware --list offseason --format table
bun run src/cli.ts detail a2005a82-4241-4a44-8cc5-31c415670ba9 --format plain
```

See `../SKILL.md` for the full flag reference and `../url-reference.md` for the README
format, parsing anchors and the deny-list.

## Tests

```bash
bun run typecheck
bun run test   # offline fixture tests + one live smoke test against GitHub
```
