import { Flex, Spinner, Text } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { useRouter } from "@tanstack/react-router"

import { useRef } from "react"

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
}

// A project file as base64, from wherever the hub keeps it
async function readProjectFile(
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
}: SandboxedHtmlProps) {
  const frameRef = useRef<HTMLIFrameElement>(null)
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
