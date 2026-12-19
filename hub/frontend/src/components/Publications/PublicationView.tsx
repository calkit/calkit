import { Image } from "@chakra-ui/react"
import type { ReactNode } from "react"

import type { Publication } from "../../client"
import NotBuiltAlert from "../Common/NotBuiltAlert"
import PdfDocumentViewer from "../Common/PdfDocumentViewer"
import SandboxedHtml, { type HtmlSelection } from "../Common/SandboxedHtml"

interface PubViewProps {
  publication: Publication
  // Optional element rendered in the PDF viewer toolbar, e.g. an "Edit LaTeX"
  // button. Shown for PDF publications (the only type with a toolbar) and in
  // the no-content fallback, so an unbuilt publication can still be edited.
  toolbarAction?: ReactNode
  // Where to show its table of contents, rather than in the viewer
  contentsContainer?: HTMLElement | null
  // The section shown, by title, and when another is picked
  section?: string
  onSectionChange?: (title: string) => void
  // For comments on text selected in an HTML build
  htmlComments?: {
    onSelection?: (selection: HtmlSelection | null) => void
    highlights?: string[]
    find?: { text: string } | null
    deselectKey?: number
  }
}

function PublicationView({
  publication,
  toolbarAction,
  contentsContainer,
  section,
  onSectionChange,
  htmlComments,
}: PubViewProps) {
  let contentView = <>Not set</>
  if (
    publication.path.endsWith(".pdf") &&
    (publication.content || publication.url)
  ) {
    contentView = (
      <PdfDocumentViewer
        url={
          publication.content
            ? `data:application/pdf;base64,${publication.content}`
            : String(publication.url)
        }
        source="showcase"
        defaultScale="page-width"
        toolbarAction={toolbarAction}
        contentsContainer={contentsContainer}
        section={section}
        onSectionChange={onSectionChange}
      />
    )
  } else if (
    publication.path.endsWith(".html") &&
    (publication.content || publication.url)
  ) {
    contentView = (
      <SandboxedHtml
        title={publication.title || publication.path}
        content={publication.content}
        url={publication.url}
        path={publication.path}
        contentsContainer={contentsContainer}
        section={section}
        onSectionChange={onSectionChange}
        {...htmlComments}
      />
    )
  } else if (
    publication.path.endsWith(".png") &&
    (publication.content || publication.url)
  ) {
    contentView = (
      <Image
        alt={publication.title}
        src={
          publication.content
            ? `data:image/png;base64,${publication.content}`
            : String(publication.url)
        }
      />
    )
  } else {
    contentView = (
      <NotBuiltAlert
        kind="publication"
        stage={publication.stage}
        path={publication.path}
        action={toolbarAction}
      />
    )
  }
  return <>{contentView}</>
}

export default PublicationView
