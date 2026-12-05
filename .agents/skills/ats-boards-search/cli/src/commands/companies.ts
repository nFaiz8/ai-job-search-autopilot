import { ATS_DELAY_MS, fetchBoard, loadCompanies, pool, splitTerms, writeError, type Ats, type Company } from "../helpers.js"

export interface CompaniesOpts {
  verify: boolean
  tags?: string
  ats?: Ats
  format: "json" | "table" | "plain"
  configPath?: string
}

/** List the configured boards; with --verify, hit each API and report status + posting count. */
export async function runCompanies(opts: CompaniesOpts): Promise<number> {
  let list: Company[]
  try {
    list = loadCompanies(opts.configPath)
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), "BAD_CONFIG")
    return 1
  }
  if (opts.ats) list = list.filter((c) => c.ats === opts.ats)
  const tags = splitTerms(opts.tags)
  if (tags.length) list = list.filter((c) => c.tags.some((t) => tags.includes(t.toLowerCase())))

  type Row = Company & { status?: "ok" | "empty" | "not_found" | "error"; postings?: number; error?: string }
  let rows: Row[] = list
  if (opts.verify) {
    rows = await pool(
      list,
      4,
      async (c): Promise<Row> => {
        try {
          const jobs = await fetchBoard(c)
          if (jobs === null) return { ...c, status: "not_found", postings: 0 }
          return { ...c, status: jobs.length ? "ok" : "empty", postings: jobs.length }
        } catch (e) {
          return { ...c, status: "error", postings: 0, error: e instanceof Error ? e.message : String(e) }
        }
      },
      (c) => ATS_DELAY_MS[c.ats],
    )
  }

  if (opts.format === "json") {
    const byAts: Record<string, number> = {}
    for (const r of rows) byAts[r.ats] = (byAts[r.ats] ?? 0) + 1
    process.stdout.write(JSON.stringify({ meta: { count: rows.length, byAts }, results: rows }, null, 2) + "\n")
  } else {
    const lines = rows.map(
      (r) =>
        `${r.name.slice(0, 28).padEnd(28)} ${r.ats.padEnd(10)} ${r.slug.padEnd(22)} ${r.tags.join(",").padEnd(26)}${
          opts.verify ? ` ${String(r.status).padEnd(9)} ${r.postings ?? ""}${r.error ? ` ${r.error}` : ""}` : ""
        }${r.enabled === false ? " (disabled)" : ""}`,
    )
    process.stdout.write(lines.join("\n") + "\n")
  }
  // --verify is a health check: exit 1 if any enabled board is broken, so CI/scripts notice.
  const broken = rows.filter((r) => r.enabled !== false && (r.status === "not_found" || r.status === "error"))
  if (opts.verify && broken.length) {
    writeError(`${broken.length} board(s) failed verification: ${broken.map((r) => `${r.ats}:${r.slug}`).join(", ")}`, "VERIFY_FAILED")
    return 1
  }
  return 0
}
