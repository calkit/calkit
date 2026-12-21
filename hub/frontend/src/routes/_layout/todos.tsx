/**
 * The to-do page's old address, e.g., in an email, which goes to its new one.
 */
import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/todos")({
  beforeLoad: ({ search }) => {
    throw redirect({ to: "/todo", search: search as any, replace: true })
  },
})
