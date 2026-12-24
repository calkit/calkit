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
  FormErrorMessage,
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
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { useState } from "react"
import { FiCopy } from "react-icons/fi"
import { useDebounce } from "use-debounce"
import { AccountsService, ProjectsService, type TodoPost } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import useProject from "../../hooks/useProject"
import { handleError } from "../../lib/errors"

type Grant = NonNullable<TodoPost["grant"]>

/**
 * A project's collaborators, to suggest as an input is typed in, by
 * username, each with their name, and with what's typed so far, anyone
 * else whose username starts with it.
 */
export function CollaboratorOptions({
  id,
  ownerName,
  projectName,
  search = "",
}: { id: string; ownerName: string; projectName: string; search?: string }) {
  const [typed] = useDebounce(search.trim().toLowerCase(), 200)
  const isUsername = typed.length >= 2 && !typed.includes("@")
  const accountsQuery = useQuery({
    queryKey: ["accounts", "search", typed],
    queryFn: () =>
      AccountsService.getAccounts({ search: typed }).then(
        (response) => response.data,
      ),
    enabled: isUsername,
    retry: false,
    staleTime: 60_000,
    // The last ones stay as more is typed
    placeholderData: keepPreviousData,
  })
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
  const collaborators = (collaboratorsQuery.data ?? []).filter(
    (c) => c.account_name,
  )
  const names = new Set(collaborators.map((c) => c.account_name))
  return (
    <datalist id={id}>
      {collaborators.map((c) => (
        <option key={c.account_name} value={c.account_name ?? ""}>
          {c.full_name ?? c.account_name}
        </option>
      ))}
      {(isUsername ? accountsQuery.data ?? [] : [])
        .filter((a) => !names.has(a.name))
        .map((a) => (
          <option key={a.name} value={a.name}>
            {a.display_name}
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
  const [chosenGrant, setGrant] = useState<Grant | "">(
    request ? defaultGrant : "",
  )
  // LaTeX is changed in its editor, which is for writers, so access to it
  // stops at commenting
  const chosenPath = target?.path ?? (path.trim() || null)
  const isLatex = /\.tex$/i.test(chosenPath ?? "")
  const grant =
    isLatex && (chosenGrant === "suggest" || chosenGrant === "edit")
      ? "comment"
      : chosenGrant
  const [trusted, setTrusted] = useState<boolean | null>(null)
  // Whether their suggestions go in a fork of their own, for someone
  // trusted less, which needs them signed in with GitHub
  const [inFork, setInFork] = useState(false)
  const [role, setRole] = useState<"write" | "read">("write")
  const [due, setDue] = useState("")
  const [expiresDays, setExpiresDays] = useState("")
  const [body, setBody] = useState("")
  const [sent, setSent] = useState<Sent | null>(null)
  // Sharing a document asks who, what they can do, and a message; what
  // has a default is under more options
  const share = Boolean(target) && !invite
  const [more, setMore] = useState(false)
  const showOptions = !share || more
  const value = recipient.trim()
  const isEmail = value.includes("@")
  const isAccount = Boolean(value) && !isEmail
  // An invitation is emailed, or a link for anyone signed in; no role can
  // be given by username, which adding a GitHub collaborator does
  const needsEmail = Boolean(invite) && isAccount
  // With no one named, a link anyone can use, which needs access to give
  const linkForAnyone = !value && Boolean(grant)
  // Only admins take suggestions outside a fork from someone sent a link,
  // which go on a branch in the project's repo
  const { userHasAdminAccess } = useProject(ownerName, projectName)
  const mustFork = !userHasAdminAccess && (isEmail || linkForAnyone)
  const forks = grant === "suggest" && (inFork || mustFork)
  // Nor do they let comments in unreviewed from someone not signed in
  const trusts = !mustFork && (trusted ?? isEmail)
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
    // Emailed to whoever it's for, unless only its link is wanted
    mutationFn: async (sendEmail: boolean): Promise<Sent> => {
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
            send_email: sendEmail,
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
          // A calendar day, as the end of it in UTC, which emails and
          // every reader give the day of
          due: due ? `${due}T23:59:59Z` : null,
          target_kind: target?.kind ?? (chosenPath ? "path" : null),
          target_path: chosenPath,
          assignee_email: isEmail ? value : null,
          assignee_account_name: isAccount ? value : null,
          assignee_name: name.trim() || null,
          assign_self: plain && !value,
          grant: grant || null,
          // As the switch shows, whatever the hub would take by default
          trusted: grant === "comment" ? trusts : null,
          in_fork: forks,
          link: linkForAnyone,
          link_identity: forks ? "account" : "anyone",
          expires_days: expiresDays ? Number(expiresDays) : null,
          send_email: sendEmail,
        },
      }).then((response) => response.data)
      return {
        // Someone with an account opens its to-do
        url:
          todo.link_url ??
          (isAccount && !sendEmail
            ? `${window.location.origin}/${ownerName}/${projectName}/todo?todo=${todo.number}`
            : null),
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
          if (!sent && !needsEmail) mutation.mutate(true)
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
              {!invite && !share && (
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
              <SimpleGrid columns={plain || share ? 1 : 2} spacing={3}>
                <FormControl isInvalid={needsEmail}>
                  <FormLabel fontSize="sm">{invite ? "Email" : "To"}</FormLabel>
                  <Input
                    value={recipient}
                    {...noAutofill}
                    list={invite ? undefined : "todo-recipients"}
                    onChange={(e) => setRecipient(e.target.value)}
                    placeholder={
                      invite
                        ? "Anyone signed in with link"
                        : plain
                          ? "Me"
                          : "Anyone with link"
                    }
                  />
                  {!invite && (
                    <>
                      <CollaboratorOptions
                        id="todo-recipients"
                        ownerName={ownerName}
                        projectName={projectName}
                        search={recipient}
                      />
                      <FormHelperText>
                        {plain ? "Calkit username" : "Email or Calkit username"}
                      </FormHelperText>
                    </>
                  )}
                  <FormErrorMessage>
                    Email needed; add usernames with Add GitHub collaborator
                  </FormErrorMessage>
                </FormControl>
                {!plain && !share && (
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
                    {!isLatex && (
                      <option value="suggest">Suggest changes</option>
                    )}
                    {!isLatex && userHasAdminAccess && (
                      <option value="edit">Edit directly</option>
                    )}
                  </Select>
                  <FormHelperText>
                    {isEmail
                      ? forks
                        ? "Own link; GitHub sign-in needed"
                        : "Own link; no sign-up needed"
                      : linkForAnyone
                        ? forks
                          ? "Link for anyone signed in with GitHub"
                          : grant === "suggest"
                            ? "Link for anyone; suggestions wait for your review"
                            : grant === "comment"
                              ? "Link for anyone; comments wait for your review"
                              : "Link for anyone"
                        : !isPublic && grant
                          ? "Lets them read whole project"
                          : "On what it's about"}
                  </FormHelperText>
                </FormControl>
              )}
              {grant === "suggest" && !invite && (
                <FormControl>
                  <HStack spacing={2}>
                    <Switch
                      id="in-fork"
                      isChecked={forks}
                      isDisabled={mustFork}
                      onChange={(e) => setInFork(e.target.checked)}
                    />
                    <FormLabel htmlFor="in-fork" fontSize="sm" mb={0}>
                      Require GitHub sign-in
                    </FormLabel>
                  </HStack>
                  <FormHelperText>
                    {mustFork
                      ? "Only admins can skip; suggestions come from their fork"
                      : forks
                        ? "Suggestions come from their fork, as any outsider's"
                        : "Suggestions go on branch in project repo"}
                  </FormHelperText>
                </FormControl>
              )}
              {share && (
                <FormControl>
                  <FormLabel fontSize="sm">Message</FormLabel>
                  <Textarea
                    value={body}
                    onChange={(e) => setBody(e.target.value)}
                    placeholder="Optional"
                    rows={3}
                  />
                </FormControl>
              )}
              {share && (
                <Button
                  size="xs"
                  variant="link"
                  alignSelf="flex-start"
                  onClick={() => setMore(!more)}
                  aria-expanded={more}
                >
                  {more ? "Fewer options" : "More options"}
                </Button>
              )}
              {share && more && (
                <SimpleGrid columns={isEmail ? 2 : 1} spacing={3}>
                  <FormControl>
                    <FormLabel fontSize="sm">To-do title</FormLabel>
                    <Input
                      value={title}
                      {...noAutofill}
                      onChange={(e) => setTitle(e.target.value)}
                      placeholder={defaultTitle}
                    />
                  </FormControl>
                  {isEmail && (
                    <FormControl>
                      <FormLabel fontSize="sm">Name</FormLabel>
                      <Input
                        value={name}
                        {...noAutofill}
                        onChange={(e) => setName(e.target.value)}
                        placeholder="For their commits"
                      />
                    </FormControl>
                  )}
                </SimpleGrid>
              )}
              {grant === "comment" && !invite && showOptions && (
                <FormControl display="flex" alignItems="center" gap={2}>
                  <Switch
                    id="trusted"
                    isChecked={trusts}
                    isDisabled={mustFork}
                    onChange={(e) => setTrusted(e.target.checked)}
                  />
                  <FormLabel htmlFor="trusted" fontSize="sm" mb={0}>
                    Comments do not require approval
                  </FormLabel>
                </FormControl>
              )}
              <SimpleGrid
                columns={invite || plain ? 1 : 2}
                spacing={3}
                display={showOptions ? undefined : "none"}
              >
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
                      placeholder={
                        invite || isEmail || linkForAnyone ? "30" : "Never"
                      }
                    />
                  </FormControl>
                )}
              </SimpleGrid>
              {!invite && !share && (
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
          {!sent && value && !plain && (
            <Button
              onClick={() => mutation.mutate(false)}
              isLoading={mutation.isPending && !mutation.variables}
              isDisabled={mutation.isPending || needsEmail}
              title="Without emailing it"
            >
              Create link
            </Button>
          )}
          {!sent && (
            <Button
              variant="primary"
              type="submit"
              isLoading={mutation.isPending && mutation.variables !== false}
              isDisabled={mutation.isPending || needsEmail}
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
