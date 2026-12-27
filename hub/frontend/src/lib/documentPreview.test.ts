import { afterEach, describe, expect, it, vi } from "vitest"

import {
  DocumentPreview,
  type PreviewRequest,
  getRenderProblems,
} from "./documentPreview"

// A worker that answers renders as told, or never
class FakeWorker {
  static made: FakeWorker[] = []
  onmessage: ((e: { data: unknown }) => void) | null = null
  onerror: ((e: { message: string }) => void) | null = null
  received: PreviewRequest[] = []
  terminated = false
  answer: ((id: number) => unknown) | null = (id) => ({
    type: "rendered",
    id,
    html: "<p>ok</p>",
  })
  constructor() {
    FakeWorker.made.push(this)
    queueMicrotask(() => this.onmessage?.({ data: { type: "ready" } }))
  }
  postMessage(msg: PreviewRequest) {
    this.received.push(msg)
    const answer = this.answer
    if (msg.type === "render" && answer) {
      queueMicrotask(() => this.onmessage?.({ data: answer(msg.id) }))
    }
  }
  terminate() {
    this.terminated = true
  }
}

afterEach(() => {
  vi.useRealTimers()
  FakeWorker.made = []
})

describe("DocumentPreview", () => {
  it("renders, and starts again after a stuck or broken render", async () => {
    vi.useFakeTimers()
    const preview = new DocumentPreview(
      () => new FakeWorker() as unknown as Worker,
      1000,
    )
    await preview.ready
    preview.setFiles(new Map([["a.qmd", "# A"]]))
    expect((await preview.render("a.qmd")).html).toBe("<p>ok</p>")
    // Stuck: stopped after the timeout, and a new worker given the files
    FakeWorker.made[0].answer = null
    const stuck = preview.render("a.qmd")
    const failed = expect(stuck).rejects.toThrow(/stopped after 1 s/)
    await vi.advanceTimersByTimeAsync(1000)
    await failed
    expect(FakeWorker.made[0].terminated).toBe(true)
    expect(FakeWorker.made[1].received[0]).toEqual({
      type: "files",
      files: { "a.qmd": "# A" },
    })
    expect((await preview.render("a.qmd")).html).toBe("<p>ok</p>")
    // Broken by a trap, which every render after would hit, so replaced
    FakeWorker.made[1].answer = (id) => ({
      type: "failed",
      id,
      error: "RuntimeError: unreachable",
    })
    await expect(preview.render("a.qmd")).rejects.toThrow(/unreachable/)
    expect(FakeWorker.made).toHaveLength(3)
    expect((await preview.render("a.qmd")).html).toBe("<p>ok</p>")
    // A plain failure, e.g., a syntax error, keeps the worker
    FakeWorker.made[2].answer = (id) => ({ type: "failed", id, error: "Bad" })
    await expect(preview.render("a.qmd")).rejects.toThrow("Bad")
    expect(FakeWorker.made).toHaveLength(3)
    // Where a worker says it failed, or what it left out when asked to
    // carry on, comes with the result
    const problems = [{ path: "a.qmd", line: 2, column: 1, message: "No" }]
    FakeWorker.made[2].answer = (id) => ({
      type: "failed",
      id,
      error: "Bad",
      problems,
    })
    await expect(preview.render("a.qmd")).rejects.toMatchObject({ problems })
    FakeWorker.made[2].answer = (id) => ({
      type: "rendered",
      id,
      html: "<p>most</p>",
      problems,
    })
    expect(await preview.render("a.qmd", true)).toEqual({
      html: "<p>most</p>",
      problems,
    })
    expect(FakeWorker.made[2].received.at(-1)).toMatchObject({ lenient: true })
    preview.terminate()
    expect(FakeWorker.made[2].terminated).toBe(true)
  })
})

describe("getRenderProblems", () => {
  it("finds where a render's error points", () => {
    const error = [
      "Error: Parse error",
      "   ╭─[ paper/paper.qmd:8:20 ]",
      "   │",
      " 8 │ Sure, this is from `someone",
      "   │                    ┬  ",
      "   │                    ╰── unexpected character or token here",
      "───╯",
      "\x1b[31mError[E1]:\x1b[0m Unknown shortcode",
      "   ╭─[ paper/intro.qmd:2:1 ]",
      "───╯",
    ].join("\n")
    expect(getRenderProblems(error)).toEqual([
      {
        path: "paper/paper.qmd",
        line: 8,
        column: 20,
        message: "Parse error: unexpected character or token here",
      },
      {
        path: "paper/intro.qmd",
        line: 2,
        column: 1,
        message: "Unknown shortcode",
      },
    ])
    // Said once however often it's reported
    expect(getRenderProblems(`${error}\n${error}`)).toHaveLength(2)
    // A warning says it's one, and what follows an error after it doesn't
    const mixed = [
      "Warning: Unresolved reference",
      "   ╭─[ a.qmd:3:1 ]",
      "Error: Parse error",
      "   ╭─[ a.qmd:9:2 ]",
    ].join("\n")
    expect(getRenderProblems(mixed).map((p) => [p.line, p.warning])).toEqual([
      [3, true],
      [9, undefined],
    ])
    // One that names no place has none
    expect(getRenderProblems("TypeError: x is undefined")).toEqual([])
    expect(getRenderProblems("")).toEqual([])
  })
})
