/**
 * Reads a file's diff, as GitHub gives one for a pull request, into its
 * changes, each a run of lines taken out and put in, so a suggestion can be
 * reviewed one change at a time.
 */

export interface PatchChange {
  // Where its lines are in the file as changed, numbered from 1, which is
  // where those it took out would go back, if it only took lines out
  newStart: number
  // The lines it took out, and those it put in their place
  oldLines: string[]
  newLines: string[]
}

// A diff's changes, in the order they're in the file
export function getPatchChanges(patch: string): PatchChange[] {
  const changes: PatchChange[] = []
  let current: PatchChange | null = null
  let newLine = 1
  for (const line of patch.split("\n")) {
    const header = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@/.exec(line)
    if (header) {
      current = null
      // With no lines on its side, a hunk gives the line before
      newLine = Number(header[1]) + (header[2] === "0" ? 1 : 0)
    } else if (line.startsWith("+") || line.startsWith("-")) {
      if (!current) {
        current = { newStart: newLine, oldLines: [], newLines: [] }
        changes.push(current)
      }
      if (line.startsWith("+")) {
        current.newLines.push(line.slice(1))
        newLine++
      } else {
        current.oldLines.push(line.slice(1))
      }
    } else if (!line.startsWith("\\")) {
      // Context, which ends a change. "\ No newline at end of file" isn't
      // a line of either side.
      current = null
      newLine++
    }
  }
  return changes
}
