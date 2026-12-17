/**
 * Draft previews of documents, rendered in a worker given the project files
 * they read, which every document editor's preview worker serves.
 */

// Where the preview keeps what the hub writes for it, which no project
// file may take the place of
export const PREVIEW_DIR = ".calkit/local/preview/"
// What the project doesn't have yet, as a JSON list of paths, which a
// worker can show as missing rather than stopping at, e.g., Typst's
export const MISSING_PATH = `${PREVIEW_DIR}missing.json`
// Calkit's MyST plugin, and its styles, as the hub wrote them: the only
// plugin the MyST worker runs
export const MYST_PLUGIN_PATH = `${PREVIEW_DIR}myst-plugin.mjs`
export const MYST_PLUGIN_CSS_PATH = `${PREVIEW_DIR}myst-plugin.css`

// How long a render can take before its worker is stopped and started
// again, e.g., stuck in a filter's endless loop
const RENDER_TIMEOUT_MS = 60000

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

// An error that leaves WebAssembly unusable, e.g., out of memory, so every
// render after it would fail too
function isTrap(error: string): boolean {
  return /RuntimeError|unreachable|out of memory|memory access out of bounds|Maximum call stack/i.test(
    error,
  )
}

export class DocumentPreview {
  private worker!: Worker
  private workerReady!: Promise<void>
  private sent = new Map<string, string | Uint8Array>()
  private nextId = 0
  private pending = new Map<
    number,
    {
      resolve: (html: string) => void
      reject: (e: Error) => void
      timer?: ReturnType<typeof setTimeout>
    }
  >()
  private closed = false
  // Resolves once the worker's renderer has loaded, which can take a while
  // the first time, e.g., Quarto's ~12 MB compressed
  readonly ready: Promise<void>

  // Given as a factory, so the bundler sees each worker's URL, and so a
  // stuck or broken worker can be replaced
  constructor(
    private createWorker: () => Worker,
    private timeoutMs = RENDER_TIMEOUT_MS,
  ) {
    this.ready = this.spawn()
  }

  private spawn(): Promise<void> {
    this.worker = this.createWorker()
    let onReady: () => void = () => {}
    let onFail: (e: Error) => void = () => {}
    this.workerReady = new Promise((resolve, reject) => {
      onReady = resolve
      onFail = reject
    })
    // Handled by whoever waits on `ready`, or not at all after a restart
    this.workerReady.catch(() => {})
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
      clearTimeout(waiting.timer)
      if (msg.type === "rendered") {
        waiting.resolve(msg.html)
      } else {
        waiting.reject(new Error(msg.error))
        if (isTrap(msg.error)) this.restart()
      }
    }
    // E.g., its script gone after a deploy
    this.worker.onerror = (event) => {
      const error = new Error(event.message || "Preview failed to load")
      onFail(error)
      this.rejectAll(error)
    }
    return this.workerReady
  }

  // A new worker in place of this one, given the files this one had
  private restart(): void {
    if (this.closed) return
    this.worker.terminate()
    void this.spawn()
    if (this.sent.size) {
      this.post({ type: "files", files: Object.fromEntries(this.sent) })
    }
  }

  private rejectAll(error: Error): void {
    for (const waiting of this.pending.values()) {
      clearTimeout(waiting.timer)
      waiting.reject(error)
    }
    this.pending.clear()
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
    const ready = this.workerReady
    return new Promise((resolve, reject) => {
      const waiting: {
        resolve: (html: string) => void
        reject: (e: Error) => void
        timer?: ReturnType<typeof setTimeout>
      } = { resolve, reject }
      this.pending.set(id, waiting)
      this.post({ type: "render", id, path })
      // Timed from when the renderer has loaded, which can take a while
      ready.then(() => {
        if (!this.pending.has(id)) return
        waiting.timer = setTimeout(() => {
          if (!this.pending.has(id)) return
          this.rejectAll(
            new Error(
              `Render stopped after ${this.timeoutMs / 1000} s, e.g., a filter that never ends`,
            ),
          )
          this.restart()
        }, this.timeoutMs)
      }, reject)
    })
  }

  terminate(): void {
    this.closed = true
    this.worker.terminate()
    this.rejectAll(new Error("Preview closed"))
  }

  private post(msg: PreviewRequest): void {
    this.worker.postMessage(msg)
  }
}
