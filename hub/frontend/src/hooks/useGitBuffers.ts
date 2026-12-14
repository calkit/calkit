/**
 * Editor buffers for project files that save as commits, with others'
 * pushes noticed by polling and three-way merged in without losing unsaved
 * edits, as the hub's document editors share.
 */
import { useQueryClient } from "@tanstack/react-query"
import mixpanel from "mixpanel-browser"
import { merge as diff3Merge } from "node-diff3"
import { useEffect, useRef, useState } from "react"

import { ProjectsService } from "../client"
import { refreshProjectContents } from "../lib/api"
import type { ProjectFile } from "../lib/latexProject"
import { trimForSave } from "../lib/strings"
import useCustomToast from "./useCustomToast"

export interface SavedFile {
  path: string
  text: string
}

interface Options {
  ownerName: string
  projectName: string
  // Poll for others' pushes while this is true
  enabled: boolean
  // Whether a text file can be edited and saved, rather than only read
  isEditable: (path: string) => boolean
  // Commits files, by default to the branch being edited
  saveFiles?: (files: SavedFile[], message: string) => Promise<void>
  // For analytics, e.g., "Quarto"
  editorName: string
}

const POLL_MS = 20000

const useGitBuffers = ({
  ownerName,
  projectName,
  enabled,
  isEditable,
  saveFiles,
  editorName,
}: Options) => {
  const showToast = useCustomToast()
  const queryClient = useQueryClient()
  const buffersRef = useRef<Map<string, string>>(new Map())
  // Last-reconciled content per text file, the common ancestor for merging
  const baseBuffersRef = useRef<Map<string, string>>(new Map())
  const baseShaRef = useRef<string | null>(null)
  const binariesRef = useRef<Map<string, Uint8Array>>(new Map())
  // Text files that are read but never edited or saved
  const readOnlyRef = useRef<Set<string>>(new Set())
  const [textPaths, setTextPaths] = useState<string[]>([])
  const [dirty, setDirty] = useState<Set<string>>(new Set())
  const dirtyRef = useRef(dirty)
  dirtyRef.current = dirty
  const [updatesAvailable, setUpdatesAvailable] = useState(false)
  const [pulling, setPulling] = useState(false)
  const [saving, setSaving] = useState(false)
  const [conflicts, setConflicts] = useState<Set<string>>(new Set())
  // Bumped when buffers change under the editor, so its pane remounts
  const [mergeNonce, setMergeNonce] = useState(0)
  const addFiles = (files: ProjectFile[]) => {
    const texts: string[] = []
    for (const f of files) {
      if (f.kind === "text") {
        buffersRef.current.set(f.path, f.text ?? "")
        baseBuffersRef.current.set(f.path, f.text ?? "")
        if (f.generated || !isEditable(f.path)) {
          readOnlyRef.current.add(f.path)
        } else {
          readOnlyRef.current.delete(f.path)
          texts.push(f.path)
        }
      } else if (f.bytes) {
        binariesRef.current.set(f.path, f.bytes)
      }
    }
    if (texts.length) {
      setTextPaths((prev) => [...new Set([...prev, ...texts])].sort())
    }
    return texts
  }
  const edit = (path: string, text: string) => {
    buffersRef.current.set(path, text)
    const changed = text !== baseBuffersRef.current.get(path)
    if (changed !== dirtyRef.current.has(path)) {
      setDirty((d) => {
        const next = new Set(d)
        if (changed) next.add(path)
        else next.delete(path)
        return next
      })
    }
  }
  const fetchRemoteHead = async (): Promise<string | null> => {
    try {
      const head = await ProjectsService.getProjectGitRemoteHead({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data)
      return head.sha ?? null
    } catch {
      return null
    }
  }
  // Record the loaded commit, then poll origin for others' pushes
  // biome-ignore lint/correctness/useExhaustiveDependencies: polls for this project while enabled
  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    fetchRemoteHead().then((sha) => {
      if (!cancelled && sha) baseShaRef.current = sha
    })
    const timer = window.setInterval(async () => {
      const sha = await fetchRemoteHead()
      if (
        !cancelled &&
        sha &&
        baseShaRef.current &&
        sha !== baseShaRef.current
      ) {
        setUpdatesAvailable(true)
      }
    }, POLL_MS)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [enabled, ownerName, projectName])
  // Others' changes merged into the buffers, keeping local edits: clean
  // merges apply silently, and overlaps get conflict markers. Returns
  // whether it merged cleanly.
  const pullUpdates = async (
    load: () => Promise<ProjectFile[]>,
  ): Promise<boolean> => {
    if (pulling) return false
    setPulling(true)
    try {
      const files = await load()
      const nextConflicts = new Set<string>()
      const added: string[] = []
      let merged = 0
      const setClean = (path: string) =>
        setDirty((d) => {
          if (!d.has(path)) return d
          const next = new Set(d)
          next.delete(path)
          return next
        })
      for (const f of files) {
        if (f.kind !== "text") {
          if (f.bytes) binariesRef.current.set(f.path, f.bytes)
          continue
        }
        const remote = f.text ?? ""
        const readOnly = f.generated || !isEditable(f.path)
        if (readOnly && !dirtyRef.current.has(f.path)) {
          buffersRef.current.set(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
          readOnlyRef.current.add(f.path)
          continue
        }
        const base = baseBuffersRef.current.get(f.path)
        const local = buffersRef.current.get(f.path)
        if (base === undefined || local === undefined) {
          buffersRef.current.set(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
          added.push(f.path)
        } else if (local === base) {
          buffersRef.current.set(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
        } else if (remote !== base) {
          const r = diff3Merge(
            local.split("\n"),
            base.split("\n"),
            remote.split("\n"),
            {
              excludeFalseConflicts: true,
              label: { a: "You (unsaved)", b: "Latest from others" },
            },
          )
          const mergedText = r.result.join("\n")
          buffersRef.current.set(f.path, mergedText)
          baseBuffersRef.current.set(f.path, remote)
          if (r.conflict) {
            nextConflicts.add(f.path)
            setDirty((d) => new Set(d).add(f.path))
          } else if (mergedText === remote) {
            setClean(f.path)
            merged++
          } else {
            setDirty((d) => new Set(d).add(f.path))
            merged++
          }
        }
      }
      if (added.length) {
        setTextPaths((prev) => [...new Set([...prev, ...added])].sort())
      }
      const sha = await fetchRemoteHead()
      if (sha) baseShaRef.current = sha
      setConflicts(nextConflicts)
      setUpdatesAvailable(false)
      setMergeNonce((n) => n + 1)
      if (nextConflicts.size > 0) {
        showToast(
          "Pulled with conflicts",
          `${nextConflicts.size} file(s) need conflict resolution (see <<<<<<< markers).`,
          "error",
        )
        return false
      }
      showToast(
        "Up to date",
        merged > 0
          ? `Merged others' changes into ${merged} file(s).`
          : "Loaded the latest changes.",
        "success",
      )
      return true
    } catch (e) {
      showToast("Pull failed", String(e), "error")
      return false
    } finally {
      setPulling(false)
    }
  }
  // Files with conflict markers left, which block saving
  const unresolved = () =>
    [...dirtyRef.current].filter((p) =>
      (buffersRef.current.get(p) ?? "").includes("<<<<<<<"),
    )
  const commitFiles = async (files: SavedFile[], message: string) => {
    for (const { path, text } of files) {
      const file = new File([text], path.split("/").pop() || path, {
        type: "text/plain",
      })
      await ProjectsService.putProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path,
        "content-length": file.size,
        bodyProjectsPutProjectContents: { file, message: message || null },
      })
    }
  }
  // Commit what's unsaved, tidied as the repo's hooks would, returning
  // whether it saved
  const save = async (message: string): Promise<boolean> => {
    if (saving) return false
    setSaving(true)
    try {
      let trimmed = false
      const files: SavedFile[] = []
      for (const path of dirtyRef.current) {
        const typed = buffersRef.current.get(path) ?? ""
        const text = trimForSave(typed, baseBuffersRef.current.get(path))
        if (text !== typed) trimmed = true
        buffersRef.current.set(path, text)
        // Unchanged from origin, so there's nothing to commit
        if (text !== baseBuffersRef.current.get(path)) {
          files.push({ path, text })
        }
      }
      await (saveFiles ?? commitFiles)(files, message)
      for (const path of dirtyRef.current) {
        baseBuffersRef.current.set(path, buffersRef.current.get(path) ?? "")
      }
      const sha = await fetchRemoteHead()
      if (sha) baseShaRef.current = sha
      setUpdatesAvailable(false)
      mixpanel.track(`Saved ${editorName} changes`, {
        project: `${ownerName}/${projectName}`,
        file_count: dirtyRef.current.size,
      })
      setDirty(new Set())
      if (trimmed) setMergeNonce((n) => n + 1)
      void refreshProjectContents(ownerName, projectName, queryClient)
      return true
    } finally {
      setSaving(false)
    }
  }
  return {
    buffersRef,
    baseBuffersRef,
    binariesRef,
    readOnlyRef,
    textPaths,
    dirty,
    dirtyRef,
    updatesAvailable,
    pulling,
    saving,
    conflicts,
    mergeNonce,
    addFiles,
    edit,
    pullUpdates,
    unresolved,
    save,
  }
}

export default useGitBuffers
