import { describe, expect, test } from "bun:test"
import { parseJSON, runCLI } from "./helpers"

interface SearchOut {
  meta: { count: number; source: string; rowsParsed: number }
  results: { id: string; title: string; company: string; location: string | null; date: string | null; url: string; section: string }[]
}

describe("simplify-internships CLI contract", () => {
  test("live search of the Hardware Engineering section returns open rows", async () => {
    const out = parseJSON<SearchOut>(await runCLI(["search", "-s", "hardware", "--limit", "5"]))
    expect(out.meta.rowsParsed).toBeGreaterThan(0)
    expect(out.meta.count).toBeGreaterThanOrEqual(1)
    for (const r of out.results) {
      expect(r.id).toBeTruthy()
      expect(r.title).toBeTruthy()
      expect(r.company).toBeTruthy()
      expect(r.url).toMatch(/^https?:\/\//)
      expect(r.url).not.toMatch(/utm_source=Simplify|ref=Simplify/)
      expect(r.section).toMatch(/hardware/i)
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

  test("bad --list exits 1", async () => {
    const r = await runCLI(["search", "--list", "winter"])
    expect(r.exitCode).toBe(1)
    expect(JSON.parse(r.stderr).code).toBe("BAD_ARG")
  })
})
