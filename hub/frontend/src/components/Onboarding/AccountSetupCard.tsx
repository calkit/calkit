import { ExternalLinkIcon } from "@chakra-ui/icons"
import { Button, HStack, Link, useDisclosure } from "@chakra-ui/react"
import { useMutation, useQuery } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { FaChrome, FaFirefoxBrowser, FaGithub } from "react-icons/fa"
import { SiOverleaf, SiZotero } from "react-icons/si"

import { UsersService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import useOnboardingFlags from "../../hooks/useOnboarding"
import { handleError } from "../../lib/errors"
import { startGitHubOAuth } from "../../lib/github"
import { DISMISSED, buildAccountSteps } from "../../lib/onboarding"
import { stashZoteroReturn } from "../../lib/zotero"
import NewProjectModal from "../Projects/NewProjectModal"
import UpdateOverleafToken from "../UserSettings/UpdateOverleafToken"
import ChecklistCard from "./ChecklistCard"
import CommandBlock from "./CommandBlock"

const CHROME_EXT_URL =
  "https://chromewebstore.google.com/detail/idhdomgapfolnpffanajdckdaojencal"
const FIREFOX_EXT_URL = "https://addons.mozilla.org/firefox/addon/calkit/"

/**
 * Account setup that every project shares: the accounts Calkit talks to on
 * the user's behalf, and the CLI that does the actual work.
 *
 * Separate from the project checklist because it's done once. Connecting
 * Zotero or Overleaf is offered rather than required -- plenty of people
 * use neither, and a checklist that can't be finished is one people learn
 * to ignore.
 */
const AccountSetupCard = ({ projectCount }: { projectCount: number }) => {
  const showToast = useCustomToast()
  const overleafModal = useDisclosure()
  const newProjectModal = useDisclosure()
  const { accountFlags, setFlag, flagsLoading } = useOnboardingFlags()
  const connectedAccountsQuery = useQuery({
    queryKey: ["user", "connected-accounts"],
    queryFn: () =>
      UsersService.getUserConnectedAccounts().then((response) => response.data),
  })
  // Zotero is OAuth 1.0a, whose request must be signed with our secret, so
  // the authorization URL comes from the backend rather than being built here.
  const zoteroMutation = useMutation({
    mutationFn: () =>
      UsersService.postUserZoteroAuthStart().then((response) => response.data),
    onSuccess: (data) => {
      stashZoteroReturn()
      location.href = data.authorize_url
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const connected = connectedAccountsQuery.data
  const steps = buildAccountSteps({
    githubConnected: Boolean(connected?.github),
    zoteroConnected: Boolean(connected?.zotero),
    overleafConnected: Boolean(connected?.overleaf),
    // A CLI that has ever authenticated against the hub, rather than one
    // that happens to be serving on localhost right now.
    cliRunning: Boolean(connected?.cli),
    projectCount,
    flags: accountFlags,
  })
  // Nothing shows until both the connected accounts and the user's flags
  // are in hand: a card rendered on either one alone flashes a full
  // checklist at a user who finished or dismissed it long ago.
  if (connectedAccountsQuery.isPending || flagsLoading) {
    return null
  }
  const actions: Record<string, React.ReactNode> = {
    github: (
      <Button
        size="xs"
        variant="primary"
        leftIcon={<FaGithub />}
        onClick={() => startGitHubOAuth("/", { chooseAccount: true })}
      >
        Connect GitHub
      </Button>
    ),
    project: (
      <>
        <Button size="xs" variant="primary" onClick={newProjectModal.onOpen}>
          Start a project
        </Button>
        <NewProjectModal
          isOpen={newProjectModal.isOpen}
          onClose={newProjectModal.onClose}
        />
      </>
    ),
    cli: (
      <>
        <CommandBlock
          label="macOS, Linux, or Git Bash"
          command="curl -LsSf install.calkit.org | sh"
        />
        <Link
          fontSize="xs"
          variant="blue"
          href="https://docs.calkit.org/installation/"
          isExternal
        >
          Windows and other options <ExternalLinkIcon mb={0.5} />
        </Link>
      </>
    ),
    browser_extension: (
      <HStack spacing={2}>
        <Button
          size="xs"
          as={Link}
          href={CHROME_EXT_URL}
          isExternal
          leftIcon={<FaChrome />}
          rightIcon={<ExternalLinkIcon />}
        >
          Get it for Chrome
        </Button>
        <Button
          size="xs"
          as={Link}
          href={FIREFOX_EXT_URL}
          isExternal
          leftIcon={<FaFirefoxBrowser />}
          rightIcon={<ExternalLinkIcon />}
        >
          Get it for Firefox
        </Button>
      </HStack>
    ),
    overleaf: (
      <>
        <Button
          size="xs"
          leftIcon={<SiOverleaf />}
          onClick={overleafModal.onOpen}
        >
          Connect Overleaf
        </Button>
        <UpdateOverleafToken
          isOpen={overleafModal.isOpen}
          onClose={overleafModal.onClose}
        />
      </>
    ),
    zotero: (
      <Button
        size="xs"
        leftIcon={<SiZotero />}
        isLoading={zoteroMutation.isPending}
        onClick={() => zoteroMutation.mutate()}
      >
        Connect Zotero
      </Button>
    ),
  }
  return (
    <ChecklistCard
      title="Set up your workspace"
      steps={steps}
      actions={actions}
      // These can be done in any order and the card spans the page, so two
      // columns keep it from being a tall ribbon of mostly empty space.
      columns={2}
      onMarkDone={setFlag}
      dismissed={accountFlags.includes(DISMISSED)}
      onDismissedChange={(dismissed) => setFlag(DISMISSED, dismissed)}
    />
  )
}

export default AccountSetupCard
