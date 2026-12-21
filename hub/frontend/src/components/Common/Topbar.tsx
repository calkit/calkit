/**
 * The hub's header: where to go, search, creating, help, notifications,
 * and the user menu.
 */
import { ChevronDownIcon, CloseIcon, HamburgerIcon } from "@chakra-ui/icons"
import {
  Badge,
  Box,
  Button,
  Flex,
  HStack,
  Icon,
  IconButton,
  Image,
  Link,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Stack,
  Text,
  useBreakpointValue,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { Link as RouterLink, useNavigate } from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"
import { useEffect } from "react"
import { FaGithub, FaPlus } from "react-icons/fa"
import { FiBookOpen, FiHelpCircle } from "react-icons/fi"

import { useQuery } from "@tanstack/react-query"

import { MiscService, ProjectsService } from "../../client"
import useAuth from "../../hooks/useAuth"
import NewOrg from "../Orgs/NewOrg"
import NewProjectModal from "../Projects/NewProjectModal"
import GlobalSearch from "./GlobalSearch"
import HelpFeedback from "./HelpFeedback"
import NotificationBell from "./NotificationBell"
import UserMenu from "./UserMenu"

interface NavItem {
  label: string
  to?: string
  href?: string
  // Only for someone signed in, e.g., their own machines
  signedIn?: boolean
}

// What connects documents to calculations and collaborators comes first,
// and the rest is under More, as are main links that don't fit
const NAV_LINKS: NavItem[] = [
  { label: "Projects", to: "/projects" },
  { label: "Collaboration", to: "/collaboration", signedIn: true },
  { label: "Workspaces", to: "/workspaces", signedIn: true },
]
const MORE_LINKS: NavItem[] = [
  { label: "Orgs", to: "/orgs" },
  { label: "Datasets", to: "/datasets" },
]
// "Docs" leaves the app entirely rather than going to a page that only
// links onward to the documentation site, which is where that content is
// actually maintained.
const DOCS_URL = "https://docs.calkit.org"

/**
 * Which hub this is, next to the repo it's built from.
 *
 * Self-hosted instances make "which Calkit is this" a real question, and
 * the answer belongs where the project it comes from is already named.
 * Nothing is shown until the hub answers, since a version that renders as
 * a gap and then appears would shift the toolbar under the cursor.
 */
const HubVersion = () => {
  const { data } = useQuery({
    queryKey: ["hub-version"],
    queryFn: () => MiscService.getHubVersion().then((res) => res.data),
    // It cannot change without a deployment, which serves a new page
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  })
  const version = data?.version
  if (!version || version === "unknown") {
    return null
  }
  return (
    <Text fontSize="xs" color="gray.500" title="Hub version">
      hub/v{version}
    </Text>
  )
}

const NavLink = ({
  label,
  to,
  href,
  count,
}: { label: string; to?: string; href?: string; count?: number }) => {
  const hoverBg = useColorModeValue("gray.200", "gray.700")
  const linkProps = href
    ? { as: "a" as const, href, target: "_blank", rel: "noopener noreferrer" }
    : { as: RouterLink, to }
  return (
    <Box
      {...(linkProps as any)}
      px={2}
      py={1}
      rounded={"md"}
      _hover={{ textDecoration: "none", bg: hoverBg }}
    >
      {label}
      {Boolean(count) && (
        <Badge ml={1} colorScheme="purple" borderRadius="full">
          {count}
        </Badge>
      )}
    </Box>
  )
}

export default function Topbar() {
  const { isOpen, onOpen, onClose } = useDisclosure()
  const secBgColor = useColorModeValue("ui.secondary", "ui.darkSlate")
  const { user } = useAuth()
  // Opened in place rather than by navigating, so the page behind it stays.
  // Also reopened with ?newProject=1 after a trip out to connect GitHub.
  const newProjectModal = useDisclosure()
  const newOrgModal = useDisclosure()
  const helpModal = useDisclosure()
  // Reopen whichever creation modal sent the user off to connect GitHub,
  // and drop the marker so a refresh doesn't reopen it again
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const toReopen = params.get("newProject")
      ? newProjectModal
      : params.get("newOrg")
        ? newOrgModal
        : null
    if (toReopen) {
      params.delete("newProject")
      params.delete("newOrg")
      const query = params.toString()
      window.history.replaceState(
        {},
        "",
        window.location.pathname + (query ? `?${query}` : ""),
      )
      toReopen.onOpen()
    }
  }, [])
  // Requests waiting on the user, counted beside Collaboration
  const requestsQuery = useQuery({
    queryKey: ["user", "collab-requests", { sent: false, done: false }],
    queryFn: () =>
      ProjectsService.getUserCollabRequests({
        sent: false,
        status: "active",
      }).then((response) => response.data),
    enabled: Boolean(user),
  })
  // And others' suggestions and comments waiting on their review, counted
  // without asking GitHub about each
  const reviewsQuery = useQuery({
    queryKey: ["user", "change-sets", "to-review", "count"],
    queryFn: () =>
      ProjectsService.getUserChangeSetsToReview({ refresh: false }).then(
        (response) => response.data,
      ),
    enabled: Boolean(user),
    staleTime: 5 * 60 * 1000,
  })
  const commentsQuery = useQuery({
    queryKey: ["user", "pending-comments", "to-review"],
    queryFn: () =>
      ProjectsService.getUserPendingCommentsToReview().then(
        (response) => response.data,
      ),
    enabled: Boolean(user),
    staleTime: 5 * 60 * 1000,
  })
  const nPending =
    (requestsQuery.data ?? []).filter((r) => r.status === "pending").length +
    (reviewsQuery.data ?? []).length +
    (commentsQuery.data ?? []).length
  const getCount = (link: NavItem) =>
    link.to === "/collaboration" ? nPending : undefined
  const renderLinks = (items: NavItem[]) =>
    items.map(({ signedIn, ...link }) => (
      <NavLink key={link.label} {...link} count={getCount(link)} />
    ))
  // As the header narrows, main links move under More, last first
  const mainLinks = NAV_LINKS.filter((link) => user || !link.signedIn)
  const nInline =
    useBreakpointValue({ base: 0, md: 0, lg: 1, xl: mainLinks.length }) ??
    mainLinks.length
  // New org goes under More too, below the width it fits at
  const newOrgInMore = useBreakpointValue({ base: true, "2xl": false }) ?? false
  const moreLinks = [...mainLinks.slice(nInline), ...MORE_LINKS]
  const nMorePending = moreLinks.reduce(
    (n, link) => n + (getCount(link) ?? 0),
    0,
  )
  const navigate = useNavigate()
  const goToLoginWithRedirect = () => {
    const href =
      typeof window !== "undefined"
        ? `${window.location.pathname}${window.location.search}${window.location.hash}`
        : "/"
    localStorage.setItem("post_login_redirect", href)
    navigate({ to: "/login" })
  }

  return (
    <>
      <Box
        bg={secBgColor}
        px={4}
        position={"sticky"}
        top={0}
        h={16}
        zIndex={1000}
      >
        <Flex h={16} alignItems={"center"} justifyContent={"space-between"}>
          <IconButton
            size={"md"}
            icon={isOpen ? <CloseIcon /> : <HamburgerIcon />}
            aria-label={"Open Menu"}
            display={{ md: "none" }}
            onClick={isOpen ? onClose : onOpen}
          />
          <HStack spacing={8} alignItems={"center"}>
            <Box px={{ base: 2, lg: 8 }} flexShrink={0}>
              <Link as={RouterLink} to="/">
                <Image
                  width={"80px"}
                  src="/assets/images/calkit.svg"
                  alt="Calkit logo"
                />
              </Link>
            </Box>
            <HStack
              as={"nav"}
              spacing={4}
              flexShrink={0}
              display={{ base: "none", md: "flex" }}
            >
              {renderLinks(mainLinks.slice(0, nInline))}
              <Menu>
                <MenuButton
                  as={Button}
                  variant="ghost"
                  fontWeight="normal"
                  size="sm"
                  px={2}
                  rightIcon={<ChevronDownIcon />}
                >
                  More
                  {Boolean(nMorePending) && (
                    <Badge ml={1} colorScheme="purple" borderRadius="full">
                      {nMorePending}
                    </Badge>
                  )}
                </MenuButton>
                <MenuList>
                  {moreLinks.map((link) => (
                    <MenuItem
                      key={link.label}
                      onClick={() => navigate({ to: link.to })}
                    >
                      {link.label}
                      {Boolean(getCount(link)) && (
                        <Badge ml={1} colorScheme="purple" borderRadius="full">
                          {getCount(link)}
                        </Badge>
                      )}
                    </MenuItem>
                  ))}
                  {user && newOrgInMore && (
                    <MenuItem onClick={newOrgModal.onOpen}>New org</MenuItem>
                  )}
                </MenuList>
              </Menu>
            </HStack>
          </HStack>
          <Flex alignItems={"center"} gap={2}>
            {/* Phones only get what can't wait: creating, signing in, and
                the user menu. Everything else lives in the drawer or the
                repo link. */}
            <Box display={{ base: "none", md: "block" }}>
              <GlobalSearch />
            </Box>
            {user ? (
              <>
                <Button
                  aria-label="new-org"
                  size="sm"
                  display={{ base: "none", "2xl": "inline-flex" }}
                  onClick={newOrgModal.onOpen}
                >
                  <Icon as={FaPlus} mr={1} />
                  New org
                </Button>
                <NewOrg
                  onClose={newOrgModal.onClose}
                  isOpen={newOrgModal.isOpen}
                />
                <Button
                  aria-label="new-project"
                  size="sm"
                  onClick={newProjectModal.onOpen}
                >
                  <Icon as={FaPlus} mr={1} />
                  New project
                </Button>
                <Button
                  aria-label="help"
                  size="sm"
                  display={{ base: "none", md: "inline-flex" }}
                  onClick={() => {
                    mixpanel.track("Opened help and feedback", {
                      source: "topbar",
                    })
                    helpModal.onOpen()
                  }}
                  title="Help"
                >
                  <Icon as={FiHelpCircle} />
                  <Box
                    as="span"
                    ml={2}
                    display={{ base: "none", "2xl": "inline" }}
                  >
                    Help
                  </Box>
                </Button>
                <HelpFeedback
                  isOpen={helpModal.isOpen}
                  onClose={helpModal.onClose}
                />
              </>
            ) : null}
            <Button
              as="a"
              href={DOCS_URL}
              target="_blank"
              rel="noopener noreferrer"
              size="sm"
              display={{ base: "none", md: "inline-flex" }}
              aria-label="Docs"
              title="Docs"
            >
              <Icon as={FiBookOpen} />
              <Box as="span" ml={2} display={{ base: "none", "2xl": "inline" }}>
                Docs
              </Box>
            </Button>
            <NewProjectModal
              onClose={newProjectModal.onClose}
              isOpen={newProjectModal.isOpen}
            />
            {/* The repo, with which hub this is beneath it */}
            <HStack spacing={1.5} display={{ base: "none", md: "flex" }}>
              <Link
                isExternal
                href="https://github.com/calkit/calkit"
                aria-label="View GitHub repo."
                display="flex"
              >
                <Icon as={FaGithub} fontSize="lg" />
              </Link>
              <Stack
                spacing={0}
                align="flex-start"
                lineHeight="short"
                whiteSpace="nowrap"
                display={{ base: "none", "2xl": "flex" }}
              >
                <Link
                  isExternal
                  href="https://github.com/calkit/calkit"
                  fontSize="xs"
                >
                  calkit/calkit
                </Link>
                <HubVersion />
              </Stack>
            </HStack>
            {user && <NotificationBell />}
            {user ? (
              <UserMenu />
            ) : (
              <>
                <Button
                  as={RouterLink}
                  to="/signup"
                  variant="primary"
                  size="sm"
                  onClick={() =>
                    mixpanel.track("Clicked sign up", { source: "topbar" })
                  }
                >
                  Sign up
                </Button>
                <Button
                  as={RouterLink}
                  to="/login"
                  variant="outline"
                  size="sm"
                  onClick={(event: React.MouseEvent) => {
                    event.preventDefault()
                    goToLoginWithRedirect()
                  }}
                >
                  Sign in
                </Button>
              </>
            )}
          </Flex>
        </Flex>
        {isOpen ? (
          <Box pb={4} display={{ md: "none" }}>
            <Stack as={"nav"} spacing={4}>
              {renderLinks([
                ...mainLinks,
                ...MORE_LINKS,
                { label: "Docs", href: DOCS_URL },
              ])}
            </Stack>
          </Box>
        ) : null}
      </Box>
    </>
  )
}
