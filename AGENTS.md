# Agent instructions for working on Calkit

## Repo structure

Most top-level directories say what they hold. The ones that don't:

- The JupyterLab extension lives in `src`
- Docker images we publish live in `images`, e.g., `images/latex`, which
  is released on its own `latex-image/vX.Y.Z` tag rather than with the CLI
- Config Calkit installs into projects, e.g., the dev container, VS Code, and
  GitHub Actions configs, lives in `calkit/resources`; see the README there
  before editing, since some of those files are generated

Be sure to read the `AGENTS.md` file in whatever subproject you're working on,
if applicable.

## Working

See `CONTRIBUTING.md` for tool usage, style guidelines, etc.

<!-- TODO: needs human review -->

Read `docs/dev/principles.md` before designing a feature;
it says what belongs in the project and why.

<!-- TODO: needs human review -->

Never break something that works for someone today.
Released CLIs, GitHub Actions pinned to old versions, project files, DVC
configs, and tokens saved as CI secrets all outlive the code that made them,
and the hub serves all of them.
Before tightening validation or auth, renaming, or changing a default, find
what relies on the old behavior, e.g., by searching the CLI, actions, and
extensions for callers of a hub route, and keep it working or migrate it
automatically.
If a break can't be avoided, say so in the PR description.

To run tests, use `uv run pytest`.

To sync the docs and format all the code, run `make format`.

Before pushing a pull request, run `make pr`, which also runs the project's
pipeline, and those of the examples the branch could make stale,
and pushes their outputs, so the pipeline check passes.

Before finishing a change, type-check it. The CLI gate is mypy
(`uv run mypy <changed files>`, or `make check` for the full suite), and the
VS Code editor uses Pylance (Pyright); keep new code clean under both.

Wrap prose in files at natural breakpoints in phrases or punctuation to keep
max line length below 80 characters.

In the docs, MkDocs Material admonitions (`!!! note`, `!!! tip`, etc.) must be
preceded by a `<!-- prettier-ignore -->` comment, or Prettier strips the
admonition body's indentation.

`calkit run` and `calkit status` preprocess the pipeline before asking DVC:
they check environments and clean notebooks, and compiling a LaTeX stage for
them maps its document's components into `_calkit/`, since each generates
dependencies the compiled DVC pipeline reads.
This runs on every call, so only very fast work belongs there, e.g.,
skipping unchanged files by size and timestamp rather than reading them.
Anything slow belongs in a stage.

<!-- TODO: needs human review -->

Name PRs and commits for developers scanning the history: say which part
changed and the outcome, or the symptom a fix removes, rather than how it
works, e.g., "Allow defining figure origins on Overleaf through browser
extension" or "Fix spurious warning for origin not being defined for
something in a directory output".
Name the mechanism only when someone would search for it, e.g.,
"Use native messaging to connect browser extension to local machine".
Use plain verbs, e.g., "Add", "Fix", "Allow", or "Speed up", drop articles,
and cover the whole PR, not just its first change.
Say "current" rather than "this", which has nothing to point to in a title,
e.g., "when current platform has no lock", not "when this platform has no
lock".

<!-- TODO: needs human review -->

Keep a title to about ten words: stack nouns rather than chaining
possessives and prepositions, and leave out what the change replaces, e.g.,
"Open Overleaf figure card links in editor on local machine", not
"Open files linked from figure's card on Overleaf in editor on this machine
rather than hub".

Start a PR description and any GitHub comment with "From <agent name>:",
e.g., "From Claude:", and don't hard wrap their lines, since GitHub wraps
them.

Tests belong in the test module named after the module the exercised code
lives in, e.g., tests for `calkit/cli/new.py` go in
`calkit/tests/cli/test_new.py`. Don't create a new test module for a feature.

Prefer tests that include multiple scenarios to comprehensively test
a feature in one function over many different test functions.

Do not write docstrings in test functions.

Start every TypeScript module, other than tests, with a doc comment saying
what it's for, even if it's one sentence.

Do not put blank lines inside function bodies; separate logical sections with
comments instead. This only applies to blank lines we write, not ones the
formatter inserts, e.g., ruff-format adds one after an in-function import
block. Don't hoist imports to module scope just to avoid those; imports are
kept inside functions to keep CLI startup fast.

Put the imports a function always needs at its top, not partway through;
only an import on a conditional path belongs where it's used.
Module scope is fine for anything that won't slow CLI startup.

Always put a comma after "i.e." and "e.g.".

<!-- TODO: needs human review -->

Text people read in an app, e.g., labels, buttons, statuses, tooltips, and
error messages, uses the fewest words that say it:

- Drop articles, pronouns, and words the layout already implies, e.g.,
  "Run pipeline" rather than "Run the pipeline first", "Creating project"
  rather than "Creating the project", "Make public" rather than
  "Make it public".
- Put the adjective first, e.g., "unsaved changes" rather than
  "changes not saved".
- Name the specific thing, or say the state plainly, rather than
  paraphrasing it, e.g., "Out of date: data/raw.csv modified" or
  "Out of date", not "Out of date: what it's made from changed since it last
  ran".
- Use these terms, in the docs too:
  - "this machine" or "your machine", not "computer"
  - "Select", not "Pick", when asking someone to choose

Don't overzealously split up functions just because they're long.
Functions should usually be used ~3 times before abstracting.
Otherwise, split up long ones into logical sections with comments.
The only exception here is if splitting up a function makes it easier to
write meaningful unit tests.
If a function is only used inside one other function, nest it inside the
caller at the top.

Start function names with a verb, e.g., `get_evidence_kind` rather than
`evidence_kind`, but a function returning a bool may drop its verb when its
name reads as a statement, e.g., `app_installed`.

Don't repeat a module's name in its functions, since they're called through
it, e.g., `calkit.office.app_installed`, not
`calkit.office.office_app_installed`.

Name functions for what they return,
e.g., `get_image_name` rather than `get_image`,
which could just as well return an image.

Name a value for what it holds, so the name tells its type:
a commit hash is `commit_sha`, not `commit`, which reads as an object;
a path is `*_path`; a count is `n_*`.

No spaces on either side of en or em dashes used for ranges or pauses in prose,
respectively.

Never create `helpers` or `utils` modules or packages--tight coupling and
low cohesion architecture.

Keep a subclass in the module of the class it extends,
so a class's variants are found where it's defined.
The only exceptions are classes written to be subclassed,
e.g., `calkit.models.base.Model` and `calkit.cli.core.OptionalValueCommand`,
and classes from other packages, e.g., pydantic's `BaseModel`.

Don't be verbose in comments. One sentence is usually fine, if anything at all.

Write comments with a plain `#`, not Sphinx's `#:` attribute comments, even
above a module constant.

Agents may make minor corrections to prose for human consumption,
e.g., fixing a sentence a change made inaccurate, without changing what it
argues.
Major writing, e.g., a new section or explanation, needs the human
developer's approval first.
Flag any new prose an agent writes as needing human attention:
put a `<!-- TODO: needs human review -->` comment above it in Markdown,
and call it out in the PR description.
