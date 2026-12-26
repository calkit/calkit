/**
 * Adding a GitHub user as a collaborator on a project's repo; others are
 * invited with a request.
 */
import {
  Button,
  FormControl,
  FormErrorMessage,
  FormHelperText,
  FormLabel,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
} from "@chakra-ui/react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { getRouteApi } from "@tanstack/react-router"
import { type SubmitHandler, useForm } from "react-hook-form"

import type { AxiosError } from "axios"
import { ProjectsService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"

interface AddCollabProps {
  isOpen: boolean
  onClose: () => void
}

interface AddCollabForm {
  identifier: string
}

const AddCollaborator = ({ isOpen, onClose }: AddCollabProps) => {
  const routeApi = getRouteApi("/_layout/$accountName/$projectName")
  const { accountName, projectName } = routeApi.useParams()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<AddCollabForm>({
    mode: "onBlur",
    criteriaMode: "all",
    defaultValues: {
      identifier: "",
    },
  })

  const mutation = useMutation({
    mutationFn: (data: AddCollabForm) =>
      ProjectsService.putProjectCollaborator({
        github_username: data.identifier.trim().replace(/^@/, ""),
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    onSuccess: () => {
      showToast("Success!", "Collaborator added successfully.", "success")
      reset()
      onClose()
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
    },
    onSettled: () => {
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "collaborators"],
      })
    },
  })

  const onSubmit: SubmitHandler<AddCollabForm> = (data) => {
    mutation.mutate(data)
  }

  return (
    <>
      <Modal
        isOpen={isOpen}
        onClose={onClose}
        size={{ base: "sm", md: "md" }}
        isCentered
        motionPreset="none"
      >
        <ModalOverlay />
        <ModalContent as="form" onSubmit={handleSubmit(onSubmit)}>
          <ModalHeader>Add GitHub collaborator</ModalHeader>
          <ModalCloseButton />
          <ModalBody pb={6}>
            <FormControl isRequired isInvalid={!!errors.identifier}>
              <FormLabel htmlFor="identifier">GitHub username</FormLabel>
              <Input
                id="identifier"
                {...register("identifier", {
                  required: "GitHub username required",
                  validate: (v) =>
                    !v.includes("@") || "Invite people by email instead",
                })}
                placeholder="octocat"
                type="string"
                autoComplete="off"
                data-form-type="other"
                data-lpignore="true"
              />
              <FormHelperText>
                Invite people without GitHub from Invite
              </FormHelperText>
              {errors.identifier && (
                <FormErrorMessage>{errors.identifier.message}</FormErrorMessage>
              )}
            </FormControl>
          </ModalBody>
          <ModalFooter gap={3}>
            <Button onClick={onClose}>Cancel</Button>
            <Button
              variant="primary"
              type="submit"
              isLoading={isSubmitting || mutation.isPending}
            >
              Save
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </>
  )
}

export default AddCollaborator
