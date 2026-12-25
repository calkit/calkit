import { Flex, Spinner, Text } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { useRouter } from "@tanstack/react-router"

import { useEffect, useRef } from "react"

import { ProjectsService } from "../../client"
import { drawDiagrams } from "../../lib/diagrams"
import { hasRelativeAssets, inlineRelativeAssets } from "../../lib/htmlAssets"
import { decodeBase64Utf8 } from "../../lib/strings"
import HeadingContents, {
  HEADINGS_SCRIPT,
  type SectionProps,
} from "./HeadingContents"

// Sends up how far through the page it's scrolled, and scrolls to a
// fraction it's sent, without echoing that back
const SCROLL_SCRIPT =
  "let ckSyncing=0;const ckRange=()=>Math.max(1,document.documentElement.scrollHeight-innerHeight);addEventListener('scroll',()=>{if(Date.now()>ckSyncing)parent.postMessage({ckScroll:scrollY/ckRange()},'*')},{passive:true});addEventListener('message',e=>{if(typeof e.data?.ckScrollTo==='number'){ckSyncing=Date.now()+150;scrollTo(0,e.data.ckScrollTo*ckRange())}})"

// Finds text in the page ignoring whitespace, which a selection's text and
// the page's differ in, e.g., between paragraphs; sends up what's selected
// and where; highlights texts it's sent, e.g., those commented on; and
// scrolls to and selects one it's asked to find
const SELECTION_SCRIPT =
  "const ckRange=t=>{const q=String(t).replace(/\\s+/g,'');if(!q)return null;const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);const m=[];let s='',n;while(n=w.nextNode()){const p=n.parentElement;if(p&&/^(SCRIPT|STYLE|NOSCRIPT)$/.test(p.tagName))continue;const d=n.data;for(let i=0;i<d.length;i++)if(!/\\s/.test(d[i])){s+=d[i];m.push([n,i])}}const i=s.indexOf(q);if(i<0)return null;const r=document.createRange();const e=m[i+q.length-1];r.setStart(m[i][0],m[i][1]);r.setEnd(e[0],e[1]+1);return r};" +
  "const ckSend=()=>{const s=getSelection();const t=String(s).trim();if(!t||!s.rangeCount){parent.postMessage({ckSelect:null},'*');return}const g=s.getRangeAt(0);const b=g.getBoundingClientRect();const r=document.createRange();r.setStart(document.body,0);r.setEnd(g.startContainer,g.startOffset);const before=r.toString();let n=0,i=-1;while((i=before.indexOf(t,i+1))>=0)n++;parent.postMessage({ckSelect:{text:t.slice(0,2000),n,rect:{left:b.left,top:b.top,width:b.width,height:b.height}}},'*')};" +
  "addEventListener('mouseup',()=>setTimeout(ckSend,0));addEventListener('keyup',e=>{if(e.shiftKey)ckSend()});addEventListener('scroll',()=>{if(!getSelection().isCollapsed)ckSend()},{passive:true});document.addEventListener('selectionchange',()=>{if(getSelection().isCollapsed)parent.postMessage({ckSelect:null},'*')});" +
  "const ckStyle=document.createElement('style');ckStyle.textContent='::highlight(ck){background:rgba(250,204,21,.45)}';document.head.appendChild(ckStyle);" +
  "addEventListener('message',e=>{const d=e.data||{};if(Array.isArray(d.ckHighlights)&&window.CSS&&CSS.highlights)CSS.highlights.set('ck',new Highlight(...d.ckHighlights.map(ckRange).filter(Boolean)));if(d.ckDeselect)getSelection().removeAllRanges();if(typeof d.ckFind==='string'){const r=ckRange(d.ckFind);if(r){r.startContainer.parentElement?.scrollIntoView({block:'center'});const s=getSelection();s.removeAllRanges();s.addRange(r)}}})"

export interface HtmlSelection {
  text: string
  // How many times it appears before it on the page
  n: number
  // Where it is on this page, rather than in the frame
  rect: DOMRect
}

interface SandboxedHtmlProps {
  title: string
  /** The page itself, when the caller already has it as text. */
  html?: string | null
  /** The page as base64, as the contents endpoints return it inline. */
  content?: string | null
  /** Where to read the page from when it isn't inline, e.g., a large file. */
  url?: string | null
  height?: string
  /** Where the page is in the project, so what it loads by relative path,
   * e.g., a Quarto page's styles and figures, can be embedded in it. */
  path?: string
  /** Whether the page reports how far it's scrolled and scrolls when
   * asked, e.g., to keep two versions side by side in step. */
  scrollSync?: boolean
  /** Where to show the page's headings as a table of contents. */
  contentsContainer?: HTMLElement | null
  section?: SectionProps["section"]
  onSectionChange?: SectionProps["onSectionChange"]
  /** Called with text selected in the page, and null once it's not. */
  onSelection?: (selection: HtmlSelection | null) => void
  /** Texts highlighted in the page, e.g., those commented on. */
  highlights?: string[]
  /** Text to scroll to and select, sent again whenever it's a new object. */
  find?: { text: string } | null
  /** Clears the page's selection whenever it changes. */
  deselectKey?: number
}

// A project file as base64, from wherever the hub keeps it
export async function readProjectFile(
  ownerName: string,
  projectName: string,
  path: string,
  ref?: string,
): Promise<string | null> {
  const item = await ProjectsService.getProjectContents({
    owner_name: ownerName,
    project_name: projectName,
    path,
    ref,
  }).then((response) => response.data)
  if (item.content) return item.content
  if (!item.url || item.type === "dir") return null
  const response = await fetch(item.url, {
    credentials: "omit",
    referrerPolicy: "no-referrer",
  })
  if (!response.ok) return null
  const bytes = new Uint8Array(await response.arrayBuffer())
  let binary = ""
  for (let i = 0; i < bytes.length; i += 0x8000)
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(binary)
}

/** Project HTML, embedded as untrusted content.
 *
 * Every page a project supplies (rendered notebooks, reports, decks, HTML
 * figures) goes through here so the policy lives in one place:
 *
 * - sandbox="allow-scripts allow-popups" without allow-same-origin, so the
 *   page runs in an opaque origin with no access to this page, its DOM or
 *   its storage, where the auth token is kept. Forms, dialogs and top-level
 *   navigation are blocked. Popups are allowed so links and a deck's speaker
 *   notes open, and inherit the same sandbox, since
 *   allow-popups-to-escape-sandbox is not granted.
 * - srcDoc rather than src, so the frame never holds a signed download URL
 *   its scripts could read from location and send elsewhere, and storage
 *   headers can't turn the frame into a download.
 * - Fetched without credentials or a referrer, so nothing identifying the
 *   viewer goes to a URL the project controls.
 */
function SandboxedHtml({
  title,
  html,
  content,
  url,
  height = "100%",
  path,
  contentsContainer,
  section,
  onSectionChange,
  scrollSync,
  onSelection,
  highlights,
  find,
  deselectKey,
}: SandboxedHtmlProps) {
  const frameRef = useRef<HTMLIFrameElement>(null)
  const onSelectionRef = useRef(onSelection)
  onSelectionRef.current = onSelection
  const highlightsKey = JSON.stringify(highlights ?? [])
  const post = (message: unknown) =>
    frameRef.current?.contentWindow?.postMessage(message, "*")
  const selectable = Boolean(onSelection)
  useEffect(() => {
    if (!selectable) return
    const onMessage = (event: MessageEvent) => {
      if (event.source !== frameRef.current?.contentWindow) return
      if (!("ckSelect" in (event.data ?? {}))) return
      const sel = event.data.ckSelect
      const frame = frameRef.current?.getBoundingClientRect()
      if (!sel || !frame || typeof sel.text !== "string") {
        onSelectionRef.current?.(null)
        return
      }
      const { left, top, width, height } = sel.rect ?? {}
      onSelectionRef.current?.({
        text: sel.text,
        n: Number(sel.n) || 0,
        rect: new DOMRect(
          frame.left + Number(left),
          frame.top + Number(top),
          Number(width),
          Number(height),
        ),
      })
    }
    window.addEventListener("message", onMessage)
    return () => window.removeEventListener("message", onMessage)
  }, [selectable])
  // biome-ignore lint/correctness/useExhaustiveDependencies: sent when they change
  useEffect(() => {
    if (highlights) post({ ckHighlights: highlights })
  }, [highlightsKey])
  // biome-ignore lint/correctness/useExhaustiveDependencies: sent when asked
  useEffect(() => {
    if (find) post({ ckFind: find.text })
  }, [find])
  // biome-ignore lint/correctness/useExhaustiveDependencies: sent when asked
  useEffect(() => {
    if (deselectKey) post({ ckDeselect: true })
  }, [deselectKey])
  // The project page it's on, if any: it's also shown outside a router
  const router = useRouter({ warn: false })
  const { accountName, projectName } = (router?.state.matches.at(-1)?.params ??
    {}) as { accountName?: string; projectName?: string }
  const ref = (router?.state.location.search as { ref?: string } | undefined)
    ?.ref
  const inline = html ?? (content ? decodeBase64Utf8(content) : null)
  const fetched = useQuery({
    queryKey: ["sandboxed-html", url],
    queryFn: async () => {
      const response = await fetch(String(url), {
        credentials: "omit",
        referrerPolicy: "no-referrer",
      })
      if (!response.ok) {
        throw new Error(`Could not load ${title}`)
      }
      return response.text()
    },
    enabled: inline == null && Boolean(url),
    retry: false,
  })
  const raw = inline ?? fetched.data
  // The frame can't load the page's own files, so they're put in it
  const needsAssets = Boolean(
    raw && path && accountName && projectName && hasRelativeAssets(raw, path),
  )
  const withAssets = useQuery({
    queryKey: [
      "sandboxed-html-assets",
      accountName,
      projectName,
      ref,
      path,
      raw,
    ],
    queryFn: () =>
      inlineRelativeAssets(raw!, path!, (assetPath) =>
        readProjectFile(accountName!, projectName!, assetPath, ref),
      ),
    enabled: needsAssets,
    retry: false,
    staleTime: Number.POSITIVE_INFINITY,
  })
  const assembled = needsAssets
    ? withAssets.data ?? (withAssets.isError ? raw : undefined)
    : raw
  // Mermaid diagrams, e.g., Calkit's provenance, which the page's own
  // loader can't reach from a frame
  const hasDiagrams =
    assembled != null && /<pre class="(?:ck-)?mermaid">/.test(assembled)
  const drawn = useQuery({
    queryKey: ["sandboxed-html-diagrams", assembled],
    queryFn: () => drawDiagrams(assembled!),
    enabled: hasDiagrams,
    retry: false,
    staleTime: Number.POSITIVE_INFINITY,
  })
  const doc = hasDiagrams
    ? drawn.data ?? (drawn.isError ? assembled : undefined)
    : assembled
  if (doc == null) {
    return (
      <Flex height={height} align="center" justify="center" color="gray.500">
        {fetched.isError || !url ? (
          <Text fontSize="sm">Couldn't load {title}.</Text>
        ) : (
          <Spinner />
        )}
      </Flex>
    )
  }
  // With somewhere to show them, the page sends up its headings, from the
  // end of its body, the last one, since an inlined script can hold the text
  const end = doc.lastIndexOf("</body>")
  const scripts = [
    contentsContainer && HEADINGS_SCRIPT,
    scrollSync && SCROLL_SCRIPT,
    (onSelection || highlights) && SELECTION_SCRIPT,
  ]
    .filter(Boolean)
    .join(";")
  const script = `<script>${scripts}</script>`
  const shown = !scripts
    ? doc
    : end < 0
      ? doc + script
      : doc.slice(0, end) + script + doc.slice(end)
  return (
    <>
      <iframe
        ref={frameRef}
        title={title}
        style={{ height, width: "100%", border: "none" }}
        sandbox="allow-scripts allow-popups"
        referrerPolicy="no-referrer"
        srcDoc={shown}
        onLoad={() => highlights && post({ ckHighlights: highlights })}
      />
      <HeadingContents
        frameRef={frameRef}
        container={contentsContainer}
        section={section}
        onSectionChange={onSectionChange}
      />
    </>
  )
}

export default SandboxedHtml
