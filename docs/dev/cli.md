# Design notes: the CLI

<!-- prettier-ignore -->
!!! note
    This document was written by Anthropic's Claude Code.

<!-- TODO: needs human review -->

Why the CLI is shaped the way it is.
Not user-facing.

## Keep it flat

A command for a tool or a job goes at the top level, e.g., `calkit latex`,
not under a grouping level, e.g., `calkit doc latex`.
A level is only worth adding if it helps people understand or find things.
The tool's name is what someone guesses first.
A `calkit doc` group, with commands that picked the tool from a document's
path and the tools' groups nested under it, was added in #2210 and removed
in #2201 for that reason.
The docs nav can group pages without moving their files,
and without the CLI following it.

## People build documents with the pipeline

A document is built by its pipeline stage with `calkit run`,
so commands for a tool are only worth having for what people do with it
directly.
`calkit latex` has those, e.g., `diff`, `to-docx`, `merge-docx`,
`comments`, and `from-json`, so it's visible,
as is `calkit quarto`, for `to-docx`, `merge-docx`, and `merge-pptx`.

## Commands stages run

`calkit latex build`, `calkit quarto render`, and `calkit myst build` are
what LaTeX, Quarto, and MyST stages compile to,
rather than the tools themselves run with `calkit xenv`,
because some of Calkit's work has to happen after the stages before them
in the same `calkit run`, and before the tool runs:

- checking the values a document shows against the results files just
  written
- writing values a tool can't read itself, e.g., LaTeX's
  `_calkit/values.tex`, or formatting them for MyST's plugin
- copying the files a LaTeX document includes into `_calkit/`
- writing what Quarto's and MyST's provenance views show, e.g., the files'
  hashes and when each stage last ran

When the pipeline compiles is too early for those, since the stages they
depend on haven't run yet.

Quarto and MyST read the files a document shows where they are, by paths
relative to the document, so unlike LaTeX, nothing's copied.
MyST copies them into what it builds, even from above its project's
folder.
Quarto doesn't for a website project: one in a subfolder showing a file
above it links to where the file isn't, without a warning.
That would take copying them into the Quarto project, as for LaTeX.

What doesn't depend on another stage's outputs is done when the pipeline
compiles instead, if it's cheap, since that runs before every
`calkit status` and `calkit run`, e.g., writing `calkit.sty`, the Quarto
extension, or the MyST plugin.

That work doesn't belong in `calkit xenv`, which runs a command in an
environment: it would take something like a `--before` option.
Nor can it be a separate command before the tool, e.g.,
`calkit prepare report && quarto render report.qmd`,
since a stage sent to a job scheduler or another machine wraps only the
first command.

<!-- TODO: needs human review -->

`calkit matlab` is what MATLAB stages in an environment compile to,
for another reason:
a stage's command is part of what DVC says it ran,
so changing it reruns the stage.
It says what to run, i.e., the environment, a script or code,
and the stage's folders,
rather than how, e.g., with `run()` and `-batch`, MathWorks' batch
licensing launcher on GitHub Actions, Docker, or Octave,
so how can change without rerunning anyone's stages.
That's also why `calkit xenv` runs MATLAB's own command line in a MATLAB
environment, as it does Julia's, rather than taking MATLAB code.

## Hidden commands

`calkit quarto`, `calkit myst`, `calkit matlab`, and `calkit detect`
are hidden at the top level, since
they're what stages run,
not something for people to use,
so nobody comes to depend on them as an API.
Hidden at the top level, rather than under a hidden `calkit internal`
group, they keep their names without another level, and nothing else will
want those names.

## Following each tool's conventions

Integrating a tool, Calkit follows the tool's own conventions, so someone
who knows it feels at home: Calkit is the layer connecting tools, not an
adapter putting an API of its own in front of each.

- Commands are the tool's: a stage runs `calkit quarto render` or
  `calkit myst build`, the command the tool chose for its own API, with
  Calkit's work done first, and passes the tool's arguments through.
- Files go where the tool's docs put them: Quarto's extension in
  `_extensions/calkit/`, as Quarto extensions are, and the MyST plugin in
  `_plugins/calkit.mjs` beside `myst.yml`. MyST has no folder for
  plugins, but projects keep theirs as single files in `plugins/`,
  `_plugins/`, or `src/`, or beside `myst.yml`, and `_plugins/` keeps it
  apart from content, as `_build/` is.
  MyST can also load a plugin from a URL, e.g., one attached to a GitHub
  release, but the plugin has to match what the installed Calkit records,
  which a URL pinned to a release wouldn't after an upgrade, and building
  would need the network.
- LaTeX is the exception: it's complex enough, e.g., choosing a TeX
  distribution, installing its packages, and running latexmk, that
  `calkit latex build` hides more of it.

## Compiled commands don't change

The commands a stage compiles to are written into `dvc.yaml`, which is
kept in Git, so changing one reruns the stage everywhere, and collaborators
on different versions of Calkit would keep changing it back and forth.
A command a stage runs keeps its name, and one renamed for people keeps
the old name as a hidden alias.
Keeping a stage's command the same also lets what it does change without
touching `dvc.yaml`.
`calkit/tests/pipeline/test_core.py::test_to_dvc_calkit_commands_exist`
checks every command stages compile to still exists.
