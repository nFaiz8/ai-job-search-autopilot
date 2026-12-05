#!/usr/bin/env bun
// Self-contained CLI that reads the SimplifyJobs internship list README from
// GitHub and returns OPEN listings (rows not marked 🔒), filterable by section,
// keyword and location. Zero runtime dependencies - runs with plain `bun`.

import { runSearch, type SearchOpts } from "./commands/search.js"
import { runDetail, type DetailOpts } from "./commands/detail.js"
import { DEFAULT_EE_TERMS, DEFAULT_REPO, LIST_FILES, writeError, type ListName } from "./helpers.js"

interface Flags {
  _: string[]
  [k: string]: string | boolean | string[]
}

const BOOLEAN_FLAGS = new Set(["ee", "exclude-advanced-degree", "include-denied", "help", "h"])

function parseFlags(argv: string[]): Flags {
  const flags: Flags = { _: [] }
  const alias: Record<string, string> = { q: "query", l: "location", n: "limit", s: "section" }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a.startsWith("-") && a !== "-") {
      const key = alias[a.replace(/^-+/, "")] ?? a.replace(/^-+/, "")
      const next = argv[i + 1]
      if (BOOLEAN_FLAGS.has(key) || next === undefined || next.startsWith("-")) {
        flags[key] = true
      } else {
        flags[key] = next
        i++
      }
    } else {
      ;(flags._ as string[]).push(a)
    }
  }
  return flags
}

const HELP = `simplify-internships-cli — open internships from the SimplifyJobs GitHub list (US-focused)

USAGE
  bun run src/cli.ts search [flags]
  bun run src/cli.ts detail <id|simplify-url> [--format json|plain]

SEARCH FLAGS
  --section, -s <name>    Category section, substring match (comma = OR): "hardware",
                          "software", "data science", "quantitative", "product".
  --query, -q <terms>     Keywords matched against role title + company (comma = OR).
  --ee                    Add the default electrical/hardware keyword set:
                          ${DEFAULT_EE_TERMS.join(", ")}
  --location, -l <text>   "US" (heuristic: "City, ST", NYC/SF, "Remote in USA"), "Remote", or a
                          substring ("NJ", "New York", "Austin"). Comma = OR.
  --jobage <days>         Only rows whose Age column is <= N days (Age is "3d", "1mo", ...).
  --exclude-advanced-degree  Drop rows marked 🎓 (Master's/PhD/MBA required).
  --include-denied        Keep rows from companies in deny-companies.json (hidden by default).
  --list <name>           summer (default, README.md) | offseason (README-Off-Season.md).
  --repo <owner/name>     GitHub repo. Default ${DEFAULT_REPO}.
  --page <n>              1-indexed page over the matches (list order = newest first). Default 1.
  --page-size <n>         Results per page. Default 100.
  --limit, -n <n>         Cap results emitted (client-side).
  --format <fmt>          json (default) | table | plain.

EXAMPLES
  bun run src/cli.ts search -s hardware -l US --format table
  bun run src/cli.ts search -s hardware -q "firmware, embedded" --format table
  bun run src/cli.ts search --ee -l "NJ, New York, NYC" --exclude-advanced-degree --format table
  bun run src/cli.ts search -s hardware --list offseason --format table
  bun run src/cli.ts detail c1bfc677-4730-4b31-93f8-ba0df7d7bea1 --format plain

Closed (🔒) rows are always excluded. Data: raw.githubusercontent.com (public).
`

const KNOWN_FLAGS: Record<string, Set<string>> = {
  search: new Set([
    "section", "query", "ee", "location", "jobage", "exclude-advanced-degree", "include-denied",
    "list", "repo", "page", "page-size", "limit", "format", "help", "h",
  ]),
  detail: new Set(["list", "repo", "format", "help", "h"]),
}

function bad(error: string, code = "BAD_ARG"): number {
  writeError(error, code)
  return 1
}

function strFlag(flags: Flags, name: string): string | undefined | null {
  const v = flags[name]
  if (v === undefined) return undefined
  if (typeof v !== "string" || !v.trim()) {
    writeError(`--${name} requires a value`, "BAD_ARG")
    return null
  }
  return v
}

async function main(): Promise<number> {
  const flags = parseFlags(process.argv.slice(2))
  const cmd = (flags._ as string[])[0]
  if (!cmd || flags.help || flags.h) {
    process.stdout.write(HELP)
    return cmd ? 0 : 1
  }
  const known = KNOWN_FLAGS[cmd]
  if (!known) return bad(`Unknown command "${cmd}"`, "BAD_CMD")
  for (const key of Object.keys(flags)) {
    if (key === "_" || known.has(key)) continue
    return bad(
      `unknown flag --${key} for '${cmd}' - flags are never silently ignored, because a discarded filter changes what the search returns; see --help`,
      "UNKNOWN_FLAG",
    )
  }

  const fmt = typeof flags.format === "string" ? flags.format : "json"
  const repo = strFlag(flags, "repo")
  const list = strFlag(flags, "list")
  if (repo === null || list === null) return 1
  if (repo !== undefined && !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) return bad(`--repo must look like owner/name, got "${repo}"`)
  if (list !== undefined && !(list in LIST_FILES)) return bad(`--list must be one of ${Object.keys(LIST_FILES).join(", ")}`)

  if (cmd === "search") {
    if (!["json", "table", "plain"].includes(fmt)) return bad("--format must be json, table or plain")
    const vals: Record<string, string | undefined> = {}
    for (const n of ["query", "section", "location"]) {
      const v = strFlag(flags, n)
      if (v === null) return 1
      vals[n] = v
    }
    const nums: Record<string, number | undefined> = {}
    for (const n of ["jobage", "page", "page-size", "limit"]) {
      if (flags[n] === undefined) continue
      const raw = flags[n]
      const v = typeof raw === "string" ? Number(raw.trim()) : NaN
      if (!Number.isInteger(v) || v < 1) return bad(`--${n} must be a whole number of at least 1, got "${raw}"`)
      nums[n] = v
    }
    const opts: SearchOpts = {
      repo: repo ?? DEFAULT_REPO,
      list: (list as ListName) ?? "summer",
      query: vals.query,
      ee: flags.ee === true,
      section: vals.section,
      location: vals.location,
      jobage: nums.jobage,
      excludeAdvancedDegree: flags["exclude-advanced-degree"] === true,
      includeDenied: flags["include-denied"] === true,
      page: nums.page ?? 1,
      pageSize: nums["page-size"] ?? 100,
      limit: nums.limit,
      format: fmt as SearchOpts["format"],
    }
    return runSearch(opts)
  }

  const id = (flags._ as string[])[1]
  if (!id) return bad("detail requires an <id|simplify-url>", "NO_ID")
  if (!["json", "plain"].includes(fmt)) return bad("--format must be json or plain")
  const opts: DetailOpts = { id, repo: repo ?? DEFAULT_REPO, list: (list as ListName) ?? "summer", format: fmt as DetailOpts["format"] }
  return runDetail(opts)
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    writeError(e instanceof Error ? e.message : String(e), "INTERNAL_ERROR")
    process.exit(1)
  })
