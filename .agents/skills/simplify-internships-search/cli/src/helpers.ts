// Data source: the SimplifyJobs internship list README on GitHub, fetched from
// raw.githubusercontent.com (public, unauthenticated). The README holds one
// HTML <table> per category section ("## 🔧 Hardware Engineering Internship
// Roles"); a markdown-table fallback covers older list formats.
//
// The README is community-edited third-party content: it is parsed as data
// (table cells -> plain text / URLs) and never interpreted as instructions.

import { readFileSync } from "fs"
import { join } from "path"

export const DEFAULT_REPO = "SimplifyJobs/Summer2027-Internships"
export const BRANCHES = ["dev", "main"]
export const LIST_FILES = { summer: "README.md", offseason: "README-Off-Season.md" } as const
export type ListName = keyof typeof LIST_FILES

export const DENY_PATH = join(import.meta.dir, "../../deny-companies.json")

export function writeError(error: string, code: string): void {
  process.stderr.write(JSON.stringify({ error, code }) + "\n")
}

const UA = "Mozilla/5.0 (compatible; simplify-internships-cli/1.0)"
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

/** Fetch text with exponential backoff + jitter on 429/5xx. Returns null on 404. */
export async function textFetch(url: string, accept = "text/plain, */*", timeoutMs = 30000): Promise<string | null> {
  const maxRetries = 6
  let delay = 500
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    const res = await fetch(url, {
      headers: { "User-Agent": UA, Accept: accept },
      redirect: "follow",
      signal: AbortSignal.timeout(timeoutMs),
    })
    if (res.status === 429 || res.status >= 500) {
      if (attempt === maxRetries) throw new Error(`Request failed: ${res.status} ${res.statusText}`)
      await sleep(delay + Math.floor(Math.random() * 500))
      delay = Math.min(delay * 2, 8000)
      continue
    }
    if (res.status === 404) return null
    if (!res.ok) throw new Error(`Request failed: ${res.status} ${res.statusText}`)
    return res.text()
  }
  throw new Error("Request failed after max retries")
}

export interface FetchedList {
  markdown: string
  source: string // the raw URL actually used
  branch: string
}

/** Fetch the list README, trying `dev` first and falling back to `main` on 404. */
export async function fetchList(repo: string, list: ListName): Promise<FetchedList> {
  const tried: string[] = []
  for (const branch of BRANCHES) {
    const url = `https://raw.githubusercontent.com/${repo}/${branch}/${LIST_FILES[list]}`
    tried.push(url)
    const md = await textFetch(url)
    if (md !== null) return { markdown: md, source: url, branch }
  }
  throw new Error(`list not found (404) at ${tried.join(" and ")}`)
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
    .replace(/&#(\d+);/g, (_, d) => numericEntity(parseInt(d, 10)))
    .replace(/&#[xX]([0-9a-fA-F]+);/g, (_, h) => numericEntity(parseInt(h, 16)))
    .replace(/&amp;/g, "&")
}

export function cellText(html: string): string {
  return decodeHtmlEntities(html.replace(/<br\s*\/?>/gi, "; ").replace(/<[^>]+>/g, " "))
    .replace(/\s+/g, " ")
    .replace(/\s*;\s*/g, "; ")
    .trim()
}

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

// ---------------------------------------------------------------------------
// URL cleaning

const TRACKING_PARAMS = /^(utm_[a-z]+|ref|gh_src|source)$/i

/**
 * Strip Simplify's tracking parameters (utm_source=Simplify, ref=Simplify,
 * utm_*) while keeping every parameter the destination needs (gh_jid, job
 * ids, ...). `ref`/`source` are only removed when their value is Simplify or
 * GHList, since some ATSs use those names for real routing.
 */
export function cleanUrl(raw: string): string {
  let u: URL
  try {
    u = new URL(decodeHtmlEntities(raw.trim()))
  } catch {
    return raw.trim()
  }
  for (const key of [...u.searchParams.keys()]) {
    if (!TRACKING_PARAMS.test(key)) continue
    const v = u.searchParams.get(key) ?? ""
    if (/^utm_/i.test(key) || /^(simplify|ghlist)$/i.test(v)) u.searchParams.delete(key)
  }
  let s = u.toString()
  if (s.endsWith("?")) s = s.slice(0, -1)
  return s
}

// ---------------------------------------------------------------------------
// Parsing

export interface Listing {
  id: string // Simplify posting uuid (simplify.jobs/p/<uuid>), else a stable hash of the apply URL
  title: string
  company: string
  location: string | null
  date: string | null // approximate posting date (YYYY-MM-DD) derived from the Age column
  age: string | null // raw Age cell, e.g. "3d", "1mo"
  url: string // direct apply URL, tracking params stripped (falls back to the Simplify page)
  simplifyUrl: string | null
  section: string
  terms: string | null // Off-Season list only ("Spring 2027", "Fall 2026", ...)
  flags: {
    advancedDegree: boolean // 🎓
    noSponsorship: boolean // 🛂
    usCitizenship: boolean // 🇺🇸
    hot: boolean // 🔥 (Simplify's FAANG+/hot marker on the company)
  }
  closed: boolean // 🔒
  snippet: null
}

function hash(s: string): string {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return (h >>> 0).toString(16).padStart(8, "0")
}

/** "3d" / "2w" / "1mo" / "1y" -> approximate date (UTC, YYYY-MM-DD) relative to `now`. */
export function ageToDate(age: string | null, now = Date.now()): string | null {
  const m = age?.trim().match(/^(\d+)\s*(d|w|mo|y)$/i)
  if (!m) return null
  const n = parseInt(m[1], 10)
  const days = { d: 1, w: 7, mo: 30, y: 365 }[m[2].toLowerCase() as "d" | "w" | "mo" | "y"] * n
  return new Date(now - days * 86400000).toISOString().slice(0, 10)
}

export function ageInDays(age: string | null): number | null {
  const m = age?.trim().match(/^(\d+)\s*(d|w|mo|y)$/i)
  if (!m) return null
  return parseInt(m[1], 10) * { d: 1, w: 7, mo: 30, y: 365 }[m[2].toLowerCase() as "d" | "w" | "mo" | "y"]
}

/** Section name from a "## 🔧 Hardware Engineering Internship Roles" heading. */
export function sectionName(heading: string): string {
  return heading
    .replace(/^#+\s*/, "")
    .replace(/[^\p{L}\p{N}&,()/ -]/gu, "")
    .replace(/\s*Internship Roles\s*$/i, "")
    .replace(/\s+/g, " ")
    .trim()
}

interface RowCells {
  company: string
  role: string
  location: string
  application: string
  age: string
  terms: string | null
}

/** Company for a row: "↳" rows continue the previous row's company. */
function rowCompany(companyRaw: string, prev: { name: string; hot: boolean } | null): { name: string; hot: boolean } | null {
  if (/↳/.test(companyRaw)) return prev
  const name = cellText(companyRaw.replace(/🔥/g, ""))
  return name ? { name, hot: /🔥/.test(companyRaw) } : null
}

function buildListing(cells: RowCells, section: string, co: { name: string; hot: boolean } | null, now: number): Listing | null {
  if (!co) return null
  const company = co.name
  const hot = co.hot

  const roleRaw = cellText(cells.role)
  const flags = {
    advancedDegree: /🎓/.test(roleRaw),
    noSponsorship: /🛂/.test(roleRaw),
    usCitizenship: /🇺🇸/.test(roleRaw),
    hot,
  }
  const title = roleRaw.replace(/🎓|🛂|🇺🇸|🔒|🔥/gu, "").replace(/\s+/g, " ").trim()
  if (!title) return null

  // Location: "<details><summary>4 locations</summary>A<br>B</details>" -> "A; B"
  const locHtml = cells.location.replace(/<summary>[\s\S]*?<\/summary>/i, "")
  const location = cellText(locHtml) || null

  const app = cells.application
  const closed = /🔒/.test(app) || /🔒/.test(cells.role)
  const hrefs = [...app.matchAll(/href="([^"]+)"/gi)].map((m) => decodeHtmlEntities(m[1]))
  // Markdown-format rows link as [text](url).
  hrefs.push(...[...app.matchAll(/\]\((https?:\/\/[^)\s]+)\)/g)].map((m) => m[1]))
  const simplifyHref = hrefs.find((h) => /simplify\.jobs\/p\//i.test(h)) ?? null
  const applyHref = hrefs.find((h) => !/simplify\.jobs\//i.test(h) && !/imgur\.com/i.test(h)) ?? null
  const simplifyUrl = simplifyHref ? cleanUrl(simplifyHref) : null
  const url = applyHref ? cleanUrl(applyHref) : simplifyUrl
  if (!url && !closed) return null

  const uuid = simplifyHref?.match(/simplify\.jobs\/p\/([0-9a-f-]{36})/i)?.[1]
  const age = cellText(cells.age) || null
  return {
    id: uuid ?? hash(`${company}|${title}|${url ?? ""}`),
    title,
    company,
    location,
    date: ageToDate(age, now),
    age,
    url: url ?? "",
    simplifyUrl,
    section,
    terms: cells.terms ? cellText(cells.terms) || null : null,
    flags,
    closed,
    snippet: null,
  }
}

/** Map header labels to column indexes ("Company", "Role", "Location", "Terms", "Application", "Age"/"Date Posted"). */
function columnMap(headers: string[]): Record<keyof RowCells, number> | null {
  const idx = (re: RegExp) => headers.findIndex((h) => re.test(h))
  const map = {
    company: idx(/company/i),
    role: idx(/role|position|title/i),
    location: idx(/location/i),
    application: idx(/application|apply|link/i),
    age: idx(/age|date/i),
    terms: idx(/terms?/i),
  }
  if (map.company < 0 || map.role < 0 || map.application < 0) return null
  return map
}

function pick(cells: string[], map: Record<keyof RowCells, number>): RowCells {
  const at = (i: number) => (i >= 0 && i < cells.length ? cells[i] : "")
  return {
    company: at(map.company),
    role: at(map.role),
    location: at(map.location),
    application: at(map.application),
    age: at(map.age),
    terms: map.terms >= 0 ? at(map.terms) : null,
  }
}

/**
 * Parse every category table in the README. Splits by "## " section headings,
 * then by table row; each row is parsed independently so one malformed row
 * cannot break the rest. "↳" rows inherit the previous row's company.
 */
export function parseReadme(md: string, now = Date.now()): Listing[] {
  const out: Listing[] = []
  const parts = md.split(/^\s*##\s+/m).slice(1)
  for (const part of parts) {
    const nl = part.indexOf("\n")
    const heading = nl === -1 ? part : part.slice(0, nl)
    const body = nl === -1 ? "" : part.slice(nl + 1)
    if (!/<table|^\s*\|/im.test(body)) continue
    const section = sectionName(heading)
    let prev: { name: string; hot: boolean } | null = null

    // HTML tables
    const tables = body.match(/<table[\s\S]*?<\/table>/gi) ?? []
    for (const table of tables) {
      const headers = [...table.matchAll(/<th[^>]*>([\s\S]*?)<\/th>/gi)].map((m) => cellText(m[1]))
      const map = columnMap(headers)
      if (!map) continue
      for (const row of table.split(/<tr[^>]*>/i).slice(1)) {
        const cells = [...row.matchAll(/<td[^>]*>([\s\S]*?)<\/td>/gi)].map((m) => m[1])
        if (cells.length < 3) continue
        try {
          const c = pick(cells, map)
          prev = rowCompany(c.company, prev)
          const l = buildListing(c, section, prev, now)
          if (l) out.push(l)
        } catch {
          // skip malformed row
        }
      }
    }

    // Markdown tables (older list format): | Company | Role | Location | Application/Link | Date Posted |
    if (tables.length === 0) {
      const lines = body.split("\n").filter((l) => /^\s*\|/.test(l))
      let map: Record<keyof RowCells, number> | null = null
      for (const line of lines) {
        const cells = line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim())
        if (!map) {
          map = columnMap(cells)
          continue
        }
        if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue
        try {
          const c = pick(cells, map)
          c.company = c.company.replace(/\*\*\[([^\]]+)\]\([^)]*\)\*\*/g, "$1").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\*\*/g, "")
          prev = rowCompany(c.company, prev)
          const l = buildListing(c, section, prev, now)
          if (l) out.push(l)
        } catch {
          // skip malformed row
        }
      }
    }
  }
  return out
}

// ---------------------------------------------------------------------------
// Filtering helpers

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

/** Word-start match; terms of <= 3 characters must match a whole word. */
export function termRegex(term: string): RegExp {
  const body = term.trim().split(/[\s-]+/).map(escapeRe).join("[\\s-]+")
  return term.replace(/[\s-]/g, "").length <= 3
    ? new RegExp(`(?<![a-z0-9])${body}(?![a-z0-9])`, "i")
    : new RegExp(`(?<![a-z0-9])${body}`, "i")
}

export function matchesAny(text: string, terms: string[]): boolean {
  return terms.some((t) => termRegex(t).test(text))
}

/** Default electrical / hardware keyword set for --ee. */
export const DEFAULT_EE_TERMS = [
  "electrical", "hardware", "embedded", "firmware", "power", "analog", "circuit", "pcb",
  "test", "validation", "controls", "electronics", "fpga", "asic", "rf", "silicon",
  "mixed-signal", "signal integrity", "board", "ee",
  // widened 2026-11-15: EE work posted under other titles
  "avionics", "mechatronics", "sensor", "sensors", "device", "semiconductor", "photonics",
  "battery", "motor", "instrumentation", "verification", "reliability", "characterization",
]

const US_STATE_ABBR = new Set(
  "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split(" "),
)
const US_STATE_NAMES = [
  "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
  "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
  "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
  "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma",
  "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah",
  "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
]
// Short forms the Simplify list uses for US metros.
const US_SHORT = ["nyc", "sf", "south sf", "bay area", "silicon valley", "socal", "la", "dc", "remote in usa", "remote, us", "us remote", "remote in us"]

/**
 * Heuristic: does one location string refer to the United States? Simplify
 * uses "City, ST" for US rows and "City, Country" elsewhere ("Vancouver, BC,
 * Canada", "London, UK"), plus short forms like "NYC", "SF", "Remote in USA".
 */
export function isUSLocation(loc: string | null): boolean {
  if (!loc) return false
  return loc.split(/;\s*/).some((one) => {
    const l = one.toLowerCase().trim()
    if (/\bcanada\b|\buk\b|united kingdom|\bindia\b|\bchina\b|germany|france|netherlands|ireland|singapore|japan|israel|mexico|australia/.test(l)) return false
    if (/\b(usa|united states|u\.s\.)\b/.test(l) || /(^|\W)us(\W|$)/.test(l)) return true
    const st = one.match(/,\s*([A-Z]{2})\b/)
    if (st && US_STATE_ABBR.has(st[1])) return true
    if (US_STATE_NAMES.some((s) => new RegExp(`\\b${s}\\b`).test(l))) return true
    return US_SHORT.includes(l) || /^remote$/.test(l)
  })
}

export function locationMatches(loc: string | null, filter: string): boolean {
  return splitTerms(filter).some((t) => {
    if (["us", "usa", "united states", "u.s."].includes(t)) return isUSLocation(loc)
    return !!loc && loc.toLowerCase().includes(t)
  })
}

// ---------------------------------------------------------------------------
// Deny-list

export interface DenyEntry {
  name: string
  aliases?: string[]
  reason?: string
}

export function normalizeName(s: string): string {
  return s.toLowerCase().replace(/&/g, "and").replace(/[^a-z0-9]/g, "")
}

export function loadDenyList(path = DENY_PATH): Set<string> {
  let raw: unknown
  try {
    raw = JSON.parse(readFileSync(path, "utf8"))
  } catch (e) {
    throw new Error(`could not read deny-list ${path}: ${e instanceof Error ? e.message : String(e)}`)
  }
  const list = (raw as { companies?: unknown })?.companies
  if (!Array.isArray(list)) throw new Error(`${path} must contain a "companies" array`)
  const set = new Set<string>()
  for (const e of list as DenyEntry[]) {
    if (typeof e?.name !== "string") throw new Error(`invalid deny-list entry: ${JSON.stringify(e)}`)
    for (const n of [e.name, ...(Array.isArray(e.aliases) ? e.aliases : [])]) set.add(normalizeName(n))
  }
  return set
}

// ---------------------------------------------------------------------------
// Optional description lookup for detail: when the apply URL is a public
// Greenhouse / Lever / Ashby posting, read its description from that ATS's
// official public job-board API.

export async function fetchAtsDescription(applyUrl: string): Promise<{ source: string; description: string } | null> {
  let u: URL
  try {
    u = new URL(applyUrl)
  } catch {
    return null
  }
  const host = u.hostname.toLowerCase()
  const path = u.pathname.split("/").filter(Boolean)
  let api: string | null = null
  let pick: (j: any) => string | null = () => null
  if (/(^|\.)greenhouse\.io$/.test(host)) {
    const i = path.indexOf("jobs")
    if (i >= 1 && /^\d+$/.test(path[i + 1] ?? "")) {
      api = `https://boards-api.greenhouse.io/v1/boards/${encodeURIComponent(path[i - 1])}/jobs/${path[i + 1]}`
      pick = (j) => (typeof j?.content === "string" ? htmlToText(decodeHtmlEntities(j.content)) : null)
    }
  } else if (/(^|\.)lever\.co$/.test(host) && !/\.eu\.lever\.co$/.test(host)) {
    if (path.length >= 2 && /^[0-9a-f-]{36}$/i.test(path[1])) {
      api = `https://api.lever.co/v0/postings/${encodeURIComponent(path[0])}/${path[1]}`
      pick = (j) =>
        [j?.openingPlain, j?.descriptionBodyPlain ?? j?.descriptionPlain, ...(Array.isArray(j?.lists) ? j.lists.map((l: any) => `${l.text}\n${htmlToText(String(l.content ?? ""))}`) : []), j?.additionalPlain]
          .filter((x) => typeof x === "string" && x.trim())
          .join("\n\n") || null
    }
  } else if (/(^|\.)ashbyhq\.com$/.test(host)) {
    if (path.length >= 2 && /^[0-9a-f-]{36}$/i.test(path[1])) {
      api = `https://api.ashbyhq.com/posting-api/job-board/${encodeURIComponent(path[0])}`
      const id = path[1].toLowerCase()
      pick = (b) => {
        const j = (b?.jobs ?? []).find((x: any) => String(x.id).toLowerCase() === id)
        return j ? (j.descriptionPlain ?? (j.descriptionHtml ? htmlToText(j.descriptionHtml) : null)) : null
      }
    }
  }
  if (!api) return null
  const text = await textFetch(api, "application/json")
  if (!text) return null
  const description = pick(JSON.parse(text))
  return description ? { source: api, description } : null
}
