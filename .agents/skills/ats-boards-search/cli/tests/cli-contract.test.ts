import { describe, expect, test } from "bun:test"
import { parseJSON, runCLI } from "./helpers"

interface SearchOut {
  meta: { count: number; page: number; errors: unknown[] }
  results: { id: string; title: string; company: string; location: string | null; date: string | null; url: string }[]
}

describe("ats-boards CLI contract", () => {
  test("live search on one board returns results with id/title/url", async () => {
    // One board (Zipline, Greenhouse) keeps the smoke test to a single request.
    const out = parseJSON<SearchOut>(await runCLI(["search", "-c", "zipline", "--all", "--limit", "5"]))
    expect(out.meta.count).toBeGreaterThanOrEqual(1)
    for (const r of out.results) {
      expect(r.id).toMatch(/^greenhouse:flyzipline:\d+$/)
      expect(r.title).toBeTruthy()
      expect(r.url).toMatch(/^https:\/\//)
      expect(r).toHaveProperty("location")
      expect(r).toHaveProperty("date")
    }
  })

  test("unknown flag exits 1 with JSON on stderr", async () => {
    const r = await runCLI(["search", "--bogus", "x"])
    expect(r.exitCode).toBe(1)
    expect(r.stdout).toBe("")
    expect(JSON.parse(r.stderr).code).toBe("UNKNOWN_FLAG")
  })

  test("detail without an id exits 1", async () => {
    const r = await runCLI(["detail"])
    expect(r.exitCode).toBe(1)
    expect(JSON.parse(r.stderr).code).toBe("NO_ID")
  })

  test("bad numeric flag exits 1 before any request", async () => {
    const r = await runCLI(["search", "--jobage", "0.5"])
    expect(r.exitCode).toBe(1)
    expect(JSON.parse(r.stderr).code).toBe("BAD_ARG")
  })

  test("unmatched company filter exits 1", async () => {
    const r = await runCLI(["search", "-c", "no-such-company-xyz"])
    expect(r.exitCode).toBe(1)
    expect(JSON.parse(r.stderr).code).toBe("NO_COMPANIES")
  })
})
