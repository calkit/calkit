/** The project's sidebar navigation, with less-used pages under More. */
import { ChevronDownIcon, ChevronRightIcon } from "@chakra-ui/icons"
import {
  Box,
  Collapse,
  Flex,
  Icon,
  Spinner,
  Text,
  useColorModeValue,
} from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import {
  Link,
  getRouteApi,
  useRouterState,
  useSearch,
} from "@tanstack/react-router"
import { useState } from "react"
import type { IconType } from "react-icons"
import { FaCubes } from "react-icons/fa"
import {
  FiBarChart2,
  FiBookOpen,
  FiDatabase,
  FiFolder,
  FiGitBranch,
  FiGrid,
  FiHardDrive,
  FiHome,
  FiImage,
  FiMonitor,
  FiMoreHorizontal,
  FiServer,
  FiSettings,
  FiTag,
  FiUsers,
} from "react-icons/fi"
import { IoLibraryOutline } from "react-icons/io5"
import { MdOutlineDashboard } from "react-icons/md"
import { SiJupyter } from "react-icons/si"
import { TiFlowMerge } from "react-icons/ti"
import { MachinesService, ProjectsService } from "../../client"
import useAuth from "../../hooks/useAuth"
import { isRunGoing, useProjectPipelineRuns } from "../../hooks/useProject"
import Tooltip from "./Tooltip"

export interface ProjectNavItem {
  icon: IconType
  title: string
  path: string
  // Hidden from the sidebar and command palette when logged out.
  requiresLogin?: boolean
  // Under More in the sidebar, since few people look at it
  more?: boolean
}

// The project's navigable sections, shared with the Cmd+K command palette.
export const projectNavItems: ProjectNavItem[] = [
  { icon: FiHome, title: "Project home", path: "" },
  { icon: MdOutlineDashboard, title: "Apps", path: "/apps", more: true },
  { icon: TiFlowMerge, title: "Pipeline", path: "/pipeline" },
  { icon: FaCubes, title: "Environments", path: "/environments", more: true },
  { icon: FiDatabase, title: "Datasets", path: "/datasets", more: true },
  { icon: FiImage, title: "Figures", path: "/figures" },
  { icon: FiGrid, title: "Tables", path: "/tables" },
  { icon: FiBarChart2, title: "Results", path: "/results", more: true },
  { icon: FiBookOpen, title: "Publications", path: "/publications" },
  { icon: FiMonitor, title: "Presentations", path: "/presentations" },
  { icon: SiJupyter, title: "Notebooks", path: "/notebooks", more: true },
  { icon: FiGitBranch, title: "History", path: "/history" },
  { icon: FiTag, title: "Releases", path: "/releases", more: true },
  { icon: FiHardDrive, title: "Software", path: "/software", more: true },
  {
    icon: FiUsers,
    title: "Collaborators",
    path: "/collaborators",
    requiresLogin: true,
  },
  { icon: IoLibraryOutline, title: "References", path: "/references" },
  { icon: FiFolder, title: "All files", path: "/files" },
  {
    icon: FiServer,
    title: "Workspaces",
    path: "/workspaces",
    requiresLogin: true,
  },
  {
    icon: FiSettings,
    title: "Settings",
    path: "/settings",
    requiresLogin: true,
  },
]

// Where whether More is open is remembered for this viewer
const MORE_OPEN_KEY = "sidebar-more-open"

interface SidebarItemsProps {
  onClose?: () => void
  basePath: string
}

const SidebarItems = ({ onClose, basePath }: SidebarItemsProps) => {
  const textColor = useColorModeValue("ui.main", "ui.light")
  const bgActive = useColorModeValue("#E2E8F0", "#4A5568")
  const finalItems = projectNavItems
  const { user } = useAuth()
  const routeApi = getRouteApi("/_layout/$accountName/$projectName")
  const { accountName, projectName } = routeApi.useParams()
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const layoutSearch = useSearch({
    from: "/_layout/$accountName/$projectName/_layout" as any,
    strict: false,
  }) as any
  const currentRef: string | undefined = layoutSearch?.ref
  // Colors the Workspaces icon green when one of the user's machines is
  // online with a workspace for this project, and says when the pipeline is
  // running on one. Same key as the Workspaces and pipeline pages, so they
  // share one request.
  const workspacesQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "workspaces"],
    queryFn: () =>
      MachinesService.getProjectWorkspaces({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: Boolean(user?.can_link_machines),
    retry: false,
    refetchOnWindowFocus: false,
    // As often as machines check in
    refetchInterval: 60000,
  })
  const workspacesColor = workspacesQuery.data?.some((ws) => ws.machine_online)
    ? "ui.success"
    : "default"
  // A pipeline that has run but no longer matches the code. The checklist
  // stops at "has it run at all", so this is where a project says its
  // results have drifted -- visible from any page, without reopening a
  // setup list the user has finished. Same key as the pipeline page and
  // the checklist, so the three share one request.
  const pipelineQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "pipeline", currentRef],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: accountName,
        project_name: projectName,
        ref: currentRef,
      }).then((response) => response.data),
    enabled: Boolean(user),
    retry: false,
    refetchOnWindowFocus: false,
  })
  const pipelineIsStale = pipelineQuery.data?.status === "stale"
  // Running on one of the user's machines, which says more than stale
  const runningOn = (workspacesQuery.data ?? [])
    .filter((ws) => ws.running)
    .map((ws) => ws.machine_name)
  // Whether it's running somewhere, e.g., on GitHub Actions, shared with
  // the pipeline page
  const { runsRequest } = useProjectPipelineRuns(accountName, projectName, {
    enabled: Boolean(user) && !currentRef,
  })
  const pipelineIsRunning = isRunGoing(runsRequest.data?.runs?.[0])

  // More opens by itself on one of its pages, and otherwise stays as the
  // viewer left it
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  })
  const onMorePage = finalItems.some(
    (item) => item.more && pathname.startsWith(basePath + item.path),
  )
  const [moreOpen, setMoreOpen] = useState(() => {
    try {
      return localStorage.getItem(MORE_OPEN_KEY) === "true"
    } catch {
      return false
    }
  })
  const toggleMore = () => {
    const open = !moreOpen
    setMoreOpen(open)
    try {
      localStorage.setItem(MORE_OPEN_KEY, String(open))
    } catch {
      // Not remembered, e.g., in a private window
    }
  }
  const renderItem = ({ icon, title, path, requiresLogin }: ProjectNavItem) => {
    if (requiresLogin && !user) {
      return null
    }

    // The Apps section has sub-routes (/apps/<appName>), so it should stay
    // highlighted on any of them, not just the exact /apps path.
    const isApps = path === "/apps"

    return (
      <Flex
        key={title}
        as={Link}
        to={basePath + path}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        search={currentRef ? ({ ref: currentRef } as any) : undefined}
        w="100%"
        p={2}
        activeOptions={{ exact: !isApps, includeSearch: false }}
        activeProps={{
          style: {
            background: bgActive,
            borderRadius: "12px",
          },
        }}
        color={textColor}
        onClick={onClose}
      >
        <Icon
          as={icon}
          color={title === "Workspaces" ? workspacesColor : "default"}
          alignSelf="center"
        />
        <Text ml={2}>{title}</Text>
        {title === "Pipeline" && runningOn.length ? (
          <Tooltip label={`Running on ${runningOn.join(", ")}`}>
            <Box
              ml="auto"
              mr={1}
              alignSelf="center"
              display="flex"
              role="img"
              aria-label="Pipeline is running"
            >
              <Spinner size="xs" color="blue.400" />
            </Box>
          </Tooltip>
        ) : title === "Pipeline" && pipelineIsRunning ? (
          <Tooltip label="The pipeline is running on GitHub Actions">
            <Spinner
              ml="auto"
              mr={1}
              size="xs"
              alignSelf="center"
              flexShrink={0}
              aria-label="Pipeline is running"
            />
          </Tooltip>
        ) : title === "Pipeline" && pipelineIsStale ? (
          <Tooltip label="The pipeline has changed since it was last run">
            <Box
              // Pushed to the far edge rather than trailing the label, so
              // it reads as a status on the row instead of punctuation.
              ml="auto"
              mr={1}
              boxSize={2}
              borderRadius="full"
              bg="orange.400"
              alignSelf="center"
              flexShrink={0}
              // A bare div with a label is invisible to a screen reader;
              // the role is what makes it an announceable status rather
              // than decoration.
              role="img"
              aria-label="Pipeline is out of date"
            />
          </Tooltip>
        ) : null}
      </Flex>
    )
  }
  // More goes after the project's own pages, before Workspaces and Settings
  const mainItems = finalItems.filter((item) => !item.more)
  const nMainBeforeMore = mainItems.findIndex(
    (item) => item.title === "Workspaces",
  )
  return (
    <Box>
      {mainItems.slice(0, nMainBeforeMore).map(renderItem)}
      <Flex
        as="button"
        w="100%"
        p={2}
        color={textColor}
        onClick={toggleMore}
        aria-expanded={moreOpen || onMorePage}
        disabled={onMorePage}
        cursor={onMorePage ? "default" : "pointer"}
      >
        <Icon as={FiMoreHorizontal} alignSelf="center" />
        <Text ml={2}>More</Text>
        <Icon
          as={moreOpen || onMorePage ? ChevronDownIcon : ChevronRightIcon}
          ml="auto"
          mr={1}
          alignSelf="center"
        />
      </Flex>
      <Collapse in={moreOpen || onMorePage} animateOpacity>
        <Box pl={2}>
          {finalItems.filter((item) => item.more).map(renderItem)}
        </Box>
      </Collapse>
      {mainItems.slice(nMainBeforeMore).map(renderItem)}
    </Box>
  )
}

export default SidebarItems
