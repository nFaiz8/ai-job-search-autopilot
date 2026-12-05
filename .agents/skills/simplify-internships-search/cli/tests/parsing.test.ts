import { describe, expect, test } from "bun:test"
import { ageToDate, cleanUrl, isUSLocation, loadDenyList, normalizeName, parseReadme } from "../src/helpers"
import { filterListings, type SearchOpts } from "../src/commands/search"
import { normalizeId } from "../src/commands/detail"

const NOW = Date.parse("2026-10-10T12:00:00Z")

const HTML_FIXTURE = `
## 💻 Software Engineering Internship Roles

<table>
<thead><tr><th>Company</th><th>Role</th><th>Location</th><th>Application</th><th>Age</th></tr></thead>
<tbody>
<tr>
<td><strong><a href="https://simplify.jobs/c/Acme?utm_source=GHList&utm_medium=company">Acme</a></strong></td>
<td>Software Engineer Intern</td>
<td>NYC</td>
<td><div align="center"><a href="https://job-boards.greenhouse.io/acme/jobs/1?utm_source=Simplify&ref=Simplify"><img src="https://i.imgur.com/x.png" alt="Apply"></a> <a href="https://simplify.jobs/p/11111111-1111-1111-1111-111111111111?utm_source=GHList"><img alt="Simplify"></a></div></td>
<td>2d</td>
</tr>
</tbody>
</table>

## 🔧 Hardware Engineering Internship Roles

<table>
<thead><tr><th>Company</th><th>Role</th><th>Location</th><th>Application</th><th>Age</th></tr></thead>
<tbody>
<tr>
<td>🔥 <strong><a href="https://simplify.jobs/c/Volt">Volt &amp; Co</a></strong></td>
<td>Firmware Engineer Intern</td>
<td><details><summary><strong>2 locations</strong></summary>Austin, TX<br>Toronto, ON, Canada</details></td>
<td><div align="center"><a href="https://www.volt.com/careers/8020865003?gh_jid=8020865003&utm_source=Simplify&ref=Simplify"><img alt="Apply"></a> <a href="https://simplify.jobs/p/22222222-2222-2222-2222-222222222222?utm_source=GHList"><img alt="Simplify"></a></div></td>
<td>1mo</td>
</tr>
<tr>
<td>↳</td>
<td>Analog Design Intern 🎓</td>
<td>Boston, MA</td>
<td><div align="center"><a href="https://jobs.lever.co/volt/33333333-3333-3333-3333-333333333333/apply?utm_source=Simplify&ref=Simplify"><img alt="Apply"></a> <a href="https://simplify.jobs/p/33333333-3333-3333-3333-333333333333"><img alt="Simplify"></a></div></td>
<td>5d</td>
</tr>
<tr>
<td>↳</td>
<td>Test Intern</td>
<td>London, UK</td>
<td>🔒</td>
<td>9d</td>
</tr>
<tr>
<td><strong><a href="https://simplify.jobs/c/Lockheed-Martin">Lockheed Martin</a></strong></td>
<td>Electrical Engineer Intern</td>
<td>Denver, CO</td>
<td><div align="center"><a href="https://lockheed.example/jobs/9?utm_source=Simplify&ref=Simplify"><img alt="Apply"></a></div></td>
<td>1d</td>
</tr>
</tbody>
</table>
`

const MD_FIXTURE = `
## Hardware Engineering

| Company | Role | Location | Application/Link | Date Posted |
| ------- | ---- | -------- | ---------------- | ----------- |
| **[Gadget](https://gadget.example)** | PCB Design Intern | Seattle, WA | <a href="https://gadget.example/apply/7?utm_source=Simplify"><img alt="Apply"></a> | 3d |
| ↳ | Embedded Intern | Remote in USA | 🔒 | 4d |
`

describe("parseReadme (HTML tables)", () => {
  const rows = parseReadme(HTML_FIXTURE, NOW)
  test("parses every row with section and continuation companies", () => {
    expect(rows.map((r) => [r.section, r.company, r.title])).toEqual([
      ["Software Engineering", "Acme", "Software Engineer Intern"],
      ["Hardware Engineering", "Volt & Co", "Firmware Engineer Intern"],
      ["Hardware Engineering", "Volt & Co", "Analog Design Intern"],
      ["Hardware Engineering", "Volt & Co", "Test Intern"],
      ["Hardware Engineering", "Lockheed Martin", "Electrical Engineer Intern"],
    ])
  })
  test("strips tracking params, keeps gh_jid, uses simplify uuid as id", () => {
    expect(rows[1].url).toBe("https://www.volt.com/careers/8020865003?gh_jid=8020865003")
    expect(rows[1].id).toBe("22222222-2222-2222-2222-222222222222")
    expect(rows[1].simplifyUrl).toBe("https://simplify.jobs/p/22222222-2222-2222-2222-222222222222")
  })
  test("flags, multi-location and closed rows", () => {
    expect(rows[1].flags.hot).toBe(true)
    expect(rows[1].location).toBe("Austin, TX; Toronto, ON, Canada")
    expect(rows[2].flags.advancedDegree).toBe(true)
    expect(rows[3].closed).toBe(true)
    expect(rows[1].date).toBe("2026-09-10")
  })
})

describe("parseReadme (markdown tables)", () => {
  test("parses markdown rows and closed markers", () => {
    const rows = parseReadme(MD_FIXTURE, NOW)
    expect(rows.map((r) => [r.company, r.title, r.closed])).toEqual([
      ["Gadget", "PCB Design Intern", false],
      ["Gadget", "Embedded Intern", true],
    ])
    expect(rows[0].url).toBe("https://gadget.example/apply/7")
  })
})

describe("filterListings", () => {
  const rows = parseReadme(HTML_FIXTURE, NOW)
  const deny = new Set([normalizeName("Lockheed Martin")])
  const base: SearchOpts = { repo: "x/y", list: "summer", ee: false, excludeAdvancedDegree: false, includeDenied: false, page: 1, pageSize: 100, format: "json" }
  test("drops closed and denied rows, filters by section", () => {
    const { results, stats } = filterListings(rows, { ...base, section: "hardware" }, deny)
    expect(results.map((r) => r.title)).toEqual(["Firmware Engineer Intern", "Analog Design Intern"])
    expect(stats.closed).toBe(1)
    expect(stats.denied).toBe(1)
  })
  test("--include-denied, --ee, --location, --exclude-advanced-degree, --jobage", () => {
    expect(filterListings(rows, { ...base, includeDenied: true, section: "hardware" }, deny).results).toHaveLength(3)
    expect(filterListings(rows, { ...base, ee: true }, deny).results.map((r) => r.title)).toEqual(["Firmware Engineer Intern", "Analog Design Intern"])
    expect(filterListings(rows, { ...base, location: "MA" }, deny).results.map((r) => r.title)).toEqual(["Analog Design Intern"])
    expect(filterListings(rows, { ...base, ee: true, excludeAdvancedDegree: true }, deny).results).toHaveLength(1)
    expect(filterListings(rows, { ...base, jobage: 7 }, deny).results.map((r) => r.title)).toEqual(["Software Engineer Intern", "Analog Design Intern"])
  })
})

describe("helpers", () => {
  test("cleanUrl keeps non-tracking params", () => {
    expect(cleanUrl("https://a.example/j?id=5&utm_source=Simplify&ref=Simplify")).toBe("https://a.example/j?id=5")
    expect(cleanUrl("https://a.example/j?ref=careers")).toBe("https://a.example/j?ref=careers")
    expect(cleanUrl("https://a.example/j?utm_source=Simplify")).toBe("https://a.example/j")
  })
  test("isUSLocation", () => {
    for (const l of ["NYC", "SF", "Austin, TX", "Remote in USA", "Boston, MA; London, UK", "United States"]) expect(isUSLocation(l)).toBe(true)
    for (const l of ["Vancouver, BC, Canada", "London, UK", "Toronto, ON, Canada", "Bengaluru, India"]) expect(isUSLocation(l)).toBe(false)
  })
  test("ageToDate", () => {
    expect(ageToDate("0d", NOW)).toBe("2026-10-10")
    expect(ageToDate("2w", NOW)).toBe("2026-09-26")
    expect(ageToDate("n/a", NOW)).toBeNull()
  })
  test("shipped deny-list loads and normalizes names", () => {
    const deny = loadDenyList()
    expect(deny.has(normalizeName("Northrop Grumman"))).toBe(true)
    expect(deny.has(normalizeName("L3Harris Technologies"))).toBe(true)
    expect(deny.has(normalizeName("Zipline"))).toBe(false)
  })
  test("detail id normalization", () => {
    expect(normalizeId("https://simplify.jobs/p/22222222-2222-2222-2222-222222222222?utm_source=GHList")).toBe("22222222-2222-2222-2222-222222222222")
    expect(normalizeId("https://example.com/x")).toBeNull()
  })
})
