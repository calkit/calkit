/**
 * One labeled row in an artifact info panel listing related things, e.g.,
 * what went into it, each a link to where it lives in the project or one
 * that opens it in place.
 */
import { Box, Code, Link, Text } from "@chakra-ui/react"
import { Link as RouterLink } from "@tanstack/react-router"
import { Fragment } from "react"
import Tooltip from "./Tooltip"

export interface InputLink {
  key: string
  /** Route path, typed as plain string so the router's `to` accepts it. */
  to: string
  search?: Record<string, unknown>
  label: string
  /** A path shown on hover when the label is a title rather than a path. */
  tooltipPath?: string
  /** Render the label in monospace, for raw paths. */
  code?: boolean
  /** Opens it in place, e.g., in a viewer, instead of going to `to`. */
  onClick?: () => void
}

export default function InputsRow({
  label,
  items,
  onNavigate,
}: {
  label: string
  items: InputLink[]
  /** Called when a link goes to another page, e.g., to close a dialog. */
  onNavigate?: () => void
}) {
  if (items.length === 0) return null
  return (
    <Box fontSize="sm" mb={1} wordBreak="break-word">
      <Text as="span" fontWeight="semibold">
        {label}:
      </Text>{" "}
      {items.map((item, i) => {
        const link = (
          <Link
            as={item.onClick ? undefined : RouterLink}
            to={item.onClick ? undefined : item.to}
            search={item.onClick ? undefined : (item.search as any)}
            onClick={item.onClick ?? onNavigate}
          >
            {item.code ? (
              <Code fontSize="xs" cursor="pointer">
                {item.label}
              </Code>
            ) : (
              item.label
            )}
          </Link>
        )
        return (
          <Fragment key={item.key}>
            {i > 0 && ", "}
            {item.tooltipPath ? (
              <Tooltip label={<Code fontSize="xs">{item.tooltipPath}</Code>}>
                <Box as="span">{link}</Box>
              </Tooltip>
            ) : (
              link
            )}
          </Fragment>
        )
      })}
    </Box>
  )
}
