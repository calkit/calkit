/**
 * An invite link from before invites were access links, which now opens
 * the link it became, by the same token.
 */
import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/join/$token")({
  beforeLoad: ({ params }) => {
    throw redirect({ to: "/links", hash: params.token, replace: true })
  },
})
