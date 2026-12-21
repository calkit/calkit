/**
 * A project's to-do page's old address, e.g., in a notification, which goes
 * to its new one.
 */
import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/todos",
)({
  beforeLoad: ({ params, search }) => {
    throw redirect({
      to: "/$accountName/$projectName/todo",
      params,
      search: search as any,
      replace: true,
    })
  },
})
