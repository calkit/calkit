import { ExternalLinkIcon } from "@chakra-ui/icons"
import {
  Button,
  Container,
  Flex,
  Heading,
  IconButton,
  Link,
  SkeletonText,
  Table,
  TableContainer,
  Tbody,
  Td,
  Th,
  Thead,
  Tr,
} from "@chakra-ui/react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Link as RouterLink,
  createFileRoute,
  useNavigate,
} from "@tanstack/react-router"
import { useEffect, useState } from "react"
import { FiTrash } from "react-icons/fi"
import { useDebounce } from "use-debounce"
import { z } from "zod"

import { type ProjectPublic, ProjectsService } from "../../client"
import ClearableInput from "../../components/Common/ClearableInput"
import Delete from "../../components/Common/DeleteAlert"
import useAuth from "../../hooks/useAuth"
import { pageWidthNoSidebar } from "../../lib/layout"
import { safeHref } from "../../lib/strings"

const projectsSearchSchema = z.object({
  page: z.number().catch(1),
})

// A calendar date, as 2026-08-21, is what "last updated" means in a list;
// the project's history page has the full timestamps.
const formatDate = (value?: string | null) =>
  value ? new Date(value).toISOString().slice(0, 10) : ""

const PER_PAGE = 10

function getAllProjectsQueryOptions({
  page,
  searchFor,
}: { page: number; searchFor?: string }) {
  return {
    queryFn: () =>
      ProjectsService.getProjects({
        offset: (page - 1) * PER_PAGE,
        limit: PER_PAGE,
        search_for: searchFor,
      }).then((response) => response.data),
    queryKey: ["projects-all", { page, searchFor }],
  }
}

export const Route = createFileRoute("/_layout/projects")({
  component: PublicProjects,
})

function PublicProjectsTable() {
  const queryClient = useQueryClient()
  const { page } = projectsSearchSchema.parse(Route.useSearch())
  const navigate = useNavigate({ from: Route.fullPath })
  const setPage = (page: number) =>
    navigate({ search: (prev) => ({ ...prev, page }) })
  const [searchForText, setSearchForText] = useState("")
  const [searchFor] = useDebounce(searchForText, 400)
  const { user } = useAuth()
  const [deleting, setDeleting] = useState<ProjectPublic>()

  const {
    data: projects,
    isPending,
    isPlaceholderData,
  } = useQuery({
    ...getAllProjectsQueryOptions({ page, searchFor }),
    placeholderData: (prevData) => prevData,
  })

  const hasNextPage = !isPlaceholderData && projects?.data.length === PER_PAGE
  const hasPreviousPage = page > 1

  useEffect(() => {
    if (hasNextPage) {
      queryClient.prefetchQuery(
        getAllProjectsQueryOptions({
          page: page + 1,
          searchFor: searchForText,
        }),
      )
    }
  }, [page, queryClient, hasNextPage])

  return (
    <>
      <ClearableInput
        mb={4}
        placeholder="Search..."
        width="33%"
        value={searchForText ?? ""}
        onValueChange={setSearchForText}
      />
      <TableContainer>
        <Table size={{ base: "sm", md: "md" }}>
          <Thead>
            <Tr>
              <Th>Owner</Th>
              <Th>Title</Th>
              <Th>GitHub URL</Th>
              <Th>Description</Th>
              <Th>Last updated</Th>
              {user?.is_superuser && <Th />}
            </Tr>
          </Thead>
          {isPending ? (
            <Tbody>
              <Tr>
                {new Array(5).fill(null).map((_, index) => (
                  <Td key={index}>
                    <SkeletonText noOfLines={1} paddingBlock="16px" />
                  </Td>
                ))}
              </Tr>
            </Tbody>
          ) : (
            <Tbody>
              {projects?.data.map((project) => (
                <Tr key={project.id} opacity={isPlaceholderData ? 0.5 : 1}>
                  <Td isTruncated maxWidth="80px">
                    {project.owner_account_display_name}
                  </Td>
                  <Td isTruncated maxWidth="150px">
                    <Link
                      as={RouterLink}
                      to={`/${project.owner_account_name}/${project.name}`}
                    >
                      {project.title}
                    </Link>
                  </Td>
                  <Td isTruncated maxWidth="150px">
                    <Link href={safeHref(project.git_repo_url)} isExternal>
                      <ExternalLinkIcon mx="2px" /> {project.git_repo_url}
                    </Link>
                  </Td>
                  <Td
                    color={!project.description ? "ui.dim" : "inherit"}
                    isTruncated
                    maxWidth="150px"
                  >
                    {project.description || "N/A"}
                  </Td>
                  <Td whiteSpace="nowrap">
                    {formatDate(project.updated ?? project.created)}
                  </Td>
                  {user?.is_superuser && (
                    <Td>
                      <IconButton
                        size="xs"
                        variant="ghost"
                        color="ui.danger"
                        aria-label="Delete project"
                        title="Delete project"
                        icon={<FiTrash />}
                        onClick={() => setDeleting(project)}
                      />
                    </Td>
                  )}
                </Tr>
              ))}
            </Tbody>
          )}
        </Table>
      </TableContainer>
      {deleting && (
        <Delete
          type="Project"
          id={deleting.id}
          name={`${deleting.owner_account_name}/${deleting.name}`}
          projectOwner={deleting.owner_account_name}
          projectName={deleting.name}
          isOpen
          onClose={() => setDeleting(undefined)}
          onDeleted={() =>
            queryClient.invalidateQueries({ queryKey: ["projects-all"] })
          }
        />
      )}
      <Flex
        gap={4}
        alignItems="center"
        mt={4}
        direction="row"
        justifyContent="flex-end"
      >
        <Button onClick={() => setPage(page - 1)} isDisabled={!hasPreviousPage}>
          Previous
        </Button>
        <span>Page {page}</span>
        <Button isDisabled={!hasNextPage} onClick={() => setPage(page + 1)}>
          Next
        </Button>
      </Flex>
    </>
  )
}

function PublicProjects() {
  return (
    <Container maxW={pageWidthNoSidebar} pb={12}>
      <Heading
        size="lg"
        textAlign={{ base: "center", md: "left" }}
        pt={12}
        mb={4}
      >
        Browse all projects
      </Heading>
      <PublicProjectsTable />
    </Container>
  )
}
