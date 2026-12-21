import { ExternalLinkIcon } from "@chakra-ui/icons"
import {
  Box,
  Flex,
  FormControl,
  FormLabel,
  Heading,
  Icon,
  IconButton,
  Link,
  SkeletonText,
  Spacer,
  Switch,
  Table,
  Tbody,
  Td,
  Text,
  Th,
  Thead,
  Tr,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import {
  Link as RouterLink,
  createFileRoute,
  useSearch,
} from "@tanstack/react-router"
import { useEffect, useRef, useState } from "react"
import { FaPlus } from "react-icons/fa"
import { MdEdit } from "react-icons/md"
import { z } from "zod"

import { ProjectsService, ReleasesService } from "../../../../../client"
import Markdown from "../../../../../components/Common/Markdown"
import FileEditorModal from "../../../../../components/Files/FileEditorModal"
import ProjectChecklist from "../../../../../components/Onboarding/ProjectChecklist"
import CreateQuestion from "../../../../../components/Projects/CreateQuestion"
import ProjectShowcase from "../../../../../components/Projects/ProjectShowcase"
import QuestionStatusLetters from "../../../../../components/Projects/QuestionStatus"
import RecentChanges from "../../../../../components/Projects/RecentChanges"
import TodoModal from "../../../../../components/Projects/TodoModal"
import Todos from "../../../../../components/Projects/Todos"
import LatexEditor from "../../../../../components/Publications/LatexEditor"
import NewRelease from "../../../../../components/Releases/NewRelease"
import useProject, {
  useProjectQuestions,
  useProjectReadme,
} from "../../../../../hooks/useProject"
import {
  formatReleaseDate,
  releaseLocation,
  releasePagePath,
} from "../../../../../lib/releases"
import {
  decodeBase64Utf8,
  removeLeadingHeading,
} from "../../../../../lib/strings"

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/",
)({
  component: Project,
  validateSearch: (search) =>
    z
      .object({
        // Whole-project "New release" modal open state, so a link reopens it.
        new_release: z.boolean().optional(),
        // Questions have their own URLs; these are kept so links made before
        // they did still land on the right one, and are forwarded on arrival.
        edit_question: z.number().optional(),
        question: z.number().optional(),
        evidence: z.number().optional(),
        // LaTeX editor open state (from a showcase publication), so a link
        // reopens it. editor_tex is the .tex source path.
        editor_open: z.boolean().optional(),
        editor_tex: z.string().optional(),
        // Path of the file open in the text editor (README.md or
        // calkit.yaml from the cards here), so a refresh keeps it open.
        edit_file: z.string().optional(),
        // The to-do open from the list here, with what's shown over it,
        // e.g., a figure, and the comment a document opens on
        todo: z.coerce.number().optional(),
        show: z.string().optional(),
        show_as: z.string().optional(),
        comment: z.string().optional(),
      })
      .parse(search),
})

function ProjectView() {
  const secBgColor = useColorModeValue("ui.secondary", "ui.darkSlate")
  const { accountName, projectName } = Route.useParams()
  const layoutSearch = useSearch({
    from: "/_layout/$accountName/$projectName/_layout" as any,
    strict: false,
  }) as any
  const ref: string | undefined = layoutSearch?.ref
  const [showClosedTodos, setShowClosedTodos] = useState(false)
  const [checklistSettled, setChecklistSettled] = useState(false)
  const { projectRequest, userHasWriteAccess, showcaseRequest } = useProject(
    accountName,
    projectName,
    ref,
  )
  // The home page shows the top of the list; the To-dos page has it all.
  // GitHub issues are among them, for the project's writers.
  const HOME_TODOS_LIMIT = 5
  const todosStatus = showClosedTodos ? "all" : "open"
  const todosRequest = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "todos",
      { status: todosStatus },
    ],
    queryFn: () =>
      ProjectsService.getProjectTodos({
        owner_name: accountName,
        project_name: projectName,
        status: todosStatus,
      }).then((response) => response.data),
  })
  const topTodos = (todosRequest.data ?? []).slice(0, HOME_TODOS_LIMIT)
  const { readmeRequest } = useProjectReadme(accountName, projectName, ref)
  const { questionsRequest } = useProjectQuestions(
    accountName,
    projectName,
    ref,
  )
  // Shares its cache with the History page's Releases tab (same query key), so
  // creating a release refreshes both.
  const releasesRequest = useQuery({
    queryKey: ["projects", accountName, projectName, "releases", undefined],
    queryFn: () =>
      ReleasesService.getProjectReleases({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
  })
  // Newest first (ISO dates sort lexically); show only the latest few on the
  // home page and link to the full list on the History page.
  const HOME_RELEASES_LIMIT = 5
  const sortedReleases = [...(releasesRequest.data ?? [])].sort((a, b) =>
    (b.date ?? "").localeCompare(a.date ?? ""),
  )
  const topReleases = sortedReleases.slice(0, HOME_RELEASES_LIMIT)
  const removeTitle = (txt: any) => removeLeadingHeading(String(txt))
  const onClosedTodosSwitch = (e: any) => {
    setShowClosedTodos(e.target.checked)
  }
  const newTodoModal = useDisclosure()
  const newQuestionModal = useDisclosure()
  // New release modal open state lives in the URL so a link can reopen it.
  const navigate = Route.useNavigate()
  const {
    new_release: newReleaseOpen,
    edit_question: editQuestionNumber,
    question: openQuestionNumber,
    evidence: openEvidenceIndex,
    editor_open: editorOpen,
    editor_tex: editorTexPath,
    edit_file: editFile,
  } = Route.useSearch()
  const setEditFile = (path?: string) =>
    navigate({ search: (prev) => ({ ...prev, edit_file: path }) })
  // The editor open state (which .tex) lives in the URL, from links made
  // before the showcase opened documents on the Documents page
  const latexDepsRef = useRef<string[] | null | undefined>(undefined)
  const closeLatexEditor = () =>
    navigate({
      search: (prev) => ({
        ...prev,
        editor_open: undefined,
        editor_tex: undefined,
      }),
    })
  const setNewReleaseOpen = (open: boolean) =>
    navigate({
      search: (prev) => ({ ...prev, new_release: open || undefined }),
    })
  const questions = questionsRequest.data ?? []
  // A question has its own URL now. Links made before it did -- a comment
  // notification, a bookmark -- arrive here with the number in the query,
  // so send them on rather than dropping them.
  const legacyQuestion = openQuestionNumber ?? editQuestionNumber
  useEffect(() => {
    if (legacyQuestion === undefined) {
      return
    }
    navigate({
      to: "/$accountName/$projectName/questions/$questionNumber",
      params: {
        accountName,
        projectName,
        questionNumber: String(legacyQuestion),
      },
      search: {
        evidence: openEvidenceIndex,
        edit: editQuestionNumber !== undefined || undefined,
      },
      replace: true,
    })
  }, [
    legacyQuestion,
    editQuestionNumber,
    openEvidenceIndex,
    accountName,
    projectName,
    navigate,
  ])

  const checklistProject =
    userHasWriteAccess && !ref ? projectRequest.data : undefined
  return (
    <>
      <Flex mt={1}>
        <Box width="65%" mr={8}>
          {/* What's left to set up, until it's done or dismissed */}
          {checklistProject ? (
            <ProjectChecklist
              accountName={accountName}
              projectName={projectName}
              projectId={checklistProject.id}
              onSettledChange={setChecklistSettled}
            />
          ) : null}
          {/* Each of these sits above the next, so hold them all until all
              have landed rather than shoving the README down mid-read; the
              project says whether there's a checklist to wait for */}
          {projectRequest.isPending ||
          (checklistProject && !checklistSettled) ||
          showcaseRequest.isPending ||
          readmeRequest.isPending ? (
            <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
              <SkeletonText noOfLines={12} spacing={3} skeletonHeight="14px" />
            </Box>
          ) : (
            <>
              {/* Showcase, only once there's one to show, so a project
                  without one doesn't open on an empty card */}
              {showcaseRequest.data?.elements.length ? (
                <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
                  <Flex alignItems="center">
                    <Heading size="md">Showcase</Heading>
                    {userHasWriteAccess && !ref ? (
                      <IconButton
                        aria-label="Edit calkit.yaml"
                        height="25px"
                        width="28px"
                        ml={1.5}
                        icon={<MdEdit />}
                        size={"xs"}
                        onClick={() => setEditFile("calkit.yaml")}
                      />
                    ) : (
                      ""
                    )}
                  </Flex>
                  <ProjectShowcase
                    ownerName={accountName}
                    projectName={projectName}
                    gitRef={ref}
                    docLinks
                    canEdit={userHasWriteAccess && !ref}
                  />
                </Box>
              ) : null}
              {/* README */}
              <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
                <Flex alignItems="center">
                  <Heading size="md">README</Heading>
                  {userHasWriteAccess && !ref ? (
                    <IconButton
                      aria-label="Edit README"
                      height="25px"
                      width="28px"
                      ml={1.5}
                      icon={<MdEdit />}
                      size={"xs"}
                      onClick={() =>
                        // With preview and comments, like any document
                        navigate({
                          to: "/$accountName/$projectName/documents",
                          params: { accountName, projectName },
                          search: { path: "README.md", editor_open: true },
                        } as any)
                      }
                    />
                  ) : (
                    ""
                  )}
                </Flex>
                {readmeRequest.data ? (
                  <Markdown repo={{ accountName, projectName, ref }}>
                    {removeTitle(
                      decodeBase64Utf8(String(readmeRequest?.data?.content)),
                    )}
                  </Markdown>
                ) : (
                  ""
                )}
              </Box>
            </>
          )}
        </Box>
        <Box width={"35%"}>
          {/* Questions  */}
          <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
            <Flex>
              <Heading size="md" mb={2}>
                <Link
                  as={RouterLink}
                  to={`/${accountName}/${projectName}/questions`}
                  // eslint-disable-next-line @typescript-eslint/no-explicit-any
                  search={{ ref } as any}
                >
                  Questions
                </Link>
              </Heading>
              {userHasWriteAccess ? (
                <>
                  <IconButton
                    aria-label="Add question"
                    height="25px"
                    width="28px"
                    ml={1.5}
                    icon={<FaPlus />}
                    size={"xs"}
                    onClick={newQuestionModal.onOpen}
                  />
                  <CreateQuestion
                    isOpen={newQuestionModal.isOpen}
                    onClose={newQuestionModal.onClose}
                  />
                </>
              ) : (
                ""
              )}
            </Flex>
            {questionsRequest.isPending ? (
              <SkeletonText noOfLines={3} spacing={2} skeletonHeight="14px" />
            ) : questions.length ? (
              <Box>
                {questions.map((question) => {
                  return (
                    // The whole row opens the question, mark included, since
                    // the answer and its evidence are the point of listing it
                    // -- editing included, which is why there's no edit
                    // button here.
                    <Flex
                      key={question.id}
                      as="button"
                      type="button"
                      role="group"
                      align="center"
                      w="100%"
                      textAlign="left"
                      py={1}
                      // A <button> doesn't get one on its own, and this one
                      // reads as a link to the question.
                      cursor="pointer"
                      sx={{ "& p": { my: 0 } }}
                      onClick={() =>
                        navigate({
                          to: "/$accountName/$projectName/questions/$questionNumber",
                          params: {
                            accountName,
                            projectName,
                            questionNumber: String(question.number),
                          },
                          // Keeps the ref being browsed; drops what was only
                          // ever here to forward an old link.
                          search: (prev) => ({
                            ...prev,
                            question: undefined,
                            evidence: undefined,
                            edit_question: undefined,
                          }),
                        })
                      }
                    >
                      <Box
                        minW={0}
                        flex="1"
                        _groupHover={{ textDecoration: "underline" }}
                      >
                        <Markdown>
                          {`${question.number}. ${question.question}`}
                        </Markdown>
                      </Box>
                      <QuestionStatusLetters question={question} ml={2} />
                    </Flex>
                  )
                })}
              </Box>
            ) : (
              <Text fontSize="sm" color="gray.500">
                No research questions defined yet.
              </Text>
            )}
          </Box>
          {/* To-dos */}
          <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
            <Flex width="full" alignItems="center" mb={2}>
              <Box>
                <Flex>
                  <Heading size="md">To-do</Heading>
                  {userHasWriteAccess ? (
                    <>
                      <IconButton
                        aria-label="New to-do"
                        height="25px"
                        width="28px"
                        ml={1.5}
                        icon={<FaPlus />}
                        size={"xs"}
                        onClick={newTodoModal.onOpen}
                      />
                      {newTodoModal.isOpen && (
                        <TodoModal
                          isOpen
                          onClose={newTodoModal.onClose}
                          ownerName={accountName}
                          projectName={projectName}
                          isPublic={Boolean(projectRequest.data?.is_public)}
                        />
                      )}
                    </>
                  ) : (
                    ""
                  )}
                </Flex>
              </Box>
              <Spacer />
              <Box>
                <FormControl display="flex" alignItems="center">
                  <FormLabel htmlFor="show-closed" mb="0">
                    Show closed
                  </FormLabel>
                  <Switch
                    id="show-closed"
                    isChecked={showClosedTodos}
                    onChange={onClosedTodosSwitch}
                  />
                </FormControl>
              </Box>
            </Flex>
            {todosRequest.isPending ? (
              <SkeletonText noOfLines={3} spacing={2} skeletonHeight="14px" />
            ) : (
              <>
                <Todos
                  todos={topTodos}
                  isLoading={false}
                  checklist
                  emptyText="Nothing to do"
                />
                {(todosRequest.data?.length ?? 0) > 0 ? (
                  <Link
                    as={RouterLink}
                    to={`/${accountName}/${projectName}/todos` as any}
                    fontSize="sm"
                    display="inline-block"
                    mt={2}
                  >
                    See all
                  </Link>
                ) : null}
              </>
            )}
          </Box>
          {/* What moved since the last visit: pushes from the CLI, a
              collaborator's commits, an Overleaf sync */}
          {!ref ? (
            <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
              <RecentChanges
                accountName={accountName}
                projectName={projectName}
              />
            </Box>
          ) : null}
          {/* Releases */}
          <Box py={4} px={6} mb={4} borderRadius="lg" bg={secBgColor}>
            <Flex>
              <Heading size="md" mb={2}>
                <Link
                  as={RouterLink}
                  to={`/${accountName}/${projectName}/releases`}
                >
                  Releases
                </Link>
              </Heading>
              {userHasWriteAccess ? (
                <>
                  <IconButton
                    aria-label="Add release"
                    height="25px"
                    width="28px"
                    ml={1.5}
                    icon={<FaPlus />}
                    size={"xs"}
                    onClick={() => setNewReleaseOpen(true)}
                  />
                  <NewRelease
                    isOpen={Boolean(newReleaseOpen)}
                    onClose={() => setNewReleaseOpen(false)}
                    ownerName={accountName}
                    projectName={projectName}
                    kind="project"
                  />
                </>
              ) : (
                ""
              )}
            </Flex>
            {releasesRequest.isPending ? (
              <SkeletonText noOfLines={3} spacing={2} skeletonHeight="14px" />
            ) : releasesRequest.isError ? (
              <Text fontSize="sm" color="red.500">
                Failed to load releases.
              </Text>
            ) : topReleases.length > 0 ? (
              <>
                <Table size="sm" variant="simple">
                  <Thead>
                    <Tr>
                      <Th px={2}>Name</Th>
                      <Th px={2}>Path</Th>
                      <Th px={2}>Date</Th>
                      <Th px={2}>Location</Th>
                    </Tr>
                  </Thead>
                  <Tbody>
                    {topReleases.map((release) => {
                      const dest = releaseLocation(release)
                      const pathLabel = release.path || "."
                      return (
                        <Tr key={`${release.source}-${release.name}`}>
                          <Td px={2}>
                            <Link
                              as={RouterLink}
                              to={
                                releasePagePath(
                                  accountName,
                                  projectName,
                                  release.name,
                                ) as any
                              }
                              color="blue.500"
                            >
                              {release.name}
                            </Link>
                          </Td>
                          <Td px={2} fontSize="sm">
                            <Link
                              as={RouterLink}
                              to={
                                releasePagePath(
                                  accountName,
                                  projectName,
                                  release.name,
                                ) as any
                              }
                              color="blue.500"
                            >
                              {pathLabel}
                            </Link>
                          </Td>
                          <Td px={2} fontSize="sm" color="gray.500">
                            {formatReleaseDate(release.date)}
                          </Td>
                          <Td px={2} fontSize="sm">
                            {dest.href ? (
                              <Link
                                href={dest.href}
                                isExternal
                                color="blue.500"
                                display="inline-flex"
                                alignItems="center"
                                gap={1}
                                aria-label={`Open ${dest.label}`}
                              >
                                {dest.label}
                                <Icon as={ExternalLinkIcon} />
                              </Link>
                            ) : (
                              <Text as="span" color="gray.500">
                                {dest.label}
                              </Text>
                            )}
                          </Td>
                        </Tr>
                      )
                    })}
                  </Tbody>
                </Table>
                {sortedReleases.length > topReleases.length ? (
                  <Link
                    as={RouterLink}
                    to={`/${accountName}/${projectName}/releases`}
                    fontSize="sm"
                  >
                    View all {sortedReleases.length} releases →
                  </Link>
                ) : (
                  ""
                )}
              </>
            ) : (
              <Text fontSize="sm" color="gray.500">
                No releases yet.
              </Text>
            )}
          </Box>
        </Box>
      </Flex>
      {editorOpen && editorTexPath && userHasWriteAccess && !ref && (
        <LatexEditor
          isOpen={Boolean(editorOpen)}
          onClose={closeLatexEditor}
          ownerName={accountName}
          projectName={projectName}
          texPath={editorTexPath}
          deps={latexDepsRef.current}
        />
      )}
      {editFile && userHasWriteAccess && !ref ? (
        <FileEditorModal
          isOpen
          onClose={() => setEditFile(undefined)}
          ownerName={accountName}
          projectName={projectName}
          path={editFile}
        />
      ) : null}
    </>
  )
}

function Project() {
  return <ProjectView />
}
