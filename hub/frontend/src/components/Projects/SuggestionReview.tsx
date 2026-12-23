/**
 * Review of a suggestion's changes, one at a time: each is accepted, or
 * dismissed, which takes it out of the suggestion's branch, beside its
 * document rendered with the changes tracked, where they can be.
 */
import {
  Badge,
  Box,
  Button,
  Flex,
  HStack,
  Skeleton,
  Stack,
  Text,
  useColorModeValue,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { useEffect, useMemo, useState } from "react"
import { ProjectsService, type TodoPublic } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { getDraftEngine } from "../../lib/documents"
import { handleError } from "../../lib/errors"
import { type PatchChange, getPatchChanges } from "../../lib/patch"
import { DocumentView } from "../Publications/DocumentEditor"

interface SuggestionReviewProps {
  todo: TodoPublic
  // Whether changes can be accepted and dismissed, i.e., by a writer, once
  // it's submitted
  canReview: boolean
  // Says how many changes are neither accepted nor dismissed yet
  onUnreviewedChange?: (n: number) => void
}

interface ReviewedChange extends PatchChange {
  path: string
  // Its file as it was read, so a dismissal isn't of one changed since
  sha: string | null
  // The same for the same change wherever its lines move to
  key: string
}

// The query a suggestion's changes are kept under, read again once it has
// more commits
export function getChangesKey(todo: TodoPublic) {
  return [
    "projects",
    todo.owner_name,
    todo.project_name,
    "todos",
    todo.number,
    "changes",
    todo.n_commits ?? 0,
  ]
}

export default function SuggestionReview({
  todo,
  canReview,
  onUnreviewedChange,
}: SuggestionReviewProps) {
  const addedBg = useColorModeValue("green.50", "rgba(46,160,67,0.15)")
  const removedBg = useColorModeValue("red.50", "rgba(248,81,73,0.15)")
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const params = {
    owner_name: todo.owner_name,
    project_name: todo.project_name,
    number: todo.number,
  }
  const changesKey = getChangesKey(todo).slice(0, -1)
  const changesQuery = useQuery({
    queryKey: getChangesKey(todo),
    queryFn: () =>
      ProjectsService.getProjectSuggestionChanges(params).then(
        (response) => response.data,
      ),
    retry: false,
  })
  const files = changesQuery.data ?? []
  const changes: ReviewedChange[] = useMemo(
    () =>
      (changesQuery.data ?? []).flatMap((file) => {
        // Alike ones in a file, e.g., two added blank lines, are told
        // apart by their order
        const seen = new Map<string, number>()
        return getPatchChanges(file.patch ?? "").map((change) => {
          const what = JSON.stringify([change.oldLines, change.newLines])
          const nth = seen.get(what) ?? 0
          seen.set(what, nth + 1)
          return {
            ...change,
            path: file.path,
            sha: file.sha ?? null,
            key: JSON.stringify([file.path, what, nth]),
          }
        })
      }),
    [changesQuery.data],
  )
  // Which are accepted is the reviewer's own note, kept in the browser,
  // since merging takes whatever's left
  const acceptedKey = `calkit:review:${todo.id}`
  const [accepted, setAccepted] = useState<Set<string>>(() => {
    try {
      return new Set(JSON.parse(localStorage.getItem(acceptedKey) ?? "[]"))
    } catch {
      return new Set()
    }
  })
  const accept = (keys: string[], on = true) => {
    const next = new Set(accepted)
    for (const key of keys) on ? next.add(key) : next.delete(key)
    setAccepted(next)
    try {
      localStorage.setItem(acceptedKey, JSON.stringify([...next]))
    } catch {
      // Not allowed, so it's only for now
    }
  }
  const nUnreviewed = changes.filter((c) => !accepted.has(c.key)).length
  // biome-ignore lint/correctness/useExhaustiveDependencies: only when the count changes
  useEffect(() => {
    if (!changesQuery.isPending) onUnreviewedChange?.(nUnreviewed)
  }, [nUnreviewed, changesQuery.isPending])
  const dismissMutation = useMutation({
    mutationFn: (change: ReviewedChange) =>
      ProjectsService.postProjectSuggestionDismissal({
        ...params,
        suggestionDismissal: {
          path: change.path,
          new_start: change.newStart,
          new_lines: change.newLines,
          old_lines: change.oldLines,
          sha: change.sha,
        },
      }).then((response) => response.data),
    onSuccess: (data) => {
      queryClient.setQueryData([...changesKey, todo.n_commits ?? 0], data)
      // Its to-do and branch have a commit more; nothing else changed
      const projectKey = ["projects", todo.owner_name, todo.project_name]
      queryClient.invalidateQueries({ queryKey: [...projectKey, "todos"] })
      queryClient.invalidateQueries({
        queryKey: [...projectKey, "suggestions"],
      })
      queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // Its document as suggested, with the changes tracked if its kind can
  // show them. A change's path is in the repo, where the project may be a
  // folder.
  const docPath = todo.doc_path ?? null
  const engine = docPath ? getDraftEngine(docPath) : null
  const docFile = docPath
    ? files.find(
        (f) =>
          f.text != null &&
          (f.path === docPath || f.path.endsWith(`/${docPath}`)),
      )
    : undefined
  const texts = useMemo(() => {
    if (!docPath || !engine || docFile?.text == null) return null
    const docChanges = getPatchChanges(docFile.patch ?? "")
    return {
      [docPath]: engine.markChanges?.(docFile.text, docChanges) ?? docFile.text,
    }
  }, [docPath, engine, docFile?.text, docFile?.patch])
  const [find, setFind] = useState<{ text: string } | null>(null)
  // Shown in the document by its first words, as far as they're plain
  const show = (change: ReviewedChange) => {
    const line = (change.newLines[0] ?? change.oldLines[0] ?? "")
      .replace(/^\s*(#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s+)?/, "")
      .split(/[[\]`*_${}<>\\|]/)[0]
      .trim()
    if (line) setFind({ text: line.split(/\s+/).slice(0, 6).join(" ") })
  }
  if (changesQuery.isPending) return <Skeleton height="80px" />
  if (changesQuery.isError) {
    return (
      <Text fontSize="sm" color="ui.dim">
        Changes unavailable
      </Text>
    )
  }
  if (!files.length) {
    return (
      <Text fontSize="sm" color="ui.dim">
        No changes saved
      </Text>
    )
  }
  const list = (
    <Stack spacing={3} flex="1" minW={0}>
      {canReview && changes.length > 0 && (
        <HStack fontSize="sm">
          <Text color="ui.dim" flex="1">
            {changes.length - nUnreviewed} of {changes.length} accepted
          </Text>
          {nUnreviewed > 0 && (
            <Button size="xs" onClick={() => accept(changes.map((c) => c.key))}>
              Accept all
            </Button>
          )}
        </HStack>
      )}
      {files.map((file) => {
        const fileChanges = changes.filter((c) => c.path === file.path)
        return (
          <Box key={file.path}>
            <Flex gap={2} fontSize="sm" mb={1}>
              <Text fontFamily="mono" noOfLines={1} flex="1">
                {file.path}
              </Text>
              {file.status !== "modified" && <Badge>{file.status}</Badge>}
              <Text color="green.400">+{file.additions}</Text>
              <Text color="red.400">−{file.deletions}</Text>
            </Flex>
            {!fileChanges.length && (
              <Text fontSize="xs" color="ui.dim">
                No text diff
              </Text>
            )}
            <Stack spacing={2}>
              {fileChanges.map((change) => {
                const isAccepted = accepted.has(change.key)
                return (
                  <Box
                    key={`${change.key}:${change.newStart}`}
                    borderWidth={1}
                    borderColor={isAccepted ? "green.400" : undefined}
                    borderRadius="md"
                    overflow="hidden"
                  >
                    <Box
                      as="pre"
                      fontSize="xs"
                      fontFamily="mono"
                      maxH="240px"
                      overflowY="auto"
                      cursor={texts ? "pointer" : undefined}
                      onClick={() => show(change)}
                    >
                      {change.oldLines.map((line, i) => (
                        <Box
                          key={`-${i}`}
                          px={2}
                          whiteSpace="pre-wrap"
                          bg={removedBg}
                        >
                          -{line || " "}
                        </Box>
                      ))}
                      {change.newLines.map((line, i) => (
                        <Box
                          key={`+${i}`}
                          px={2}
                          whiteSpace="pre-wrap"
                          bg={addedBg}
                        >
                          +{line || " "}
                        </Box>
                      ))}
                    </Box>
                    {canReview && (
                      <HStack px={2} py={1} borderTopWidth={1} spacing={2}>
                        <Text fontSize="xs" color="ui.dim" flex="1">
                          Line {change.newStart}
                        </Text>
                        <Button
                          size="xs"
                          variant="ghost"
                          title="Take out of suggestion"
                          onClick={() => dismissMutation.mutate(change)}
                          isLoading={
                            dismissMutation.isPending &&
                            dismissMutation.variables?.key === change.key
                          }
                          isDisabled={dismissMutation.isPending}
                        >
                          Dismiss
                        </Button>
                        <Button
                          size="xs"
                          colorScheme={isAccepted ? "green" : undefined}
                          onClick={() => accept([change.key], !isAccepted)}
                          isDisabled={dismissMutation.isPending}
                        >
                          {isAccepted ? "Accepted" : "Accept"}
                        </Button>
                      </HStack>
                    )}
                  </Box>
                )
              })}
            </Stack>
          </Box>
        )
      })}
    </Stack>
  )
  if (!texts || !engine || !docPath) return list
  return (
    <Flex gap={4} align="flex-start" direction={{ base: "column", lg: "row" }}>
      <Box flex="3" minW={0} w="100%" borderWidth={1} borderRadius="lg">
        <DocumentView
          engine={engine}
          ownerName={todo.owner_name}
          projectName={todo.project_name}
          docPath={docPath}
          height="62vh"
          texts={texts}
          find={find}
        />
      </Box>
      <Box flex="2" minW={0} w="100%" maxH="62vh" overflowY="auto">
        {list}
      </Box>
    </Flex>
  )
}
