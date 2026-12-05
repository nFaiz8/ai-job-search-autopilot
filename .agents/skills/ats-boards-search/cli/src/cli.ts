#!/usr/bin/env bun
// Self-contained CLI that searches the official public job-board APIs of
// Greenhouse, Lever and Ashby across a curated, editable list of companies
// (../../companies.json). No external CLI framework and zero runtime
// dependencies, so it runs anywhere `bun` is available.

import { runSearch, type SearchOpts } from "./commands/search.js"
import { runDetail, type DetailOpts } from "./commands/detail.js"
import { runCompanies, type CompaniesOpts } from "./commands/companies.js"
import { ATS_LIST, DEFAULT_EE_TERMS, writeError, type Ats } from "./helpers.js"

interface Flags {
  _: string[]
  [k: string]: string | boolean | string[]
}

// Boolean switches never consume the following token as their value.
const BOOLEAN_FLAGS = new Set(["intern", "in-description", "all", "verify", "help", "h"])

function parseFlags(argv: string[]): Flags {
  const flags: Flags = { _: [] }
  const alias: Record<string, string> = { q: "query", l: "location", n: "limit", c: "companies", t: "tags" }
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

const HELP = `ats-boards-cli — search public Greenhouse / Lever / Ashby job boards (US hardware/EE employers)

USAGE
  bun run src/cli.ts search [flags]
  bun run src/cli.ts detail <id|url> [--format json|plain]
  bun run src/cli.ts companies [--verify] [--tags <t,...>] [--ats <ats>] [--format json|table]

SEARCH FLAGS
  --query, -q <terms>     Keywords matched against the job TITLE. Comma or | separates OR-terms
                          ("firmware, embedded"). Omit to use the default EE set:
                          ${DEFAULT_EE_TERMS.join(", ")}
  --all                   No keyword filter (every title; combine with --intern).
  --in-description        Also match keywords in the description, not just the title.
  --intern                Only intern / internship / co-op titles.
  --year <yyyy>           Drop titles naming a different year (e.g. "Summer 2026 Intern").
  --location, -l <text>   "US" (heuristic: states, US cities, "United States", "Remote - US"),
                          "Remote", or any substring ("CA", "New York"). Comma = OR.
  --companies, -c <list>  Restrict to company names/slugs from companies.json (comma = OR).
  --tags, -t <list>       Restrict to company tags: ev, av, aerospace, robotics, consumer, medtech,
                          energy, climate, semis, quantum, quant, nj-ny (comma = OR).
  --ats <name>            greenhouse | lever | ashby.
  --jobage <days>         Posted within N days (first-published / created date).
  --page <n>              1-indexed page over the merged, newest-first result list. Default 1.
  --page-size <n>         Results per page. Default 100.
  --limit, -n <n>         Cap results emitted (client-side).
  --format <fmt>          json (default) | table | plain.

EXAMPLES
  bun run src/cli.ts search --intern -l US --format table
  bun run src/cli.ts search -q "firmware, embedded" --intern --year 2027 --format table
  bun run src/cli.ts search -q "electrical, pcb, power" --intern -t ev,energy --format table
  bun run src/cli.ts search -q fpga -t quant -l "New York, Chicago" --format table
  bun run src/cli.ts detail greenhouse:waymo:1234567 --format plain
  bun run src/cli.ts companies --verify --format table

Data: official public job-board APIs; one request per company board, rate-limited.
`

const KNOWN_FLAGS: Record<string, Set<string>> = {
  search: new Set([
    "query", "all", "in-description", "intern", "year", "location", "companies", "tags", "ats",
    "jobage", "page", "page-size", "limit", "format", "help", "h",
  ]),
  detail: new Set(["format", "help", "h"]),
  companies: new Set(["verify", "tags", "ats", "format", "help", "h"]),
}

function bad(error: string, code = "BAD_ARG"): number {
  writeError(error, code)
  return 1
}

function intFlag(name: string, raw: string | boolean | string[]): number | null {
  const v = typeof raw === "string" ? Number(raw.trim()) : NaN
  if (!Number.isInteger(v) || v < 1) {
    writeError(`--${name} must be a whole number of at least 1, got "${raw}"`, "BAD_ARG")
    return null
  }
  return v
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
  const ats = strFlag(flags, "ats")
  if (ats === null) return 1
  if (ats !== undefined && !ATS_LIST.includes(ats as Ats)) return bad(`--ats must be one of ${ATS_LIST.join(", ")}`)

  if (cmd === "search") {
    if (!["json", "table", "plain"].includes(fmt)) return bad("--format must be json, table or plain")
    const query = strFlag(flags, "query")
    const location = strFlag(flags, "location")
    const companies = strFlag(flags, "companies")
    const tags = strFlag(flags, "tags")
    const year = strFlag(flags, "year")
    if ([query, location, companies, tags, year].includes(null)) return 1
    if (year !== undefined && !/^20\d\d$/.test(year as string)) return bad(`--year must be a 4-digit year, got "${year}"`)
    if (flags.all && query) return bad("--all and --query conflict; pass one", "CONFLICTING_FLAGS")

    const nums: Record<string, number | undefined> = {}
    for (const n of ["jobage", "page", "page-size", "limit"]) {
      if (flags[n] === undefined) continue
      const v = intFlag(n, flags[n])
      if (v === null) return 1
      nums[n] = v
    }
    const opts: SearchOpts = {
      query: query ?? undefined,
      allTitles: flags.all === true,
      inDescription: flags["in-description"] === true,
      location: location ?? undefined,
      intern: flags.intern === true,
      year: year ?? undefined,
      companies: companies ?? undefined,
      tags: tags ?? undefined,
      ats: (ats as Ats) ?? undefined,
      jobage: nums.jobage,
      page: nums.page ?? 1,
      pageSize: nums["page-size"] ?? 100,
      limit: nums.limit,
      format: fmt as SearchOpts["format"],
    }
    return runSearch(opts)
  }

  if (cmd === "detail") {
    const id = (flags._ as string[])[1]
    if (!id) return bad("detail requires an <id|url>", "NO_ID")
    if (!["json", "plain"].includes(fmt)) return bad("--format must be json or plain")
    const opts: DetailOpts = { id, format: fmt as DetailOpts["format"] }
    return runDetail(opts)
  }

  // companies
  if (!["json", "table", "plain"].includes(fmt)) return bad("--format must be json, table or plain")
  const tags = strFlag(flags, "tags")
  if (tags === null) return 1
  const opts: CompaniesOpts = {
    verify: flags.verify === true,
    tags: tags ?? undefined,
    ats: (ats as Ats) ?? undefined,
    format: fmt as CompaniesOpts["format"],
  }
  return runCompanies(opts)
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    writeError(e instanceof Error ? e.message : String(e), "INTERNAL_ERROR")
    process.exit(1)
  })
