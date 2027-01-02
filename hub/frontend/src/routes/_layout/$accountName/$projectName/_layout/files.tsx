import {
  Box,
  Button,
  ButtonGroup,
  Flex,
  Heading,
  Icon,
  IconButton,
  Tag,
  TagCloseButton,
  TagLabel,
  Text,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import { useEffect, useMemo, useState } from "react"
import { AiOutlinePython } from "react-icons/ai"
import { BsFiletypeYml } from "react-icons/bs"
import {
  FaDocker,
  FaHistory,
  FaList,
  FaRegFileImage,
  FaRegFolderOpen,
  FaSync,
} from "react-icons/fa"
import { FaLock, FaMarkdown, FaPlus } from "react-icons/fa6"
import { FiDatabase, FiFile, FiFolder } from "react-icons/fi"
import { SiAnaconda, SiJupyter } from "react-icons/si"
import { z } from "zod"
import LoadingSpinner from "../../../../../components/Common/LoadingSpinner"
import Tooltip from "../../../../../components/Common/Tooltip"

import { type ContentsItem, ProjectsService } from "../../../../../client"
import { ArtifactCompareModal } from "../../../../../components/Common/ArtifactCompareModal"
import PageMenu from "../../../../../components/Common/PageMenu"
import {
  DatasetTable,
  Hdf5Browser,
  getTableSearchParams,
} from "../../../../../components/Datasets/DatasetViewer"
import FigureView from "../../../../../components/Figures/FigureView"
import FileContent from "../../../../../components/Files/FileContent"
import FileEditorModal, {
  isEditableText,
} from "../../../../../components/Files/FileEditorModal"
import SelectedItemInfo, {
  type FileKind,
  inferKindFromPath,
} from "../../../../../components/Files/SelectedItemInfo"
import UploadFile from "../../../../../components/Files/UploadFile"
import NotebookRunLauncher from "../../../../../components/Notebooks/NotebookRunLauncher"
import NotebookView from "../../../../../components/Notebooks/NotebookView"
import DocumentEditor, {
  DocumentView,
} from "../../../../../components/Publications/DocumentEditor"
import LatexEditor from "../../../../../components/Publications/LatexEditor"
import { isLoggedIn } from "../../../../../hooks/useAuth"
import useProject from "../../../../../hooks/useProject"
import useRefreshProject from "../../../../../hooks/useRefreshProject"
import { mystEngine } from "../../../../../lib/mystProject"
import { quartoEngine } from "../../../../../lib/quartoProject"
import { decodeBase64Utf8 } from "../../../../../lib/strings"
import { typstEngine } from "../../../../../lib/typstProject"

const fileSearchSchema = z.object({
  path: z.string().catch(""),
  ref: z.string().optional(),
  compare_open: z.boolean().optional(),
  base_ref: z.string().optional(),
  compare_ref: z.string().optional(),
  editor_open: z.boolean().optional(),
  file_editor_open: z.boolean().optional(),
  // Whether the document editor shows its comments
  editor_comments: z.boolean().optional(),
  // For a notebook: whether the source or the executed copy is shown, and
  // whether the in-browser runner is open
  nb_view: z.enum(["source", "executed"]).optional(),
  // A table or Markdown file as its raw text, rather than rendered
  view: z.enum(["raw"]).optional(),
  // A table's search, sort ("2:desc"), and page of rows
  tq: z.string().optional(),
  tsort: z.string().optional(),
  tpage: z.number().int().min(1).optional(),
  nb_run: z.boolean().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/files",
)({
  component: Files,
  validateSearch: (search) => fileSearchSchema.parse(search),
})

function sortByTypeAndName(a: ContentsItem, b: ContentsItem) {
  if (a.type === "dir" && b.type === "dir") {
    if (a.name < b.name) {
      return -1
    }
  } else if (a.type === "dir" && b.type === "file") {
    return -1
  } else if (a.type === "file" && b.type === "file") {
    if (a.name < b.name) {
      return -1
    }
  }
  return 0
}

interface ItemProps {
  item: ContentsItem
  level?: number
  selectedPath: string
  setSelectedPath: (path: string) => void
}

// A component to render an individual item in the list of contents
// If a directory, expand to show files when clicked
// If a file, get content and display to the right in a viewer
function Item({ item, level, selectedPath, setSelectedPath }: ItemProps) {
  const bgActive = useColorModeValue("#E2E8F0", "#4A5568")
  const navigate = useNavigate({ from: Route.fullPath })
  const indent = level ? level : 0
  const [isExpanded, setIsExpanded] = useState(
    pathShouldBeExpanded(item.path, selectedPath),
  )
  const { accountName, projectName } = Route.useParams()
  const { ref } = Route.useSearch()
  const { data } = useQuery({
    queryKey: ["projects", accountName, projectName, "files", item.path, ref],
    queryFn: () =>
      ProjectsService.getProjectContents({
        owner_name: accountName,
        project_name: projectName,
        path: item.path,
        ref,
      }).then((response) => response.data),
    enabled: isExpanded,
  })

  // Determine if a given path should be expanded based on whether or not it is
  // a parent directory of the selected path
  function pathShouldBeExpanded(path: string, selectedPath: string) {
    if (path === selectedPath) {
      return true
    }
    const parentTokens = path.split("/").filter((i) => i.length)
    const childTokens = selectedPath.split("/").filter((i) => i.length)
    return parentTokens.every((t, i) => childTokens[i] === t)
  }

  // Helper function to get the appropriate icon based on item type
  const getIcon = (item: ContentsItem, isExpanded = false) => {
    if (item.calkit_object) {
      if (item.calkit_object.kind === "dataset" && item.type !== "dir") {
        return FiDatabase
      }
      if (item.calkit_object.kind === "figure") {
        return FaRegFileImage
      }
      if (item.calkit_object.kind === "references") {
        return FaList
      }
    }
    if (item.type === "dir" && !isExpanded) {
      return FiFolder
    }
    if (item.type === "dir" && isExpanded) {
      return FaRegFolderOpen
    }
    if (item.name.endsWith(".png")) {
      return FaRegFileImage
    }
    if (item.name.endsWith(".py")) {
      return AiOutlinePython
    }
    if (item.name.endsWith(".ipynb")) {
      return SiJupyter
    }
    if (item.name.endsWith(".md")) {
      return FaMarkdown
    }
    if (item.name.endsWith("yaml") || item.name === "dvc.lock") {
      return BsFiletypeYml
    }
    if (item.name === "environment.yml") {
      return SiAnaconda
    }
    if (item.name === "Dockerfile") {
      return FaDocker
    }
    return FiFile
  }

  const handleClick = () => {
    setIsExpanded(!isExpanded)
    setSelectedPath(item.path)
    navigate({
      search: (prev) => ({
        ...prev,
        path: item.path,
        // How the last file was being viewed
        view: undefined,
        tq: undefined,
        tsort: undefined,
        tpage: undefined,
      }),
    })
  }

  if (Array.isArray(data)) {
    data.sort(sortByTypeAndName)
  }

  const itemIsSelected = item.path === selectedPath

  return (
    <>
      <Tooltip label={item.path} placement="right">
        <Flex
          cursor="pointer"
          onClick={handleClick}
          ml={indent * 4}
          bg={itemIsSelected ? bgActive : ""}
          borderRadius="md"
          px="2px"
        >
          <Icon
            as={getIcon(item, isExpanded)}
            alignSelf="center"
            mr={1}
            color={item.calkit_object ? "green.500" : "default"}
          />
          <Text
            isTruncated
            noOfLines={1}
            whiteSpace="nowrap"
            overflow="hidden"
            textOverflow="ellipsis"
            display="inline-block"
            maxW="100%"
          >
            {item.name}
          </Text>
          {item.lock ? (
            <Icon
              as={FaLock}
              ml={0.1}
              color={"yellow.500"}
              alignSelf="center"
              height={"12px"}
            />
          ) : (
            ""
          )}
        </Flex>
      </Tooltip>
      {isExpanded && item.type === "dir" ? (
        <Box>
          {data?.dir_items?.map((subItem: ContentsItem) => (
            <Item
              key={subItem.name}
              item={subItem}
              level={indent + 1}
              selectedPath={selectedPath}
              setSelectedPath={setSelectedPath}
            />
          ))}
        </Box>
      ) : (
        ""
      )}
    </>
  )
}

function Files() {
  const { accountName, projectName } = Route.useParams()
  const {
    path,
    ref,
    compare_open,
    base_ref,
    compare_ref,
    editor_open,
    file_editor_open,
    editor_comments,
    nb_view,
    view,
    tq,
    tsort,
    tpage,
    nb_run,
  } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { userHasWriteAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const {
    isPending: filesPending,
    data: files,
    refetch,
    isRefetching,
  } = useQuery({
    queryKey: ["projects", accountName, projectName, "files", ref],
    queryFn: () =>
      ProjectsService.getProjectContents({
        owner_name: accountName,
        project_name: projectName,
        ref,
      }).then((response) => response.data),
  })
  const [selectedPath, setSelectedPath] = useState<string>(path)
  // Keep selectedPath in sync when the URL `path` param changes (e.g., back/forward)
  useEffect(() => {
    setSelectedPath(path)
  }, [path])
  const selectedItemQuery = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "files",
      selectedPath,
      ref,
    ],
    queryFn: () =>
      ProjectsService.getProjectContents({
        owner_name: accountName,
        project_name: projectName,
        path: selectedPath,
        ref,
      }).then((response) => response.data),
    enabled: selectedPath !== undefined,
  })
  // Pre-fetch all ancestor directories so tree expansion doesn't waterfall.
  // Using prefetchQuery (fire-and-forget) avoids extra re-renders that
  // useQueries subscriptions would cause.
  const queryClient = useQueryClient()
  useEffect(() => {
    if (!selectedPath) return
    const segments = selectedPath.split("/").slice(0, -1)
    segments.forEach((_, i, arr) => {
      const ancestorPath = arr.slice(0, i + 1).join("/")
      queryClient.prefetchQuery({
        queryKey: [
          "projects",
          accountName,
          projectName,
          "files",
          ancestorPath,
          ref,
        ],
        queryFn: () =>
          ProjectsService.getProjectContents({
            owner_name: accountName,
            project_name: projectName,
            path: ancestorPath,
            ref,
          }).then((response) => response.data),
      })
    })
  }, [selectedPath, accountName, projectName, ref])
  const fileUploadModal = useDisclosure()
  if (Array.isArray(files?.dir_items)) {
    files.dir_items.sort(sortByTypeAndName)
  }
  const refreshProject = useRefreshProject(accountName, projectName)
  // Fetching from the repo needs a login; otherwise just reload what we have
  const refresh = () => {
    if (isLoggedIn()) {
      refreshProject.mutate()
    } else {
      refetch()
      selectedItemQuery.refetch()
    }
  }

  const clearRef = () => {
    navigate({ search: (prev) => ({ ...prev, ref: undefined }) })
  }

  const openCompare = () =>
    navigate({
      search: (prev) => ({ ...prev, compare_open: true }),
    })

  const closeCompare = () =>
    navigate({
      search: (prev) => ({
        ...prev,
        compare_open: undefined,
        base_ref: undefined,
        compare_ref: undefined,
      }),
    })

  const selectedItem = selectedItemQuery.data
  const artifactKind: FileKind | undefined =
    selectedItem?.type === "file"
      ? (selectedItem.calkit_object?.kind as FileKind | undefined) ??
        inferKindFromPath(selectedItem.path)
      : undefined
  // The in-browser LaTeX editor can open a .tex source directly, or a LaTeX
  // publication (whose source we derive as <name>.tex, matching the
  // publications page). deps help load figures from outside the paper dir.
  // Only a PDF publication gets that treatment: an .html or .md one has no
  // .tex behind it, and deriving one would open the LaTeX editor on a file
  // that doesn't exist instead of editing the publication itself.
  const latexTexPath: string | undefined =
    selectedItem?.type === "file"
      ? selectedItem.path.endsWith(".tex")
        ? selectedItem.path
        : artifactKind === "publication" && selectedItem.path.endsWith(".pdf")
          ? selectedItem.path.replace(/\.pdf$/, ".tex")
          : undefined
      : undefined
  // A Quarto, Typst, or Markdown document gets its editor and preview,
  // Markdown's by MyST, which renders plain Markdown too, as on the
  // Documents page
  const documentPath: string | undefined =
    selectedItem?.type === "file" &&
    selectedItem.in_repo &&
    /\.(qmd|typ|md|markdown)$/i.test(selectedItem.path)
      ? selectedItem.path
      : undefined
  const documentEngine = !documentPath
    ? null
    : /\.typ$/i.test(documentPath)
      ? typstEngine
      : /\.qmd$/i.test(documentPath)
        ? quartoEngine
        : mystEngine
  // No pipeline deps here (that lives on the Publication object, not a file
  // listing) — the editor falls back to loading the .tex's own directory.
  const openEditor = () =>
    navigate({ search: (prev) => ({ ...prev, editor_open: true }) })
  const closeEditor = () =>
    navigate({ search: (prev) => ({ ...prev, editor_open: undefined }) })
  // Anything textual and in the repo can be edited in the app. DVC-tracked
  // files live outside Git, so committing one here wouldn't update the pointer
  // the project actually reads.
  const editableFilePath: string | undefined =
    selectedItem?.type === "file" &&
    selectedItem.in_repo &&
    isEditableText(selectedItem.path)
      ? selectedItem.path
      : undefined
  // One "Edit file" button, whichever editor it opens: a .tex source (and a
  // LaTeX publication, whose source we derive) gets the LaTeX editor with its
  // preview, everything else textual gets the plain one.
  const canEdit = Boolean(
    (latexTexPath || documentPath || editableFilePath) &&
      userHasWriteAccess &&
      !ref,
  )
  const openFileEditor = () =>
    navigate({ search: (prev) => ({ ...prev, file_editor_open: true }) })
  const closeFileEditor = () =>
    navigate({
      search: (prev) => ({
        ...prev,
        file_editor_open: undefined,
        editor_comments: undefined,
      }),
    })
  // A notebook has two faces: its source, and the executed copy the
  // pipeline produced (HTML or a notebook with outputs). The notebooks
  // endpoint knows about the second and about the stage that runs it.
  const isNotebook = Boolean(selectedPath?.toLowerCase().endsWith(".ipynb"))
  const notebooksQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "notebooks", ref],
    queryFn: () =>
      ProjectsService.getProjectNotebooks({
        owner_name: accountName,
        project_name: projectName,
        ref,
      }).then((response) => response.data),
    enabled: isNotebook,
    retry: false,
  })
  const notebook = isNotebook
    ? (notebooksQuery.data ?? []).find((nb) => nb.path === selectedPath)
    : undefined
  const hasExecuted = Boolean(notebook && (notebook.content || notebook.url))
  // Executed is the default: it's what the pipeline made, and the thing a
  // reader wants first. Source is the fallback when there isn't one.
  const nbView = nb_view ?? "executed"
  const showExecuted =
    isNotebook &&
    nbView === "executed" &&
    (notebooksQuery.isPending || hasExecuted)
  const setNbView = (view: "source" | "executed") =>
    navigate({ search: (prev) => ({ ...prev, nb_view: view }) })
  // Tabular data shows as a table, paged, searched, and sorted by the
  // server, with its raw text a toggle away for the text formats
  const suffix = selectedPath?.toLowerCase().split(".").pop() ?? ""
  const isHdf5 = suffix === "h5" || suffix === "hdf5"
  const isTabular =
    selectedItemQuery?.data?.type === "file" &&
    (["csv", "tsv", "jsonl", "ndjson", "parquet"].includes(suffix) || isHdf5)
  const hasRaw = isTabular && suffix !== "parquet" && !isHdf5
  const showTable = isTabular && (view !== "raw" || !hasRaw)
  // Markdown renders, with its source a toggle away too
  const isMarkdown = suffix === "md" || suffix === "qmd"
  // A Quarto or Typst document renders as the editor's draft does
  const renderedEngine = selectedItemQuery?.data?.in_repo
    ? suffix === "qmd"
      ? quartoEngine
      : suffix === "typ"
        ? typstEngine
        : null
    : null
  // And so does a Plotly figure, which is JSON with data and a layout
  const selectedContent = selectedItemQuery?.data?.content
  const isPlotly = useMemo(() => {
    if (suffix !== "json" || !selectedContent) return false
    try {
      const spec = JSON.parse(decodeBase64Utf8(selectedContent))
      return Boolean(spec?.data && spec?.layout)
    } catch {
      return false
    }
  }, [suffix, selectedContent])
  const setView = (next: "raw" | undefined) =>
    navigate({ search: (prev) => ({ ...prev, view: next }) })

  return (
    <>
      {filesPending || isRefetching || refreshProject.isPending ? (
        <LoadingSpinner />
      ) : (
        <Flex height={"100%"} overflowX="hidden">
          <PageMenu>
            <Flex align="center" gap={1} mb={2} wrap="wrap">
              <Heading size="md">All files</Heading>
              {userHasWriteAccess && !ref ? (
                <IconButton
                  variant="primary"
                  height="25px"
                  fontSize="sm"
                  onClick={fileUploadModal.onOpen}
                  icon={<FaPlus />}
                  aria-label="upload"
                />
              ) : null}
              <IconButton
                aria-label="refresh"
                height="25px"
                icon={<FaSync />}
                onClick={refresh}
              />
            </Flex>

            {/* Version badge when a ref is active */}
            {ref && (
              <Box mb={3}>
                <Tag size="sm" colorScheme="blue" borderRadius="full">
                  <Icon as={FaHistory} mr={1} fontSize="10px" />
                  <TagLabel fontSize="xs" maxW="120px" isTruncated>
                    {ref}
                  </TagLabel>
                  <TagCloseButton onClick={clearRef} />
                </Tag>
              </Box>
            )}
            <UploadFile
              isOpen={fileUploadModal.isOpen}
              onClose={fileUploadModal.onClose}
            />
            {Array.isArray(files?.dir_items)
              ? files.dir_items?.map((file) => (
                  <Item
                    key={file.name}
                    item={file}
                    selectedPath={selectedPath}
                    setSelectedPath={setSelectedPath}
                  />
                ))
              : ""}
          </PageMenu>
          <Flex flex={1} minW={0} gap={6} align="flex-start">
            <Box flex={1} minW={0} minH={0} overflowY="auto" overflowX="auto">
              {isNotebook && selectedItemQuery?.data ? (
                <ButtonGroup size="xs" isAttached variant="outline" mb={2}>
                  <Button
                    onClick={() => setNbView("source")}
                    isActive={
                      nbView === "source" ||
                      (!notebooksQuery.isPending && !hasExecuted)
                    }
                  >
                    Source
                  </Button>
                  <Button
                    onClick={() => setNbView("executed")}
                    isActive={nbView === "executed" && hasExecuted}
                    isDisabled={!notebooksQuery.isPending && !hasExecuted}
                    title={
                      hasExecuted
                        ? undefined
                        : "No executed copy yet; run the pipeline to make one"
                    }
                  >
                    Executed
                  </Button>
                </ButtonGroup>
              ) : null}
              {hasRaw ||
              isPlotly ||
              renderedEngine ||
              (isMarkdown && selectedContent) ? (
                <ButtonGroup size="xs" isAttached variant="outline" mb={2}>
                  <Button
                    onClick={() => setView(undefined)}
                    isActive={view !== "raw"}
                  >
                    {isTabular ? "Table" : isPlotly ? "Figure" : "Rendered"}
                  </Button>
                  <Button
                    onClick={() => setView("raw")}
                    isActive={view === "raw"}
                  >
                    Raw
                  </Button>
                </ButtonGroup>
              ) : null}
              {selectedPath !== undefined && selectedItemQuery.isPending ? (
                <LoadingSpinner />
              ) : showTable && selectedPath ? (
                <Box height="calc(100vh - 200px)">
                  {isHdf5 ? (
                    <Hdf5Browser
                      key={selectedPath}
                      ownerName={accountName}
                      projectName={projectName}
                      path={selectedPath}
                      gitRef={ref}
                    />
                  ) : (
                    <DatasetTable
                      key={selectedPath}
                      ownerName={accountName}
                      projectName={projectName}
                      dataset={{ path: selectedPath }}
                      gitRef={ref}
                      state={{ q: tq, sort: tsort, page: tpage }}
                      onStateChange={(patch) =>
                        navigate({
                          search: (prev) => ({
                            ...prev,
                            ...getTableSearchParams(patch),
                          }),
                          replace: true,
                        })
                      }
                    />
                  )}
                </Box>
              ) : isPlotly && view !== "raw" && selectedPath ? (
                <Box height="calc(100vh - 200px)">
                  <FigureView
                    figure={{
                      path: selectedPath,
                      title: selectedItemQuery.data?.name ?? selectedPath,
                      content: selectedContent,
                    }}
                    fillHeight
                  />
                </Box>
              ) : renderedEngine && view !== "raw" && selectedPath ? (
                <DocumentView
                  key={selectedPath}
                  engine={renderedEngine}
                  ownerName={accountName}
                  projectName={projectName}
                  docPath={selectedPath}
                  gitRef={ref}
                />
              ) : showExecuted ? (
                notebooksQuery.isPending || !notebook ? (
                  <LoadingSpinner />
                ) : (
                  // NotebookView fills its container, and this column has no
                  // height of its own, so give it the same height FileContent
                  // uses for its panes, less the toggle above.
                  <Box height="calc(100vh - 200px)">
                    <NotebookView notebook={notebook} />
                  </Box>
                )
              ) : selectedItemQuery?.data?.content ||
                selectedItemQuery?.data?.url ? (
                <FileContent
                  item={selectedItemQuery.data!}
                  accountName={accountName}
                  projectName={projectName}
                  gitRef={ref}
                  raw={view === "raw"}
                />
              ) : null}
            </Box>
            <Box
              w="280px"
              flexShrink={0}
              px={3}
              py={2}
              borderRadius="lg"
              bg={useColorModeValue("ui.secondary", "ui.darkSlate")}
              h="fit-content"
              overflow="hidden"
            >
              <Heading size="md" mb={2}>
                Info
              </Heading>
              {selectedPath !== undefined && selectedItemQuery.isPending ? (
                ""
              ) : (
                <>
                  {selectedItemQuery?.data && selectedPath !== undefined ? (
                    <SelectedItemInfo
                      selectedItem={selectedItemQuery.data}
                      ownerName={accountName}
                      projectName={projectName}
                      userHasWriteAccess={userHasWriteAccess}
                      onOpenCompare={openCompare}
                      gitRef={ref}
                      isPublic={projectRequest.data?.is_public}
                      onEditFile={
                        canEdit
                          ? latexTexPath || documentPath
                            ? openEditor
                            : openFileEditor
                          : undefined
                      }
                    />
                  ) : (
                    ""
                  )}
                  {isNotebook && selectedPath && userHasWriteAccess && !ref ? (
                    <NotebookRunLauncher
                      ownerName={accountName}
                      projectName={projectName}
                      path={selectedPath}
                      stage={notebook?.stage}
                      source="files-page"
                      isOpen={Boolean(nb_run)}
                      onOpenChange={(open) =>
                        navigate({
                          search: (prev) => ({
                            ...prev,
                            nb_run: open || undefined,
                          }),
                        })
                      }
                    />
                  ) : null}
                </>
              )}
            </Box>
          </Flex>
        </Flex>
      )}

      {selectedItem?.type === "file" && (
        <ArtifactCompareModal
          isOpen={Boolean(compare_open)}
          onClose={closeCompare}
          ownerName={accountName}
          projectName={projectName}
          path={selectedItem.path}
          kind={
            artifactKind === "figure" ||
            artifactKind === "publication" ||
            artifactKind === "notebook"
              ? artifactKind
              : "file"
          }
          initialRef={base_ref}
          initialRef2={compare_ref}
          onRefsChange={(r1, r2) =>
            navigate({
              search: (prev) => ({
                ...prev,
                base_ref: r1,
                compare_ref: r2,
              }),
            })
          }
        />
      )}

      {file_editor_open && editableFilePath && canEdit && (
        <FileEditorModal
          isOpen={Boolean(file_editor_open)}
          onClose={closeFileEditor}
          ownerName={accountName}
          projectName={projectName}
          path={editableFilePath}
        />
      )}

      {editor_open && latexTexPath && canEdit && (
        <LatexEditor
          isOpen={Boolean(editor_open)}
          onClose={closeEditor}
          ownerName={accountName}
          projectName={projectName}
          texPath={latexTexPath}
        />
      )}
      {editor_open && documentPath && documentEngine && canEdit && (
        <DocumentEditor
          engine={documentEngine}
          isOpen={Boolean(editor_open)}
          onClose={closeEditor}
          ownerName={accountName}
          projectName={projectName}
          docPath={documentPath}
          commentsOpen={Boolean(editor_comments)}
          onCommentsOpenChange={(open) =>
            navigate({
              search: (prev) => ({
                ...prev,
                editor_comments: open || undefined,
              }),
            })
          }
        />
      )}
    </>
  )
}
