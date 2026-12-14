/**
 * Draft previews of Quarto documents, rendered in a worker by Quarto 2's
 * WebAssembly build, given the project files they read.
 */
import type { PreviewRequest, PreviewResponse } from "./quartoPreview.worker"

export class QuartoPreview {
  private worker: Worker
  private sent = new Map<string, string | Uint8Array>()
  private nextId = 0
  private pending = new Map<
    number,
    { resolve: (html: string) => void; reject: (e: Error) => void }
  >()
  // Resolves once the WebAssembly build has loaded, which takes a while the
  // first time, since it's ~12 MB compressed
  readonly ready: Promise<void>

  constructor() {
    this.worker = new Worker(
      new URL("./quartoPreview.worker.ts", import.meta.url),
      { type: "module" },
    )
    let onReady: () => void = () => {}
    let onFail: (e: Error) => void = () => {}
    this.ready = new Promise((resolve, reject) => {
      onReady = resolve
      onFail = reject
    })
    this.worker.onmessage = (event: MessageEvent<PreviewResponse>) => {
      const msg = event.data
      if (msg.type === "ready") {
        onReady()
        return
      }
      if (msg.id === -1 && msg.type === "failed") {
        onFail(new Error(msg.error))
        return
      }
      const waiting = this.pending.get(msg.id)
      if (!waiting) return
      this.pending.delete(msg.id)
      if (msg.type === "rendered") {
        waiting.resolve(msg.html)
      } else {
        waiting.reject(new Error(msg.error))
      }
    }
  }

  // Make the worker's files these, sending only what changed
  setFiles(files: Map<string, string | Uint8Array>): void {
    const changed: Record<string, string | Uint8Array> = {}
    for (const [path, content] of files) {
      if (this.sent.get(path) !== content) {
        changed[path] = content
        this.sent.set(path, content)
      }
    }
    const remove = [...this.sent.keys()].filter((p) => !files.has(p))
    for (const path of remove) {
      this.sent.delete(path)
    }
    if (Object.keys(changed).length || remove.length) {
      this.post({ type: "files", files: changed, remove })
    }
  }

  render(path: string): Promise<string> {
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.post({ type: "render", id, path })
    })
  }

  terminate(): void {
    this.worker.terminate()
    for (const waiting of this.pending.values()) {
      waiting.reject(new Error("Preview closed"))
    }
    this.pending.clear()
  }

  private post(msg: PreviewRequest): void {
    this.worker.postMessage(msg)
  }
}
