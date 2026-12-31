/**
 * The project's documents, of every type, to search, view, and edit.
 */
import { createFileRoute } from "@tanstack/react-router"

import DocumentsPage, {
  documentsSearchSchema,
} from "../../../../../components/Documents/DocumentsPage"

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/documents",
)({
  component: Documents,
  validateSearch: (search) => documentsSearchSchema.parse(search),
})

function Documents() {
  return <DocumentsPage />
}
