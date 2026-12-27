import rendererWasm from "@myriaddreamin/typst-ts-renderer/pkg/typst_ts_renderer_bg.wasm?url"
import compilerWasm from "@myriaddreamin/typst-ts-web-compiler/pkg/typst_ts_web_compiler_bg.wasm?url"
/**
 * Compiles Typst documents off the main thread with Typst's WebAssembly
 * build, for the Typst editor's preview. Typst keeps what an edit didn't
 * change, so compiling again takes milliseconds, and the page comes back as
 * SVG with a script that updates it in place, so it doesn't reload.
 */
import {
  FetchPackageRegistry,
  MemoryAccessModel,
  createTypstCompiler,
  createTypstRenderer,
  initOptions,
  loadFonts,
} from "@myriaddreamin/typst.ts"
import { MISSING_PATH, type PreviewRequest } from "./documentPreview"

// Lays out each page in its own box, from the one SVG Typst draws them all
// in, and takes the next draft from the editor in place of the body
const PAGE_SCRIPT = `
function ckLayout(){
  const root=document.querySelector('body>svg.typst-doc');
  if(!root)return;
  const NS='http://www.w3.org/2000/svg';
  const shared=document.createElementNS(NS,'svg');
  shared.setAttribute('width','0');shared.setAttribute('height','0');
  shared.style.position='absolute';
  const pages=document.createElement('div');pages.className='ck-pages';
  for(const e of [...root.children]){
    if(!e.classList.contains('typst-page')){shared.append(e);continue}
    const w=e.getAttribute('data-page-width'),h=e.getAttribute('data-page-height');
    const s=document.createElementNS(NS,'svg');
    s.setAttribute('viewBox','0 0 '+w+' '+h);s.setAttribute('class','typst-doc');
    s.style.aspectRatio=w+'/'+h;
    e.removeAttribute('transform');s.append(e);
    const box=document.createElement('div');box.className='ck-page';box.append(s);
    pages.append(box);
  }
  root.replaceWith(shared,pages);
}
addEventListener('DOMContentLoaded',ckLayout);
addEventListener('message',e=>{
  const page=e.data&&e.data.ckPreviewUpdate;
  if(typeof page!=='string')return;
  const y=scrollY;
  const body=new DOMParser().parseFromString(page,'text/html').body;
  document.body.replaceChildren(...body.childNodes);
  ckLayout();
  scrollTo(0,y);
});
`

const PAGE_CSS = `
body{margin:0;background:#e5e7eb}
.ck-pages{display:flex;flex-direction:column;align-items:center;gap:16px;padding:16px}
.ck-page{width:min(100%,960px);background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.25)}
.ck-page svg{display:block;width:100%;height:auto}
a[data-ck-path]{cursor:pointer}
`

type Compiler = ReturnType<typeof createTypstCompiler>
type Renderer = ReturnType<typeof createTypstRenderer>

const access = new MemoryAccessModel()
let ready: Promise<[Compiler, Renderer]> | null = null

function start(): Promise<[Compiler, Renderer]> {
  ready ??= (async () => {
    const compiler = createTypstCompiler()
    const renderer = createTypstRenderer()
    await Promise.all([
      compiler.init({
        getModule: () => compilerWasm,
        beforeBuild: [
          // Typst's default fonts, as its CLI embeds them
          loadFonts([], { assets: ["text"] }),
          initOptions.withAccessModel(access),
          initOptions.withPackageRegistry(new FetchPackageRegistry(access)),
        ],
      }),
      renderer.init({ getModule: () => rendererWasm }),
    ])
    return [compiler, renderer] as [Compiler, Renderer]
  })()
  return ready
}

const encoder = new TextEncoder()
// What the project doesn't have yet, as JSON
let missing = "[]"

type Diagnostic = {
  package?: string
  path?: string
  range?: string
  severity?: string
  message?: string
}

// Errors as path:line:col: message, from 1
function describe(diagnostics: Diagnostic[]): string {
  return diagnostics
    .filter((d) => d.severity?.toLowerCase() === "error")
    .map((d) => {
      const m = d.range?.match(/^(\d+):(\d+)/)
      const where = `${d.package ? `${d.package}/` : ""}${(d.path ?? "").replace(/^\//, "")}`
      const at = m ? `:${+m[1] + 1}:${+m[2] + 1}` : ""
      return `${where}${at}: ${d.message ?? "error"}`
    })
    .join("\n")
}

async function handle(msg: PreviewRequest): Promise<void> {
  let compiler: Compiler
  let renderer: Renderer
  try {
    ;[compiler, renderer] = await start()
  } catch (e) {
    if (msg.type === "render") {
      self.postMessage({ type: "failed", id: msg.id, error: String(e) })
    }
    return
  }
  if (msg.type === "files") {
    for (const path of msg.remove ?? []) {
      if (path === MISSING_PATH) missing = "[]"
      else compiler.unmapShadow(`/${path}`)
    }
    for (const [path, content] of Object.entries(msg.files)) {
      if (path === MISSING_PATH) {
        missing = typeof content === "string" ? content : "[]"
      } else if (typeof content === "string" && path.endsWith(".typ")) {
        compiler.addSource(`/${path}`, content)
      } else {
        compiler.mapShadow(
          `/${path}`,
          typeof content === "string" ? encoder.encode(content) : content,
        )
      }
    }
    return
  }
  try {
    const result = await compiler.compile({
      mainFilePath: `/${msg.path}`,
      inputs: { "calkit-preview": "1", "calkit-missing": missing },
      diagnostics: "full",
    })
    const diagnostics = (result.diagnostics ?? []) as Diagnostic[]
    if (!result.result) {
      self.postMessage({
        type: "failed",
        id: msg.id,
        error: describe(diagnostics) || "Compile failed",
      })
      return
    }
    const svg = (await renderer.renderSvg({
      format: "vector",
      artifactContent: result.result,
      data_selection: { body: true, defs: true, css: true, js: false },
    } as Parameters<Renderer["renderSvg"]>[0])) as string
    // A component Calkit's library links to where it came from, which the
    // editor opens
    const marked = svg.replace(
      /(?:xlink:)?href="calkit:([^"]*)"/g,
      (_, path) => `data-ck-path="${path}"`,
    )
    const html = `<!DOCTYPE html><html><head><meta charset="utf-8"><style>${PAGE_CSS}</style><script>${PAGE_SCRIPT}</script></head><body>${marked}</body></html>`
    self.postMessage({ type: "rendered", id: msg.id, html })
    await compiler.evictCache(30)
  } catch (e) {
    self.postMessage({ type: "failed", id: msg.id, error: String(e) })
  }
}

// One at a time, since the compiler isn't reentrant
let queue = Promise.resolve()
self.onmessage = (event: MessageEvent<PreviewRequest>) => {
  const msg = event.data
  queue = queue.then(() => handle(msg))
}

start().then(
  () => self.postMessage({ type: "ready" }),
  (e) => self.postMessage({ type: "failed", id: -1, error: String(e) }),
)
