/**
 * Asking someone, or anyone with a link, to view, comment on, suggest
 * changes to, or edit part of a project, e.g., a document, from the editor
 * or the Collaboration page, where asking to view or edit the whole project
 * invites them to collaborate on it.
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
  Switch,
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
  anyone: "No sign-in; only comments, which owners review in PR",
  account: "Calkit sign-in needed (at submit, to comment or suggest)",
  verified: "Calkit sign-in with this email needed",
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
  // Inviting to the whole project, to view or edit it
  invite?: boolean
  // What to ask first, e.g., to comment, from the viewer
  defaultAction?: Action
}

const CollabRequestModal = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  isPublic,
  target,
  invite,
  defaultAction = "suggest",
}: CollabRequestModalProps) => {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [path, setPath] = useState("")
  const [recipient, setRecipient] = useState("")
  const [name, setName] = useState("")
  // Whether to send a link, if chosen, rather than the default for who it's to
  const [sendLink, setSendLink] = useState<boolean | null>(null)
  const [action, setAction] = useState<Action>(invite ? "edit" : defaultAction)
  const [identity, setIdentity] = useState<Identity>("account")
  const [due, setDue] = useState("")
  const [expiresDays, setExpiresDays] = useState("")
  const [maxUses, setMaxUses] = useState("")
  const [message, setMessage] = useState("")
  const [created, setCreated] = useState<CollabRequestCreated | null>(null)
  const chosenPath = invite ? null : target?.path ?? (path.trim() || null)
  const targetKind = target?.kind ?? (chosenPath ? "path" : "project")
  const value = recipient.trim()
  const isEmail = value.includes("@")
  const isAccount = Boolean(value) && !isEmail
  // An account is notified, and needs no link unless asked for one, and an
  // email gets one by default
  const link = !value || (sendLink ?? isEmail)
  const invites =
    targetKind === "project" && (action === "view" || action === "edit")
  // Without signing in, only comments, which can't change what CI runs
  const anyoneAllowed = isPublic && (action === "comment" || action === "view")
  const close = () => {
    setCreated(null)
    onClose()
  }
  const mutation = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectCollabRequest({
        owner_name: ownerName,
        project_name: projectName,
        collabRequestPost: {
          action,
          target_kind: targetKind,
          target_path: chosenPath,
          recipient_email: isEmail ? value : null,
          recipient_account_name: isAccount ? value : null,
          recipient_name: name.trim() || null,
          identity,
          link,
          message: message.trim() || null,
          // The end of the day it's due, where they are
          due: due ? new Date(`${due}T23:59:59`).toISOString() : null,
          expires_days: expiresDays ? Number(expiresDays) : null,
          max_uses: !value && maxUses ? Number(maxUses) : null,
        },
      }).then((response) => response.data),
    onSuccess: (data) => {
      setCreated(data)
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "collab-requests"],
      })
      queryClient.invalidateQueries({ queryKey: ["user", "collab-requests"] })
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
  const sentTo =
    created?.recipient_account_name ||
    created?.recipient_email ||
    created?.recipient_name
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
          {invite
            ? "Invite to project"
            : target
              ? `Share ${target.path}`
              : "New request"}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          {created ? (
            <VStack align="stretch" spacing={2}>
              {(created.emailed || created.notified) && (
                <Text fontSize="sm">
                  {created.notified && created.emailed
                    ? `Notified and emailed ${sentTo}`
                    : created.notified
                      ? `Notified ${sentTo}`
                      : `Emailed ${sentTo}`}
                </Text>
              )}
              {created.url ? (
                <Box>
                  <Text fontSize="sm" mb={2}>
                    Copy link now; it won't be shown again.
                  </Text>
                  <HStack>
                    <Code flex="1" isTruncated p={2}>
                      {created.url}
                    </Code>
                    <IconButton
                      aria-label="Copy link"
                      icon={<FiCopy />}
                      onClick={() => created.url && copyLink(created.url)}
                    />
                  </HStack>
                </Box>
              ) : (
                !created.notified &&
                !created.emailed && <Text fontSize="sm">Sent</Text>
              )}
            </VStack>
          ) : (
            <VStack align="stretch" spacing={3}>
              {!target && !invite && (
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
                  <FormLabel fontSize="sm">To</FormLabel>
                  <Input
                    value={recipient}
                    autoComplete="off"
                    data-form-type="other"
                    data-1p-ignore
                    data-lpignore="true"
                    onChange={(e) => {
                      setRecipient(e.target.value)
                      if (
                        !e.target.value.includes("@") &&
                        identity === "verified"
                      ) {
                        setIdentity("account")
                      }
                    }}
                    placeholder="Anyone with link"
                  />
                  <FormHelperText>Email or Calkit username</FormHelperText>
                </FormControl>
                <FormControl>
                  <FormLabel fontSize="sm">Name</FormLabel>
                  <Input
                    value={name}
                    autoComplete="off"
                    data-form-type="other"
                    data-1p-ignore
                    data-lpignore="true"
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Optional"
                  />
                </FormControl>
              </SimpleGrid>
              {Boolean(value) && (
                <FormControl display="flex" alignItems="center" gap={2}>
                  <Switch
                    id="send-link"
                    isChecked={link}
                    onChange={(e) => setSendLink(e.target.checked)}
                  />
                  <FormLabel htmlFor="send-link" fontSize="sm" mb={0}>
                    Send link
                  </FormLabel>
                  {isEmail && !link && (
                    <Text fontSize="xs" color="ui.dim">
                      Sent anyway without Calkit account
                    </Text>
                  )}
                </FormControl>
              )}
              <FormControl>
                <FormLabel fontSize="sm">Ask to</FormLabel>
                <Select
                  value={action}
                  onChange={(e) => {
                    const next = e.target.value as Action
                    setAction(next)
                    if (
                      identity === "anyone" &&
                      next !== "comment" &&
                      next !== "view"
                    ) {
                      setIdentity("account")
                    }
                  }}
                >
                  {invite ? (
                    <>
                      <option value="edit">Edit (collaborator)</option>
                      <option value="view">View</option>
                    </>
                  ) : (
                    <>
                      <option value="suggest">Suggest changes</option>
                      <option value="comment">Comment</option>
                      <option value="edit">Edit directly</option>
                      <option value="view">View</option>
                    </>
                  )}
                </Select>
                {invites ? (
                  <FormHelperText>
                    {action === "edit"
                      ? "Accepting adds them as collaborator"
                      : isPublic
                        ? "Project is public"
                        : "Accepting gives them read access"}
                  </FormHelperText>
                ) : (
                  !isPublic && (
                    <FormHelperText color="orange.400">
                      Accepting lets them read whole project
                    </FormHelperText>
                  )
                )}
              </FormControl>
              <FormControl>
                <FormLabel fontSize="sm">Who can answer</FormLabel>
                <Select
                  value={identity}
                  onChange={(e) => setIdentity(e.target.value as Identity)}
                >
                  <option value="anyone" disabled={!anyoneAllowed}>
                    Anyone with link
                    {!isPublic
                      ? " (public projects)"
                      : anyoneAllowed
                        ? ""
                        : " (comments only)"}
                  </option>
                  <option value="account">Signed in</option>
                  <option value="verified" disabled={!isEmail}>
                    Verified email{isEmail ? "" : " (needs email)"}
                  </option>
                  <option value="github">GitHub account</option>
                </Select>
                <FormHelperText>{IDENTITY_HELP[identity]}</FormHelperText>
              </FormControl>
              <SimpleGrid columns={value ? 2 : 3} spacing={3}>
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
                {!value && (
                  <FormControl>
                    <FormLabel fontSize="sm">Max uses</FormLabel>
                    <Input
                      type="number"
                      min={1}
                      value={maxUses}
                      onChange={(e) => setMaxUses(e.target.value)}
                      placeholder="No limit"
                    />
                  </FormControl>
                )}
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
              {invites && value ? "Invite" : value ? "Send" : "Create link"}
            </Button>
          )}
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

export default CollabRequestModal
