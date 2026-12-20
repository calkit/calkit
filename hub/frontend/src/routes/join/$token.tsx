/**
 * An invite link from before invites were requests, which now opens the
 * request it became, by the same token.
 */
import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/join/$token")({
  beforeLoad: ({ params }) => {
    throw redirect({
      to: "/requests/$token",
      params: { token: params.token },
      replace: true,
    })
  },
})
