/** Dialog with the commands to clone a project to this machine. */
import {
  Link,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Text,
} from "@chakra-ui/react"

import type { ProjectOptionalExtended } from "../../client"
import CommandBlock from "../Onboarding/CommandBlock"

interface CloneProjectProps {
  project: ProjectOptionalExtended
  isOpen: boolean
  onClose: () => void
}

/**
 * Return the commands to clone a project and move into it. A project in a
 * folder is cloned with its whole repo, by the repo's root project if it's on
 * the hub, then the folder is where to work.
 */
export function getCloneCommands(
  project: Pick<
    ProjectOptionalExtended,
    "owner_account_name" | "name" | "git_repo_url" | "path" | "repo_project"
  >,
): [string, string] {
  const repoName =
    (project.git_repo_url ?? "")
      .replace(/\/$/, "")
      .split("/")
      .pop()
      ?.replace(/\.git$/, "") || project.name
  if (!project.path) {
    return [
      `calkit clone ${project.owner_account_name}/${project.name}`,
      `cd ${repoName}`,
    ]
  }
  const source =
    project.repo_project ?? project.git_repo_url.replace(/^https?:\/\//, "")
  return [`calkit clone ${source}`, `cd ${repoName}/${project.path}`]
}

const CloneProject = ({ project, isOpen, onClose }: CloneProjectProps) => {
  const [clone, cd] = getCloneCommands(project)
  const command = `${clone}\n${cd}`
  return (
    <>
      <Modal
        isOpen={isOpen}
        onClose={onClose}
        size="xl"
        isCentered
        motionPreset="none"
      >
        <ModalOverlay />
        <ModalContent>
          <ModalHeader>Clone project</ModalHeader>
          <ModalCloseButton />
          <ModalBody pb={6} maxW="100%">
            <Text mb={4}>
              To clone the project to your machine, first ensure you have the{" "}
              <Link
                target="_blank"
                variant="blue"
                href="https://github.com/calkit/calkit?tab=readme-ov-file#installation"
              >
                Calkit CLI installed
              </Link>
              , then run:
            </Text>
            <CommandBlock command={command} />
          </ModalBody>
        </ModalContent>
      </Modal>
    </>
  )
}

export default CloneProject
