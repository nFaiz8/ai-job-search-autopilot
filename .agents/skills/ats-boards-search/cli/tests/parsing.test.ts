import { describe, expect, test } from "bun:test"
import {
  INTERN_RE,
  isUSLocation,
  locationMatches,
  matchesAny,
  normalizeAshby,
  normalizeGreenhouse,
  normalizeLever,
  parsePostingRef,
  splitTerms,
  yearOk,
  type Company,
} from "../src/helpers"
import { filterJobs, selectCompanies, type SearchOpts } from "../src/commands/search"

const co = (ats: Company["ats"], slug = "acme"): Company => ({ name: "Acme", ats, slug, tags: ["ev"] })

describe("keyword matching", () => {
  test("terms match at word starts, not mid-word", () => {
    expect(matchesAny("Electrical Engineering Intern", ["electric"])).toBe(true)
    expect(matchesAny("Performance Engineer", ["rf"])).toBe(false)
    expect(matchesAny("RF Engineer Intern", ["rf"])).toBe(true)
    expect(matchesAny("Hardware Test Intern", ["test"])).toBe(true)
    expect(matchesAny("Latest Things", ["test"])).toBe(false)
    expect(matchesAny("Mixed Signal Design", ["mixed-signal"])).toBe(true)
  })
  test("splitTerms splits on comma and pipe", () => {
    expect(splitTerms("firmware, embedded|PCB")).toEqual(["firmware", "embedded", "pcb"])
  })
  test("intern regex accepts intern/internship/co-op but not internal/international", () => {
    for (const t of ["Firmware Intern", "2027 Internship - EE", "Electrical Co-op", "EE Co-Op", "Interns"]) expect(INTERN_RE.test(t)).toBe(true)
    for (const t of ["Internal Tools Engineer", "International Sales"]) expect(INTERN_RE.test(t)).toBe(false)
  })
  test("yearOk drops titles naming only another year", () => {
    expect(yearOk("Summer 2026 Intern", "2027")).toBe(false)
    expect(yearOk("Summer 2027 Intern", "2027")).toBe(true)
    expect(yearOk("Firmware Intern", "2027")).toBe(true)
  })
})

describe("location", () => {
  test("US heuristic", () => {
    for (const l of ["Austin, TX", "South San Francisco, California, USA", "New York, United States", "Remote - US", "Everett, WA"]) {
      expect(isUSLocation(l)).toBe(true)
    }
    for (const l of ["Amsterdam, Netherlands", "London", "Bengaluru", "Shanghai, China", null]) expect(isUSLocation(l)).toBe(false)
  })
  test("substring + OR", () => {
    expect(locationMatches("Chicago, IL", "new york, chicago")).toBe(true)
    expect(locationMatches("Remote - US", "remote")).toBe(true)
    expect(locationMatches("Boston, MA", "us")).toBe(true)
  })
})

describe("normalizers", () => {
  test("greenhouse decodes double-escaped content and prefers first_published", () => {
    const j = normalizeGreenhouse(co("greenhouse"), {
      id: 42,
      title: "EE Intern",
      location: { name: "Austin, TX" },
      absolute_url: "https://job-boards.greenhouse.io/acme/jobs/42",
      first_published: "2026-09-01T00:00:00-04:00",
      updated_at: "2026-10-01T00:00:00-04:00",
      content: "&lt;p&gt;Design &amp;amp; test PCBs&lt;/p&gt;",
    })
    expect(j.id).toBe("greenhouse:acme:42")
    expect(j.date).toBe("2026-09-01T04:00:00.000Z")
    expect(j.description).toBe("Design & test PCBs")
  })
  test("lever joins locations and formats salary", () => {
    const j = normalizeLever(co("lever"), {
      id: "u1", text: "Firmware Intern", createdAt: 1790000000000, hostedUrl: "https://jobs.lever.co/acme/u1",
      categories: { allLocations: ["Boston, MA", "Remote"], commitment: "Intern" },
      salaryRange: { min: 30, max: 40, currency: "USD", interval: "per-hour-wage" },
      descriptionPlain: "Write firmware.",
    })
    expect(j.location).toBe("Boston, MA; Remote")
    expect(j.compensation).toBe("$30 – $40 USD per hour wage")
    expect(j.description).toContain("Write firmware.")
  })
  test("ashby merges secondary locations", () => {
    const j = normalizeAshby(co("ashby"), {
      id: "a1", title: "Hardware Intern", location: "SF", secondaryLocations: [{ location: "Austin, TX" }],
      jobUrl: "https://jobs.ashbyhq.com/acme/a1", publishedAt: "2026-09-01T00:00:00Z", descriptionPlain: "Boards.",
    })
    expect(j.location).toBe("SF; Austin, TX")
    expect(j.url).toBe("https://jobs.ashbyhq.com/acme/a1")
  })
})

describe("filterJobs", () => {
  const base: SearchOpts = { allTitles: false, inDescription: false, intern: true, page: 1, pageSize: 100, format: "json" }
  const jobs = [
    normalizeAshby(co("ashby"), { id: "1", title: "Electrical Engineering Intern", location: "Austin, TX", publishedAt: "2026-10-01T00:00:00Z", descriptionPlain: "PCB layout" }),
    normalizeAshby(co("ashby"), { id: "2", title: "Electrical Engineer", location: "Austin, TX", publishedAt: "2026-10-01T00:00:00Z" }),
    normalizeAshby(co("ashby"), { id: "3", title: "Marketing Intern", location: "Austin, TX", publishedAt: "2026-10-01T00:00:00Z", descriptionPlain: "pcb" }),
    normalizeAshby(co("ashby"), { id: "4", title: "Electrical Intern", location: "London", publishedAt: "2020-01-01T00:00:00Z" }),
  ]
  test("intern + title keyword", () => {
    expect(filterJobs(jobs, base, ["electrical"]).map((j) => j.id)).toEqual(["ashby:acme:1", "ashby:acme:4"])
  })
  test("in-description widens the match", () => {
    expect(filterJobs(jobs, { ...base, inDescription: true }, ["pcb"]).map((j) => j.id)).toEqual(["ashby:acme:1", "ashby:acme:3"])
  })
  test("location and jobage", () => {
    const now = Date.parse("2026-10-10T00:00:00Z")
    expect(filterJobs(jobs, { ...base, location: "us", jobage: 30 }, ["electrical"], now).map((j) => j.id)).toEqual(["ashby:acme:1"])
  })
  test("results carry a snippet and no full description", () => {
    const [r] = filterJobs(jobs, { ...base, inDescription: true }, ["pcb"])
    expect(r.snippet).toBe("PCB layout")
    expect((r as any).description).toBeUndefined()
  })
})

describe("selectCompanies", () => {
  const all: Company[] = [
    { name: "Zipline", ats: "greenhouse", slug: "flyzipline", tags: ["robotics"] },
    { name: "Helion", ats: "ashby", slug: "helion", tags: ["energy"] },
    { name: "Off", ats: "lever", slug: "off", tags: ["energy"], enabled: false },
  ]
  test("tags, ats, names, enabled", () => {
    expect(selectCompanies(all, { tags: "energy" }).map((c) => c.slug)).toEqual(["helion"])
    expect(selectCompanies(all, { ats: "greenhouse" }).map((c) => c.slug)).toEqual(["flyzipline"])
    expect(selectCompanies(all, { companies: "zipline" }).map((c) => c.slug)).toEqual(["flyzipline"])
  })
})

describe("parsePostingRef", () => {
  test("ids and URLs", () => {
    expect(parsePostingRef("greenhouse:waymo:123")).toEqual({ ats: "greenhouse", slug: "waymo", postingId: "123" })
    expect(parsePostingRef("https://job-boards.greenhouse.io/verkada/jobs/5211595007")).toEqual({ ats: "greenhouse", slug: "verkada", postingId: "5211595007" })
    expect(parsePostingRef("https://jobs.lever.co/zoox/5c0d521e-3198-4c00-989e-ebfc73b7e0e9/apply")?.slug).toBe("zoox")
    expect(parsePostingRef("https://jobs.ashbyhq.com/helion/045d97eb-5efd-4e35-90f5-65eebe3363f4")?.ats).toBe("ashby")
  })
  test("rejects other hosts and look-alikes", () => {
    expect(parsePostingRef("https://example.com/jobs/123")).toBeNull()
    expect(parsePostingRef("https://greenhouse.io.evil.com/acme/jobs/1")).toBeNull()
    expect(parsePostingRef("https://www.zipline.com/open-roles/8020865003?gh_jid=8020865003")).toBeNull()
  })
})
