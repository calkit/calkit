/**
 * Draft previews of documents, rendered in a worker given the project files
 * they read, which every document editor's preview worker serves.
 */

// What the project doesn't have yet, as a JSON list of paths, which a
// worker can show as missing rather than stopping at, e.g., Typst's
export const MISSING_PATH = ".calkit/local/preview/missing.json"

export type PreviewRequest =
  | {
      type: "files"
      // Text or bytes by project path, added or replaced
      files: Record<string, string | Uint8Array>
      remove?: string[]
    }
  | { type: "render"; id: number; path: string }

export type PreviewResponse =
  | { type: "ready" }
  | { type: "rendered"; id: number; html: string }
  | { type: "failed"; id: number; error: string }

export class DocumentPreview {
  private worker: Worker
  private sent = new Map<string, string | Uint8Array>()
  private nextId = 0
  private pending = new Map<
    number,
    { resolve: (html: string) => void; reject: (e: Error) => void }
  >()
  // Resolves once the worker's renderer has loaded, which can take a while
  // the first time, e.g., Quarto's ~12 MB compressed
  readonly ready: Promise<void>

  // Given as a factory, so the bundler sees each worker's URL
  constructor(createWorker: () => Worker) {
    this.worker = createWorker()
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
    // E.g., its script gone after a deploy
    this.worker.onerror = (event) => {
      const error = new Error(event.message || "Preview failed to load")
      onFail(error)
      for (const waiting of this.pending.values()) waiting.reject(error)
      this.pending.clear()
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
