import {
  Container,
  Heading,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Tabs,
} from "@chakra-ui/react"
import { useQueryClient } from "@tanstack/react-query"
import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router"
import { useState } from "react"
import { z } from "zod"

import type { UserPublic } from "../../client"
import Appearance from "../../components/UserSettings/Appearance"
import ChangePassword from "../../components/UserSettings/ChangePassword"
import ConnectedAccounts from "../../components/UserSettings/ConnectedAccounts"
import DeleteAccount from "../../components/UserSettings/DeleteAccount"
import Machines from "../../components/UserSettings/Machines"
import OnboardingChecklists from "../../components/UserSettings/OnboardingChecklists"
import Privacy from "../../components/UserSettings/Privacy"
import Subscription from "../../components/UserSettings/Subscription"
import UserInformation from "../../components/UserSettings/UserInformation"
import UserTokens from "../../components/UserSettings/UserTokens"
import { isLoggedIn } from "../../hooks/useAuth"
import { setPostLoginRedirect } from "../../lib/auth"
import { pageWidthNoSidebar } from "../../lib/layout"

const tabsConfig = [
  { title: "My profile", component: UserInformation, slug: "profile" },
  {
    title: "Connected accounts",
    component: ConnectedAccounts,
    slug: "connected-accounts",
  },
  { title: "Subscription", component: Subscription, slug: "subscription" },
  { title: "Password", component: ChangePassword, slug: "password" },
  { title: "Appearance", component: Appearance, slug: "appearance" },
  { title: "Privacy", component: Privacy, slug: "privacy" },
  { title: "Setup", component: OnboardingChecklists, slug: "setup" },
  { title: "Tokens", component: UserTokens, slug: "tokens" },
  { title: "Machines", component: Machines, slug: "machines" },
  { title: "Danger zone", component: DeleteAccount, slug: "delete-account" },
]

// `verify` opens the email verification code form on the profile tab, and
// `verify_2fa` the one that comes before setting up two-factor
// authentication, so a reload or a shared link lands on the same step.
// They're kept apart so only one code form is ever on the page.
// `connect=google` starts connecting Google Drive, and `select_google`
// opens Google's file picker on a file, connecting Google Drive first if it
// isn't, for the CLI to link to.
const tabSearchSchema = z.object({
  tab: z.string().catch(""),
  verify: z.boolean().optional().catch(undefined),
  verify_2fa: z.boolean().optional().catch(undefined),
  connect: z.enum(["google"]).optional().catch(undefined),
  // A Google file to select in Google's picker, so Calkit can open it
  select_google: z.string().optional().catch(undefined),
  // A connected account being disconnected, e.g., "huggingface"
  disconnect: z.string().optional().catch(undefined),
  // S3 keys being added, or replaced, by connection name
  add_s3_keys: z.boolean().optional().catch(undefined),
  s3_connection: z.string().optional().catch(undefined),
})

export const Route = createFileRoute("/_layout/settings")({
  component: UserSettings,
  validateSearch: (search) => tabSearchSchema.parse(search),
  beforeLoad: async ({ location }) => {
    if (!isLoggedIn()) {
      // Back here after signing in, e.g., to a link the CLI opened to
      // connect an account or select a Google file
      setPostLoginRedirect(location.href)
      throw redirect({
        to: "/login",
      })
    }
  },
})

function UserSettings() {
  const queryClient = useQueryClient()
  const currentUser = queryClient.getQueryData<UserPublic>(["currentUser"])
  const finalTabs = tabsConfig.filter(
    (t) =>
      !(t.slug === "delete-account" && currentUser?.is_superuser) &&
      !(t.slug === "machines" && !currentUser?.can_link_machines),
  )
  const { tab } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  // The setup tab used to be called "checklists"; old links still land on it.
  const requestedTab = tab === "checklists" ? "setup" : tab
  let initialTabIndex = 0
  if (requestedTab) {
    finalTabs.forEach((tabDef, index) => {
      if (requestedTab === tabDef.slug) {
        initialTabIndex = index
      }
    })
  }
  const [activeTabIndex, setActiveTabIndex] = useState(initialTabIndex)
  const handleTabChange = (index: number) => {
    setActiveTabIndex(index)
    navigate({ search: { tab: finalTabs[index].slug } })
  }

  return (
    <Container maxW={pageWidthNoSidebar}>
      <Heading size="lg" textAlign={{ base: "center", md: "left" }} py={12}>
        Settings
      </Heading>
      <Tabs
        variant="enclosed"
        index={activeTabIndex}
        onChange={handleTabChange}
      >
        <TabList>
          {finalTabs.map((tab, index) => (
            <Tab key={index}>{tab.title}</Tab>
          ))}
        </TabList>
        <TabPanels>
          {finalTabs.map((tab, index) => (
            <TabPanel key={index}>
              <tab.component />
            </TabPanel>
          ))}
        </TabPanels>
      </Tabs>
    </Container>
  )
}
