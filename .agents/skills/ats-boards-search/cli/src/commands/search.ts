import {
  ATS_DELAY_MS,
  DEFAULT_EE_TERMS,
  INTERN_RE,
  fetchBoard,
  loadCompanies,
  locationMatches,
  makeSnippet,
  matchesAny,
  oneLine,
  pool,
  splitTerms,
  writeError,
  yearOk,
  type Ats,
  type Company,
  type Job,
  type JobDetail,
} from "../helpers.js"

export interface SearchOpts {
  query?: string
  allTitles: boolean // --all: no keyword filter at all
  inDescription: boolean
  location?: string
  intern: boolean
  year?: string
  companies?: string
  tags?: string
  ats?: Ats
  jobage?: number
  page: number
  pageSize: number
  limit?: number
  format: "json" | "table" | "plain"
  configPath?: string
}

const CONCURRENCY = 4

export function selectCompanies(all: Company[], opts: Pick<SearchOpts, "companies" | "tags" | "ats">): Company[] {
  let list = all.filter((c) => c.enabled !== false)
  if (opts.ats) list = list.filter((c) => c.ats === opts.ats)
  const tags = splitTerms(opts.tags)
  if (tags.length) list = list.filter((c) => c.tags.some((t) => tags.includes(t.toLowerCase())))
  const names = splitTerms(opts.companies)
  if (names.length) {
    list = list.filter((c) =>
      names.some((n) => c.slug.toLowerCase() === n || c.name.toLowerCase().includes(n)),
    )
  }
  return list
}

/** Apply every client-side filter to one board's postings. */
export function filterJobs(jobs: JobDetail[], opts: SearchOpts, terms: string[], now = Date.now()): Job[] {
  const out: Job[] = []
  for (const j of jobs) {
    if (!j.title) continue
    if (opts.intern && !INTERN_RE.test(j.title)) continue
    if (opts.year && !yearOk(j.title, opts.year)) continue
    if (terms.length) {
      const hit = matchesAny(j.title, terms) || (opts.inDescription && !!j.description && matchesAny(j.description, terms))
      if (!hit) continue
    }
    if (opts.location && !locationMatches(j.location, opts.location)) continue
    if (opts.jobage !== undefined) {
      const t = j.date ? Date.parse(j.date) : NaN
      if (isNaN(t) || now - t > opts.jobage * 86400000) continue
    }
    const { description, ...rest } = j
    out.push({ ...rest, snippet: makeSnippet(description, terms) })
  }
  return out
}

function renderTable(jobs: Job[]): string {
  if (jobs.length === 0) return "No results."
  const header = `${"COMPANY".padEnd(22)} ${"TITLE".padEnd(52)} ${"LOCATION".padEnd(28)} DATE        URL`
  const rows = jobs.map(
    (j) =>
      `${j.company.slice(0, 22).padEnd(22)} ${j.title.slice(0, 52).padEnd(52)} ${(j.location || "—").slice(0, 28).padEnd(28)} ${(j.date || "—").slice(0, 10).padEnd(11)} ${j.url}`,
  )
  return [header, "-".repeat(header.length), ...rows].join("\n")
}

export async function runSearch(opts: SearchOpts): Promise<number> {
  let companies: Company[]
  try {
    companies = selectCompanies(loadCompanies(opts.configPath), opts)
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), "BAD_CONFIG")
    return 1
  }
  if (companies.length === 0) {
    writeError("no companies match --companies/--tags/--ats (see `companies` command)", "NO_COMPANIES")
    return 1
  }

  const terms = opts.allTitles ? [] : opts.query ? splitTerms(opts.query) : DEFAULT_EE_TERMS
  const errors: { company: string; ats: Ats; slug: string; error: string }[] = []

  const perBoard = await pool(
    companies,
    CONCURRENCY,
    async (c) => {
      try {
        const jobs = await fetchBoard(c)
        if (jobs === null) {
          errors.push({ company: c.name, ats: c.ats, slug: c.slug, error: "board not found (404)" })
          return []
        }
        return filterJobs(jobs, opts, terms)
      } catch (e) {
        errors.push({ company: c.name, ats: c.ats, slug: c.slug, error: oneLine(e instanceof Error ? e.message : String(e)) })
        return []
      }
    },
    (c) => ATS_DELAY_MS[c.ats],
  )

  if (errors.length === companies.length) {
    writeError(`every board request failed (first: ${errors[0].company}: ${errors[0].error})`, "SEARCH_FAILED")
    return 1
  }

  // Newest first; undated postings last.
  const all = perBoard.flat().sort((a, b) => (b.date ?? "").localeCompare(a.date ?? ""))
  const start = (opts.page - 1) * opts.pageSize
  let results = all.slice(start, start + opts.pageSize)
  if (opts.limit !== undefined) results = results.slice(0, opts.limit)

  if (opts.format === "table") {
    process.stdout.write(renderTable(results) + "\n")
    if (errors.length) process.stdout.write(`\n(${errors.length} board(s) failed: ${errors.map((e) => e.company).join(", ")})\n`)
  } else if (opts.format === "plain") {
    process.stdout.write(
      results
        .map(
          (j) =>
            `${j.title}\n  ${j.company} · ${j.location || "—"} · ${(j.date || "—").slice(0, 10)}\n  id: ${j.id}\n  ${j.url}${j.snippet ? `\n  ${j.snippet}` : ""}`,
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
            totalMatches: all.length,
            companiesQueried: companies.length,
            keywords: terms,
            errors,
          },
          results,
        },
        null,
        2,
      ) + "\n",
    )
  }
  return 0
}
