# Design notes: named entities

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from discussions
    with Pete.
    It's a proposal, not a description of what's built.

<!-- TODO: needs human review -->

How a project's important things, e.g., its figures, tables, values,
documents, and comments, could each have a kind and a name,
so they can be referred to anywhere in the project by name rather than by
where they're stored.
Not user-facing.

## Status

<!-- TODO: needs human review -->

Parked on 2026-12-18.
Collaborative document editing ships with paths and keys,
plus the result names Quarto and Markdown already read.
Names wait for a user problem that needs them,
and nothing built meanwhile may take away room for them.
These are decided:

- **One slot takes a name or a path,** called `source` in every format.
  A name has no `/` or `.`,
  and a name wins over a root-level path written without its extension,
  as Quarto and Markdown already resolve them.
- **Link kinds say what something is, not its role:**
  `figure`, `table`, `value`, and `values`.
  Whether a set of values is a result or parameters depends on where it
  sits in the pipeline, which changes,
  e.g., one stage's result is the next one's input,
  and a link in an emailed file shouldn't go wrong when it does.
  The hub and CLI show the role, worked out from the pipeline.
  The released `results` section, questions' `result` evidence,
  and `kind: result` on a stage output keep the word.
- **A value is linked by its own name,
  or by a set's name or path with a key,**
  as documents write it, e.g., `\ckvalue{fit-results}{rmse}`.
- **A result is declared, never implied:**
  <!-- TODO: needs human review -->
  in `results`, or as a stage output of `kind: result`,
  with a name, and a title and description that someone who knows what
  the project is about, but not how it works, could read on their own.
  Naming an output's values doesn't make it a result,
  so a project's results are the findings someone chose to put forward,
  not every JSON file a stage writes.
  A result's values are the keys in it,
  and one file can hold several results, each at its own key.
  `calkit list results` shows each with its values:
  those named in it, or else all its keys.
- **A value and a set of values can't share a name,**
  since allowing it later breaks nothing, and forbidding it later would.
- **Values Calkit stores itself,**
  rather than files a stage writes,
  get a path under `.calkit/`,
  so every entry keeps the `path` older CLIs require,
  and people refer to them by name.
- **Tools write a link's full form,**
  `calkit://<hub>/<owner>/<project>/...`,
  whenever the project is on a hub,
  and only read the short form, `calkit:<path>`, for links typed by hand,
  since a short link copied into another project would point at that
  project's files.
  The host says which hub, not a fixed address,
  so a self-hosted hub or a new domain still reads old files.
- **A value's format stays in its link,**
  as it's an argument in documents, since how a number reads belongs to
  where it's shown.

## Why

A pipeline is a program built from smaller programs.
Its stages are the functions,
and Calkit takes the variables they'd keep in memory and puts them on the
file system,
so the program's whole trace is exposed:
every intermediate result can be seen, checked, reused, and commented on.

A path is that variable's address.
A program refers to its variables by name,
and so could a project:
a document shows `fit-slope`,
a comment is on `figure:fit`,
and neither cares where the file is.
Names make references shorter,
keep them working when files move,
and say what a project is about:
a project is understood by its objects,
its figures, tables, values, documents, and the comments on them,
more than by its directory tree.

Internal things, e.g., a stage's scratch files, can stay unnamed,
reached by path as now.

## What's named today

- **By name already:** stages, environments, subprojects, and references,
as keys in calkit.yaml.
<!-- TODO: needs human review -->
- **By path, with an optional name:** figures, tables, datasets,
  documents, and results, in their sections or on the stage output that
  makes them, and values, i.e., an output's `values`.
  <!-- TODO: needs human review -->
  An entry in `results` with a `key` is the result at that key,
  which documents show by its name alone, as they do a value,
  e.g., `#ckvalue("fit-slope")`;
  a result's name with a key is the value at that key in its file,
  e.g., `#ckvalue("metrics", "n")`, as before values had names;
  a value's name with a key reads its file the same way.
- **By kind, without a name:** a notebook's `cell_outputs`,
  which say each is a `value`, `figure`, or `table`.
- **Comments:** threads in a document's source, with stable IDs;
  comments on PDFs with no source, in review files;
  and comments on figures, notebooks, other files, and the project,
  only in the hub's database
  (see the document editor's
  [notes](document-editor.md#comments-on-everything-else)).

## Proposal

### Identity

An entity is identified by its kind and a name unique among that kind in
the project, e.g., `figure:fit` and `value:fit-slope` can both exist.
The kinds are the objects in [Concepts](../concepts.md).
A path is where an entity is stored, if it's stored on its own:

- **A result**
  <!-- TODO: needs human review -->
  is a set of keys, each with one value, like a pandas
  Series, e.g., `n_samples` 55, `mean` 55.445, and `std` 544.343,
  stored as a file, e.g., JSON, or as a key within one, since a result
  can nest others.
  <!-- TODO: needs human review -->
  It's declared rather than inferred,
  so the project's results are the ones someone chose to name.
- **A table** is rows and columns, like a DataFrame.
- **A value** is one key into a result, e.g., `results/fit.json` and
  `fit.slope`, so it's a first-class entity without a file of its own.
- **Parameters**
  <!-- TODO: needs human review -->
  are the project's inputs, shaped like a result,
  in calkit.yaml's `parameters`,
  and **a parameter** is one of them, by name.
  A notebook stage's own `parameters` are scoped to it,
  and may be templates over the project's, e.g., `'{name}'`.
- **A comment** is an entity whose target is another entity,
  with an anchor within it, e.g., a highlight in a document, a region of a
  PDF, or a notebook cell.
- **The project** is an entity too, so comments can be on it.

Kinds are the existing ones, plus `value` and `comment`.

### Declaring

Names can be declared where the entity is made or where it's described,
and compiling the pipeline merges them into one registry per project:

```yaml
pipeline:
  stages:
    fit:
      kind: python-script
      script_path: scripts/fit.py
      outputs:
        - path: figures/fit.png
          kind: figure
          name: fit
        - path: results/fit.json
          kind: result
          name: fit-results
          title: Line fit to the calibration data
          values:
            - name: fit-slope
              key: fit.slope
results:
  # Part of a file as a result of its own
  - name: sweep-best
    path: results/sweep.json
    key: best
    title: Best point of the parameter sweep
figures:
  # Something no stage makes, or a title for one that a stage does
  - name: setup-photo
    path: figures/setup.jpg
    title: Experimental setup
    imported_from: ...
```

<!-- TODO: needs human review -->

Two entities of one kind with the same name are an error,
as DVC fails on two stages writing one path,
and so are one thing with two names, and a result and a value sharing one,
since `ckvalue` looks in both.
A document showing a name nothing declares shows `??`,
and compiling it reports the name.
A notebook's `cell_outputs` could take a `name` the same way.

### Referring

In YAML and on the command line, an entity is `kind:name`,
e.g., `calkit list comments --on figure:fit`.
A subproject's entities are prefixed with its path,
e.g., `figure:analysis/fit`.

Documents get the kind from the call, so they use the bare name:

```latex
\ckfigure{fit}
The slope is \ckvalue{fit-slope}.
```

```typst
#ckfigure("fit") <fig-fit>
The slope is #ckvalue("fit-slope").
```

One argument is a name; a path and a key still work, so nothing written
today breaks.

<!-- TODO: needs human review -->

A name has no `/` or `.`, so whether an argument is a name or a path is
plain from the argument itself, in every format.
Whether new documents may still use paths is open, below.

### Listing and renaming

`calkit list figures`, `calkit list values`, and so on list the registry,
wherever each entity was declared,
and the hub shows the same list on each kind's page.

<!-- TODO: needs human review -->

`calkit list results` shows each declared result's name, title,
and values as a table of keys and values,
so the project's findings read at a glance,
then lists the results files found but not declared.

Since names are what references and comments hold,
renaming one is the breaking change, not moving a file.
`calkit rename figure fit fit-residuals` would update every document and
comment that refers to it.

### Comments as entities

With entities named, every comment has the same shape:
an ID, a target, an optional anchor, its messages, whether it's resolved,
and an optional issue link.
Where it's kept follows its target:

- **On prose:** in the document's source, as now,
  so it travels with the text and shows in every editor.
- **On anything else:** a tracked file per thread in `.calkit/comments`,
  so concurrent comments don't conflict,
  replacing the copies in the hub's database.

### Self-contained formats

PowerPoint, Word, Google Slides, and Google Docs files get emailed,
copied, and moved away from the project,
so what's in them has to name its component on its own.
They use one URI grammar, the one #2363 introduced for decks,
so one parser reads every carrier:

```text
calkit://calkit.io/owner/project?kind=figure&name=fit
calkit://calkit.io/owner/project?kind=value&name=fit-slope&format=.2f
calkit://calkit.io/owner/project/results/fit.json?kind=value&key=r2
calkit://calkit.io/owner/project?kind=value&name=fit-results&key=rmse
calkit://calkit.io/owner/project?kind=values&name=fit-results
calkit://calkit.io/owner/project/results/fit.json?kind=values&key=fit
calkit://calkit.io/owner/project/data/params.json?kind=values
calkit:figures/fit.png?kind=figure
```

- **A name or a path, never both,**
  since two identities in one link disagree the first time something is
  renamed.
  A component with a name is linked by it.
- **The kind is always given,**
  with the text commands' names, so a figure is a figure in every format.
- **The kinds are `figure`, `table`, `value`, and `values`,**
  <!-- TODO: needs human review -->
  by what something is, not its role, as decided above.
  Others wait until a format needs to treat one differently.
- **One value is `kind=value`,**
  <!-- TODO: needs human review -->
  by its own name with no key (`kind=value&name=x`),
  or by a set's name or path with a key
  (`kind=value&name=fit-results&key=rmse`,
  `.../results/fit.json?kind=value&key=y`).
- **A set of values is `kind=values`,**
  <!-- TODO: needs human review -->
  whether a stage writes it or reads it,
  linked by a name or a path,
  with a key picking a set nested inside,
  and shown as rows of keys and values;
  inserting one inserts all its values.
  A `values` link whose key lands on a single value is refused.
- **Parameters have no link kind yet.**
  <!-- TODO: needs human review -->
  Documents reach them with `ckparam`, giving the stage for one scoped to
  a notebook stage.
  How a parameter given as a list or range, for iterating a stage,
  shows as one value is still open.
- **Names and paths are normalized the same way,**
  and anything leaving the project is refused.
- **Names resolve in the project holding the file,**
  so a fork or a renamed project still reads its own,
  as #2363 does with the project a deck records.

The carrier differs by format,
some of which are still to check:

- **Images:** the alt text title, in PowerPoint, Google Slides, Word
  (`wp:docPr`), and Google Docs (an inline object's title).
- **Values in running text:** a PowerPoint field whose type is the link;
  in Word, a content control (`w:sdt`) with the link as its tag, since
  bookmarks' names are too short and restricted;
  in Google Docs, a named range named by the link.

### Across projects

People who split their work into several projects will want to show
another project's entity by its name, e.g.:

```typst
#ckfigure(project: "calkit.io/someone/something", "their-thing")
```

Imports already do most of this:
an `imported_from` pinned to a commit,
a lock recording the hash of what was brought in,
and the hub telling when the source has changed since.
A reference to another project's entity could be an import declared
inline, which compiling turns into the same thing:

- **Run** brings the entity in at the pinned commit,
  from a local clone or the hub,
  so the build reads a local copy, as it does an import's.
- **Status and staleness** say when the other project's entity has
  changed since the pinned commit,
  as an import's "update available" does,
  without rerunning anything until someone takes the update.
- **Sync** moves the pin forward, and the document reruns as for any
  changed input.
- **The name is the other project's,**
  so a rename there is caught when the pin moves,
  rather than breaking the build before anyone chose to update.

The PowerPoint links in #2363 already name their project,
e.g., `calkit://calkit.io/owner/project?kind=value&name=gain`,
and refuse links to other projects for now;
reading those would go through the same pinned import.

## Open questions

- **Required or optional names.**
  Optional with nudges keeps every project working,
  e.g., `calkit list values` showing values documents reach by path.
  Requiring names on anything a document or comment refers to makes
  references and comments survive moves,
  and few documents use Calkit's macros yet, so now is the time to choose.
- **One place or two.**
  Declaring on stage outputs puts a name next to what makes it,
  and lets compiling catch a stage that stops writing it.
  Top-level sections are one place to look.
  Allowing both means `calkit list` and the hub have to merge them.
- **Sugar on writing.**
  When the hub editor's picker inserts a value that has no name yet,
  it could declare one in the same commit,
  so naming happens without anyone thinking about it.
  `calkit check latex-figures --fix` (#2427) could do the same when
  turning `\includegraphics` into `\ckfigure`.
- **Names across connected projects.**
  An import could bring an entity's name with it,
  or take a new one in the importing project.
- **Migrating comments** from the hub's database into `.calkit/comments`.
