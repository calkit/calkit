/**
 * For a file synced with a Google Docs document, opening it there, and, for
 * writers, bringing each side's edits to the other.
 */
import { IconButton } from "@chakra-ui/react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import mixpanel from "mixpanel-browser"
import { FaSync } from "react-icons/fa"
import { SiGoogledocs } from "react-icons/si"

import { ProjectsService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"
import { safeHref } from "../../lib/strings"
import Tooltip from "../Common/Tooltip"

interface GoogleDocsButtonsProps {
  url: string
  // The synced file
  path: string
  ownerName: string
  projectName: string
  canSync: boolean
  // Called once the file may have changed
  onSynced: () => void
}

export default function GoogleDocsButtons({
  url,
  path,
  ownerName,
  projectName,
  canSync,
  onSynced,
}: GoogleDocsButtonsProps) {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const syncMutation = useMutation({
    mutationFn: () => {
      mixpanel.track("Clicked sync with Google Docs")
      return ProjectsService.postProjectGoogleDocsSync({
        owner_name: ownerName,
        project_name: projectName,
        googleDocsSyncPost: { path },
      }).then((response) => response.data)
    },
    onSuccess: ({ pulled, pushed, warnings }) => {
      const done = [
        pulled && "Brought in edits from Google Docs",
        pushed && "Sent edits to Google Docs",
      ].filter(Boolean)
      showToast("Synced", done.join(". ") || "Already up to date", "success")
      for (const warning of warnings) {
        showToast("Synced with a warning", warning, "warning")
      }
      onSynced()
      // Whatever else shows the file, e.g., the project's files
      return queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName],
      })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  return (
    <>
      <Tooltip label="Open in Google Docs">
        <IconButton
          as="a"
          target="_blank"
          href={safeHref(url)}
          rel="noopener noreferrer"
          size="sm"
          variant="ghost"
          aria-label="Open in Google Docs"
          icon={<SiGoogledocs />}
        />
      </Tooltip>
      {canSync && (
        <Tooltip label="Sync with Google Docs">
          <IconButton
            size="sm"
            variant="ghost"
            aria-label="Sync with Google Docs"
            icon={<FaSync />}
            onClick={() => syncMutation.mutate()}
            isLoading={syncMutation.isPending}
          />
        </Tooltip>
      )}
    </>
  )
}
