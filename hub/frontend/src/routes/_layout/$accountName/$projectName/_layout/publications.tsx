/**
 * The project's publications: the Documents page filtered to them.
 */
import { createFileRoute } from "@tanstack/react-router"

import DocumentsPage, {
  documentsSearchSchema,
} from "../../../../../components/Documents/DocumentsPage"

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/publications",
)({
  component: Publications,
  validateSearch: (search) => documentsSearchSchema.parse(search),
})

function Publications() {
  return <DocumentsPage category="publication" />
}
