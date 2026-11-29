/** A centered spinner filling its space while something loads. */
import { Flex, Spinner } from "@chakra-ui/react"

interface LoadingSpinnerProps {
  height?: string
  width?: string
  /** Smaller for something small, e.g., a thumbnail. */
  size?: "sm" | "md" | "lg" | "xl"
}

export default function LoadingSpinner({
  height = "full",
  width = "full",
  size = "xl",
}: LoadingSpinnerProps) {
  return (
    <Flex justify="center" align="center" height={height} width={width}>
      <Spinner size={size} color="ui.main" />
    </Flex>
  )
}
