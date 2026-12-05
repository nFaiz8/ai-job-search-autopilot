import {
  DEFAULT_EE_TERMS,
  ageInDays,
  fetchList,
  loadDenyList,
  locationMatches,
  matchesAny,
  normalizeName,
  parseReadme,
  splitTerms,
  writeError,
  type ListName,
  type Listing,
} from "../helpers.js"

export interface SearchOpts {
  repo: string
  list: ListName
  query?: string
  ee: boolean
  section?: string
  location?: string
  jobage?: number
  excludeAdvancedDegree: boolean
  includeDenied: boolean
  page: number
  pageSize: number
  limit?: number
  format: "json" | "table" | "plain"
}

export interface FilterStats {
  total: number
  closed: number
  denied: number
}

/** Apply every client-side filter. Closed (🔒) rows are always dropped. */
export function filterListings(all: Listing[], opts: SearchOpts, deny: Set<string>): { results: Listing[]; stats: FilterStats } {
  const stats: FilterStats = { total: all.length, closed: 0, denied: 0 }
  const terms = [...splitTerms(opts.query), ...(opts.ee ? DEFAULT_EE_TERMS : [])]
  const sections = splitTerms(opts.section)
  const results: Listing[] = []
  for (const l of all) {
    if (l.closed) {
      stats.closed++
      continue
    }
    if (!opts.includeDenied && deny.has(normalizeName(l.company))) {
      stats.denied++
      continue
    }
    if (sections.length && !sections.some((s) => l.section.toLowerCase().includes(s))) continue
    if (terms.length && !matchesAny(`${l.title} ${l.company}`, terms)) continue
    if (opts.location && !locationMatches(l.location, opts.location)) continue
    if (opts.excludeAdvancedDegree && l.flags.advancedDegree) continue
    if (opts.jobage !== undefined) {
      const d = ageInDays(l.age)
      if (d === null || d > opts.jobage) continue
    }
    results.push(l)
  }
  return { results, stats }
}

function renderTable(rows: Listing[]): string {
  if (rows.length === 0) return "No results."
  const header = `${"COMPANY".padEnd(22)} ${"TITLE".padEnd(50)} ${"LOCATION".padEnd(26)} ${"AGE".padEnd(4)} URL`
  return [
    header,
    "-".repeat(header.length),
    ...rows.map(
      (l) =>
        `${l.company.slice(0, 22).padEnd(22)} ${(l.title + (l.flags.advancedDegree ? " 🎓" : "")).slice(0, 50).padEnd(50)} ${(l.location || "—").slice(0, 26).padEnd(26)} ${(l.age || "—").padEnd(4)} ${l.url}`,
    ),
  ].join("\n")
}

export async function runSearch(opts: SearchOpts): Promise<number> {
  let deny: Set<string>
  try {
    deny = loadDenyList()
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), "BAD_CONFIG")
    return 1
  }
  try {
    const fetched = await fetchList(opts.repo, opts.list)
    const all = parseReadme(fetched.markdown)
    if (all.length === 0) {
      writeError(`parsed 0 rows from ${fetched.source} - the README format may have changed (see url-reference.md)`, "PARSE_FAILED")
      return 1
    }
    const { results: matched, stats } = filterListings(all, opts, deny)
    const sections = [...new Set(all.map((l) => l.section))]
    const start = (opts.page - 1) * opts.pageSize
    let results = matched.slice(start, start + opts.pageSize)
    if (opts.limit !== undefined) results = results.slice(0, opts.limit)

    if (opts.format === "table") {
      process.stdout.write(renderTable(results) + "\n")
    } else if (opts.format === "plain") {
      process.stdout.write(
        results
          .map(
            (l) =>
              `${l.title}\n  ${l.company} · ${l.location || "—"} · ${l.age || "—"} ago · ${l.section}${l.terms ? ` · ${l.terms}` : ""}\n  id: ${l.id}\n  ${l.url}`,
          )
          .join("\n\n") + "\n",
      )
    } else {
      process.stdout.write(
        JSON.stringify(
          {
            meta: {
              count: results.length,
              page: opts.page,
              totalMatches: matched.length,
              source: fetched.source,
              sections,
              rowsParsed: stats.total,
              closedSkipped: stats.closed,
              deniedSkipped: stats.denied,
            },
            results,
          },
          null,
          2,
        ) + "\n",
      )
    }
    return 0
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), "SEARCH_FAILED")
    return 1
  }
}
