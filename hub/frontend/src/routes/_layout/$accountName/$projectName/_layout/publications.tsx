import { ExternalLinkIcon } from "@chakra-ui/icons"
import {
  Badge,
  Box,
  Button,
  Code,
  Flex,
  HStack,
  Heading,
  Icon,
  Link,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Portal,
  Text,
  VStack,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Link as RouterLink,
  createFileRoute,
  useNavigate,
  useSearch,
} from "@tanstack/react-router"
import { Fragment, useEffect, useRef, useState } from "react"
import { FaCodeBranch, FaPlus, FaSync } from "react-icons/fa"
import { FiBookOpen, FiFile } from "react-icons/fi"
import { MdEdit } from "react-icons/md"
import { SiOverleaf } from "react-icons/si"
import { z } from "zod"
import Tooltip from "../../../../../components/Common/Tooltip"

import type { AxiosError } from "axios"
import type { Publication, PublicationLatexDiff } from "../../../../../client"
import { ProjectsService } from "../../../../../client"
import { ArtifactCompareModal } from "../../../../../components/Common/ArtifactCompareModal"
import CommentsPanel, {
  projectCommentToPanelComment,
} from "../../../../../components/Common/CommentsPanel"
import InputsRow, {
  type InputLink,
} from "../../../../../components/Common/InputsRow"
import LoadingSpinner from "../../../../../components/Common/LoadingSpinner"
import NoArtifactFound from "../../../../../components/Common/NoArtifactFound"
import PageMenu from "../../../../../components/Common/PageMenu"
import DocumentEditor from "../../../../../components/Publications/DocumentEditor"
import ImportOverleaf from "../../../../../components/Publications/ImportOverleaf"
import LatexEditor from "../../../../../components/Publications/LatexEditor"
import NewPublication from "../../../../../components/Publications/NewPublication"
import PdfAnnotator, {
  commentToHighlight,
  latexThreadToHighlight,
  latexThreadToPanelComments,
  useLatexComments,
  type AnnotationHighlight,
} from "../../../../../components/Publications/PdfAnnotator"
import PublicationComponents from "../../../../../components/Publications/PublicationComponents"
import PublicationView from "../../../../../components/Publications/PublicationView"
import ArtifactReleasesPanel from "../../../../../components/Releases/ArtifactReleasesPanel"
import useAuth from "../../../../../hooks/useAuth"
import useCustomToast from "../../../../../hooks/useCustomToast"
import useProject, {
  useProjectPublications,
} from "../../../../../hooks/useProject"
import type { DocumentEngine } from "../../../../../lib/documentEngine"
import { handleError } from "../../../../../lib/errors"
import { getLatexSourcePath } from "../../../../../lib/latexProject"
import { getMystSourcePath, mystEngine } from "../../../../../lib/mystProject"
import {
  classifyPublicationDeps,
  declaredInputs,
} from "../../../../../lib/provenance"
import {
  getQuartoSourcePath,
  quartoEngine,
} from "../../../../../lib/quartoProject"
import {
  getTypstSourcePath,
  typstEngine,
} from "../../../../../lib/typstProject"

const pubSearchSchema = z.object({
  path: z.string().optional(),
  compare_open: z.boolean().optional(),
  base_ref: z.string().optional(),
  compare_ref: z.string().optional(),
  compare_view: z.enum(["side-by-side", "latex-diff"]).optional(),
  editor_open: z.boolean().optional(),
  // Whether the editor is showing the comment threads in the source
  editor_comments: z.boolean().optional(),
  components_open: z.boolean().optional(),
  // Which file of unknown origin is being resolved, and how
  resolve_path: z.string().optional(),
  resolve_as: z.enum(["figure", "attest", "import"]).optional(),
  // Path of the LaTeX diff being viewed in place of the publication
  diff: z.string().optional(),
})

const getDiffLabel = (diff: PublicationLatexDiff) =>
  diff.to_ref === "HEAD"
    ? `Changes since ${diff.from_ref}`
    : `Changes from ${diff.from_ref} to ${diff.to_ref}`

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/publications",
)({
  component: Publications,
  validateSearch: (search) => pubSearchSchema.parse(search),
})

interface PubInfoProps {
  publication: Publication
  ownerName: string
  projectName: string
  gitRef?: string
  userHasWriteAccess: boolean
  onOpenCompare: () => void
}

// The document a publication is built from that the document editor can
// edit, e.g., a Quarto, Typst, or MyST one, and which kind it is. Without a stage,
// e.g., a labeled document, it's the publication's own file.
function getEditableDocument(
  publication: Publication,
): { engine: DocumentEngine; path: string } | null {
  if (!publication.calkit_stage) {
    const path = publication.path ?? ""
    if (/\.qmd$/i.test(path)) return { engine: quartoEngine, path }
    if (/\.typ$/i.test(path)) return { engine: typstEngine, path }
    if (/\.(md|markdown)$/i.test(path)) return { engine: mystEngine, path }
    return null
  }
  const quartoPath = getQuartoSourcePath(publication)
  if (quartoPath) return { engine: quartoEngine, path: quartoPath }
  const typstPath = getTypstSourcePath(publication)
  if (typstPath) return { engine: typstEngine, path: typstPath }
  const mystPath = getMystSourcePath(publication)
  return mystPath ? { engine: mystEngine, path: mystPath } : null
}

function PubInfo({
  publication,
  ownerName,
  projectName,
  gitRef,
  userHasWriteAccess,
  onOpenCompare,
}: PubInfoProps) {
  const secBgColor = useColorModeValue("ui.secondary", "ui.darkSlate")
  const showToast = useCustomToast()
  const queryClient = useQueryClient()
  // Editor open state lives in the URL (editor_open) so a session is shareable
  // and restorable by link, like the compare modal.
  const {
    editor_open: editorOpen,
    editor_comments: editorComments,
    diff: diffPath,
  } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const closeEditor = () =>
    navigate({
      search: (prev) => ({
        ...prev,
        editor_open: undefined,
        editor_comments: undefined,
      }),
    })
  const texPath = getLatexSourcePath(publication)
  const editableDoc = getEditableDocument(publication)
  // What went into the publication: its stage's concrete inputs in dvc.yaml,
  // sorted against the declared figures, plus any stage that copies files
  // into the publication's folder (e.g., a map-paths stage).
  const pipelineQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "pipeline", undefined],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: Boolean(publication.stage),
    retry: false,
  })
  const figuresQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "figures"],
    queryFn: () =>
      ProjectsService.getProjectFigures({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: Boolean(publication.stage),
    retry: false,
  })
  // The stage as declared in calkit.yaml: its inputs are what the author
  // meant, whereas dvc.yaml's deps also carry what Calkit adds for itself
  // (environment locks, the script). `from_stage_outputs` is expanded
  // through the compiled pipeline.
  const stageQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "stage", publication.stage],
    queryFn: () =>
      ProjectsService.getProjectPipelineStage({
        owner_name: ownerName,
        project_name: projectName,
        stage_name: publication.stage!,
      }).then((response) => response.data),
    enabled: Boolean(publication.stage),
    retry: false,
  })
  // Figures and references get rows of their own; everything else the
  // stage reads, and what other stages copy in, is in the components list
  const figureLinks: InputLink[] = []
  const referenceLinks: InputLink[] = []
  if (publication.stage) {
    const dvcStages = pipelineQuery.data?.dvc_stages ?? {}
    const calkitYaml = pipelineQuery.data?.calkit_yaml
    // What the author declared in calkit.yaml, with other stages' outputs
    // expanded; dvc.yaml's deps also carry environment locks and the like
    const deps = declaredInputs(stageQuery.data?.yaml, dvcStages, calkitYaml)
    const inputs = classifyPublicationDeps(deps, figuresQuery.data?.items ?? [])
    for (const { path, figure } of inputs.figures) {
      figureLinks.push(
        figure
          ? {
              key: path,
              to: "../figures",
              search: { path },
              label: figure.title || path,
              tooltipPath: figure.title ? path : undefined,
              code: !figure.title,
            }
          : {
              key: path,
              to: "../files",
              search: { path },
              label: path,
              code: true,
            },
      )
    }
    // The references tab takes the collection's path and opens it, which is
    // where someone following a bibliography link wants to land -- the file
    // viewer would show them the raw BibTeX instead.
    for (const path of inputs.references)
      referenceLinks.push({
        key: path,
        to: "../references",
        search: { path },
        label: path,
        code: true,
      })
  }

  const overleafSyncMutation = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectOverleafSync({
        owner_name: ownerName,
        project_name: projectName,
        overleafSyncPost: { path: publication.path },
      }).then((response) => response.data),
    onSuccess: (data) => {
      let message = "Synced with Overleaf."
      if (data.commits_from_overleaf > 0)
        message = `Applied ${data.commits_from_overleaf} changes from Overleaf.`
      if (data.committed_overleaf)
        message += ` Updated Overleaf to rev ${data.overleaf_commit.slice(0, 7)}.`
      if (data.committed_project)
        message += ` Updated project to rev ${data.project_commit.slice(0, 7)}.`
      if (
        !data.commits_from_overleaf &&
        !data.committed_overleaf &&
        !data.committed_project
      )
        message += " No changes made."
      showToast("Success!", message, "success")
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "publications"],
      })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })

  return (
    <Box bg={secBgColor} borderRadius="lg" p={3} h="fit-content">
      <Heading size="sm" mb={2}>
        Info
      </Heading>
      {userHasWriteAccess && texPath && editorOpen && (
        <LatexEditor
          isOpen={Boolean(editorOpen)}
          onClose={closeEditor}
          ownerName={ownerName}
          projectName={projectName}
          texPath={texPath}
          deps={publication.stage_info?.deps ?? undefined}
          stage={publication.stage}
          commentsOpen={Boolean(editorComments)}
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
      {userHasWriteAccess && editableDoc && editorOpen && (
        <DocumentEditor
          engine={editableDoc.engine}
          isOpen={Boolean(editorOpen)}
          onClose={closeEditor}
          ownerName={ownerName}
          projectName={projectName}
          docPath={editableDoc.path}
          deps={publication.stage_info?.deps ?? undefined}
          publication={publication}
          commentsOpen={Boolean(editorComments)}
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
      <Text fontSize="sm" mb={1}>
        <Text as="span" fontWeight="semibold">
          Title:
        </Text>{" "}
        <Text as="span" color="gray.500">
          {publication.title ?? ""}
        </Text>
      </Text>
      <Text fontSize="sm" mb={1}>
        <Text as="span" fontWeight="semibold">
          Description:
        </Text>{" "}
        <Text as="span" color="gray.500">
          {publication.description ?? ""}
        </Text>
      </Text>
      {publication.path && (
        <Text fontSize="sm" mb={1}>
          <Text as="span" fontWeight="semibold">
            Path:
          </Text>{" "}
          <Link
            as={RouterLink}
            to="../files"
            search={{ path: publication.path } as any}
          >
            {publication.path}
          </Link>
        </Text>
      )}
      {publication.kind && (
        <Text fontSize="sm" mb={1}>
          <Text as="span" fontWeight="semibold">
            Type:
          </Text>{" "}
          <Badge>{publication.kind}</Badge>
        </Text>
      )}
      <Text fontSize="sm" mb={1}>
        <Text as="span" fontWeight="semibold">
          Pipeline stage:
        </Text>{" "}
        {publication.stage ? (
          <Link
            as={RouterLink}
            to="../pipeline"
            search={{ stage: publication.stage } as any}
          >
            <Code fontSize="xs" cursor="pointer">
              {publication.stage}
            </Code>
          </Link>
        ) : (
          <Text as="span" color="red.500">
            Not in pipeline
          </Text>
        )}
      </Text>
      <InputsRow label="Figures" items={figureLinks} />
      <InputsRow label="References" items={referenceLinks} />
      {(publication.latex_diffs?.length ?? 0) > 0 && (
        <Box fontSize="sm" mb={1}>
          <Text as="span" fontWeight="semibold">
            Diffs:
          </Text>{" "}
          {publication.latex_diffs?.map((d, i) => (
            <Fragment key={d.path}>
              {i > 0 && ", "}
              <Link
                as={RouterLink}
                from={Route.fullPath}
                to="."
                search={((prev: any) => ({ ...prev, diff: d.path })) as any}
                fontWeight={d.path === diffPath ? "semibold" : undefined}
              >
                {getDiffLabel(d)}
              </Link>
            </Fragment>
          ))}
        </Box>
      )}
      <PublicationComponents
        ownerName={ownerName}
        projectName={projectName}
        publication={publication}
        gitRef={gitRef}
        userHasWriteAccess={userHasWriteAccess}
      />
      {publication.overleaf?.project_id && (
        <Box mt={2}>
          <Flex align="center" gap={1}>
            <Link
              isExternal
              href={`https://www.overleaf.com/project/${publication.overleaf.project_id}`}
              fontSize="sm"
            >
              <Flex align="center" gap={1}>
                <Icon as={SiOverleaf} color="green.500" />
                <Text>View on Overleaf</Text>
                <Icon as={ExternalLinkIcon} />
              </Flex>
            </Link>
            {userHasWriteAccess && (
              <Button
                size="xs"
                onClick={() => overleafSyncMutation.mutate()}
                isLoading={overleafSyncMutation.isPending}
                rightIcon={<FaSync />}
                ml={1}
              >
                Sync
              </Button>
            )}
          </Flex>
        </Box>
      )}
      <Button mt={3} size="sm" onClick={onOpenCompare}>
        <Icon as={FaCodeBranch} mr={1} />
        Browse history
      </Button>
    </Box>
  )
}

function Publications() {
  const uploadPubModal = useDisclosure()
  const labelPubModal = useDisclosure()
  const newPubTemplateModal = useDisclosure()
  const overleafImportModal = useDisclosure()
  const { accountName, projectName } = Route.useParams()
  const layoutSearch = useSearch({
    from: "/_layout/$accountName/$projectName/_layout" as any,
    strict: false,
  }) as any
  const ref: string | undefined = layoutSearch?.ref
  const secBgColor = useColorModeValue("ui.secondary", "ui.darkSlate")
  const { userHasWriteAccess } = useProject(accountName, projectName)
  const { publicationsRequest } = useProjectPublications(
    accountName,
    projectName,
    ref,
  )
  const {
    path: selectedPath,
    compare_open,
    base_ref,
    compare_ref,
    compare_view,
    diff: diffPath,
  } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const setSelectedPath = (p: string) =>
    navigate({ search: (prev) => ({ ...prev, path: p, diff: undefined }) })

  const openCompare = (pubPath: string) =>
    navigate({
      search: (prev) => ({ ...prev, path: pubPath, compare_open: true }),
    })

  const closeCompare = () =>
    navigate({
      search: (prev) => ({
        ...prev,
        compare_open: undefined,
        base_ref: undefined,
        compare_ref: undefined,
        compare_view: undefined,
      }),
    })
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const [showResolved, setShowResolved] = useState(false)
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const pdfScrollRef = useRef<(h: any) => void>(() => {})

  const selectedPub =
    publicationsRequest.data?.find((p) => p.path === selectedPath) ??
    publicationsRequest.data?.[0]

  // Landing without a path shows the first publication, so put it in the URL
  // to match: otherwise a link copied from here points at "whichever is
  // first", which is not necessarily what the sender was looking at.
  // Replaced rather than pushed, so arriving doesn't cost a back step.
  useEffect(() => {
    if (selectedPath || !selectedPub?.path) return
    navigate({
      search: (prev) => ({ ...prev, path: selectedPub.path }),
      replace: true,
    })
  }, [selectedPath, selectedPub?.path, navigate])

  // Arriving from a question's evidence (or right after committing an edit)
  // can transiently return an empty list; if we expected a specific
  // publication (path in the URL) but got none, refetch once so it appears
  // without a manual page refresh.
  const emptyRetriedRef = useRef(false)
  useEffect(() => {
    if (
      publicationsRequest.isSuccess &&
      (publicationsRequest.data?.length ?? 0) === 0 &&
      selectedPath &&
      !emptyRetriedRef.current
    ) {
      emptyRetriedRef.current = true
      publicationsRequest.refetch()
    }
  }, [
    publicationsRequest.isSuccess,
    publicationsRequest.data,
    publicationsRequest.refetch,
    selectedPath,
  ])

  const selectedDiff = selectedPub?.latex_diffs?.find(
    (d) => d.path === diffPath,
  )
  const isPdf = selectedPub?.path?.endsWith(".pdf") ?? false
  const texPath = selectedPub ? getLatexSourcePath(selectedPub) : null
  const editableDoc = selectedPub ? getEditableDocument(selectedPub) : null
  const canEditLatex = userHasWriteAccess && !!texPath
  const canEditDoc = userHasWriteAccess && !!editableDoc
  const isStale = selectedPub?.stage_status?.status === "stale"
  const toolbarAction =
    isStale || canEditLatex || canEditDoc ? (
      <HStack spacing={2}>
        {isStale && (
          <Tooltip label="This publication is out of date. Re-run the pipeline to rebuild it.">
            <Badge colorScheme="orange">Stale</Badge>
          </Tooltip>
        )}
        {canEditLatex && (
          <Button
            size="xs"
            variant="ghost"
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, editor_open: true }) })
            }
          >
            <Icon as={MdEdit} mr={1} />
            Edit LaTeX
          </Button>
        )}
        {canEditDoc && (
          <Button
            size="xs"
            variant="ghost"
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, editor_open: true }) })
            }
          >
            <Icon as={MdEdit} mr={1} />
            Edit {editableDoc?.engine.name}
          </Button>
        )}
      </HStack>
    ) : undefined

  // A PDF a latex or typst stage builds keeps its comments in its source
  const isLatexPub = ["latex", "typst"].includes(
    (selectedPub?.calkit_stage as { kind?: string } | null | undefined)?.kind ??
      "",
  )
  const latexComments = useLatexComments(
    accountName,
    projectName,
    selectedPub?.path ?? "",
    ref,
    !!selectedPub && isLatexPub,
  )
  const latexThreads = latexComments.query.data?.threads ?? []
  const commentsQuery = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "comments",
      "publication",
      selectedPub?.path ?? "",
    ],
    queryFn: () =>
      ProjectsService.getProjectComments({
        owner_name: accountName,
        project_name: projectName,
        artifact_type: "publication",
        artifact_path: selectedPub!.path,
      }).then((response) => response.data),
    enabled: !!selectedPub,
  })

  const invalidateComments = () =>
    queryClient.invalidateQueries({
      queryKey: [
        "projects",
        accountName,
        projectName,
        "comments",
        "publication",
        selectedPub?.path,
      ],
    })
  const resolvePubCommentMutation = useMutation({
    mutationFn: ({
      commentId,
      resolved,
    }: {
      commentId: string
      resolved: boolean
    }) =>
      ProjectsService.patchProjectComment({
        owner_name: accountName,
        project_name: projectName,
        comment_id: commentId,
        projectCommentPatch: { resolved },
      }).then((response) => response.data),
    onSuccess: invalidateComments,
  })
  const postCommentMutation = useMutation({
    mutationFn: (vars: { body: string; createIssue: boolean }) =>
      ProjectsService.postProjectComment({
        owner_name: accountName,
        project_name: projectName,
        projectCommentPost: {
          artifact_path: selectedPub!.path,
          artifact_type: "publication",
          comment: vars.body,
          create_github_issue: vars.createIssue,
          git_ref: ref ?? null,
        },
      }).then((response) => response.data),
    onSuccess: invalidateComments,
  })
  const replyCommentMutation = useMutation({
    mutationFn: (vars: { commentId: string; body: string }) =>
      ProjectsService.postProjectCommentReply({
        owner_name: accountName,
        project_name: projectName,
        comment_id: vars.commentId,
        commentReply: { body: vars.body },
      }).then((response) => response.data),
    onSuccess: invalidateComments,
  })

  const pdfComments = commentsQuery.data ?? []
  const pdfHighlights: AnnotationHighlight[] = [
    ...(isLatexPub ? latexThreads.map(latexThreadToHighlight) : []),
    ...pdfComments.map(commentToHighlight),
  ].filter((h): h is AnnotationHighlight => h !== null)
  // On a PDF built from source, comments kept here rather than in the source
  // are from before the source kept them, until they're moved into it
  const keptHere = new Set(pdfComments.map((c) => c.id))
  const keptHereThreads = isLatexPub
    ? pdfComments.filter((c) => !c.parent_id).length
    : 0
  const canMove = keptHereThreads > 0 && !!latexComments.query.data?.can_comment

  return (
    <>
      {publicationsRequest.isPending ? (
        <LoadingSpinner height="100vh" />
      ) : (
        <Flex height="100%" gap={0}>
          {/* Left: tree index */}
          <PageMenu>
            <Flex align="center" mb={2}>
              <Heading size="md">Publications</Heading>
              {userHasWriteAccess && (
                <>
                  <Menu>
                    <MenuButton
                      as={Button}
                      variant="primary"
                      height="25px"
                      width="9px"
                      px={1}
                      ml={2}
                    >
                      <Icon as={FaPlus} fontSize="xs" />
                    </MenuButton>
                    <Portal>
                      <MenuList zIndex="popover">
                        <MenuItem onClick={newPubTemplateModal.onOpen}>
                          Create new from template
                        </MenuItem>
                        <MenuItem onClick={overleafImportModal.onOpen}>
                          Import from Overleaf
                        </MenuItem>
                        <MenuItem onClick={uploadPubModal.onOpen}>
                          Upload
                        </MenuItem>
                        <MenuItem onClick={labelPubModal.onOpen}>
                          Label existing file
                        </MenuItem>
                      </MenuList>
                    </Portal>
                  </Menu>
                  <NewPublication
                    isOpen={newPubTemplateModal.isOpen}
                    onClose={newPubTemplateModal.onClose}
                    variant="template"
                  />
                  <ImportOverleaf
                    isOpen={overleafImportModal.isOpen}
                    onClose={overleafImportModal.onClose}
                  />
                  <NewPublication
                    isOpen={uploadPubModal.isOpen}
                    onClose={uploadPubModal.onClose}
                    variant="upload"
                  />
                  <NewPublication
                    isOpen={labelPubModal.isOpen}
                    onClose={labelPubModal.onClose}
                    variant="label"
                  />
                </>
              )}
            </Flex>
            {publicationsRequest.data?.map((pub) => {
              const isSelected = pub.path === selectedPub?.path
              return (
                <Tooltip key={pub.path} label={pub.title} placement="right">
                  <HStack
                    px={1}
                    py={0.5}
                    borderRadius="md"
                    cursor="pointer"
                    fontWeight={isSelected ? "semibold" : "normal"}
                    _hover={{ color: "blue.500" }}
                    onClick={() => setSelectedPath(pub.path)}
                    spacing={1}
                  >
                    <Icon as={FiFile} flexShrink={0} />
                    <Text fontSize="sm" noOfLines={1}>
                      {pub.title}
                    </Text>
                  </HStack>
                </Tooltip>
              )
            })}
          </PageMenu>

          {/* Center: publication viewer */}
          <Box flex={1} minW={0} mr={6} minH={0}>
            {selectedPub ? (
              <>
                {selectedDiff ? (
                  // Shown like the publication itself, but without comments,
                  // which belong to the publication's own PDF
                  <Box height="82vh" borderRadius="lg" overflow="hidden">
                    <PublicationView
                      publication={{
                        ...selectedPub,
                        path: selectedDiff.path,
                        title: getDiffLabel(selectedDiff),
                        stage: selectedDiff.stage,
                        url: selectedDiff.url,
                        content: selectedDiff.content,
                      }}
                      toolbarAction={
                        <HStack spacing={2}>
                          <Badge>{getDiffLabel(selectedDiff)}</Badge>
                          <Button
                            size="xs"
                            variant="ghost"
                            onClick={() =>
                              navigate({
                                search: (prev) => ({
                                  ...prev,
                                  diff: undefined,
                                }),
                              })
                            }
                          >
                            Close diff
                          </Button>
                        </HStack>
                      }
                    />
                  </Box>
                ) : isPdf && selectedPub.url ? (
                  <Box height="82vh">
                    <PdfAnnotator
                      url={String(selectedPub.url)}
                      ownerName={accountName}
                      projectName={projectName}
                      publicationPath={selectedPub.path}
                      gitRef={ref}
                      showResolved={showResolved}
                      externalScrollRef={pdfScrollRef}
                      toolbarAction={toolbarAction}
                      latex={isLatexPub}
                    />
                  </Box>
                ) : (
                  <Box height="82vh" borderRadius="lg" overflow="hidden">
                    <PublicationView
                      publication={selectedPub}
                      toolbarAction={toolbarAction}
                    />
                  </Box>
                )}
              </>
            ) : publicationsRequest.isFetching ? (
              // A background refetch (e.g. after arriving from a question's
              // evidence, or a just-committed edit) can briefly leave the list
              // empty; show loading rather than a false "not found" that sticks
              // until a manual refresh.
              <LoadingSpinner height="300px" />
            ) : (
              <NoArtifactFound
                icon={FiBookOpen}
                title="No publications found"
                hint="Start one from a template, or link the Overleaf project you're already writing in."
                docsUrl="https://docs.calkit.org/latex/"
              />
            )}
          </Box>

          {/* Right: info + compare + comments */}
          {selectedPub && (
            <Box w="280px" flexShrink={0} overflowY="auto">
              <VStack align="stretch" spacing={3}>
                <PubInfo
                  publication={selectedPub}
                  ownerName={accountName}
                  projectName={projectName}
                  gitRef={ref}
                  userHasWriteAccess={userHasWriteAccess}
                  onOpenCompare={() => openCompare(selectedPub.path)}
                />
                <ArtifactCompareModal
                  isOpen={Boolean(compare_open)}
                  onClose={closeCompare}
                  ownerName={accountName}
                  projectName={projectName}
                  path={selectedPub.path}
                  kind="publication"
                  initialRef={base_ref}
                  initialRef2={compare_ref}
                  initialArtifact={selectedPub}
                  compareView={compare_view}
                  onCompareViewChange={(view) =>
                    navigate({
                      search: (prev) => ({ ...prev, compare_view: view }),
                    })
                  }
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
                {selectedPub.path && (
                  <Box bg={secBgColor} borderRadius="lg" p={3}>
                    <ArtifactReleasesPanel
                      ownerName={accountName}
                      projectName={projectName}
                      path={selectedPub.path}
                      userHasWriteAccess={userHasWriteAccess}
                      kind="publication"
                    />
                  </Box>
                )}
                {canMove && (
                  <Box bg={secBgColor} borderRadius="lg" p={3}>
                    <Text fontSize="sm" mb={2}>
                      {keptHereThreads === 1
                        ? "1 comment is kept on the hub rather than in the source."
                        : `${keptHereThreads} comments are kept on the hub rather than in the source.`}
                    </Text>
                    <Button
                      size="sm"
                      variant="primary"
                      isLoading={latexComments.move.isPending}
                      onClick={() => latexComments.move.mutate()}
                    >
                      Move into the source
                    </Button>
                  </Box>
                )}
                {selectedPub && (
                  <CommentsPanel
                    key={selectedPub.path}
                    comments={[
                      ...(isLatexPub
                        ? latexThreads.flatMap(latexThreadToPanelComments)
                        : []),
                      ...pdfComments.map((c) => ({
                        ...projectCommentToPanelComment(c),
                        note: isLatexPub ? "Kept on the hub" : null,
                      })),
                    ]}
                    isLoading={
                      isLatexPub
                        ? latexComments.query.isPending
                        : commentsQuery.isPending
                    }
                    canComment={
                      isLatexPub
                        ? !!latexComments.query.data?.can_comment
                        : !!user
                    }
                    canResolve={
                      isLatexPub
                        ? !!latexComments.query.data?.can_comment
                        : !!user
                    }
                    showResolved={showResolved}
                    onShowResolvedChange={setShowResolved}
                    showCreateIssueCheckbox
                    defaultCreateIssue={!isLatexPub}
                    emptyText="Select text in the PDF or use the button below to add a comment."
                    onHighlightClick={(c) => {
                      const h = pdfHighlights.find((x) => x.dbId === c.id)
                      if (h) pdfScrollRef.current(h)
                    }}
                    onPostComment={(body, opts) =>
                      isLatexPub
                        ? latexComments.post.mutateAsync({
                            comment: body,
                            highlight: null,
                            createIssue: opts.createIssue,
                          })
                        : postCommentMutation.mutateAsync({
                            body,
                            createIssue: opts.createIssue,
                          })
                    }
                    postingComment={
                      isLatexPub
                        ? latexComments.post.isPending
                        : postCommentMutation.isPending
                    }
                    onPostReply={(parentId, body) =>
                      isLatexPub && !keptHere.has(parentId)
                        ? latexComments.reply.mutateAsync({
                            key: parentId,
                            body,
                          })
                        : replyCommentMutation.mutateAsync({
                            commentId: parentId,
                            body,
                          })
                    }
                    postingReplyForId={
                      latexComments.reply.isPending
                        ? latexComments.reply.variables?.key ?? null
                        : replyCommentMutation.isPending
                          ? replyCommentMutation.variables?.commentId ?? null
                          : null
                    }
                    onResolve={(id, resolved) =>
                      isLatexPub && !keptHere.has(id)
                        ? latexComments.resolve.mutate({ key: id, resolved })
                        : resolvePubCommentMutation.mutate({
                            commentId: id,
                            resolved,
                          })
                    }
                    resolvingId={
                      latexComments.resolve.isPending
                        ? latexComments.resolve.variables?.key ?? null
                        : resolvePubCommentMutation.isPending
                          ? resolvePubCommentMutation.variables?.commentId ??
                            null
                          : null
                    }
                  />
                )}
              </VStack>
            </Box>
          )}
        </Flex>
      )}
    </>
  )
}
