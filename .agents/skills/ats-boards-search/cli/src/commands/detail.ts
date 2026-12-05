import {
  boardUrl,
  jsonFetch,
  loadCompanies,
  normalizeAshby,
  normalizeGreenhouse,
  normalizeLever,
  parsePostingRef,
  writeError,
  type Company,
  type JobDetail,
} from "../helpers.js"

export interface DetailOpts {
  id: string
  format: "json" | "plain"
  configPath?: string
}

export async function runDetail(opts: DetailOpts): Promise<number> {
  const ref = parsePostingRef(opts.id)
  if (!ref) {
    writeError(
      `Could not parse "${opts.id}" - pass an id from search output (e.g. greenhouse:waymo:1234567) or a Greenhouse/Lever/Ashby posting URL`,
      "BAD_ID",
    )
    return 1
  }
  // Use the configured display name when the board is in companies.json.
  let company: Company = { name: ref.slug, ats: ref.ats, slug: ref.slug, tags: [] }
  try {
    const known = loadCompanies(opts.configPath).find((c) => c.ats === ref.ats && c.slug.toLowerCase() === ref.slug.toLowerCase())
    if (known) company = known
  } catch {
    // A broken config must not block a detail lookup by URL.
  }

  try {
    const s = encodeURIComponent(ref.slug)
    const id = encodeURIComponent(ref.postingId)
    let job: JobDetail | null = null
    if (ref.ats === "greenhouse") {
      const j = (await jsonFetch(`https://boards-api.greenhouse.io/v1/boards/${s}/jobs/${id}`)) as Record<string, any> | null
      if (j) {
        if (company.name === ref.slug && typeof j.company_name === "string") company = { ...company, name: j.company_name }
        job = normalizeGreenhouse(company, j)
      }
    } else if (ref.ats === "lever") {
      const j = (await jsonFetch(`https://api.lever.co/v0/postings/${s}/${id}`)) as Record<string, any> | null
      if (j) job = normalizeLever(company, j)
    } else {
      // Ashby's public posting API has no single-posting endpoint: fetch the board and pick the id.
      const board = (await jsonFetch(boardUrl(company))) as { jobs?: Record<string, any>[] } | null
      const j = board?.jobs?.find((x) => String(x.id).toLowerCase() === ref.postingId.toLowerCase())
      if (j) job = normalizeAshby(company, j)
    }
    if (!job) {
      writeError("Posting not found (it may have been filled or taken down)", "NOT_FOUND")
      return 1
    }

    if (opts.format === "plain") {
      const lines = [
        job.title,
        `${job.company} · ${job.location || "—"}`,
        "",
        job.department ? `Department: ${job.department}` : "",
        job.employmentType ? `Employment: ${job.employmentType}` : "",
        job.workplaceType ? `Workplace: ${job.workplaceType}` : "",
        job.compensation ? `Compensation: ${job.compensation}` : "",
        job.date ? `Posted: ${job.date.slice(0, 10)}` : "",
        "",
        job.description || "(no description)",
        "",
        `URL: ${job.url}`,
        job.applyUrl ? `Apply: ${job.applyUrl}` : "",
      ].filter((l, i, a) => l !== "" || (a[i - 1] !== "" && i > 0))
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
