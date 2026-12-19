import { afterEach, describe, expect, it, vi } from "vitest"

import { DocumentPreview, type PreviewRequest } from "./documentPreview"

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
    expect(await preview.render("a.qmd")).toBe("<p>ok</p>")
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
    expect(await preview.render("a.qmd")).toBe("<p>ok</p>")
    // Broken by a trap, which every render after would hit, so replaced
    FakeWorker.made[1].answer = (id) => ({
      type: "failed",
      id,
      error: "RuntimeError: unreachable",
    })
    await expect(preview.render("a.qmd")).rejects.toThrow(/unreachable/)
    expect(FakeWorker.made).toHaveLength(3)
    expect(await preview.render("a.qmd")).toBe("<p>ok</p>")
    // A plain failure, e.g., a syntax error, keeps the worker
    FakeWorker.made[2].answer = (id) => ({ type: "failed", id, error: "Bad" })
    await expect(preview.render("a.qmd")).rejects.toThrow("Bad")
    expect(FakeWorker.made).toHaveLength(3)
    preview.terminate()
    expect(FakeWorker.made[2].terminated).toBe(true)
  })
})
