/**
 * Requesting something of a collaborator, e.g., a review, some writing, or
 * a new figure, from the viewer, the editor, or a project's to-dos, which
 * gives the access it needs to a Calkit user, an email, sent a link of
 * their own, or anyone with a link; making a plain to-do; or inviting
 * someone to collaborate on the whole project by a link.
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
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { useState } from "react"
import { FiCopy } from "react-icons/fi"
import { ProjectsService, type TodoPost } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"

type Grant = NonNullable<TodoPost["grant"]>

/**
 * A project's collaborators, to suggest as an input is typed in, by
 * username, each with their name.
 */
export function CollaboratorOptions({
  id,
  ownerName,
  projectName,
}: { id: string; ownerName: string; projectName: string }) {
  const collaboratorsQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "collaborators"],
    queryFn: () =>
      ProjectsService.getProjectCollaborators({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    retry: false,
    staleTime: 60_000,
  })
  return (
    <datalist id={id}>
      {(collaboratorsQuery.data ?? [])
        .filter((c) => c.account_name)
        .map((c) => (
          <option key={c.account_name} value={c.account_name ?? ""}>
            {c.full_name ?? c.account_name}
          </option>
        ))}
    </datalist>
  )
}

interface TodoModalProps {
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  isPublic: boolean
  // What it's about, e.g., the editor's document, or else chosen here
  target?: { kind: "document" | "path"; path: string }
  // Inviting to the whole project instead
  invite?: boolean
  // A request to someone, which gives access, rather than a plain to-do
  request?: boolean
  // Access to give first, e.g., to comment, from the viewer
  defaultGrant?: Grant
}

// Without an account, by default, to look at what it's about
const DEFAULT_TITLES: Record<Grant, string> = {
  view: "Look at",
  comment: "Review",
  suggest: "Suggest changes to",
  edit: "Edit",
}

interface Sent {
  url: string | null
  emailed: boolean
  notified: boolean
  to: string | null
}

const TodoModal = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  isPublic,
  target,
  invite,
  request: requestProp,
  defaultGrant = "comment",
}: TodoModalProps) => {
  // Sharing a document is a request about it
  const request = requestProp ?? Boolean(target)
  // A plain to-do, for whoever makes it unless they name someone
  const plain = !invite && !request
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [title, setTitle] = useState("")
  const [path, setPath] = useState("")
  const [recipient, setRecipient] = useState("")
  const [name, setName] = useState("")
  const [grant, setGrant] = useState<Grant | "">(request ? defaultGrant : "")
  const [trusted, setTrusted] = useState<boolean | null>(null)
  const [role, setRole] = useState<"write" | "read">("write")
  const [due, setDue] = useState("")
  const [expiresDays, setExpiresDays] = useState("")
  const [body, setBody] = useState("")
  const [sent, setSent] = useState<Sent | null>(null)
  const chosenPath = target?.path ?? (path.trim() || null)
  const value = recipient.trim()
  const isEmail = value.includes("@")
  const isAccount = Boolean(value) && !isEmail
  // With no one named, a link anyone can use, which needs access to give
  const linkForAnyone = !value && Boolean(grant)
  const defaultTitle =
    grant && chosenPath ? `${DEFAULT_TITLES[grant]} ${chosenPath}` : ""
  const close = () => {
    setSent(null)
    onClose()
  }
  const invalidate = () => {
    queryClient.invalidateQueries({
      queryKey: ["projects", ownerName, projectName, "todos"],
    })
    queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
    queryClient.invalidateQueries({
      queryKey: ["projects", ownerName, projectName, "access-links"],
    })
  }
  const mutation = useMutation({
    mutationFn: async (): Promise<Sent> => {
      if (invite) {
        const link = await ProjectsService.postProjectAccessLink({
          owner_name: ownerName,
          project_name: projectName,
          accessLinkPost: {
            role,
            identity: isEmail ? "verified" : "account",
            recipient_name: name.trim() || null,
            recipient_email: isEmail ? value : null,
            expires_days: expiresDays ? Number(expiresDays) : null,
          },
        }).then((response) => response.data)
        return {
          url: link.url ?? null,
          emailed: link.emailed ?? false,
          notified: false,
          to: link.recipient_email ?? null,
        }
      }
      const todo = await ProjectsService.postProjectTodo({
        owner_name: ownerName,
        project_name: projectName,
        todoPost: {
          title: title.trim() || defaultTitle,
          body: body.trim() || null,
          // The end of the day it's due, where they are
          due: due ? new Date(`${due}T23:59:59`).toISOString() : null,
          target_kind: target?.kind ?? (chosenPath ? "path" : null),
          target_path: chosenPath,
          assignee_email: isEmail ? value : null,
          assignee_account_name: isAccount ? value : null,
          assignee_name: name.trim() || null,
          assign_self: plain && !value,
          grant: grant || null,
          trusted: grant === "comment" ? trusted : null,
          link: linkForAnyone,
          expires_days: expiresDays ? Number(expiresDays) : null,
        },
      }).then((response) => response.data)
      return {
        url: todo.link_url ?? null,
        emailed: todo.emailed ?? false,
        notified: todo.notified ?? false,
        to: todo.assignee ?? null,
      }
    },
    onSuccess: (data) => {
      setSent(data)
      invalidate()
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
  const noAutofill = {
    autoComplete: "off",
    "data-form-type": "other",
    "data-1p-ignore": true,
    "data-lpignore": "true",
  }
  return (
    <Modal isOpen={isOpen} onClose={close} size="lg" isCentered>
      <ModalOverlay />
      <ModalContent
        as="form"
        onSubmit={(e) => {
          e.preventDefault()
          if (!sent) mutation.mutate()
        }}
      >
        <ModalHeader>
          {invite
            ? "Invite to project"
            : target
              ? `Share ${target.path}`
              : request
                ? "New request"
                : "New to-do"}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          {sent ? (
            <VStack align="stretch" spacing={2}>
              {(sent.emailed || sent.notified) && (
                <Text fontSize="sm">
                  {sent.notified && sent.emailed
                    ? `Notified and emailed ${sent.to}`
                    : sent.notified
                      ? `Notified ${sent.to}`
                      : `Emailed ${sent.to}`}
                </Text>
              )}
              {sent.url ? (
                <Box>
                  <Text fontSize="sm" mb={2}>
                    Copy link to share; it's also on{" "}
                    {invite ? "Collaborators" : "its to-do"}.
                  </Text>
                  <HStack>
                    <Code flex="1" isTruncated p={2}>
                      {sent.url}
                    </Code>
                    <IconButton
                      aria-label="Copy link"
                      icon={<FiCopy />}
                      onClick={() => sent.url && copyLink(sent.url)}
                    />
                  </HStack>
                </Box>
              ) : (
                !sent.notified &&
                !sent.emailed && <Text fontSize="sm">Sent</Text>
              )}
            </VStack>
          ) : (
            <VStack align="stretch" spacing={3}>
              {!invite && (
                <FormControl>
                  <FormLabel fontSize="sm">Title</FormLabel>
                  <Input
                    value={title}
                    {...noAutofill}
                    onChange={(e) => setTitle(e.target.value)}
                    placeholder={
                      defaultTitle ||
                      (request
                        ? "E.g., Review the introduction, or add a figure"
                        : "E.g., Try another fit")
                    }
                    isRequired={!defaultTitle}
                  />
                </FormControl>
              )}
              {!target && !invite && (
                <FormControl>
                  <FormLabel fontSize="sm">Path</FormLabel>
                  <Input
                    value={path}
                    {...noAutofill}
                    onChange={(e) => setPath(e.target.value)}
                    placeholder="Whole project"
                  />
                  <FormHelperText>May not exist yet</FormHelperText>
                </FormControl>
              )}
              <SimpleGrid columns={plain ? 1 : 2} spacing={3}>
                <FormControl>
                  <FormLabel fontSize="sm">To</FormLabel>
                  <Input
                    value={recipient}
                    {...noAutofill}
                    list="todo-recipients"
                    onChange={(e) => setRecipient(e.target.value)}
                    placeholder={
                      invite
                        ? "Anyone signed in with link"
                        : plain
                          ? "Me"
                          : "Anyone with link"
                    }
                  />
                  <CollaboratorOptions
                    id="todo-recipients"
                    ownerName={ownerName}
                    projectName={projectName}
                  />
                  <FormHelperText>
                    {plain ? "Calkit username" : "Email or Calkit username"}
                  </FormHelperText>
                </FormControl>
                {!plain && (
                  <FormControl>
                    <FormLabel fontSize="sm">Name</FormLabel>
                    <Input
                      value={name}
                      {...noAutofill}
                      onChange={(e) => setName(e.target.value)}
                      placeholder={isEmail ? "For their commits" : "Optional"}
                    />
                  </FormControl>
                )}
              </SimpleGrid>
              {invite ? (
                <FormControl>
                  <FormLabel fontSize="sm">Role</FormLabel>
                  <Select
                    value={role}
                    onChange={(e) =>
                      setRole(e.target.value as "write" | "read")
                    }
                  >
                    <option value="write">Write (collaborator)</option>
                    <option value="read">Read</option>
                  </Select>
                  {isEmail && (
                    <FormHelperText>
                      Sign-in with this email needed
                    </FormHelperText>
                  )}
                </FormControl>
              ) : plain ? null : (
                <FormControl>
                  <FormLabel fontSize="sm">Access</FormLabel>
                  <Select
                    value={grant}
                    onChange={(e) => setGrant(e.target.value as Grant)}
                  >
                    <option value="view">View</option>
                    <option value="comment">Comment</option>
                    <option value="suggest">Suggest changes</option>
                    <option value="edit">Edit directly</option>
                  </Select>
                  <FormHelperText>
                    {isEmail
                      ? "Emailed own link; no sign-up needed"
                      : linkForAnyone
                        ? "Link for anyone; comments wait for your review"
                        : !isPublic && grant
                          ? "Lets them read whole project"
                          : "On what it's about"}
                  </FormHelperText>
                </FormControl>
              )}
              {grant === "comment" && !invite && (
                <FormControl display="flex" alignItems="center" gap={2}>
                  <Switch
                    id="trusted"
                    isChecked={trusted ?? isEmail}
                    onChange={(e) => setTrusted(e.target.checked)}
                  />
                  <FormLabel htmlFor="trusted" fontSize="sm" mb={0}>
                    Comments do not require approval
                  </FormLabel>
                </FormControl>
              )}
              <SimpleGrid columns={invite || plain ? 1 : 2} spacing={3}>
                {!invite && (
                  <FormControl>
                    <FormLabel fontSize="sm">Due</FormLabel>
                    <Input
                      type="date"
                      value={due}
                      onChange={(e) => setDue(e.target.value)}
                    />
                  </FormControl>
                )}
                {!plain && (
                  <FormControl>
                    <FormLabel fontSize="sm">Access expires in days</FormLabel>
                    <Input
                      type="number"
                      min={1}
                      max={365}
                      value={expiresDays}
                      onChange={(e) => setExpiresDays(e.target.value)}
                      placeholder={isEmail || linkForAnyone ? "30" : "Never"}
                    />
                  </FormControl>
                )}
              </SimpleGrid>
              {!invite && (
                <FormControl>
                  <FormLabel fontSize="sm">
                    {plain ? "Description" : "Message"}
                  </FormLabel>
                  <Textarea
                    value={body}
                    onChange={(e) => setBody(e.target.value)}
                    placeholder="Optional"
                    rows={3}
                  />
                </FormControl>
              )}
            </VStack>
          )}
        </ModalBody>
        <ModalFooter gap={3}>
          <Button onClick={close}>{sent ? "Done" : "Cancel"}</Button>
          {!sent && (
            <Button
              variant="primary"
              type="submit"
              isLoading={mutation.isPending}
            >
              {invite
                ? value
                  ? "Invite"
                  : "Create link"
                : value
                  ? "Send"
                  : linkForAnyone
                    ? "Create link"
                    : "Create"}
            </Button>
          )}
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

export default TodoModal
