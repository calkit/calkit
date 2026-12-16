# Questions, hypotheses, answers, and evidence

The whole purpose of collecting and analyzing data, creating artifacts,
and calculating numbers is to produce evidence to support answers to
questions.
Calkit connects these together through the metadata in `calkit.yaml`.

Take this example:

```yaml
questions:
  - question: How does the system respond to increasing $x$?
    hypothesis: The value of $y$ increases linearly with $x$.
    approach: Measure $y$ at ten values of $x$ and fit linear and quadratic
      models to it.
    answer: $y$ increases quadratically with $x$, not linearly
      ($R^2 = {r2:.3f}$ for the quadratic fit).
    evidence:
      - kind: figure
        path: figures/x-vs-y.png
      - kind: value
        path: results/summary.json
        key: r_squared_quadratic
        name: r2
      - kind: publication
        path: paper/paper.pdf
        section: "3.2"
        label: sec:scaling
```

Early on in the project, we may start with a question,
then add a hypothesis and the approach we'll take to answer it,
then an answer with some evidence.
The approach is one sentence on how the question is answered.
The evidence references artifacts created by the project pipeline,
so each answer can be traced back to the raw data and code behind it,
as long as the pipeline is up to date.
`calkit show question` prints a question as Markdown,
including the pipeline stages behind its evidence,
worked out from the pipeline itself, so they never need to be written down.
`calkit list questions`, or `calkit ls q` for short,
lists every question with a row of letters,
H A V V,
for whether it has a hypothesis, an answer,
and has been verified and validated.
Together, the questions form a structured summary of the project's
findings,
and the natural place to start when reviewing a project.

## Evidence

<!-- TODO: needs human review: the last item of this list -->

There are a few kinds of evidence:

- `figure`, `table`, and `publication` refer to an artifact by path.
- `document` refers to a written document by path, e.g., a Markdown
  write-up, without declaring it as a publication.
- `result` refers to a whole results file,
  optionally naming several `values` inside it.
- `value` refers to one value inside a JSON or YAML results file,
  found by its `key`.
- An entry with no `kind` cites a file as it is, by its `path`,
  optionally at some `lines`; see [citing a file](#citing-a-file).

A `result` entry with a `key` is the older way of writing a `value` entry.
It still works, but new entries should use `kind: value`.
Likewise, an entry with no `kind` that has a `key` or `values` is a
`result`, since that's how results used to be written.

Evidence should come from somewhere the project records.
A `value` must be in a file produced by a pipeline stage, or declared
under `datasets` with `imported_from` if another project computed it.
Otherwise it's a number someone typed in, which can't be traced or kept
up to date, so `calkit check questions` reports it as an error.
Other kinds of evidence can also be declared under `figures`, `datasets`,
or `publications` with `created_by`, e.g., for a hand-drawn schematic.
Evidence with no record at all is reported as `unattributed`, which is a
warning.

<!-- TODO: needs human review -->

A file inside a directory that a stage lists as an output is produced by
that stage, so a stage can write several files into one output directory
and each can be cited without being listed.

## Reading values from results

A `value` entry reads one value from a results file and gives it a name:

```yaml
evidence:
  - kind: value
    path: results/scan.json
    key: features.0.p-family-wise-all
    name: p
  - kind: value
    path: results/scan.json
    key: leading-feature
    name: leader
```

The key is split on dots and used to walk into nested objects,
with integers indexing into lists,
so `features.0.p-family-wise-all` reads a field of the first feature.
At each level, the longest run of parts that names a key is used,
so keys that contain dots work at any depth,
e.g., `sweep.back_off_1.50_k.failed` reads `failed` from the
`back_off_1.50_k` entry of `sweep`.

The `name` defaults to the key, so it can be left out when the key is
already a good name.
Names must be unique within a question.

When several values come from one file,
e.g., the outputs of one calculation,
a `result` entry can name them together, like the fields of a struct
or object,
mapping each name to its key:

```yaml
evidence:
  - kind: result
    path: results/calibration.json
    values:
      worst: reference.worst_ratio
      mean: reference.mean_ratio
      margin: reference.minimum_safety_margin_k
```

Each value works just like a `value` entry's:
it can be used in the text and in conditions,
and it's checked and compared with history on its own.
A `result` takes either `values` or the older `key`, not both.

## Putting numbers in the text

The value behind a `value` entry is never copied into `calkit.yaml`.
To use it in the `answer`, `hypothesis`, `approach`, `rationale`, `notes`,
or an evidence `explanation`, write its name in braces, optionally with a
Python format spec, `r` for
[significant figures in full](latex.md#formatting-values), e.g.,
`{rate:.2r}`, or `m` for
[scientific notation as math](latex.md#formatting-values), e.g.,
`{rate:.2m}`:

```yaml
answer: The closure cuts the error by about {improvement:.1f}x.
```

`calkit show question` shows the text with these placeholders filled in
from the results files, so the number always matches what the pipeline
produced.
Use `--raw` to see the text as written.

Braces are Python's format syntax, so a brace meant to stay in the text
has to be doubled, e.g., `\frac{{a}}{{b}}`.

## Conditional answers

Sometimes the wording of an answer depends on a value, e.g., whether a
result is significant.
In that case, the answer can be written with `if`, `elif`, and `else`
branches:

```yaml
answer:
  if p < 0.05: "{leader} predicts where staging pays (rho {rho:+.2f})."
  elif p < 0.1: There is weak evidence that {leader} predicts it.
  else: No measured feature predicts where staging pays.
```

The branches are tried in order, and the first whose condition holds is
used.
Placeholders in it are then filled in as usual.
Quote a branch that starts with a brace, since YAML would otherwise read
it as a mapping.

Conditions use the names of `value` evidence.
They can compare values, including chained comparisons like
`0.05 <= p < 0.1`, combine them with `and`, `or`, and `not`, and do
arithmetic like `n / 2 > 8`.
A true/false value can also be used on its own,
e.g., `passes and not flaky`,
but other values have to be compared,
so a number is never read as true or false.
Function calls and attribute access aren't allowed.
Since conditions are Python expressions, the names in them must be valid
Python identifiers.
For a key like `paired-gain`, set `name` to something like `gain`.

Writing the branches before running the pipeline makes the threshold part
of the claim.
When the pipeline runs again, the answer updates to match the new result.
`calkit check questions` checks every branch, so a mistake in one that
doesn't currently apply still shows up.

## Declaring before answering

Write the question, hypothesis, and approach down before running the
analysis that answers them.
The project's history then shows that they came first.
This matters most when an AI agent does the analysis:
it can try many variations in seconds, and the code left behind shows only
the one it kept.
With the approach declared up front, a reviewer can check the code against
it, rather than against the agent's account of what it did.
Conditional answers work the same way:
writing the branches first makes the threshold part of the claim.

## Recording why an approach was chosen

<!-- TODO: needs human review -->

An approach is usually one choice among several,
e.g., one statistical model, one way of removing a trend,
or one dataset among those that could have been used.
A reader who sees only the approach can't tell whether the answer depends
on that choice.
The `rationale` says why the approach was chosen over the alternatives:

```yaml
questions:
  - name: detrending
    question: Do the sensitivities come from the trends themselves?
    approach: Fit a linear time term alongside the predictors.
    rationale: Detrending the predictors first gives the same coefficient
      ({beta_detrended:.2f} vs. {beta:.2f}), and first differencing gives
      {beta_differenced:.2f}, so the result doesn't depend on how the
      trend is removed.
    answer: No; they come from year-to-year covariability.
    evidence:
      - kind: result
        path: results/detrending.json
        values:
          beta: time_term.beta
          beta_detrended: detrended.beta
          beta_differenced: differenced.beta
```

The alternatives are run by the pipeline, like the approach,
e.g., as a stage that iterates over each method,
so their results are evidence the rationale can cite and template in,
rather than claims about runs nobody can see.
This keeps decisions with the question they bear on,
instead of in a separate log,
and a validation covers the rationale along with the answer.
An alternative that was simply wrong, e.g., a bug,
needn't stay in the pipeline;
the project's history records it.

## Checking questions

```sh
calkit check questions         # Exits with an error if something is wrong
calkit check questions --json  # For tools
```

Each answered question is reported with one of these statuses:

- `ok`: the evidence exists and is current.
- `stale`: a stage that produces some of the evidence is out of date, so
  the pipeline needs to be run.
- `frozen`: some of the evidence comes from a frozen stage.
  Cite a `git_ref` on the evidence to pin the version the answer is
  based on.
- `missing`: some of the evidence doesn't exist.
- `error`: a reference is broken, e.g., a key that isn't in its file,
  a placeholder or condition naming no evidence, a publication label that
  can't be found, or a value no stage computes.

`stale`, `missing`, and `error` fail the check.

The check also notes any evidence that has changed since the question was
last edited in `calkit.yaml`, according to Git history, or `dvc.lock` for
DVC-tracked files.
This doesn't fail the check, since the answer may still be correct,
but it's a sign the answer should be read again.
If it still holds, [validate it](#verifying-and-validating-answers) to
record that.

Checking questions is separate from `calkit status` because it needs to
read the history of `calkit.yaml`.

## Verifying and validating answers

Before trusting an answer, someone should check it,
and there are two different things to check.
The terms come from computational science and engineering,
where they're often summed up as:

> Verification: Are we solving the equations right?

> Validation: Are we solving the right equations?

For a question in a Calkit project,
verification means checking that the implementation matches the approach,
i.e., that the pipeline stages behind the evidence do what the approach
says they do.
If the approach says we fit linear and quadratic models to $y$ at ten
values of $x$,
verifying means reading the code and confirming that's what it does.

Validation means checking that the answer is justified.
Does the approach make sense for the question?
Does the evidence actually back up the answer,
and is the reasoning logical?
An answer can be verified and still not valid,
e.g., if the quadratic fit only wins on $R^2$,
which an extra parameter can never make worse.

Basically, verification is about the code,
and validation is about the argument.
They don't need to be done by the same person,
e.g., someone who knows the code can verify,
and a domain expert can validate.

Sign off on a question with `calkit update question`:

```sh
calkit update question 1 --verify "fit.py fits both models as stated."
calkit update question 1 --validate "The linear fit's residuals curve."
```

Each adds a sign-off with your name and email from Git and the time,
replacing any earlier one of yours of the same kind:

```yaml
questions:
  - question: How does the system respond to increasing $x$?
    # ...
    verifications:
      - by:
          name: Ada Lovelace
          email: ada@example.org
        date: 2026-10-05 14:32:10-04:00
        notes: fit.py fits both models as stated.
    validations:
      - by:
          name: Ada Lovelace
          email: ada@example.org
        date: 2026-10-05 14:32:11-04:00
        notes: The linear fit's residuals curve.
```

Add `--with-ai` to note any AI tools used,
e.g., `--with-ai "Claude Opus 5.5"`.

A sign-off covers the project as it was when it was added,
and goes stale when what it vouches for changes:

- A verification goes stale when the approach changes,
  or any of the question's stages does,
  i.e., its definition in `calkit.yaml`,
  or a dependency `dvc.lock` lists for it, such as its script.
- A validation goes stale when the question, hypothesis, approach,
  rationale, or answer changes, or any of its evidence does,
  including evidence pinned to a branch or tag that has moved since.

Editing a question's `notes` doesn't make either stale.
Nor does rewrapping its text, since a line break reads as a space,
though a blank line does, since it starts a new paragraph.
A stale sign-off fails `calkit check questions` until someone signs off
again.
A question nobody has signed off on doesn't fail the check.

Because every answer leads to its evidence and the stages behind it,
a project can be verified and validated a little at a time as the work
goes, rather than all at once at the end.

## Quoting questions and answers in a LaTeX document

A `questions-to-latex` stage renders every question, hypothesis, approach,
rationale, answer, and note,
with conditionals resolved and values filled from their evidence,
into a LaTeX command the document can quote from:

```yaml
questions:
  - name: staging
    question: Does staging help?
    answer: Yes, by {gain:+.3f}.
    evidence:
      - kind: value
        path: results/summary.json
        key: gain
        name: gain

pipeline:
  stages:
    questions-tex:
      kind: questions-to-latex
      command_name: questions
      outputs:
        - paper/questions.tex
```

```latex
\input{questions.tex}
...
\questions[staging.answer]
```

Each field is keyed `<question>.<field>`, where the question is its `name`
or its 1-based position, and the field is `question`, `hypothesis`,
`approach`, `rationale`, `answer`, or `notes`.
Give a question a `name` if a document quotes it, since positions change
when questions are added or reordered.
A key that doesn't exist renders as `??`.

The stage depends on the questions in `calkit.yaml` and on every file
they cite as evidence, so the text is rebuilt when an answer or a value it
reads changes.
Unlike the display in `calkit show question`, a placeholder that can't be
filled is an error here rather than being left in the text.
The same output can be written without a stage with
`calkit latex from-questions -o questions.tex`.

## Pointing at the publication

The reasoning behind an answer belongs in the publication.
A `publication` evidence entry can point to it: `section` is for the
reader, e.g., `"3.2"` or `Results`, and `label` is a LaTeX label in the
source, e.g., `sec:scaling`.
`calkit check questions` checks that the label still exists in the source
of the LaTeX stage that builds the publication.
This keeps answers short, with the numbers coming from `value` evidence
and the argument in the publication.

When the reasoning lives in a document that isn't a publication, e.g.,
notes kept in `docs/`, cite it with `kind: document` and a `section`.
A document has to be built by a pipeline stage, usually a Markdown stage
that injects its numbers from the results, so they're checked like any
other evidence and reported stale when their stage is.
Like a value no stage computes, a document written by hand is an error,
since nothing checks what it says.
For a Quarto stage, cite what it renders, e.g., the HTML or PDF, rather
than the `.qmd` source, since its numbers are only computed on render.

```yaml
evidence:
  - kind: document
    path: docs/notes.md
    section: Method
```

<!-- TODO: needs human review -->

## Citing a file

Some evidence is neither a result nor a document,
e.g., an AI agent's log, an excerpt of a session transcript, a script,
or a raw output.
Cite it by its `path` alone, leaving out `kind`,
and point at the `lines` that matter, as a single line or a range:

```yaml
evidence:
  - path: results/trace/run-1/RESULTS.md
    lines: 8
    explanation: The write-up states the wrong modulus here.
  - path: results/trace/run-1/transcript.txt
    lines: 12-20
    explanation: The command that printed it, with its output.
```

A `kind` of `null` means the same as leaving it out.
`calkit check questions` checks that the file exists, at the `git_ref` if
there is one, and that the file still has the cited lines,
reporting a broken reference if it doesn't, since lines that are gone
mean the citation has rotted.
Like a figure, a file nothing records the origin of is reported as
`unattributed`, and one whose stage is out of date is reported stale.

A file inside a directory tracked by DVC as one output is compared with
the directory's hash in `dvc.lock`, since DVC doesn't record one per file,
so any change in the directory counts as the file changing.

A question that is still open should have no `answer`.
Use `notes` to say why it's open and what would settle it.

<!-- prettier-ignore -->
!!! note
    These records are designed to be compatible in spirit with the
    [ASTRA](https://github.com/LightconeResearch/astra-spec) analysis
    specification, whose evidence entries likewise cite an analysis
    artifact by identifier, note the commit it came from, and carry a
    selector locating the claim within a document.
