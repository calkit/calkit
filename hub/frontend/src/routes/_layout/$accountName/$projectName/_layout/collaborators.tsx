/** The collaboration page's old address, kept for links to it. */
import { createFileRoute, redirect } from "@tanstack/react-router"

import { collaborationSearchSchema } from "./collaboration"

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/collaborators",
)({
  validateSearch: (search) => collaborationSearchSchema.parse(search),
  beforeLoad: ({ params, search }) => {
    throw redirect({
      to: "/$accountName/$projectName/collaboration",
      params,
      search,
      replace: true,
    })
  },
})
