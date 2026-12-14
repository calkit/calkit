# Quarto editor on the hub

<!-- TODO: needs human review -->

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from a design
    discussion with Pete.

The hub's Quarto editor is for coauthors who work on the writing, not the
calculations:
Overleaf's experience for people who don't use Git,
while the leads doing the computational work keep the Git repo and their
local editor.
Everything it writes is a commit to the project,
so nothing is locked in the hub.

## Why not another editor

Quarto Hub, Posit's preview of a collaborative editor on Quarto 2,
keeps projects in its own sync service, with a zip download as the way out,
and runs no code.
Other editors keep their own copy too, or review in rounds.
What the hub adds is what only a Calkit project has:
the repo as the record,
figures, tables, and values from the pipeline with whether they're out of
date,
numbers typed in by hand flagged,
and comments that travel with the source to VS Code, Positron, and Overleaf.

## Preview

The preview is a draft, as the LaTeX editor's is;
the official output comes from running the pipeline.
It renders in the browser with Quarto 2's WebAssembly build,
pinned to a release's `quarto-hub-client-wasm` asset,
as busytex is for LaTeX,
so the hub runs no render servers.

Nothing executes.
A code cell shows the output saved when the pipeline last rendered the
document, if its code hasn't changed since,
and is marked out of date if it has.
Cells written for WebAssembly engines, e.g., webR or Pyodide,
still run in the reader's browser.
Documents that do heavy work in stages, shown with `ckvalue`, `ckfigure`,
and `cktable`, preview fully,
which is one more reason to move computation out of documents.

`calkit.lua` runs in Quarto 2 as in Quarto 1,
with what Quarto 2's build lacks filled in,
e.g., a CSV reader, and float formatting its C shims don't do.
Components' provenance, e.g., "Out of date: scripts/fit.py modified",
comes from the hub, which works it out as `calkit quarto render` does.

## Saving

Saving commits and pushes, as the LaTeX editor does,
with other people's pushes merged in the browser.
Real-time editing can come later, for both editors at once.

A session has a mode, as Google Docs does:

- **Editing** commits to the branch being edited.
- **Suggesting** commits to the session's own branch,
  shown as tracked changes against where it started.
  Submitting it opens a pull request,
  or a contribution response for someone without GitHub,
  and the lead accepts or rejects each change.
  Suggestions stay out of the source,
  so merging one never leaves markup behind.
- **Commenting** adds comments only.

Coauthors without accounts join with a link,
optionally verifying an email address,
and commits are attributed to the name and email they give.

## Comments

Comments use Quarto 2's editorial marks,
so Quarto 2 and Quarto Hub show them natively,
with attributes for what threads need.
A thread is a `[>> ...]` mark after the text it's about,
optionally with that text highlighted by a `[!! ...]` mark just before it,
and replies follow it:

```markdown
The wake [!! recovers quickly][>> How quickly?]{#c-3f9a2c1b author="Someone Name" email="someone@example.com" date="2025-01-01 01:00"}[>> Within 3D.]{reply-to="c-3f9a2c1b" author="Other Person"}.
```

A mark and its attributes stay on one line,
and a thread's marks are adjacent, so the source wraps around them.

The attributes mean what they do in the
[LaTeX schema](../latex.md#comments):
`resolved="true"` keeps a finished thread in the source,
and tools keep attributes they don't know.
Under Quarto 1, `calkit.lua` removes comments and keeps highlighted text,
since Quarto 1 would show the marks as written.
