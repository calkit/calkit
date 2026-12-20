/**
 * A request's link with its token in the path, as links were first made,
 * which now opens it with the token after the "#".
 */
import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/requests/$token")({
  beforeLoad: ({ params }) => {
    throw redirect({ to: "/requests", hash: params.token, replace: true })
  },
})
