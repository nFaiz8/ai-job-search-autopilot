import { fetchAtsDescription, fetchList, parseReadme, writeError, type ListName, type Listing } from "../helpers.js"

export interface DetailOpts {
  id: string
  repo: string
  list: ListName
  format: "json" | "plain"
}

/** Accept a listing id (Simplify uuid / hash) or a simplify.jobs/p/<uuid> URL. */
export function normalizeId(input: string): string | null {
  const t = input.trim()
  const m = t.match(/simplify\.jobs\/p\/([0-9a-f-]{36})/i)
  if (m) return m[1].toLowerCase()
  if (/^[0-9a-f-]{36}$/i.test(t) || /^[0-9a-f]{8}$/i.test(t)) return t.toLowerCase()
  return null
}

export async function runDetail(opts: DetailOpts): Promise<number> {
  const id = normalizeId(opts.id)
  if (!id) {
    writeError(`Could not parse "${opts.id}" - pass an id from search output or a simplify.jobs/p/<uuid> URL`, "BAD_ID")
    return 1
  }
  try {
    const fetched = await fetchList(opts.repo, opts.list)
    const row: Listing | undefined = parseReadme(fetched.markdown).find((l) => l.id.toLowerCase() === id)
    if (!row) {
      writeError(`No listing with id ${id} in ${fetched.source} (it may have closed and moved to README-Inactive.md)`, "NOT_FOUND")
      return 1
    }
    // Description: only available when the apply link is a public Greenhouse/Lever/Ashby posting.
    let description: string | null = null
    let descriptionSource: string | null = null
    try {
      const d = await fetchAtsDescription(row.url)
      if (d) {
        description = d.description
        descriptionSource = d.source
      }
    } catch {
      // Description is best-effort; the listing itself is still valid.
    }
    const job = { ...row, description, descriptionSource }
    if (opts.format === "plain") {
      const lines = [
        job.title,
        `${job.company} · ${job.location || "—"}`,
        "",
        `Section: ${job.section}`,
        job.terms ? `Terms: ${job.terms}` : "",
        `Age: ${job.age || "—"} (≈ ${job.date || "—"})`,
        `Status: ${job.closed ? "CLOSED" : "OPEN (listed in the active README)"}`,
        job.flags.advancedDegree ? "Flag: advanced degree required (🎓)" : "",
        job.flags.noSponsorship ? "Flag: no sponsorship (🛂)" : "",
        job.flags.usCitizenship ? "Flag: U.S. citizenship required (🇺🇸)" : "",
        "",
        description || "(no description - the apply link is not a public Greenhouse/Lever/Ashby posting; open the URL)",
        "",
        `Apply: ${job.url}`,
        job.simplifyUrl ? `Simplify: ${job.simplifyUrl}` : "",
      ].filter((l, i, a) => l !== "" || (i > 0 && a[i - 1] !== ""))
      process.stdout.write(lines.join("\n").trim() + "\n")
    } else {
      process.stdout.write(JSON.stringify(job, null, 2) + "\n")
    }
    return 0
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), "DETAIL_FAILED")
    return 1
  }
}
