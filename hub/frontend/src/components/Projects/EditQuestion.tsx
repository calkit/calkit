import {
  Box,
  Button,
  Code,
  Flex,
  FormControl,
  FormErrorMessage,
  FormLabel,
  IconButton,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Select,
  Text,
  Textarea,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { getRouteApi } from "@tanstack/react-router"
import { useEffect } from "react"
import { type SubmitHandler, useFieldArray, useForm } from "react-hook-form"
import { FaPlus, FaTrash } from "react-icons/fa"

import type { AxiosError } from "axios"
import {
  ProjectsService,
  type QuestionEvidencePost,
  type QuestionPublic,
} from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import {
  useProjectFigures,
  useProjectPublications,
  useProjectResults,
  useProjectTables,
} from "../../hooks/useProject"
import { handleError } from "../../lib/errors"
import { submitOnCmdEnter } from "../../lib/keyboard"
import DeleteAlert from "../Common/DeleteAlert"
import { parseLines } from "./QuestionStatus"

interface EditQuestionProps {
  question: QuestionPublic | null
  isOpen: boolean
  onClose: () => void
  // Git ref currently being browsed, so figure/result options come from the
  // same snapshot the question does.
  gitRef?: string
  // Where to go once the question is deleted; defaults to closing
  onDeleted?: () => void
}

interface EvidenceRow {
  // Combined "kind:path" so a single dropdown can pick figure or result.
  selection: string
  key: string
  explanation: string
  // Not editable here: evidence can name the ref it was written against,
  // and the form rewrites the whole list, so a row that carries one has to
  // hand it back or saving an unrelated edit would quietly drop it.
  gitRef?: string
  // Carried back for the same reason: a template names its value, and a
  // citation of a publication or document points at a section of it.
  name?: string
  section?: string
  label?: string
  // A result's named values, which the form doesn't edit but must keep,
  // and the file they're keys into, since they mean nothing in another
  values?: Record<string, string>
  valuesPath?: string
  // A plain file is typed in rather than picked, so its path is its own field
  filePath?: string
  lines?: string
}

interface EditQuestionForm {
  question: string
  hypothesis: string
  approach: string
  rationale: string
  answer: string
  evidence: EvidenceRow[]
}

const rowToSelection = (kind: string, path: string) => `${kind}:${path}`

// A plain file has no kind on the wire; its path is typed, not selected
const FILE_SELECTION = rowToSelection("file", "")

const parseSelection = (selection: string) => {
  const idx = selection.indexOf(":")
  if (idx < 0) {
    return null
  }
  return {
    kind: selection.slice(0, idx) as
      | "figure"
      | "result"
      | "value"
      | "table"
      | "publication"
      | "document"
      | "file",
    path: selection.slice(idx + 1),
  }
}

const EditQuestion = ({
  question,
  isOpen,
  onClose,
  gitRef,
  onDeleted,
}: EditQuestionProps) => {
  const deleteDisclosure = useDisclosure()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const routeApi = getRouteApi("/_layout/$accountName/$projectName")
  const { accountName, projectName } = routeApi.useParams()
  // These four feed the evidence picker and are only needed once the modal is
  // showing. The modal itself stays mounted while closed, so without the gate
  // every project home page load pays for them, including for visitors who
  // can't edit a question at all. Figures and publications are the two most
  // expensive reads the API has.
  const { figuresRequest } = useProjectFigures(
    accountName,
    projectName,
    gitRef,
    isOpen,
  )
  const { resultsRequest } = useProjectResults(
    accountName,
    projectName,
    gitRef,
    isOpen,
  )
  const { publicationsRequest } = useProjectPublications(
    accountName,
    projectName,
    gitRef,
    isOpen,
  )
  // Metadata only: the dropdown needs paths, not the rows themselves.
  const { tablesRequest } = useProjectTables(
    accountName,
    projectName,
    gitRef,
    false,
    isOpen,
  )
  const {
    register,
    control,
    handleSubmit,
    reset,
    watch,
    formState: { errors, isSubmitting },
  } = useForm<EditQuestionForm>({
    mode: "onBlur",
    defaultValues: {
      question: "",
      hypothesis: "",
      approach: "",
      rationale: "",
      answer: "",
      evidence: [],
    },
  })
  const { fields, append, remove } = useFieldArray({
    control,
    name: "evidence",
  })
  // Prefill from the selected question whenever it changes.
  useEffect(() => {
    if (!question) {
      return
    }
    reset({
      question: question.question,
      hypothesis: question.hypothesis ?? "",
      approach: question.approach ?? "",
      rationale: question.rationale ?? "",
      answer: question.answer ?? "",
      evidence: (question.evidence ?? []).map((ev) => ({
        selection:
          ev.kind == null ? FILE_SELECTION : rowToSelection(ev.kind, ev.path),
        filePath: ev.kind == null ? ev.path : undefined,
        lines: ev.lines ?? undefined,
        key: ev.key ?? "",
        explanation: ev.explanation ?? "",
        gitRef: ev.git_ref ?? undefined,
        name: ev.name ?? undefined,
        section: ev.section ?? undefined,
        label: ev.label ?? undefined,
        values: ev.values
          ? Object.fromEntries(ev.values.map((v) => [v.name, v.key]))
          : undefined,
        valuesPath: ev.values ? ev.path : undefined,
      })),
    })
  }, [question, reset])
  const mutation = useMutation({
    mutationFn: (data: EditQuestionForm) =>
      ProjectsService.putProjectQuestion({
        owner_name: accountName,
        project_name: projectName,
        number: Number(question?.number),
        questionPut: {
          question: data.question,
          hypothesis: data.hypothesis,
          approach: data.approach,
          rationale: data.rationale,
          answer: data.answer,
          evidence: data.evidence.flatMap((row): QuestionEvidencePost[] => {
            const parsed = parseSelection(row.selection)
            if (!parsed) {
              return []
            }
            if (parsed.kind === "file") {
              return row.filePath?.trim()
                ? [
                    {
                      kind: null,
                      path: row.filePath.trim(),
                      lines: row.lines?.trim() ? row.lines.trim() : undefined,
                      explanation: row.explanation
                        ? row.explanation
                        : undefined,
                      git_ref: row.gitRef ? row.gitRef : undefined,
                    },
                  ]
                : []
            }
            return [
              {
                kind: parsed.kind,
                path: parsed.path,
                key:
                  (parsed.kind === "result" || parsed.kind === "value") &&
                  row.key
                    ? row.key
                    : undefined,
                name: row.name ? row.name : undefined,
                values:
                  parsed.kind === "result" &&
                  row.values &&
                  parsed.path === row.valuesPath
                    ? row.values
                    : undefined,
                section: row.section ? row.section : undefined,
                label: row.label ? row.label : undefined,
                explanation: row.explanation ? row.explanation : undefined,
                git_ref: row.gitRef ? row.gitRef : undefined,
              },
            ]
          }),
        },
      }).then((response) => response.data),
    onSuccess: () => {
      showToast("Success!", "Question updated.", "success")
      onClose()
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
    },
    onSettled: () => {
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "questions"],
      })
    },
  })
  const onSubmit: SubmitHandler<EditQuestionForm> = (data) => {
    if (!question) {
      return
    }
    mutation.mutate(data)
  }
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      size={{ base: "sm", md: "lg" }}
      isCentered
      // The evidence list grows without limit, so this form outgrows the
      // viewport. Centered, that leaves it with nothing to scroll: the
      // content runs off both ends and the page behind is locked. Scrolling
      // inside keeps the header and the save button where they are and
      // gives the body the overflow.
      scrollBehavior="inside"
      // This opens on top of the question's own modal, which already holds
      // the page still. A second scroll lock takes the scrollbar away and
      // puts it back, shifting everything underneath for a frame -- keeping
      // the gap is what stops that.
      preserveScrollBarGap
      // No fade. The overlay's fade is a Web Animation whose final value is
      // committed to the element a frame after the animation ends, and the
      // form's own first render lands in exactly that gap -- so the page
      // paints one frame undimmed before the overlay settles, which reads
      // as a flash. Nothing to animate, nothing to race.
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent
        as="form"
        onSubmit={handleSubmit(onSubmit)}
        onKeyDown={submitOnCmdEnter(handleSubmit(onSubmit))}
      >
        <ModalHeader>Edit question</ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={6}>
          <FormControl isRequired isInvalid={!!errors.question} mb={4}>
            <FormLabel htmlFor="question">Question</FormLabel>
            <Textarea
              id="question"
              {...register("question", { required: "Question is required" })}
            />
            {errors.question ? (
              <FormErrorMessage>{errors.question.message}</FormErrorMessage>
            ) : null}
          </FormControl>
          <FormControl mb={4}>
            <FormLabel htmlFor="hypothesis">Hypothesis</FormLabel>
            <Textarea
              id="hypothesis"
              {...register("hypothesis")}
              placeholder="What you expect the answer to be"
            />
          </FormControl>
          <FormControl mb={4}>
            <FormLabel htmlFor="approach">Approach</FormLabel>
            <Textarea
              id="approach"
              {...register("approach")}
              placeholder="How the question is answered, in one sentence"
            />
          </FormControl>
          <FormControl mb={4}>
            <FormLabel htmlFor="rationale">Rationale</FormLabel>
            <Textarea
              id="rationale"
              {...register("rationale")}
              placeholder="Why this approach over the alternatives, citing their results"
            />
          </FormControl>
          <FormControl mb={4}>
            <FormLabel htmlFor="answer">Answer</FormLabel>
            <Textarea
              id="answer"
              {...register("answer")}
              placeholder="What the project found"
            />
          </FormControl>
          <FormControl>
            <Flex align="center" mb={2}>
              <FormLabel mb={0}>Evidence</FormLabel>
              <IconButton
                aria-label="Add evidence"
                icon={<FaPlus />}
                size="xs"
                ml={-1.5}
                onClick={() =>
                  append({ selection: "", key: "", explanation: "" })
                }
              />
            </Flex>
            {fields.length === 0 ? (
              <Text fontSize="sm" color="gray.500">
                No evidence linked yet.
              </Text>
            ) : null}
            {fields.map((field, index) => {
              const selection = watch(`evidence.${index}.selection`) || ""
              const parsed = parseSelection(selection)
              const rowValues =
                parsed?.path === watch(`evidence.${index}.valuesPath`)
                  ? watch(`evidence.${index}.values`)
                  : undefined
              const figures = figuresRequest.data ?? []
              const results = resultsRequest.data ?? []
              const publications = publicationsRequest.data ?? []
              const tables = tablesRequest.data ?? []
              // Always keep the current selection as an available option, even
              // if it isn't in the fetched lists (still loading, or the file
              // was renamed/removed), so the dropdown never blanks out.
              const selectionInList =
                parsed?.kind === "file" ||
                (parsed?.kind === "figure" &&
                  figures.some((f) => f.path === parsed.path)) ||
                (parsed?.kind === "result" &&
                  results.some((r) => r.path === parsed.path)) ||
                (parsed?.kind === "table" &&
                  tables.some((t) => t.path === parsed.path)) ||
                (parsed?.kind === "publication" &&
                  publications.some((p) => p.path === parsed.path))
              return (
                <Box
                  key={field.id}
                  borderWidth={1}
                  borderRadius="md"
                  p={3}
                  mb={2}
                >
                  {/* Registered so the ref this row was written against
                      survives a save; there is nothing to edit here. */}
                  <input
                    type="hidden"
                    {...register(`evidence.${index}.gitRef`)}
                  />
                  <input
                    type="hidden"
                    {...register(`evidence.${index}.name`)}
                  />
                  <input
                    type="hidden"
                    {...register(`evidence.${index}.section`)}
                  />
                  <input
                    type="hidden"
                    {...register(`evidence.${index}.label`)}
                  />
                  <Flex justify="flex-end" align="center" gap={2}>
                    {field.gitRef ? (
                      <Text fontSize="xs" color="gray.500" mr="auto">
                        at {field.gitRef}
                      </Text>
                    ) : null}
                    <IconButton
                      aria-label="Remove evidence"
                      icon={<FaTrash />}
                      size="xs"
                      variant="ghost"
                      onClick={() => remove(index)}
                    />
                  </Flex>
                  <FormControl mb={2}>
                    <FormLabel fontSize="xs" mb={1}>
                      Figure, result, table, publication, or file
                    </FormLabel>
                    <Select
                      {...register(`evidence.${index}.selection`)}
                      value={selection}
                      placeholder="Select a figure, result, table, publication, or file"
                      size="sm"
                    >
                      {parsed && !selectionInList ? (
                        <option value={selection}>{parsed.path}</option>
                      ) : null}
                      {figures.length > 0 ? (
                        <optgroup label="Figures">
                          {figures.map((fig) => (
                            <option
                              key={`figure:${fig.path}`}
                              value={rowToSelection("figure", fig.path)}
                            >
                              {fig.path}
                            </option>
                          ))}
                        </optgroup>
                      ) : null}
                      {results.length > 0 ? (
                        <optgroup label="Results">
                          {results.map((res) => (
                            <option
                              key={`result:${res.path}`}
                              value={rowToSelection("result", res.path)}
                            >
                              {res.path}
                            </option>
                          ))}
                        </optgroup>
                      ) : null}
                      {tables.length > 0 ? (
                        <optgroup label="Tables">
                          {tables.map((table) => (
                            <option
                              key={`table:${table.path}`}
                              value={rowToSelection("table", table.path)}
                            >
                              {table.path}
                            </option>
                          ))}
                        </optgroup>
                      ) : null}
                      {publications.length > 0 ? (
                        <optgroup label="Publications">
                          {publications.map((pub) => (
                            <option
                              key={`publication:${pub.path}`}
                              value={rowToSelection("publication", pub.path)}
                            >
                              {pub.path}
                            </option>
                          ))}
                        </optgroup>
                      ) : null}
                      <optgroup label="Other">
                        <option value={FILE_SELECTION}>File</option>
                      </optgroup>
                    </Select>
                  </FormControl>
                  {parsed?.kind === "file" ? (
                    <Flex gap={2}>
                      <FormControl
                        mb={2}
                        isRequired
                        isInvalid={!!errors.evidence?.[index]?.filePath}
                      >
                        <FormLabel fontSize="xs" mb={1}>
                          Path
                        </FormLabel>
                        <Input
                          autoComplete="off"
                          data-form-type="other"
                          data-lpignore="true"
                          {...register(`evidence.${index}.filePath`, {
                            validate: (value) =>
                              parseSelection(
                                watch(`evidence.${index}.selection`) || "",
                              )?.kind !== "file" ||
                              !!value?.trim() ||
                              "Path is required",
                          })}
                          placeholder="e.g., logs/run.log"
                          size="sm"
                        />
                        <FormErrorMessage>
                          {errors.evidence?.[index]?.filePath?.message}
                        </FormErrorMessage>
                      </FormControl>
                      <FormControl
                        mb={2}
                        maxW="140px"
                        isInvalid={!!errors.evidence?.[index]?.lines}
                      >
                        <FormLabel fontSize="xs" mb={1}>
                          Lines (optional)
                        </FormLabel>
                        <Input
                          autoComplete="off"
                          data-form-type="other"
                          data-lpignore="true"
                          {...register(`evidence.${index}.lines`, {
                            validate: (value) =>
                              !value?.trim() ||
                              !!parseLines(value) ||
                              "A line or a range, e.g., 8 or 8-12",
                          })}
                          placeholder="e.g., 8 or 8-12"
                          size="sm"
                        />
                        <FormErrorMessage>
                          {errors.evidence?.[index]?.lines?.message}
                        </FormErrorMessage>
                      </FormControl>
                    </Flex>
                  ) : null}
                  {parsed?.kind === "result" && rowValues ? (
                    // Kept as written in calkit.yaml, since the form has no
                    // editor for a map of names to keys
                    <Box mb={2} fontSize="xs">
                      <Text mb={1} fontWeight="medium">
                        Values
                      </Text>
                      {Object.entries(rowValues).map(([name, key]) => (
                        <Text key={name} color="gray.500">
                          <Code fontSize="xs">{name}</Code>: {key}
                        </Text>
                      ))}
                    </Box>
                  ) : parsed?.kind === "result" || parsed?.kind === "value" ? (
                    <FormControl mb={2}>
                      <FormLabel fontSize="xs" mb={1}>
                        Key (optional)
                      </FormLabel>
                      <Input
                        autoComplete="off"
                        {...register(`evidence.${index}.key`)}
                        placeholder="e.g. mean"
                        size="sm"
                      />
                    </FormControl>
                  ) : null}
                  <FormControl>
                    <FormLabel fontSize="xs" mb={1}>
                      Explanation (optional)
                    </FormLabel>
                    <Input
                      autoComplete="off"
                      {...register(`evidence.${index}.explanation`)}
                      placeholder="How this supports the answer"
                      size="sm"
                    />
                  </FormControl>
                </Box>
              )
            })}
          </FormControl>
        </ModalBody>
        <ModalFooter gap={3}>
          {/* Deleting writes to the default branch, where question numbers
              may not match those at the ref being browsed */}
          <Button
            variant="danger"
            mr="auto"
            onClick={deleteDisclosure.onOpen}
            isDisabled={!!gitRef}
            title={
              gitRef ? "Switch to the default branch to delete" : undefined
            }
          >
            Delete
          </Button>
          <Button
            variant="primary"
            type="submit"
            isLoading={isSubmitting || mutation.isPending}
          >
            Save
          </Button>
          <Button onClick={onClose}>Cancel</Button>
        </ModalFooter>
        <DeleteAlert
          type="Question"
          id={String(question?.number ?? "")}
          isOpen={deleteDisclosure.isOpen}
          onClose={deleteDisclosure.onClose}
          onDeleted={onDeleted ?? onClose}
          projectOwner={accountName}
          projectName={projectName}
        />
      </ModalContent>
    </Modal>
  )
}

export default EditQuestion
