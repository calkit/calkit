# Document editor on the hub

<!-- TODO: needs human review -->

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from a design
    discussion with Pete.

The hub's document editor, for Quarto, MyST, and Typst, is for coauthors
who work
on the writing, not the calculations:
Overleaf's experience for people who don't use Git,
while the leads doing the computational work keep the Git repo and their
local editor.
Everything it writes is a commit to the project,
so nothing is locked in the hub.
It shows what only a Calkit project has:
figures, tables, and values from the pipeline with whether they're out of
date,
and comments that travel with the source to VS Code, Positron, and Overleaf.
Flagging numbers typed in by hand could come later.

Each format is an engine, in `hub/frontend/src/lib/`,
saying how to preview it, what Calkit shows in it, and how its comments are
written, so the editor itself is the same for all of them,
and a format can be added or dropped on its own.

## Preview

The preview is a draft, as the LaTeX editor's is;
the official output comes from running the pipeline.
It renders in the browser with Quarto 2's WebAssembly build,
pinned to a release's `quarto-hub-client-wasm` asset,
as busytex is for LaTeX,
so the hub runs no render servers.

Nothing executes.
A code cell shows the output from the page the pipeline last rendered,
even if its code has changed since, which isn't marked yet.
Cells written for WebAssembly engines, e.g., webR or Pyodide,
don't run either.
Documents that do heavy work in stages, shown with `ckvalue`, `ckfigure`,
and `cktable`, preview fully,
which is one more reason to move computation out of documents.

`calkit.lua` runs in Quarto 2 as in Quarto 1,
with what Quarto 2's build lacks filled in,
e.g., a CSV reader, and float formatting its C shims don't do.
Components' provenance, e.g., "Out of date: scripts/fit.py modified",
comes from the hub, which works it out as `calkit quarto render` does.

A MyST document renders with MyST's own parser and transforms,
which are JavaScript, so its preview loads quickly.
Calkit's plugin runs as `calkit myst build` writes it,
given the few Node modules it uses over the editor's files,
so there's one copy of it.
Since MyST doesn't read results files,
the hub formats values, as `calkit myst build` does,
along with where components came from.
The preview follows the page being edited,
since a MyST project's documents are pages.

<!-- TODO: needs human review -->

A Typst document compiles in the browser with typst.ts,
Typst's compiler built for WebAssembly,
and anything the pipeline hasn't made yet shows as missing.

## Saving

Saving commits and pushes, as the LaTeX editor does,
with other people's pushes merged in the browser.
Real-time editing can come later, for both editors at once.

A session could have a mode, as Google Docs does,
though none of these is built yet:

- **Editing** commits to the branch being edited.
- **Suggesting** commits to the session's own branch,
  shown as tracked changes against where it started.
  Submitting it opens a pull request,
  or a contribution response for someone without GitHub,
  and the lead accepts or rejects each change.
  Suggestions stay out of the source,
  so merging one never leaves markup behind.
- **Commenting** adds comments only.

Coauthors without accounts could join with a link,
optionally verifying an email address,
with commits attributed to the name and email they give;
that isn't built yet either.

## Comments

In MyST, as in any Markdown, comments use the
[LaTeX schema](../latex.md#comments) in HTML comments,
`<!-- COMMENT ... -->` blocks above the paragraph they're about.
Front matter can't hold one.

<!-- TODO: needs human review -->

In Typst, comments use the same schema in line comments,
`// COMMENT` blocks above the paragraph they're about,
and never inside raw text, e.g., a fenced code block.

In Quarto, comments use Quarto 2's editorial marks,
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

### Comments on everything else

Comments on figures, notebooks, other files, and the project itself, and
those from a release's share link, are kept only in the hub's database,
so they don't travel with the repo.
Each thread could be a file in `.calkit/comments`, one per thread so
concurrent comments never conflict, saying what it's on, e.g., a path and
a PDF region or notebook cell,
committed by the hub as the editors commit,
so the CLI and the VS Code extension read every kind of thread from the
repo.
