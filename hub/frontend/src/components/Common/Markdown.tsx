import {
  Code,
  Heading,
  Link,
  ListItem,
  OrderedList,
  Text,
  UnorderedList,
  useColorModeValue,
} from "@chakra-ui/react"
import { Box } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { useRouter } from "@tanstack/react-router"
import React, {
  type MouseEvent,
  createContext,
  useContext,
  useMemo,
} from "react"
import ReactMarkdown from "react-markdown"
import rehypeKatex from "rehype-katex"
import rehypeRaw from "rehype-raw"
import rehypeSanitize, { defaultSchema } from "rehype-sanitize"
import remarkGfm from "remark-gfm"
import remarkMath from "remark-math"
import "katex/dist/katex.min.css"

import { ProjectsService } from "../../client"

// Preserve the class names remark-math emits (`math`, `math-inline`,
// `math-display`) through sanitization so rehype-katex, which runs afterward,
// can find and render them. KaTeX's own output is trusted (no user scripts).
const sanitizeSchema = {
  ...defaultSchema,
  attributes: {
    ...defaultSchema.attributes,
    span: [...(defaultSchema.attributes?.span ?? []), "className"],
    div: [...(defaultSchema.attributes?.div ?? []), "className"],
  },
}

interface MarkdownProps {
  children: string
  /** Give headings ids like the docs site's, so in-page links work. */
  headingIds?: boolean
  /** Render user-controlled short text without block elements or links. */
  inline?: boolean
  /** Truncate with an ellipsis after this many lines. */
  noOfLines?: number
  /**
   * Text that came out of a YAML folded block (``>``), e.g. prose written in
   * calkit.yaml. Folding collapses the blank line between paragraphs into a
   * single newline, which Markdown then reads as a soft break and joins back
   * into one wall of text. Set this to get the paragraphs back.
   */
  foldedProse?: boolean
  /**
   * The project the text comes from, e.g., its README, so images given by
   * a path in the repo load from it, as they do on GitHub, rather than
   * from this page's URL.
   */
  repo?: {
    accountName: string
    projectName: string
    ref?: string
    /** The directory the text's file is in; the repo root by default. */
    dir?: string
  }
  /**
   * Text nobody vetted, e.g., an agent's output: raw HTML is left out and
   * images become links, so nothing loads from elsewhere by itself.
   */
  untrusted?: boolean
  /**
   * Opens a link into the hub some other way than going to its page, e.g.,
   * a figure in a modal, returning whether it did.
   */
  onLinkClick?: (href: string) => boolean
}

/** The repo path an image source points at, resolved against the directory
 * of the file it's in, or null for one that isn't in the repo, e.g., a URL.
 */
export const repoImagePath = (src: string, dir = ""): string | null => {
  if (!src || /^([a-z][a-z0-9+.-]*:|\/\/|#)/i.test(src)) {
    return null
  }
  // A leading slash is the repo root, as on GitHub
  const parts = (src.startsWith("/") ? [] : dir.split("/")).filter(Boolean)
  for (const raw of src.split(/[?#]/)[0].split("/")) {
    // Written URL-encoded in Markdown, e.g., "my%20logo.png", but named
    // plainly in the repo. An encoded separator would smuggle in a path
    // this loop never sees, so one is refused.
    let part: string
    try {
      part = decodeURIComponent(raw)
    } catch {
      return null
    }
    if (/[/\\]/.test(part)) {
      return null
    }
    if (part === "..") {
      if (parts.length === 0) {
        return null
      }
      parts.pop()
    } else if (part && part !== ".") {
      parts.push(part)
    }
  }
  return parts.length ? parts.join("/") : null
}

const IMAGE_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
}

/** Restore paragraph breaks YAML folding collapsed into single newlines.
 *
 * Fenced code is left alone: a blank line inside one is content, not a
 * break.
 */
const expandFoldedParagraphs = (text: string) =>
  text
    .split(/(```[\s\S]*?```)/g)
    .map((part, i) =>
      i % 2 === 1 ? part : part.replace(/([^\n])\n(?!\n)/g, "$1\n\n"),
    )
    .join("")

interface codeProps extends React.HTMLAttributes<HTMLElement> {
  insidePre?: boolean
}

/** Rehype plugin that gives each heading an id made from its text. */
const rehypeHeadingIds = () => (tree: any) => {
  const getText = (node: any): string =>
    node.type === "text"
      ? node.value
      : (node.children ?? []).map(getText).join("")
  const setIds = (node: any) => {
    if (node.type === "element" && /^h[1-6]$/.test(node.tagName)) {
      node.properties = {
        ...node.properties,
        id: getText(node)
          .toLowerCase()
          .trim()
          .replace(/[^\w\s-]/g, "")
          .replace(/[\s-]+/g, "-"),
      }
    }
    for (const child of node.children ?? []) {
      setIds(child)
    }
  }
  setIds(tree)
}

const H1 = (props: any) => {
  return <Heading size="lg" mb={4} {...props} />
}
const H2 = (props: any) => {
  return <Heading size="md" mb={2} mt={3} {...props} />
}
const H3 = (props: any) => {
  return <Heading size="sm" my={2} {...props} />
}
const blockquote = (props: any) => {
  return (
    <Box
      as="blockquote"
      borderLeftWidth={2}
      pl={3}
      my={2}
      color="ui.dim"
      {...props}
    />
  )
}
const p = (props: any) => {
  return <Text my={2} mt={3} {...props} />
}
// What opens a link in place of following it, saying whether it did
const LinkClickContext = createContext<((href: string) => boolean) | undefined>(
  undefined,
)

// A link into the hub goes through the router, rather than loading the
// page again
const BlueLink = (props: any) => {
  const router = useRouter({ warn: false })
  const onLinkClick = useContext(LinkClickContext)
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    props.onClick?.(e)
    const href = String(props.href ?? "")
    if (
      e.defaultPrevented ||
      e.button !== 0 ||
      e.metaKey ||
      e.ctrlKey ||
      e.shiftKey ||
      e.altKey ||
      props.target === "_blank" ||
      !href ||
      href.startsWith("#")
    ) {
      return
    }
    let url: URL
    try {
      url = new URL(href, window.location.href)
    } catch {
      return
    }
    if (url.origin !== window.location.origin) return
    if (onLinkClick?.(url.href)) {
      e.preventDefault()
      return
    }
    if (!router) return
    e.preventDefault()
    router.history.push(`${url.pathname}${url.search}${url.hash}`)
  }
  return <Link variant="blue" {...props} onClick={onClick} />
}

// An image in untrusted text, as a link to it rather than a request for it
const imageLink = ({ src, alt }: any) => {
  return (
    <Link variant="blue" href={src} isExternal rel="noreferrer">
      {alt || src}
    </Link>
  )
}

const inlineParagraph = ({ children, ...props }: any) => {
  return (
    <Text as="span" my={0} {...props}>
      {children}
    </Text>
  )
}

// Send prop to children of <pre> to differentiate if they are block code or not
// The background lives on this scrolling box rather than on the inner <code>:
// a block <code> is only as wide as the container, so when the content
// overflows and scrolls, the area revealed to the right of it had no
// background at all.
const pre = ({ children, ...props }: any) => {
  return (
    <Box
      as="pre"
      maxW="100%"
      overflowX="auto"
      my={2}
      p={2}
      borderRadius="sm"
      bg="gray.100"
      _dark={{ bg: "whiteAlpha.300" }}
      {...props}
    >
      {React.Children.map(children, (child) => {
        return React.cloneElement(child, { insidePre: true })
      })}
    </Box>
  )
}

const code = ({ insidePre = false, ...props }: codeProps) => {
  if (insidePre) {
    // A block keeps its own line breaks; the <pre> around it scrolls and
    // carries the background, so this must not paint one of its own on top.
    return (
      <Code
        bg="transparent"
        _dark={{ bg: "transparent" }}
        color="inherit"
        whiteSpace={"pre"}
        display={"block"}
        p={0}
        fontSize="0.9em"
        {...props}
      />
    )
  }
  // Wraps rather than running out of its container, and sized relative to
  // the text it sits in -- Chakra's own size is absolute, which reads as
  // much bigger than the words around it wherever that text is small.
  return (
    <Code
      my={0}
      whiteSpace={"pre-wrap"}
      wordBreak="break-word"
      px={1}
      fontSize="0.9em"
      {...props}
    />
  )
}

const Markdown = ({
  children,
  inline = false,
  noOfLines,
  foldedProse = false,
  repo,
  untrusted = false,
  headingIds = false,
  onLinkClick,
}: MarkdownProps) => {
  const tableBorderColor = useColorModeValue("gray.200", "whiteAlpha.300")
  const tableHeaderBg = useColorModeValue("gray.50", "whiteAlpha.100")
  const tableHeaderText = useColorModeValue("gray.700", "gray.100")
  const tableRowAltBg = useColorModeValue("blackAlpha.50", "whiteAlpha.50")

  // Built once per color scheme rather than per render: the memo below
  // is only as stable as what goes into it.
  const tableComponents = useMemo(() => {
    const table = ({ children, ...props }: any) => {
      return (
        <Box
          my={4}
          overflowX="auto"
          borderWidth="1px"
          borderColor={tableBorderColor}
          borderRadius="md"
        >
          <Box
            as="table"
            width="full"
            borderCollapse="separate"
            borderSpacing={0}
            {...props}
          >
            {children}
          </Box>
        </Box>
      )
    }

    const tr = ({ ...props }: any) => {
      return <Box as="tr" _even={{ bg: tableRowAltBg }} {...props} />
    }

    const th = ({ ...props }: any) => {
      return (
        <Box
          as="th"
          px={3}
          py={2}
          textAlign="left"
          fontWeight="semibold"
          bg={tableHeaderBg}
          color={tableHeaderText}
          borderBottomWidth="1px"
          borderColor={tableBorderColor}
          whiteSpace="normal"
          {...props}
        />
      )
    }

    const td = ({ ...props }: any) => {
      return (
        <Box
          as="td"
          px={3}
          py={2}
          borderBottomWidth="1px"
          borderColor={tableBorderColor}
          verticalAlign="top"
          whiteSpace="normal"
          {...props}
        />
      )
    }
    return { table, tr, th, td }
  }, [tableBorderColor, tableHeaderBg, tableHeaderText, tableRowAltBg])

  // Memoized as one object, and every member of it with it: React compares
  // component *identity* to decide whether to update a subtree or replace
  // it, so a map rebuilt each render tears down and re-creates everything
  // this Markdown rendered. That reads as a flash wherever something else
  // on the page re-renders -- opening a modal over it, say.
  const repoOwner = repo?.accountName
  const repoName = repo?.projectName
  const repoRef = repo?.ref
  const repoDir = repo?.dir
  const repoImage = useMemo(() => {
    if (!repoOwner || !repoName) {
      return undefined
    }
    // Fetched through the hub, so a private project's images load too,
    // from Git or DVC alike
    const FetchedImage = ({ path, alt, ...props }: any) => {
      const { data } = useQuery({
        queryKey: ["projects", repoOwner, repoName, "contents", path, repoRef],
        queryFn: () =>
          ProjectsService.getProjectContents({
            owner_name: repoOwner,
            project_name: repoName,
            path,
            ref: repoRef,
          }).then((response) => response.data),
        retry: false,
      })
      const ext = String(path).split(".").pop()?.toLowerCase() ?? ""
      const resolved = data?.content
        ? `data:${IMAGE_TYPES[ext] ?? "image/png"};base64,${data.content}`
        : data?.url ?? undefined
      return resolved ? <img {...props} src={resolved} alt={alt ?? ""} /> : null
    }
    // Only an image in the repo goes through the hub; anything else is
    // left as written and never touches the query cache
    const RepoImage = ({ src, alt, ...props }: any) => {
      const path = repoImagePath(String(src ?? ""), repoDir)
      return path === null ? (
        <img {...props} src={src} alt={alt ?? ""} />
      ) : (
        <FetchedImage path={path} alt={alt} {...props} />
      )
    }
    return RepoImage
  }, [repoOwner, repoName, repoRef, repoDir])

  const components = useMemo(
    () => ({
      h1: H1,
      h2: H2,
      h3: H3,
      li: ListItem,
      ol: OrderedList,
      ul: UnorderedList,
      p: inline ? inlineParagraph : p,
      blockquote,
      pre,
      code,
      a: BlueLink,
      ...(untrusted ? { img: imageLink } : repoImage ? { img: repoImage } : {}),
      ...tableComponents,
    }),
    [inline, tableComponents, repoImage, untrusted],
  )

  return (
    <Box
      // Inline rendering must not introduce a block-level wrapper, or short text
      // like a title or description would break onto its own line.
      as={inline ? "span" : "div"}
      // Clamping needs the block-level -webkit-box display that noOfLines sets,
      // so don't also ask for an inline one and rely on which of the two wins.
      display={inline && !noOfLines ? "inline" : undefined}
      // The clamp has to live on this wrapper rather than on a descendant `p`,
      // since inline rendering emits paragraphs as spans.
      noOfLines={noOfLines}
      /*
       * Chakra's CSS reset sets img { display: block }, which makes README badges
       * stack vertically. Override within markdown so images (and linked images)
       * behave inline like on GitHub.
       */
      sx={{
        "& p img": {
          display: "inline",
          verticalAlign: "middle",
          marginRight: "0.375rem",
        },
        "& p a img": {
          display: "inline",
          verticalAlign: "middle",
          marginRight: "0.375rem",
        },
        // Avoid extra right margin on the last image in a paragraph
        "& p img:last-child, & p a:last-child img": {
          marginRight: 0,
        },
      }}
    >
      <LinkClickContext.Provider value={onLinkClick}>
        <ReactMarkdown
          components={components}
          allowedElements={
            inline
              ? ["p", "span", "em", "strong", "del", "code", "br"]
              : undefined
          }
          unwrapDisallowed={inline}
          remarkPlugins={[remarkGfm, remarkMath]}
          rehypePlugins={[
            ...(untrusted ? [] : [rehypeRaw]),
            [rehypeSanitize, sanitizeSchema],
            // After sanitizing, which would prefix the ids
            ...(headingIds ? [rehypeHeadingIds] : []),
            rehypeKatex,
          ]}
        >
          {foldedProse ? expandFoldedParagraphs(children) : children}
        </ReactMarkdown>
      </LinkClickContext.Provider>
    </Box>
  )
}

export default Markdown
