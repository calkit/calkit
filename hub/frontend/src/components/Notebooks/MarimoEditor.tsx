/**
 * Edit and run a marimo notebook in the browser with marimo itself, and
 * commit what's saved there.
 */
import {
  AlertDialog,
  AlertDialogBody,
  AlertDialogContent,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogOverlay,
  Box,
  Button,
  Code,
  Kbd,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Text,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { isAxiosError } from "axios"
import mixpanel from "mixpanel-browser"
import { useEffect, useMemo, useRef, useState } from "react"

import { ProjectsService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"
import { envPackages } from "../../lib/figureScript"
import {
  getEditorUrl,
  getSavedCode,
  isMarimoNotebook,
  withScriptBlock,
} from "../../lib/marimo"
import { decodeBase64Utf8 } from "../../lib/strings"
import LoadingSpinner from "../Common/LoadingSpinner"

interface MarimoEditorProps {
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  /** Repo path of the notebook. */
  path: string
  /** The stage that runs it. */
  stage?: string | null
  /** The environment that stage runs in, whose packages are installed. */
  envName?: string
}

/**
 * The editor is a page the API serves, on its own origin, so the
 * notebook's code can't reach the web app's. The notebook goes in its URL
 * fragment, which never leaves the browser, and marimo writes what it
 * saves back there, which the page posts here to commit.
 */
const isMac = /Mac|iPhone|iPad/.test(navigator.platform)
const MarimoEditor = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  path,
  stage,
  envName,
}: MarimoEditorProps) => {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const discardDialog = useDisclosure()
  const keepEditingRef = useRef<HTMLButtonElement>(null)
  const apiUrl = String(import.meta.env.VITE_API_URL)
  // On the web app's origin, the notebook's code could act as the user
  const editorOrigin = new URL(apiUrl, window.location.href).origin
  const sameOrigin = editorOrigin === window.location.origin
  const [baseline, setBaseline] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  const notebookQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "contents", path],
    queryFn: () =>
      ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path,
      }).then((response) => response.data),
    enabled: isOpen,
    retry: false,
  })
  const environmentsQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "environments"],
    queryFn: () =>
      ProjectsService.getProjectEnvironments({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: isOpen && Boolean(envName),
  })
  // The source as committed, taken once, so a refetch after committing
  // doesn't reload the editor
  useEffect(() => {
    if (baseline !== null || !notebookQuery.data?.content) return
    setBaseline(decodeBase64Utf8(notebookQuery.data.content))
  }, [notebookQuery.data, baseline])
  // Opened once, with the environment's packages, since committing moves
  // the baseline but mustn't reload the editor
  const [opened, setOpened] = useState<{ code: string; block: string } | null>(
    null,
  )
  const envReady = !envName || !environmentsQuery.isPending
  useEffect(() => {
    if (opened || baseline === null || !envReady) return
    const env = environmentsQuery.data?.find((e) => e.name === envName) ?? null
    setOpened(withScriptBlock(baseline, envPackages(env)))
  }, [opened, baseline, envReady, environmentsQuery.data, envName])
  const editorUrl = useMemo(
    () =>
      opened
        ? getEditorUrl(apiUrl, opened.code, path.split("/").pop() || path)
        : null,
    [opened, apiUrl, path],
  )
  useEffect(() => {
    if (!opened) return
    const onMessage = (event: MessageEvent) => {
      if (
        event.origin !== editorOrigin ||
        event.source !== iframeRef.current?.contentWindow
      ) {
        return
      }
      const code = getSavedCode(event.data, opened.block)
      if (code !== null) setSaved(code)
    }
    window.addEventListener("message", onMessage)
    return () => window.removeEventListener("message", onMessage)
  }, [opened, editorOrigin])
  const dirty = saved !== null && saved !== baseline
  // The code committed is passed in, since more may be saved while it's
  // committing
  const commitMutation = useMutation({
    mutationFn: async (code: string) => {
      // Not over a change made elsewhere since the editor opened
      const current = await ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path,
      })
      if (
        current.data.content &&
        decodeBase64Utf8(current.data.content) !== baseline
      ) {
        throw new Error(`${path} changed since opened`)
      }
      const file = new File([code], path.split("/").pop() || path, {
        type: "text/x-python",
      })
      await ProjectsService.putProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path,
        "content-length": file.size,
        bodyProjectsPutProjectContents: {
          file,
          message: `Update ${path}`,
        },
      })
    },
    onSuccess: (_, code) => {
      showToast("Saved", `${path} was committed.`, "success")
      mixpanel.track("Saved notebook from marimo editor", { stage })
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName],
      })
      setBaseline(code)
    },
    onError: (err: Error) => {
      if (isAxiosError(err)) {
        handleError(err, showToast)
        return
      }
      showToast("Not committed", err.message, "error")
    },
  })
  const requestClose = () => {
    if (dirty) {
      discardDialog.onOpen()
      return
    }
    onClose()
  }
  const isNotebook = baseline === null || isMarimoNotebook(baseline)
  return (
    <Modal
      isOpen={isOpen}
      onClose={requestClose}
      size="full"
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent display="flex" flexDirection="column" h="100vh">
        <ModalHeader py={3}>
          Notebook: <Code fontSize="md">{path}</Code>
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody p={0} flex={1} display="flex" flexDirection="column">
          {notebookQuery.isError ? (
            <Text color="red.400" fontSize="sm" px={6}>
              Couldn't load notebook.
            </Text>
          ) : !isNotebook ? (
            <Text color="red.400" fontSize="sm" px={6}>
              Not a marimo notebook.
            </Text>
          ) : sameOrigin ? (
            <Text color="red.400" fontSize="sm" px={6}>
              Editor needs API on its own origin.
            </Text>
          ) : editorUrl ? (
            <Box
              as="iframe"
              ref={iframeRef}
              src={editorUrl}
              title={path}
              flex={1}
              width="100%"
              border="none"
              // Pyodide's worker needs same-origin, which is the API's
              // origin, not this app's
              sandbox="allow-scripts allow-same-origin allow-popups allow-downloads allow-modals"
            />
          ) : (
            <LoadingSpinner height="40vh" />
          )}
        </ModalBody>
        <ModalFooter gap={3} py={3}>
          <Text fontSize="xs" color="ui.dim" mr="auto">
            Save in notebook with <Kbd>{isMac ? "⌘" : "Ctrl"}</Kbd>+<Kbd>S</Kbd>{" "}
            to commit.
          </Text>
          <Button
            variant="primary"
            onClick={() => saved !== null && commitMutation.mutate(saved)}
            isLoading={commitMutation.isPending}
            isDisabled={!dirty}
            title={dirty ? undefined : "No saved changes"}
          >
            Commit
          </Button>
          <Button onClick={requestClose}>Close</Button>
        </ModalFooter>
      </ModalContent>
      <AlertDialog
        isOpen={discardDialog.isOpen}
        leastDestructiveRef={keepEditingRef}
        onClose={discardDialog.onClose}
        isCentered
        motionPreset="none"
      >
        <AlertDialogOverlay>
          <AlertDialogContent>
            <AlertDialogHeader fontSize="lg">Discard edits?</AlertDialogHeader>
            <AlertDialogBody>
              The notebook has saved edits that haven't been committed. Closing
              now drops them.
            </AlertDialogBody>
            <AlertDialogFooter gap={3}>
              <Button ref={keepEditingRef} onClick={discardDialog.onClose}>
                Keep editing
              </Button>
              <Button
                colorScheme="red"
                onClick={() => {
                  discardDialog.onClose()
                  onClose()
                }}
              >
                Discard
              </Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialogOverlay>
      </AlertDialog>
    </Modal>
  )
}

export default MarimoEditor
