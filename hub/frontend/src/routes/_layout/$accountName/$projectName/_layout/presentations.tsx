/**
 * The project's presentations: the Documents page filtered to them.
 */
import { createFileRoute } from "@tanstack/react-router"

import DocumentsPage, {
  documentsSearchSchema,
} from "../../../../../components/Documents/DocumentsPage"

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/presentations",
)({
  component: Presentations,
  validateSearch: (search) => documentsSearchSchema.parse(search),
})

function Presentations() {
  return <DocumentsPage category="presentation" />
}
