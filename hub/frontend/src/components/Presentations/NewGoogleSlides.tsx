/**
 * The modal for starting a Google Slides presentation in the user's Drive,
 * declared with the stage that exports it into the project.
 */
import {
  Alert,
  AlertIcon,
  Button,
  Code,
  FormControl,
  FormHelperText,
  FormLabel,
  Input,
  Link,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Select,
  Text,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Link as RouterLink } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useState } from "react"
import { FiExternalLink } from "react-icons/fi"

import type { Presentation } from "../../client"
import { ProjectsService, UsersService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"
import { safeHref } from "../../lib/strings"

/** Where an exported presentation lives, from its title. */
function getDefaultPath(title: string): string {
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
  return slug ? `presentations/${slug}.pdf` : ""
}

interface NewGoogleSlidesProps {
  isOpen: boolean
  onClose: () => void
  accountName: string
  projectName: string
}

export default function NewGoogleSlides({
  isOpen,
  onClose,
  accountName,
  projectName,
}: NewGoogleSlidesProps) {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [title, setTitle] = useState("")
  const [path, setPath] = useState("")
  const [pathEdited, setPathEdited] = useState(false)
  const [kind, setKind] = useState<"slides" | "poster">("slides")
  // Linked from here once made, since opening a window after the request
  // returns, rather than on a click, gets blocked as a pop-up
  const [created, setCreated] = useState<Presentation | null>(null)
  const connectedAccountsQuery = useQuery({
    queryFn: () =>
      UsersService.getUserConnectedAccounts().then((response) => response.data),
    queryKey: ["user", "connected-accounts"],
    enabled: isOpen,
  })
  // Signing in with Google isn't enough, since it doesn't reach Drive
  const googleConnected = connectedAccountsQuery.data?.google ?? false
  const close = () => {
    setTitle("")
    setPath("")
    setPathEdited(false)
    setKind("slides")
    setCreated(null)
    onClose()
  }
  const mutation = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectGoogleSlidesPresentation({
        owner_name: accountName,
        project_name: projectName,
        googleSlidesPresentationPost: { title, path, kind },
      }).then((response) => response.data),
    onSuccess: (data) => {
      setCreated(data)
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
    },
    onSettled: () => {
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "presentations"],
      })
    },
  })
  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      size="md"
      isCentered
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent
        as="form"
        onSubmit={(e) => {
          e.preventDefault()
          mutation.mutate()
        }}
      >
        <ModalHeader>New Google Slides presentation</ModalHeader>
        <ModalCloseButton />
        {created ? (
          <>
            <ModalBody>
              <Text>
                Created <b>{created.title}</b>. The pipeline exports it to{" "}
                <Code>{created.path}</Code>.
              </Text>
            </ModalBody>
            <ModalFooter gap={3}>
              <Button
                as="a"
                // SWC 1.12 renames target to edit_url if it follows href
                target="_blank"
                href={safeHref(created.edit_url)}
                rel="noopener noreferrer"
                variant="primary"
                leftIcon={<FiExternalLink />}
                onClick={close}
              >
                Open in Google Slides
              </Button>
              <Button onClick={close}>Done</Button>
            </ModalFooter>
          </>
        ) : (
          <>
            <ModalBody>
              {connectedAccountsQuery.isSuccess && !googleConnected && (
                <Alert status="warning" mb={4} borderRadius="md" fontSize="sm">
                  <AlertIcon />
                  <Text>
                    Connect Google Drive in{" "}
                    <Link
                      as={RouterLink}
                      to="/settings"
                      search={{ tab: "connected-accounts" } as any}
                      textDecoration="underline"
                    >
                      your settings
                    </Link>{" "}
                    first.
                  </Text>
                </Alert>
              )}
              <FormControl isRequired>
                <FormLabel>Title</FormLabel>
                <Input
                  value={title}
                  autoComplete="off"
                  placeholder="My poster"
                  onChange={(e) => {
                    setTitle(e.target.value)
                    if (!pathEdited) setPath(getDefaultPath(e.target.value))
                  }}
                />
              </FormControl>
              <FormControl mt={4}>
                <FormLabel>Kind</FormLabel>
                <Select
                  value={kind}
                  onChange={(e) =>
                    setKind(e.target.value as "slides" | "poster")
                  }
                >
                  <option value="slides">Slides</option>
                  <option value="poster">Poster</option>
                </Select>
              </FormControl>
              <FormControl mt={4} isRequired>
                <FormLabel>PDF path</FormLabel>
                <Input
                  value={path}
                  autoComplete="off"
                  placeholder="presentations/my-poster.pdf"
                  onChange={(e) => {
                    setPath(e.target.value)
                    setPathEdited(true)
                  }}
                />
                <FormHelperText>
                  Where the pipeline exports it in the project, with a
                  PowerPoint copy beside it.
                </FormHelperText>
              </FormControl>
            </ModalBody>
            <ModalFooter gap={3}>
              <Button
                variant="primary"
                type="submit"
                isLoading={mutation.isPending}
                isDisabled={!googleConnected || !title || !path}
              >
                Create
              </Button>
              <Button onClick={close}>Cancel</Button>
            </ModalFooter>
          </>
        )}
      </ModalContent>
    </Modal>
  )
}
