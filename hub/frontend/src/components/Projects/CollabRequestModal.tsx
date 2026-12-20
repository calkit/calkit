/**
 * Asking someone, or anyone with a link, to comment on, suggest changes
 * to, or edit part of a project, e.g., a document, from the editor or the
 * Collaboration page.
 */
import {
  Box,
  Button,
  Code,
  FormControl,
  FormHelperText,
  FormLabel,
  HStack,
  IconButton,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Select,
  SimpleGrid,
  Text,
  Textarea,
  VStack,
} from "@chakra-ui/react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { useState } from "react"
import { FiCopy } from "react-icons/fi"
import {
  type CollabRequestCreated,
  type CollabRequestPost,
  ProjectsService,
} from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"

type Identity = NonNullable<CollabRequestPost["identity"]>
type Action = NonNullable<CollabRequestPost["action"]>

const IDENTITY_HELP: Record<Identity, string> = {
  anyone: "No sign-in; changes go on branch in this repo, where CI runs them",
  account: "Calkit sign-in needed; emailed address must match",
  github: "GitHub sign-in needed; changes go in their fork",
}

interface CollabRequestModalProps {
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  isPublic: boolean
  // What it's for, e.g., the editor's document, or else chosen here
  target?: { kind: "document" | "path"; path: string }
}

const CollabRequestModal = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  isPublic,
  target,
}: CollabRequestModalProps) => {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [path, setPath] = useState("")
  const [email, setEmail] = useState("")
  const [name, setName] = useState("")
  const [action, setAction] = useState<Action>("suggest")
  const [identity, setIdentity] = useState<Identity>("account")
  const [due, setDue] = useState("")
  const [expiresDays, setExpiresDays] = useState("")
  const [message, setMessage] = useState("")
  const [created, setCreated] = useState<CollabRequestCreated | null>(null)
  const close = () => {
    setCreated(null)
    onClose()
  }
  const mutation = useMutation({
    mutationFn: () => {
      const chosenPath = target?.path ?? (path.trim() || null)
      return ProjectsService.postProjectCollabRequest({
        owner_name: ownerName,
        project_name: projectName,
        collabRequestPost: {
          action,
          target_kind: target?.kind ?? (chosenPath ? "path" : "project"),
          target_path: chosenPath,
          recipient_email: email.trim() || null,
          recipient_name: name.trim() || null,
          identity,
          message: message.trim() || null,
          // The end of the day it's due, where they are
          due: due ? new Date(`${due}T23:59:59`).toISOString() : null,
          expires_days: expiresDays ? Number(expiresDays) : null,
        },
      }).then((response) => response.data)
    },
    onSuccess: (data) => {
      setCreated(data)
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "collab-requests"],
      })
    },
    onError: (e) => handleError(e as AxiosError, showToast),
  })
  const copyLink = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url)
      showToast("Copied", "Link copied", "success")
    } catch {
      showToast("Copy failed", "Copy link manually", "error")
    }
  }
  return (
    <Modal isOpen={isOpen} onClose={close} size="lg" isCentered>
      <ModalOverlay />
      <ModalContent
        as="form"
        onSubmit={(e) => {
          e.preventDefault()
          if (!created) mutation.mutate()
        }}
      >
        <ModalHeader>
          {target ? `Share ${target.path}` : "New request"}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          {created ? (
            <Box>
              <Text fontSize="sm" mb={2}>
                {created.emailed
                  ? `Emailed to ${created.recipient_email}. `
                  : ""}
                Copy link now; it won't be shown again.
              </Text>
              <HStack>
                <Code flex="1" isTruncated p={2}>
                  {created.url}
                </Code>
                <IconButton
                  aria-label="Copy link"
                  icon={<FiCopy />}
                  onClick={() => copyLink(created.url)}
                />
              </HStack>
            </Box>
          ) : (
            <VStack align="stretch" spacing={3}>
              {!target && (
                <FormControl>
                  <FormLabel fontSize="sm">Path</FormLabel>
                  <Input
                    value={path}
                    onChange={(e) => setPath(e.target.value)}
                    placeholder="Whole project"
                  />
                </FormControl>
              )}
              <SimpleGrid columns={2} spacing={3}>
                <FormControl>
                  <FormLabel fontSize="sm">Email</FormLabel>
                  <Input
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="Anyone with link"
                  />
                </FormControl>
                <FormControl>
                  <FormLabel fontSize="sm">Name</FormLabel>
                  <Input
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Optional"
                  />
                </FormControl>
              </SimpleGrid>
              <FormControl>
                <FormLabel fontSize="sm">Ask to</FormLabel>
                <Select
                  value={action}
                  onChange={(e) => setAction(e.target.value as Action)}
                >
                  <option value="suggest">Suggest changes</option>
                  <option value="comment">Comment</option>
                  <option value="edit">Edit directly</option>
                </Select>
              </FormControl>
              <FormControl>
                <FormLabel fontSize="sm">Who can answer</FormLabel>
                <Select
                  value={identity}
                  onChange={(e) => setIdentity(e.target.value as Identity)}
                >
                  <option value="anyone" disabled={!isPublic}>
                    Anyone with link{isPublic ? "" : " (public projects)"}
                  </option>
                  <option value="account">Calkit account</option>
                  <option value="github">GitHub account</option>
                </Select>
                <FormHelperText>{IDENTITY_HELP[identity]}</FormHelperText>
              </FormControl>
              <SimpleGrid columns={2} spacing={3}>
                <FormControl>
                  <FormLabel fontSize="sm">Due</FormLabel>
                  <Input
                    type="date"
                    value={due}
                    onChange={(e) => setDue(e.target.value)}
                  />
                </FormControl>
                <FormControl>
                  <FormLabel fontSize="sm">Expires in days</FormLabel>
                  <Input
                    type="number"
                    min={1}
                    max={365}
                    value={expiresDays}
                    onChange={(e) => setExpiresDays(e.target.value)}
                    placeholder="Never"
                  />
                </FormControl>
              </SimpleGrid>
              <FormControl>
                <FormLabel fontSize="sm">Message</FormLabel>
                <Textarea
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                  placeholder="Optional"
                  rows={3}
                />
              </FormControl>
            </VStack>
          )}
        </ModalBody>
        <ModalFooter gap={3}>
          <Button onClick={close}>{created ? "Done" : "Cancel"}</Button>
          {!created && (
            <Button
              variant="primary"
              type="submit"
              isLoading={mutation.isPending}
            >
              {email.trim() ? "Send" : "Create link"}
            </Button>
          )}
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

export default CollabRequestModal
