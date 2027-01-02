import {
  ChevronDownIcon,
  ChevronUpIcon,
  ExternalLinkIcon,
} from "@chakra-ui/icons"
import {
  Badge,
  Box,
  Code,
  Container,
  Drawer,
  DrawerBody,
  DrawerCloseButton,
  DrawerContent,
  DrawerHeader,
  DrawerOverlay,
  Flex,
  Heading,
  Icon,
  IconButton,
  Input,
  Link,
  Menu,
  MenuButton,
  MenuDivider,
  MenuItem,
  MenuList,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Portal,
  Skeleton,
  Spinner,
  Text,
  VStack,
  useDisclosure,
} from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import {
  Outlet,
  Link as RouterLink,
  createFileRoute,
  notFound,
  useNavigate,
} from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"
import { useEffect, useState } from "react"
import { BsThreeDots } from "react-icons/bs"
import { FaCodeBranch, FaSync } from "react-icons/fa"
import { FaGithub, FaQuestion, FaRegClone, FaRegFileAlt } from "react-icons/fa"
import { FiCheckSquare } from "react-icons/fi"
import { LuCopyPlus } from "react-icons/lu"
import { MdEdit } from "react-icons/md"
import { SiOverleaf } from "react-icons/si"
import { z } from "zod"

import {
  type GitRef,
  type ProjectPublic,
  ProjectsService,
} from "../../../../client"
import ProjectCommandPalette from "../../../../components/Common/ProjectCommandPalette"
import Sidebar from "../../../../components/Common/Sidebar"
import CloneProject from "../../../../components/Projects/CloneProject"
import EditProject from "../../../../components/Projects/EditProject"
import HelpContent from "../../../../components/Projects/HelpContent"
import MakeProjectPublic from "../../../../components/Projects/MakeProjectPublic"
import NewProjectModal from "../../../../components/Projects/NewProjectModal"
import ProjectStatus from "../../../../components/Projects/ProjectStatus"
import ImportOverleaf from "../../../../components/Publications/ImportOverleaf"
import NewPublication from "../../../../components/Publications/NewPublication"
import useAuth from "../../../../hooks/useAuth"
import useOnboardingFlags from "../../../../hooks/useOnboarding"
import useProject from "../../../../hooks/useProject"
import useRefreshProject from "../../../../hooks/useRefreshProject"
import { isAuthenticationError } from "../../../../lib/auth"
import { DISMISSED } from "../../../../lib/onboarding"
import { safeHref } from "../../../../lib/strings"

interface CommitHistory {
  hash: string
  short_hash: string
  message: string
  author: string
  author_email: string
  timestamp: string
  committed_date: number
  parent_hashes: string[]
  summary: string
}

const layoutSearchSchema = z.object({
  ref: z.string().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout",
)({
  component: ProjectLayout,
  validateSearch: (search) => layoutSearchSchema.parse(search),
})

function SwitchVersionModal({
  isOpen,
  onClose,
  branches,
  currentRef,
  defaultBranchName,
  onSetRef,
  accountName,
  projectName,
}: {
  isOpen: boolean
  onClose: () => void
  branches: GitRef[]
  currentRef: string | undefined
  defaultBranchName: string | undefined
  onSetRef: (ref: string | undefined) => void
  accountName: string
  projectName: string
}) {
  const [query, setQuery] = useState("")

  const commitsQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "git-history-all"],
    queryFn: async () =>
      (await ProjectsService.getProjectHistory({
        owner_name: accountName,
        project_name: projectName,
        limit: 100,
      }).then((response) => response.data)) as unknown as CommitHistory[],
    enabled: isOpen,
  })

  const filteredBranches = branches.filter((r) =>
    r.name.toLowerCase().includes(query.toLowerCase()),
  )
  const filteredCommits = (commitsQuery.data ?? []).filter(
    (c: CommitHistory) =>
      c.summary.toLowerCase().includes(query.toLowerCase()) ||
      c.short_hash.toLowerCase().includes(query.toLowerCase()),
  )

  const handleSelect = (ref: string, isDefault?: boolean) => {
    onSetRef(isDefault ? undefined : ref)
    onClose()
    setQuery("")
  }

  return (
    <Modal
      isOpen={isOpen}
      onClose={() => {
        onClose()
        setQuery("")
      }}
      size="md"
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent>
        <ModalHeader>Switch version</ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={4}>
          <Input
            autoComplete="off"
            placeholder="Search branches or commits…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            mb={3}
            autoFocus
          />
          <VStack align="stretch" spacing={1} maxH="60vh" overflowY="auto">
            {filteredBranches.length > 0 && (
              <>
                <Text
                  fontSize="xs"
                  color="gray.500"
                  fontWeight="semibold"
                  px={2}
                  pt={1}
                >
                  Branches
                </Text>
                {filteredBranches.map((r) => (
                  <Box
                    key={r.name}
                    px={2}
                    py={1}
                    borderRadius="md"
                    cursor="pointer"
                    fontWeight={
                      (currentRef ?? defaultBranchName) === r.name
                        ? "semibold"
                        : "normal"
                    }
                    _hover={{ bg: "gray.100", _dark: { bg: "gray.700" } }}
                    onClick={() => handleSelect(r.name, r.is_default)}
                  >
                    <Flex align="center" gap={2}>
                      <Icon as={FaCodeBranch} fontSize="xs" color="gray.400" />
                      <Text fontSize="sm">{r.name}</Text>
                      {r.is_default && (
                        <Badge colorScheme="green" fontSize="xs">
                          default
                        </Badge>
                      )}
                    </Flex>
                  </Box>
                ))}
              </>
            )}
            {filteredCommits.length > 0 && (
              <>
                <Text
                  fontSize="xs"
                  color="gray.500"
                  fontWeight="semibold"
                  px={2}
                  pt={2}
                >
                  Commits
                </Text>
                {filteredCommits.map((c: CommitHistory) => (
                  <Box
                    key={c.hash}
                    px={2}
                    py={1}
                    borderRadius="md"
                    cursor="pointer"
                    fontWeight={
                      currentRef === c.short_hash ? "semibold" : "normal"
                    }
                    _hover={{ bg: "gray.100", _dark: { bg: "gray.700" } }}
                    onClick={() => handleSelect(c.short_hash)}
                  >
                    <Flex align="center" gap={2}>
                      <Code fontSize="xs" flexShrink={0}>
                        {c.short_hash}
                      </Code>
                      <Text fontSize="sm" noOfLines={1}>
                        {c.summary}
                      </Text>
                    </Flex>
                    <Text fontSize="xs" color="gray.500" pl={7}>
                      {new Date(c.timestamp).toLocaleDateString()}
                    </Text>
                  </Box>
                ))}
                {commitsQuery.isPending && (
                  <Flex justify="center" py={2}>
                    <Spinner size="sm" color="ui.main" />
                  </Flex>
                )}
              </>
            )}
            {filteredBranches.length === 0 &&
              filteredCommits.length === 0 &&
              !commitsQuery.isPending && (
                <Text fontSize="sm" color="gray.500" px={2}>
                  No results
                </Text>
              )}
          </VStack>
        </ModalBody>
      </ModalContent>
    </Modal>
  )
}

interface ProjectMenuProps {
  project: ProjectPublic
  userHasWriteAccess: boolean
  branches: GitRef[]
  currentRef: string | undefined
  defaultBranchName: string | undefined
  onSetRef: (ref: string | undefined) => void
  accountName: string
  projectName: string
}

function ProjectMenu({
  project,
  userHasWriteAccess,
  branches,
  currentRef,
  defaultBranchName,
  onSetRef,
  accountName,
  projectName,
}: ProjectMenuProps) {
  const { user } = useAuth()
  const navigate = useNavigate()
  // Clearing the flag is what brings the checklist back on the home page.
  const { setFlag } = useOnboardingFlags(project.id)
  const editProjectModal = useDisclosure()
  const newProjectModal = useDisclosure()
  const cloneProjectModal = useDisclosure()
  const switchVersionModal = useDisclosure()
  const newPubTemplateModal = useDisclosure()
  const overleafImportModal = useDisclosure()
  const refreshProject = useRefreshProject(accountName, projectName)
  // Codespaces gives a browser editor that can also run the pipeline; the
  // CLI signs in on its own there, so no token setup stands in the way.
  const githubRepo = project.git_repo_url?.match(
    /^https?:\/\/(?:www\.)?github\.com\/([^/]+\/[^/]+?)(?:\.git)?\/?$/,
  )?.[1]
  const codespacesUrl = githubRepo
    ? `https://codespaces.new/${githubRepo}?quickstart=1`
    : null

  return (
    <>
      <Menu>
        <MenuButton as={IconButton} icon={<BsThreeDots />} size="xs" mr={1} />
        <Portal>
          <MenuList zIndex="popover">
            <MenuItem
              icon={<MdEdit fontSize={18} />}
              onClick={editProjectModal.onOpen}
              isDisabled={!userHasWriteAccess}
            >
              Edit title or description
            </MenuItem>
            <MenuItem
              icon={<LuCopyPlus fontSize={18} />}
              onClick={newProjectModal.onOpen}
              isDisabled={!user}
            >
              Use this project as a template
            </MenuItem>
            <MenuItem
              icon={<FaRegClone fontSize={18} />}
              onClick={cloneProjectModal.onOpen}
            >
              Clone to local machine
            </MenuItem>
            {codespacesUrl ? (
              <MenuItem
                icon={<FaGithub fontSize={18} />}
                as="a"
                href={safeHref(codespacesUrl)}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open in GitHub Codespace
                <ExternalLinkIcon ml={1.5} mb={0.5} fontSize="xs" />
              </MenuItem>
            ) : null}
            <MenuDivider />
            <MenuItem
              icon={<FaRegFileAlt fontSize={16} />}
              onClick={newPubTemplateModal.onOpen}
              isDisabled={!userHasWriteAccess}
            >
              New publication from template
            </MenuItem>
            <MenuItem
              icon={<SiOverleaf fontSize={16} />}
              onClick={overleafImportModal.onOpen}
              isDisabled={!userHasWriteAccess}
            >
              Link an Overleaf publication
            </MenuItem>
            {/* The checklist hides itself once it's done or dismissed, so
                this is the way back to it. It only renders on the project
                home at the default ref, so clearing the flag alone would
                leave this doing nothing visible from anywhere else. */}
            {userHasWriteAccess ? (
              <MenuItem
                icon={<FiCheckSquare fontSize={16} />}
                onClick={() => {
                  mixpanel.track("Restored onboarding checklist", {
                    source: "project-menu",
                  })
                  setFlag(DISMISSED, false)
                  onSetRef(undefined)
                  navigate({
                    to: "/$accountName/$projectName",
                    params: { accountName, projectName },
                  })
                }}
              >
                Show setup checklist
              </MenuItem>
            ) : null}
            <MenuDivider />
            {user ? (
              <MenuItem
                icon={<FaSync fontSize={14} />}
                onClick={() => refreshProject.mutate()}
                isDisabled={refreshProject.isPending}
              >
                Refresh
              </MenuItem>
            ) : null}
            <MenuItem
              icon={<FaCodeBranch fontSize={16} />}
              onClick={switchVersionModal.onOpen}
            >
              Switch version
            </MenuItem>
          </MenuList>
        </Portal>
      </Menu>
      {userHasWriteAccess ? (
        <>
          <NewPublication
            isOpen={newPubTemplateModal.isOpen}
            onClose={newPubTemplateModal.onClose}
            variant="template"
          />
          <ImportOverleaf
            isOpen={overleafImportModal.isOpen}
            onClose={overleafImportModal.onClose}
          />
        </>
      ) : null}
      <EditProject
        project={project}
        isOpen={editProjectModal.isOpen}
        onClose={editProjectModal.onClose}
      />
      <NewProjectModal
        isOpen={newProjectModal.isOpen}
        onClose={newProjectModal.onClose}
        defaultTemplate={`${project.owner_account_name}/${project.name}`}
      />
      <CloneProject
        project={project}
        isOpen={cloneProjectModal.isOpen}
        onClose={cloneProjectModal.onClose}
      />
      <SwitchVersionModal
        isOpen={switchVersionModal.isOpen}
        onClose={switchVersionModal.onClose}
        branches={branches}
        currentRef={currentRef}
        defaultBranchName={defaultBranchName}
        onSetRef={onSetRef}
        accountName={accountName}
        projectName={projectName}
      />
    </>
  )
}

function ProjectLayout() {
  const { accountName, projectName } = Route.useParams()
  const { ref: currentRef } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { projectRequest, userHasWriteAccess } = useProject(
    accountName,
    projectName,
  )
  const isPending = projectRequest.isPending
  const error = projectRequest.error
  const project = projectRequest.data
  // A session/token 403 (an expired token that briefly slipped through) is not
  // a missing project — don't render NotFound for it; the auth layer refreshes
  // or logs out. Only a real 404 or a genuine permission denial is NotFound.
  // The status lives on the response; the message is axios's generic
  // "Request failed with status code 404", so it can't be matched on.
  const errorStatus = (error as any)?.response?.status ?? (error as any)?.status
  if (
    errorStatus === 404 ||
    (errorStatus === 403 && !isAuthenticationError(error))
  ) {
    throw notFound()
  }
  // Redirect if the URL doesn't match the stored names, e.g., in casing, or
  // since the project was renamed
  useEffect(() => {
    if (!project) return
    const canonicalOwner = project.owner_account_name
    const canonicalProject = project.name
    if (accountName !== canonicalOwner || projectName !== canonicalProject) {
      navigate({
        params: { accountName: canonicalOwner, projectName: canonicalProject },
        search: (s: any) => s,
        hash: true,
        replace: true,
      })
    }
  }, [project, accountName, projectName, navigate])
  const helpDrawer = useDisclosure()
  const refsQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "refs"],
    queryFn: () =>
      ProjectsService.searchProjectRefs({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: !isPending,
  })
  const branches = (refsQuery.data ?? []).filter(
    (r: GitRef) => r.kind === "branch",
  )
  const defaultBranch = branches.find((r: GitRef) => r.is_default)

  const setRef = (newRef: string | undefined) => {
    navigate({ search: (prev) => ({ ...prev, ref: newRef }) })
  }

  const titleSize = "lg"
  const onClickHelp = () => {
    // Record which page's help was opened (home, releases, pipeline, …) so we
    // can see which concepts users look up.
    const lastSeg = location.pathname.split("/").filter(Boolean).pop()
    const helpPage = !lastSeg || lastSeg === projectName ? "home" : lastSeg
    mixpanel.track("Clicked project help button", { page: helpPage })
    helpDrawer.onOpen()
  }
  const projectStatusModal = useDisclosure()
  const projectPublicModal = useDisclosure()
  const subprojectsMenu = useDisclosure()

  return (
    <>
      <Flex>
        <ProjectCommandPalette />
        <Sidebar basePath={`/${accountName}/${projectName}`} />
        <Container
          maxW="full"
          mx={6}
          height="calc(100vh - 64px)"
          overflow="hidden"
          display="flex"
          flexDirection="column"
          px={0}
        >
          <Container
            maxW="100%"
            alignContent="center"
            alignItems="center"
            mt={5}
            mb={4}
            display="flex"
            flexWrap="wrap"
            px={0}
            flexShrink={0}
          >
            {/* Only the title waits on the project; the page below renders
                its own placeholders in its own shape meanwhile */}
            {isPending ? (
              <Skeleton height="36px" width="40%" />
            ) : (
              <>
                <Box maxW="100%" mr={2}>
                  <Heading size={titleSize}>{project?.title}</Heading>
                </Box>
                {/* Only a superproject's calkit.yaml makes this a part of
                    it; sharing a repo with it doesn't */}
                {project?.superproject && (
                  <Box mr={2} display="flex" alignItems="center">
                    <Text fontSize="sm" lineHeight={1}>
                      Part of{" "}
                      <Link as={RouterLink} to={`/${project.superproject}`}>
                        {project.superproject}
                      </Link>
                    </Text>
                  </Box>
                )}
                {/* A project in a folder of a repo whose root project is on
                    the hub, unless that's what it's part of already */}
                {project?.repo_project &&
                  project.repo_project !== project.superproject && (
                    <Box mr={2} display="flex" alignItems="center">
                      <Text fontSize="sm" lineHeight={1}>
                        In{" "}
                        <Link as={RouterLink} to={`/${project.repo_project}`}>
                          {project.repo_project}
                        </Link>
                      </Text>
                    </Box>
                  )}
                {currentRef && currentRef !== defaultBranch?.name && (
                  <Box mr={2} display="flex" alignItems="center">
                    <Code
                      fontSize="xs"
                      cursor="pointer"
                      title="Click to reset to default branch"
                      onClick={() => setRef(undefined)}
                      px={2}
                      py={0.5}
                      borderRadius="md"
                      colorScheme="orange"
                    >
                      {currentRef} ✕
                    </Code>
                  </Box>
                )}
                {/* Public/private badge */}
                <Box mr={2} display="flex" alignItems="center">
                  <Badge
                    color={project?.is_public ? "green.500" : "yellow.500"}
                    onClick={() => {
                      !project?.is_public ? projectPublicModal.onOpen() : null
                    }}
                    cursor={!project?.is_public ? "pointer" : "default"}
                  >
                    {project?.is_public ? "Public" : "Private"}
                  </Badge>
                  {project && !project?.is_public ? (
                    <MakeProjectPublic
                      project={project}
                      isOpen={projectPublicModal.isOpen}
                      onClose={projectPublicModal.onClose}
                    />
                  ) : (
                    ""
                  )}
                </Box>
                {/* Status badge */}
                <Box mr={2} display="flex" alignItems="center">
                  <Link display="flex">
                    <Badge
                      color={
                        project?.status === "in-progress"
                          ? "green.500"
                          : project?.status === "completed"
                            ? "blue.500"
                            : "gray.500"
                      }
                      onClick={projectStatusModal.onOpen}
                    >
                      {project?.status
                        ? project.status.replaceAll("-", " ")
                        : "no status"}
                    </Badge>
                  </Link>
                  {project ? (
                    <ProjectStatus
                      project={project}
                      isOpen={projectStatusModal.isOpen}
                      onClose={projectStatusModal.onClose}
                    />
                  ) : (
                    ""
                  )}
                </Box>
                {/* Subprojects, in a menu of links to their pages */}
                {project?.subprojects?.length ? (
                  <Box mr={2} display="flex" alignItems="center">
                    <Menu
                      isOpen={subprojectsMenu.isOpen}
                      onOpen={subprojectsMenu.onOpen}
                      onClose={subprojectsMenu.onClose}
                    >
                      <MenuButton
                        as={Badge}
                        color="purple.400"
                        cursor="pointer"
                      >
                        <Flex alignItems="center" gap={1}>
                          {project.subprojects.length}{" "}
                          {project.subprojects.length === 1
                            ? "subproject"
                            : "subprojects"}
                          {subprojectsMenu.isOpen ? (
                            <ChevronUpIcon />
                          ) : (
                            <ChevronDownIcon />
                          )}
                        </Flex>
                      </MenuButton>
                      <Portal>
                        <MenuList maxW="lg" zIndex="dropdown">
                          {/* "as" before "key": after it, the router plugin's
                              code splitting renames "as" to "project" */}
                          {project.subprojects.map((sub) => (
                            <MenuItem
                              as={RouterLink}
                              key={sub.project}
                              to={`/${sub.project}`}
                            >
                              <Box minW={0}>
                                <Text fontSize="sm">{sub.title}</Text>
                                {sub.description ? (
                                  <Text
                                    fontSize="xs"
                                    color="gray.500"
                                    noOfLines={2}
                                  >
                                    {sub.description}
                                  </Text>
                                ) : null}
                              </Box>
                            </MenuItem>
                          ))}
                        </MenuList>
                      </Portal>
                    </Menu>
                  </Box>
                ) : null}
                {/* GitHub link, to the project's folder when it's in one */}
                {project?.git_repo_url ? (
                  <Box mr={2} display="flex" alignItems="center">
                    <Link
                      href={safeHref(
                        project.path
                          ? `${project.git_repo_url}/tree/HEAD/${project.path}`
                          : project.git_repo_url,
                      )}
                      isExternal
                    >
                      <Flex alignItems="center" gap={1}>
                        <Icon as={FaGithub} />
                        <Icon as={ExternalLinkIcon} boxSize={3} />
                      </Flex>
                    </Link>
                  </Box>
                ) : (
                  ""
                )}
                <Box mr={2} display="flex" alignItems="center">
                  <Flex>
                    {project ? (
                      <ProjectMenu
                        project={project}
                        userHasWriteAccess={userHasWriteAccess}
                        branches={branches}
                        currentRef={currentRef}
                        defaultBranchName={defaultBranch?.name}
                        onSetRef={setRef}
                        accountName={accountName}
                        projectName={projectName}
                      />
                    ) : (
                      ""
                    )}
                    <IconButton
                      isRound
                      aria-label="Open help"
                      size={"xs"}
                      onClick={onClickHelp}
                      icon={<FaQuestion />}
                    />
                  </Flex>
                </Box>
                <Box>
                  {project?.description ? (
                    <Text fontSize="small">→ {project.description}</Text>
                  ) : (
                    ""
                  )}
                </Box>
              </>
            )}
          </Container>
          <Box flex={1} overflowY="auto" minH={0}>
            <Outlet />
          </Box>
        </Container>
        <Drawer
          isOpen={helpDrawer.isOpen}
          onClose={helpDrawer.onClose}
          placement="right"
          size="sm"
        >
          <DrawerOverlay />
          <DrawerContent>
            <DrawerCloseButton />
            <DrawerHeader>Help</DrawerHeader>
            <DrawerBody>
              <HelpContent userHasWriteAccess={userHasWriteAccess} />
            </DrawerBody>
          </DrawerContent>
        </Drawer>
      </Flex>
    </>
  )
}
