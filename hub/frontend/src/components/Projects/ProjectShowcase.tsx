import { Badge, Box, Code, HStack, IconButton, Text } from "@chakra-ui/react"
import { useNavigate } from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"
import { FiMaximize2 } from "react-icons/fi"
import { MdEdit } from "react-icons/md"

import useProject from "../../hooks/useProject"
import { getEditorKind, getSourcePath } from "../../lib/documents"
import LoadingSpinner from "../Common/LoadingSpinner"
import Markdown from "../Common/Markdown"
import Tooltip from "../Common/Tooltip"
import FigureView from "../Figures/FigureView"
import NotebookView from "../Notebooks/NotebookView"
import PublicationView from "../Publications/PublicationView"

interface ProjectShowcaseProps {
  ownerName: string
  projectName: string
  gitRef?: string
  // Whether a publication links to the Documents page, to view it there,
  // or to edit it, with write access on the live view
  docLinks?: boolean
  canEdit?: boolean
}

function ProjectShowcase({
  ownerName,
  projectName,
  gitRef,
  docLinks = false,
  canEdit = false,
}: ProjectShowcaseProps) {
  const { showcaseRequest } = useProject(ownerName, projectName, gitRef)
  const navigate = useNavigate()
  const openDocument = (path: string, edit: boolean) => {
    mixpanel.track("Opened document from showcase", {
      project: `${ownerName}/${projectName}`,
      doc_path: path,
      edit,
    })
    navigate({
      to: "/$accountName/$projectName/documents",
      params: { accountName: ownerName, projectName },
      search: {
        path,
        ...(edit ? { editor_open: true } : {}),
        ...(gitRef ? { ref: gitRef } : {}),
      },
    } as any)
  }
  return (
    <>
      {showcaseRequest.isPending ? (
        <LoadingSpinner height="100px" />
      ) : showcaseRequest.data ? (
        <>
          {showcaseRequest.data.elements.map((item, index) => {
            const sourcePath =
              "publication" in item ? getSourcePath(item.publication) : null
            const editable = canEdit && sourcePath && getEditorKind(sourcePath)
            return (
              // eslint-disable-next-line react/no-array-index-key
              <Box mt={3} key={index}>
                {"figure" in item ? (
                  <FigureView figure={item.figure} />
                ) : "publication" in item ? (
                  <Box height="600px">
                    <PublicationView
                      publication={item.publication}
                      toolbarAction={
                        item.publication.stage_status?.status === "stale" ||
                        docLinks ? (
                          <HStack spacing={2}>
                            {item.publication.stage_status?.status ===
                              "stale" && (
                              <Tooltip label="This publication is out of date. Re-run the pipeline to rebuild it.">
                                <Badge colorScheme="orange">Stale</Badge>
                              </Tooltip>
                            )}
                            {docLinks && (
                              <Tooltip label="Open in viewer">
                                <IconButton
                                  size="xs"
                                  variant="ghost"
                                  aria-label="Open in viewer"
                                  icon={<FiMaximize2 />}
                                  onClick={() =>
                                    openDocument(item.publication.path, false)
                                  }
                                />
                              </Tooltip>
                            )}
                            {docLinks && editable && (
                              <Tooltip label="Edit">
                                <IconButton
                                  size="xs"
                                  variant="ghost"
                                  aria-label="Edit"
                                  icon={<MdEdit />}
                                  onClick={() =>
                                    openDocument(item.publication.path, true)
                                  }
                                />
                              </Tooltip>
                            )}
                          </HStack>
                        ) : null
                      }
                    />
                  </Box>
                ) : "text" in item ? (
                  <Text>{item.text}</Text>
                ) : "markdown" in item ? (
                  <Markdown>{item.markdown}</Markdown>
                ) : "yaml" in item ? (
                  <Code whiteSpace="pre" width="100%" overflow="auto" p={2}>
                    {item.yaml}
                  </Code>
                ) : "notebook" in item ? (
                  <Box height="600px">
                    <NotebookView notebook={item.notebook} />
                  </Box>
                ) : (
                  ""
                )}
              </Box>
            )
          })}
        </>
      ) : (
        ""
      )}
    </>
  )
}

export default ProjectShowcase
