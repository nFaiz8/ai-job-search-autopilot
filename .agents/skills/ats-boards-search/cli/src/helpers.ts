// Data source: the official, public, unauthenticated job-board APIs of three
// applicant-tracking systems. Each company publishes one board; we fetch the
// whole board (one request per company) and filter client-side.
//
//   Greenhouse  https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
//   Lever       https://api.lever.co/v0/postings/{slug}?mode=json
//   Ashby       https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
//
// Response bodies are untrusted third-party data: they are parsed as JSON,
// reduced to plain-text fields, and never interpreted as instructions.

import { readFileSync } from "fs"
import { join } from "path"

export type Ats = "greenhouse" | "lever" | "ashby"
export const ATS_LIST: Ats[] = ["greenhouse", "lever", "ashby"]

export interface Company {
  name: string
  ats: Ats
  slug: string
  tags: string[]
  enabled?: boolean
}

export interface Job {
  id: string // "<ats>:<slug>:<postingId>" - pass to `detail`
  title: string
  company: string
  location: string | null
  date: string | null // first published (Greenhouse/Ashby) or created (Lever), ISO 8601
  updated: string | null // Greenhouse updated_at; null elsewhere
  url: string // absolute public posting URL
  applyUrl: string | null
  ats: Ats
  department: string | null
  employmentType: string | null
  workplaceType: string | null
  compensation: string | null
  snippet: string | null
  tags: string[]
}

export interface JobDetail extends Job {
  description: string | null
}

export const CONFIG_PATH = join(import.meta.dir, "../../companies.json")

export function writeError(error: string, code: string): void {
  process.stderr.write(JSON.stringify({ error, code }) + "\n")
}

const UA = "Mozilla/5.0 (compatible; ats-boards-cli/1.0)"

export const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

/**
 * Fetch JSON with exponential backoff + jitter on 429/5xx (max 6 retries).
 * Returns null on 404 (unknown board / posting) rather than throwing.
 */
export async function jsonFetch(url: string, timeoutMs = 30000): Promise<unknown | null> {
  const maxRetries = 6
  let delay = 500
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    const response = await fetch(url, {
      headers: { "User-Agent": UA, Accept: "application/json" },
      redirect: "follow",
      signal: AbortSignal.timeout(timeoutMs),
    })
    if (response.status === 429 || response.status >= 500) {
      if (attempt === maxRetries) throw new Error(`Request failed: ${response.status} ${response.statusText}`)
      await sleep(delay + Math.floor(Math.random() * 500))
      delay = Math.min(delay * 2, 8000)
      continue
    }
    if (response.status === 404) return null
    if (!response.ok) throw new Error(`Request failed: ${response.status} ${response.statusText}`)
    return response.json()
  }
  throw new Error("Request failed after max retries")
}

export function loadCompanies(path = CONFIG_PATH): Company[] {
  let raw: unknown
  try {
    raw = JSON.parse(readFileSync(path, "utf8"))
  } catch (e) {
    throw new Error(`could not read company config ${path}: ${e instanceof Error ? e.message : String(e)}`)
  }
  const list = (raw as { companies?: unknown })?.companies
  if (!Array.isArray(list)) throw new Error(`${path} must contain a "companies" array`)
  const out: Company[] = []
  for (const c of list as Record<string, unknown>[]) {
    if (typeof c?.name !== "string" || typeof c?.slug !== "string" || !ATS_LIST.includes(c?.ats as Ats)) {
      throw new Error(`invalid company entry in ${path}: ${JSON.stringify(c)}`)
    }
    out.push({
      name: c.name,
      ats: c.ats as Ats,
      slug: c.slug,
      tags: Array.isArray(c.tags) ? (c.tags as string[]) : [],
      enabled: c.enabled !== false,
    })
  }
  return out
}

// ---------------------------------------------------------------------------
// Text helpers

function numericEntity(cp: number): string {
  return cp >= 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : ""
}

export function decodeHtmlEntities(text: string): string {
  return text
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&apos;/g, "'")
    .replace(/&nbsp;/g, " ")
    .replace(/&#(\d+);/g, (_, dec) => numericEntity(parseInt(dec, 10)))
    .replace(/&#[xX]([0-9a-fA-F]+);/g, (_, hex) => numericEntity(parseInt(hex, 16)))
    .replace(/&amp;/g, "&")
}

/** HTML -> readable plain text, keeping paragraph/list breaks as newlines. */
export function htmlToText(html: string): string {
  return decodeHtmlEntities(
    html
      .replace(/<\s*(script|style)[^>]*>[\s\S]*?<\/\s*\1\s*>/gi, " ")
      .replace(/<\s*br\s*\/?>/gi, "\n")
      .replace(/<\s*li[^>]*>/gi, "\n- ")
      .replace(/<\/(p|li|ul|ol|div|h\d|tr)>/gi, "\n")
      .replace(/<[^>]+>/g, " "),
  )
    .replace(/[ \t ]+/g, " ")
    .replace(/ *\n */g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim()
}

export function oneLine(s: string): string {
  return s.replace(/\s+/g, " ").trim()
}

// ---------------------------------------------------------------------------
// Matching

/** Split a query into OR-terms on commas or pipes. */
export function splitTerms(q: string | undefined): string[] {
  if (!q) return []
  return q
    .split(/[,|]/)
    .map((t) => t.trim().toLowerCase())
    .filter(Boolean)
}

function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}

/**
 * Build a matcher for one term. Terms match at a word start (so "electric"
 * matches "Electrical", "test" matches "Testing") but not mid-word (so "rf"
 * does not match "Performance"). Terms of three characters or fewer must
 * match a whole word ("ee", "pcb", "rf", "ic").
 */
export function termRegex(term: string): RegExp {
  // Spaces and hyphens are interchangeable ("mixed-signal" == "mixed signal").
  const body = term.trim().split(/[\s-]+/).map(escapeRe).join("[\\s-]+")
  return term.replace(/[\s-]/g, "").length <= 3
    ? new RegExp(`(?<![a-z0-9])${body}(?![a-z0-9])`, "i")
    : new RegExp(`(?<![a-z0-9])${body}`, "i")
}

export function matchesAny(text: string, terms: string[]): boolean {
  return terms.some((t) => termRegex(t).test(text))
}

/** Default electrical / hardware keyword set used when --query is omitted. */
export const DEFAULT_EE_TERMS = [
  "electrical", "hardware", "embedded", "firmware", "power", "analog", "circuit", "pcb",
  "test", "validation", "controls", "electronics", "fpga", "asic", "rf", "silicon",
  "mixed-signal", "signal integrity", "board", "ee",
  // widened 2026-11-15: EE work posted under other titles
  "avionics", "mechatronics", "sensor", "sensors", "device", "semiconductor", "photonics",
  "battery", "motor", "instrumentation", "verification", "reliability", "characterization",
]

export const INTERN_RE = /(?<![a-z])(interns?|internships?|co-?ops?)(?![a-z])/i

/** Explicit year in a title, e.g. "Summer 2026 Intern" -> ["2026"]. */
export function yearsInTitle(title: string): string[] {
  return title.match(/(?<!\d)20[2-3]\d(?!\d)/g) ?? []
}

/**
 * Keep a posting for `--year Y` when the title names Y, or names no year at
 * all (most intern postings are year-agnostic). Drops titles that name only
 * other years, e.g. stale "Summer 2026" listings.
 */
export function yearOk(title: string, year: string): boolean {
  const ys = yearsInTitle(title)
  return ys.length === 0 || ys.includes(year)
}

const US_STATES: Record<string, string> = {
  AL: "alabama", AK: "alaska", AZ: "arizona", AR: "arkansas", CA: "california", CO: "colorado",
  CT: "connecticut", DE: "delaware", FL: "florida", GA: "georgia", HI: "hawaii", ID: "idaho",
  IL: "illinois", IN: "indiana", IA: "iowa", KS: "kansas", KY: "kentucky", LA: "louisiana",
  ME: "maine", MD: "maryland", MA: "massachusetts", MI: "michigan", MN: "minnesota",
  MS: "mississippi", MO: "missouri", MT: "montana", NE: "nebraska", NV: "nevada",
  NH: "new hampshire", NJ: "new jersey", NM: "new mexico", NY: "new york", NC: "north carolina",
  ND: "north dakota", OH: "ohio", OK: "oklahoma", OR: "oregon", PA: "pennsylvania",
  RI: "rhode island", SC: "south carolina", SD: "south dakota", TN: "tennessee", TX: "texas",
  UT: "utah", VT: "vermont", VA: "virginia", WA: "washington", WV: "west virginia",
  WI: "wisconsin", WY: "wyoming", DC: "district of columbia",
}
const US_CITIES = [
  "new york", "nyc", "san francisco", "sf", "bay area", "south sf", "los angeles", "seattle",
  "boston", "chicago", "austin", "palo alto", "mountain view", "san jose", "santa clara",
  "sunnyvale", "redwood city", "menlo park", "fremont", "el segundo", "foster city", "pittsburgh",
  "detroit", "houston", "dallas", "denver", "boulder", "miami", "atlanta", "berkeley", "oakland",
  "irvine", "san diego", "everett", "cambridge, ma", "remote - us", "remote (us)", "remote, us",
]

/** Heuristic: does a free-text location string refer to the United States? */
export function isUSLocation(loc: string | null): boolean {
  if (!loc) return false
  const l = loc.toLowerCase()
  if (/\b(united states|usa|u\.s\.a?\.?)\b/.test(l) || /(^|[\s,(-])us($|[\s,)-])/.test(l)) return true
  for (const [abbr, name] of Object.entries(US_STATES)) {
    if (new RegExp(`(,|\\s)\\s*${abbr}(\\b|$)`).test(loc)) return true
    if (new RegExp(`\\b${name}\\b`).test(l) && !(name === "georgia" && /tbilisi/.test(l))) {
      // "Washington" alone is fine; "New South Wales" etc. never match a state name.
      return true
    }
  }
  return US_CITIES.some((c) => l.includes(c))
}

/**
 * Location filter: "us"/"usa"/"united states" uses the US heuristic;
 * anything else is a case-insensitive substring match (comma/pipe = OR).
 */
export function locationMatches(loc: string | null, filter: string): boolean {
  const terms = splitTerms(filter)
  return terms.some((t) => {
    if (["us", "usa", "united states", "u.s."].includes(t)) return isUSLocation(loc)
    if (t === "remote") return !!loc && /remote/i.test(loc)
    return !!loc && loc.toLowerCase().includes(t)
  })
}

/** A short snippet: text around the first keyword hit, else the opening. */
export function makeSnippet(text: string | null, terms: string[], len = 240): string | null {
  if (!text) return null
  const flat = oneLine(text)
  if (!flat) return null
  for (const t of terms) {
    const m = termRegex(t).exec(flat)
    if (m) {
      const start = Math.max(0, m.index - 80)
      const s = flat.slice(start, start + len)
      return (start > 0 ? "…" : "") + s + (start + len < flat.length ? "…" : "")
    }
  }
  return flat.slice(0, len) + (flat.length > len ? "…" : "")
}

// ---------------------------------------------------------------------------
// Board URLs and normalizers (one per ATS)

export function boardUrl(c: Pick<Company, "ats" | "slug">): string {
  const s = encodeURIComponent(c.slug)
  switch (c.ats) {
    case "greenhouse":
      return `https://boards-api.greenhouse.io/v1/boards/${s}/jobs?content=true`
    case "lever":
      return `https://api.lever.co/v0/postings/${s}?mode=json`
    case "ashby":
      return `https://api.ashbyhq.com/posting-api/job-board/${s}?includeCompensation=true`
  }
}

type Raw = Record<string, any>

function iso(v: unknown): string | null {
  if (v === null || v === undefined || v === "") return null
  const d = typeof v === "number" ? new Date(v) : new Date(String(v))
  return isNaN(d.getTime()) ? null : d.toISOString()
}

function str(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? oneLine(v) : null
}

function money(n: number): string {
  return n >= 1000 ? `$${Math.round(n / 1000)}K` : `$${n}`
}

export function normalizeGreenhouse(c: Company, j: Raw): JobDetail {
  const description = typeof j.content === "string" ? htmlToText(decodeHtmlEntities(j.content)) : null
  return {
    id: `greenhouse:${c.slug}:${j.id}`,
    title: oneLine(String(j.title ?? "")),
    company: c.name,
    location: str(j.location?.name),
    date: iso(j.first_published) ?? iso(j.updated_at),
    updated: iso(j.updated_at),
    url: str(j.absolute_url) ?? `https://job-boards.greenhouse.io/${c.slug}/jobs/${j.id}`,
    applyUrl: null,
    ats: "greenhouse",
    department: str(j.departments?.[0]?.name),
    employmentType: null,
    workplaceType: null,
    compensation: null,
    snippet: null,
    tags: c.tags,
    description,
  }
}

export function normalizeLever(c: Company, j: Raw): JobDetail {
  const cat = j.categories ?? {}
  const locs: string[] = Array.isArray(cat.allLocations) && cat.allLocations.length ? cat.allLocations : cat.location ? [cat.location] : []
  const parts = [j.openingPlain, j.descriptionBodyPlain ?? j.descriptionPlain]
  if (Array.isArray(j.lists)) {
    for (const l of j.lists) parts.push(`${l.text ?? ""}\n${htmlToText(String(l.content ?? ""))}`)
  }
  if (j.additionalPlain) parts.push(j.additionalPlain)
  const description = parts.filter((p) => typeof p === "string" && p.trim()).join("\n\n").trim() || null
  const sr = j.salaryRange
  const compensation =
    sr && typeof sr.min === "number" && typeof sr.max === "number"
      ? `${money(sr.min)} – ${money(sr.max)} ${sr.currency ?? ""} ${String(sr.interval ?? "").replace(/-/g, " ")}`.trim()
      : null
  return {
    id: `lever:${c.slug}:${j.id}`,
    title: oneLine(String(j.text ?? "")),
    company: c.name,
    location: locs.length ? locs.join("; ") : null,
    date: iso(j.createdAt),
    updated: null,
    url: str(j.hostedUrl) ?? `https://jobs.lever.co/${c.slug}/${j.id}`,
    applyUrl: str(j.applyUrl),
    ats: "lever",
    department: str(cat.department) ?? str(cat.team),
    employmentType: str(cat.commitment),
    workplaceType: str(j.workplaceType),
    compensation,
    snippet: null,
    tags: c.tags,
    description,
  }
}

export function normalizeAshby(c: Company, j: Raw): JobDetail {
  const locs = [j.location, ...(Array.isArray(j.secondaryLocations) ? j.secondaryLocations.map((s: Raw) => s?.location) : [])]
    .filter((x) => typeof x === "string" && x.trim())
  const description =
    typeof j.descriptionPlain === "string" && j.descriptionPlain.trim()
      ? j.descriptionPlain.trim()
      : typeof j.descriptionHtml === "string"
        ? htmlToText(j.descriptionHtml)
        : null
  return {
    id: `ashby:${c.slug}:${j.id}`,
    title: oneLine(String(j.title ?? "")),
    company: c.name,
    location: locs.length ? [...new Set(locs)].join("; ") : null,
    date: iso(j.publishedAt),
    updated: null,
    url: str(j.jobUrl) ?? `https://jobs.ashbyhq.com/${c.slug}/${j.id}`,
    applyUrl: str(j.applyUrl),
    ats: "ashby",
    department: str(j.department) ?? str(j.team),
    employmentType: str(j.employmentType),
    workplaceType: str(j.workplaceType),
    compensation: str(j.compensation?.compensationTierSummary) ?? str(j.compensation?.scrapeableCompensationSalarySummary),
    snippet: null,
    tags: c.tags,
    description,
  }
}

/** Fetch one company's board and normalize every posting. null = board not found (404). */
export async function fetchBoard(c: Company): Promise<JobDetail[] | null> {
  const data = await jsonFetch(boardUrl(c), 45000)
  if (data === null) return null
  if (c.ats === "greenhouse") {
    const jobs = (data as Raw)?.jobs
    if (!Array.isArray(jobs)) throw new Error("unexpected Greenhouse response shape")
    return jobs.map((j: Raw) => normalizeGreenhouse(c, j))
  }
  if (c.ats === "lever") {
    if (!Array.isArray(data)) throw new Error("unexpected Lever response shape")
    return (data as Raw[]).map((j) => normalizeLever(c, j))
  }
  const jobs = (data as Raw)?.jobs
  if (!Array.isArray(jobs)) throw new Error("unexpected Ashby response shape")
  // Ashby lists unlisted postings with isListed:false; skip those.
  return jobs.filter((j: Raw) => j?.isListed !== false).map((j: Raw) => normalizeAshby(c, j))
}

/** Per-ATS politeness delay between requests from one worker (Lever robots.txt asks Crawl-delay: 1). */
export const ATS_DELAY_MS: Record<Ats, number> = { greenhouse: 250, lever: 1000, ashby: 250 }

/**
 * Run `fn` over `items` with a small worker pool. Each worker sleeps the
 * ATS-specific delay between its requests.
 */
export async function pool<T, R>(items: T[], concurrency: number, fn: (item: T) => Promise<R>, delayFor: (item: T) => number): Promise<R[]> {
  const results: R[] = new Array(items.length)
  let next = 0
  const worker = async () => {
    while (true) {
      const i = next++
      if (i >= items.length) return
      results[i] = await fn(items[i])
      await sleep(delayFor(items[i]))
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, items.length) }, worker))
  return results
}

// ---------------------------------------------------------------------------
// Detail-id parsing

export interface PostingRef {
  ats: Ats
  slug: string
  postingId: string
}

/**
 * Accept "<ats>:<slug>:<id>" (from search output) or a public posting URL on
 * a Greenhouse / Lever / Ashby host. Any other host is rejected.
 */
export function parsePostingRef(input: string): PostingRef | null {
  const t = input.trim()
  const m = t.match(/^(greenhouse|lever|ashby):([A-Za-z0-9._-]+):([A-Za-z0-9-]+)$/)
  if (m) return { ats: m[1] as Ats, slug: m[2], postingId: m[3] }
  let u: URL
  try {
    u = new URL(/^https?:\/\//i.test(t) ? t : `https://${t}`)
  } catch {
    return null
  }
  const host = u.hostname.toLowerCase()
  const path = u.pathname.split("/").filter(Boolean)
  if (/(^|\.)greenhouse\.io$/.test(host)) {
    // boards.greenhouse.io/<slug>/jobs/<id>, job-boards.greenhouse.io/<slug>/jobs/<id>,
    // boards-api.greenhouse.io/v1/boards/<slug>/jobs/<id>
    const i = path.indexOf("jobs")
    if (i >= 1 && /^\d+$/.test(path[i + 1] ?? "")) {
      const slug = path[i - 1]
      return { ats: "greenhouse", slug, postingId: path[i + 1] }
    }
    return null
  }
  if (/(^|\.)lever\.co$/.test(host)) {
    // jobs.lever.co/<slug>/<uuid>[/apply], api.lever.co/v0/postings/<slug>/<uuid>
    const p = path[0] === "v0" ? path.slice(2) : path
    if (p.length >= 2 && /^[0-9a-f-]{36}$/i.test(p[1])) return { ats: "lever", slug: p[0], postingId: p[1] }
    return null
  }
  if (/(^|\.)ashbyhq\.com$/.test(host)) {
    // jobs.ashbyhq.com/<slug>/<uuid>[/application]
    if (path.length >= 2 && /^[0-9a-f-]{36}$/i.test(path[1])) return { ats: "ashby", slug: path[0], postingId: path[1] }
    return null
  }
  return null
}
