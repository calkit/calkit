/**
 * The headings of a page shown in a frame, as a table of contents somewhere
 * else on the page, e.g., beside a document, scrolling the frame to one
 * picked there.
 */
import { Box, Text } from "@chakra-ui/react"
import { type RefObject, useEffect, useRef, useState } from "react"
import { createPortal } from "react-dom"

// Put in the framed page, which sends its headings up when loaded and
// scrolls to the one it's asked to
export const HEADINGS_SCRIPT =
  "const ckHeadings=()=>[...document.querySelectorAll('h1,h2,h3')].filter(h=>h.textContent.trim());addEventListener('load',()=>parent.postMessage({ckPreviewHeadings:ckHeadings().map(h=>({text:h.textContent.trim(),level:+h.tagName[1]}))},'*'));addEventListener('message',e=>{if(typeof e.data?.ckPreviewHeading==='number')ckHeadings()[e.data.ckPreviewHeading]?.scrollIntoView({behavior:'smooth'})})"

interface Heading {
  text: string
  level: number
}

export interface SectionProps {
  // The heading to show, by its text, and when another is picked
  section?: string
  onSectionChange?: (title: string) => void
}

interface HeadingContentsProps extends SectionProps {
  // Where the headings are: a page in a frame, or an element of this one,
  // e.g., Markdown rendered in place
  frameRef?: RefObject<HTMLIFrameElement>
  root?: HTMLElement | null
  container: HTMLElement | null | undefined
}

const getHeadingElements = (root: HTMLElement) =>
  [...root.querySelectorAll<HTMLElement>("h1,h2,h3")].filter((h) =>
    h.textContent?.trim(),
  )

export default function HeadingContents({
  frameRef,
  root,
  container,
  section,
  onSectionChange,
}: HeadingContentsProps) {
  const [headings, setHeadings] = useState<Heading[]>([])
  const goTo = (n: number) =>
    root
      ? getHeadingElements(root)[n]?.scrollIntoView({ behavior: "smooth" })
      : frameRef?.current?.contentWindow?.postMessage(
          { ckPreviewHeading: n },
          "*",
        )
  // The section a link names, once the page has loaded
  const sectionRef = useRef(section)
  sectionRef.current = section
  // Read again as the element's content changes, going to the section a
  // link names the first time it's there
  useEffect(() => {
    if (!root) return
    let found = false
    const read = () => {
      const elements = getHeadingElements(root)
      setHeadings(
        elements.map((h) => ({
          text: h.textContent?.trim() ?? "",
          level: Number(h.tagName[1]),
        })),
      )
      const target = elements.find(
        (h) => h.textContent?.trim() === sectionRef.current,
      )
      if (target && !found) {
        found = true
        target.scrollIntoView()
      }
    }
    read()
    const observer = new MutationObserver(read)
    observer.observe(root, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [root])
  useEffect(() => {
    if (!frameRef) return
    const onMessage = (event: MessageEvent) => {
      if (event.source !== frameRef.current?.contentWindow) return
      if (Array.isArray(event.data?.ckPreviewHeadings)) {
        const found: Heading[] = event.data.ckPreviewHeadings
        setHeadings(found)
        const n = found.findIndex((h) => h.text === sectionRef.current)
        if (n >= 0) {
          frameRef.current?.contentWindow?.postMessage(
            { ckPreviewHeading: n },
            "*",
          )
        }
      }
    }
    window.addEventListener("message", onMessage)
    return () => window.removeEventListener("message", onMessage)
  }, [frameRef])
  if (!container || !headings.length) return null
  const top = Math.min(...headings.map((h) => h.level))
  return createPortal(
    <Box w="220px">
      <Text fontWeight="semibold" fontSize="sm" mb={1}>
        Contents
      </Text>
      {headings.map((h, n) => (
        <Box
          key={`${n}-${h.text}`}
          as="button"
          type="button"
          display="block"
          textAlign="left"
          width="100%"
          fontSize="xs"
          py={0.5}
          pl={(h.level - top) * 3}
          noOfLines={2}
          _hover={{ color: "ui.main" }}
          onClick={() => {
            goTo(n)
            onSectionChange?.(h.text)
          }}
        >
          {h.text}
        </Box>
      ))}
    </Box>,
    container,
  )
}
