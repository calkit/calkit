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
import { useEffect, useState } from "react"
import type { IconType } from "react-icons"
import { FaCubes } from "react-icons/fa"
import {
  FiBarChart2,
  FiBookOpen,
  FiCheckSquare,
  FiDatabase,
  FiFileText,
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
import useProject, {
  isRunGoing,
  useProjectPipelineRuns,
} from "../../hooks/useProject"
import Tooltip from "./Tooltip"

export interface ProjectNavItem {
  icon: IconType
  title: string
  path: string
  // Hidden from the sidebar and command palette when logged out.
  requiresLogin?: boolean
  // Hidden from those who only have access because the project is public
  requiresMembership?: boolean
  // Under More in the sidebar, since few people look at it
  more?: boolean
  // Indented under the item above, being a view of it, e.g., Publications
  // under Documents
  nested?: boolean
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
  { icon: FiFileText, title: "Documents", path: "/documents" },
  {
    icon: FiBookOpen,
    title: "Publications",
    path: "/publications",
    nested: true,
  },
  {
    icon: FiMonitor,
    title: "Presentations",
    path: "/presentations",
    nested: true,
  },
  { icon: SiJupyter, title: "Notebooks", path: "/notebooks", more: true },
  { icon: IoLibraryOutline, title: "References", path: "/references" },
  { icon: FiGitBranch, title: "History", path: "/history" },
  { icon: FiCheckSquare, title: "To-do", path: "/todo" },
  {
    icon: FiUsers,
    title: "Collaborators",
    path: "/collaborators",
    requiresMembership: true,
    more: true,
  },
  { icon: FiTag, title: "Releases", path: "/releases", more: true },
  { icon: FiHardDrive, title: "Software", path: "/software", more: true },
  { icon: FiFolder, title: "All files", path: "/files" },
  {
    icon: FiServer,
    title: "Workspaces",
    path: "/workspaces",
    requiresLogin: true,
    more: true,
  },
  {
    icon: FiSettings,
    title: "Settings",
    path: "/settings",
    requiresLogin: true,
    more: true,
  },
]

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
  const { projectRequest } = useProject(accountName, projectName, currentRef)
  const isMember = Boolean(projectRequest.data?.current_user_is_member)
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

  // More is open on one of its pages and closed elsewhere, following
  // navigation, and can be toggled either way
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  })
  const onMorePage = finalItems.some(
    (item) => item.more && pathname.startsWith(basePath + item.path),
  )
  const [moreOpen, setMoreOpen] = useState(onMorePage)
  useEffect(() => {
    setMoreOpen(onMorePage)
  }, [onMorePage])
  const lineColor = useColorModeValue("gray.300", "gray.600")
  const renderItem = (
    {
      icon,
      title,
      path,
      requiresLogin,
      requiresMembership,
      nested,
    }: ProjectNavItem,
    index: number,
    items: ProjectNavItem[],
  ) => {
    if ((requiresLogin && !user) || (requiresMembership && !isMember)) {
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
        pl={nested ? 7 : 2}
        position={nested ? "relative" : undefined}
        // A nested item hangs off a thin line down from the one above, like
        // a leaf on a branch
        _before={
          nested
            ? {
                content: '""',
                position: "absolute",
                left: "15px",
                top: 0,
                bottom: items[index + 1]?.nested ? 0 : "50%",
                borderLeftWidth: "1px",
                borderLeftStyle: "solid",
                borderColor: lineColor,
              }
            : undefined
        }
        _after={
          nested
            ? {
                content: '""',
                position: "absolute",
                left: "15px",
                top: "50%",
                width: "8px",
                borderTopWidth: "1px",
                borderTopStyle: "solid",
                borderColor: lineColor,
              }
            : undefined
        }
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
  return (
    <Box>
      {finalItems.filter((item) => !item.more).map(renderItem)}
      <Flex
        as="button"
        w="100%"
        p={2}
        color={textColor}
        onClick={() => setMoreOpen(!moreOpen)}
        aria-expanded={moreOpen}
      >
        <Icon as={FiMoreHorizontal} alignSelf="center" />
        <Text ml={2}>More</Text>
        <Icon
          as={moreOpen ? ChevronDownIcon : ChevronRightIcon}
          ml="auto"
          mr={1}
          alignSelf="center"
        />
      </Flex>
      <Collapse in={moreOpen} animateOpacity>
        <Box pl={2}>
          {finalItems.filter((item) => item.more).map(renderItem)}
        </Box>
      </Collapse>
    </Box>
  )
}

export default SidebarItems
