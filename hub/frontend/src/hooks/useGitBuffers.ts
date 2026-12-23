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
  saveFiles?: (
    files: SavedFile[],
    message: string,
    base: string | null,
  ) => Promise<void>
  // What saving builds on, by default origin's head of that branch
  fetchHead?: () => Promise<string | null>
  // For analytics, e.g., "Quarto"
  editorName: string
}

const POLL_MS = 20000

// What saving did: committed everything, stopped because others pushed
// first, which needs merging, or nothing, since a save was running
export type SaveResult = "saved" | "behind" | "busy"

const useGitBuffers = ({
  ownerName,
  projectName,
  enabled,
  isEditable,
  saveFiles,
  fetchHead,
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
  // Bumped when buffers' text changes under the editor, e.g., merged from
  // others or tidied on save, so it shows what's there now
  const [mergeNonce, setMergeNonce] = useState(0)
  // Files loaded at `commitSha`, or newer, which is read before them so
  // nothing pushed meanwhile is missed
  const addFiles = (files: ProjectFile[], commitSha?: string | null) => {
    if (commitSha) baseShaRef.current = commitSha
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
      if (fetchHead) return await fetchHead()
      const head = await ProjectsService.getProjectGitRemoteHead({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data)
      return head.sha ?? null
    } catch {
      return null
    }
  }
  // Poll origin for others' pushes, and check at once when something done
  // in the app may have pushed, e.g., a comment made in the document viewer,
  // or when coming back to the page from elsewhere, e.g., another window
  // beside it, which hiding and showing the page doesn't tell of
  // biome-ignore lint/correctness/useExhaustiveDependencies: polls for this project while enabled
  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    const check = async () => {
      const sha = await fetchRemoteHead()
      if (
        !cancelled &&
        sha &&
        baseShaRef.current &&
        sha !== baseShaRef.current
      ) {
        setUpdatesAvailable(true)
      }
    }
    const timer = window.setInterval(check, POLL_MS)
    const unsubscribe = queryClient.getMutationCache().subscribe((event) => {
      if (event.type === "updated" && event.action.type === "success") {
        void check()
      }
    })
    const onVisible = () => {
      if (document.visibilityState === "visible") void check()
    }
    document.addEventListener("visibilitychange", onVisible)
    window.addEventListener("focus", onVisible)
    return () => {
      window.removeEventListener("focus", onVisible)
      cancelled = true
      window.clearInterval(timer)
      unsubscribe()
      document.removeEventListener("visibilitychange", onVisible)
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
      const sha = await fetchRemoteHead()
      const files = await load()
      const nextConflicts = new Set<string>()
      const added: string[] = []
      let merged = 0
      // Whether any buffer's text changed, which the editor has to show
      let changed = false
      const setText = (path: string, text: string) => {
        if (buffersRef.current.get(path) !== text) changed = true
        buffersRef.current.set(path, text)
      }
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
          setText(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
          readOnlyRef.current.add(f.path)
          continue
        }
        const base = baseBuffersRef.current.get(f.path)
        const local = buffersRef.current.get(f.path)
        if (base === undefined || local === undefined) {
          setText(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
          added.push(f.path)
        } else if (local === base) {
          setText(f.path, remote)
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
          setText(f.path, mergedText)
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
      if (sha) baseShaRef.current = sha
      setConflicts(nextConflicts)
      setUpdatesAvailable(false)
      if (changed) setMergeNonce((n) => n + 1)
      if (nextConflicts.size > 0) {
        showToast(
          "Pulled with conflicts",
          `Conflicts in ${nextConflicts.size} file(s), marked <<<<<<<`,
          "error",
        )
        return false
      }
      showToast(
        "Up to date",
        merged > 0
          ? `Others' changes merged into ${merged} file(s)`
          : "Latest changes loaded",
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
  // Unsaved text kept from an earlier visit, edited on `base`, merged with
  // what the file has now, with conflict markers where they overlap, saying
  // whether it could be, i.e., the file is loaded and can be edited
  const restore = (path: string, base: string, text: string): boolean => {
    const current = baseBuffersRef.current.get(path)
    if (current === undefined || readOnlyRef.current.has(path)) return false
    if (base === current) {
      edit(path, text)
      return true
    }
    const r = diff3Merge(
      text.split("\n"),
      base.split("\n"),
      current.split("\n"),
      {
        excludeFalseConflicts: true,
        label: { a: "You (unsaved)", b: "Latest from others" },
      },
    )
    edit(path, r.result.join("\n"))
    if (r.conflict) setConflicts((c) => new Set(c).add(path))
    return true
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
  // Origin's head, failing rather than guessing when it can't be read
  const getRemoteHead = async (): Promise<string> => {
    const sha = await fetchRemoteHead()
    if (!sha) throw new Error("Couldn't check for others' changes; not saved")
    return sha
  }
  // Whether others pushed since the buffers' base, so saving would replace
  // their changes
  const behind = async (): Promise<boolean> => {
    const isBehind = (await getRemoteHead()) !== baseShaRef.current
    if (isBehind) setUpdatesAvailable(true)
    return isBehind
  }
  // Commit what's unsaved, tidied as the repo's hooks would, a file at a
  // time, each only onto the head the buffers were reconciled with, which
  // the hub writes whole files over, so nothing others pushed is replaced
  const save = async (message: string): Promise<SaveResult> => {
    if (saving) return "busy"
    setSaving(true)
    try {
      let trimmed = false
      const files: SavedFile[] = []
      for (const path of dirtyRef.current) {
        const typed = buffersRef.current.get(path) ?? ""
        const text = trimForSave(typed, baseBuffersRef.current.get(path), {
          markdown: /\.(md|qmd|markdown)$/i.test(path),
        })
        if (text !== typed) trimmed = true
        buffersRef.current.set(path, text)
        // Unchanged from origin, so there's nothing to commit
        if (text !== baseBuffersRef.current.get(path)) {
          files.push({ path, text })
        }
      }
      if (trimmed) setMergeNonce((n) => n + 1)
      const n = files.length
      let result: SaveResult = "saved"
      try {
        for (const file of files) {
          if ((await getRemoteHead()) !== baseShaRef.current) {
            setUpdatesAvailable(true)
            result = "behind"
            break
          }
          await (saveFiles ?? commitFiles)([file], message, baseShaRef.current)
          baseBuffersRef.current.set(file.path, file.text)
          // TODO: have the hub say which commit it made, and on what, since
          // a push landing between it and this read is taken as ours
          baseShaRef.current = await getRemoteHead()
        }
      } finally {
        // What was committed isn't unsaved anymore
        setDirty(
          new Set(
            [...dirtyRef.current].filter(
              (p) =>
                buffersRef.current.get(p) !== baseBuffersRef.current.get(p),
            ),
          ),
        )
      }
      if (result === "saved") {
        setUpdatesAvailable(false)
        setConflicts(new Set())
        mixpanel.track(`Saved ${editorName} changes`, {
          project: `${ownerName}/${projectName}`,
          file_count: n,
        })
      }
      void refreshProjectContents(ownerName, projectName, queryClient)
      return result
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
    restore,
    fetchRemoteHead,
    behind,
    pullUpdates,
    unresolved,
    save,
  }
}

export default useGitBuffers
