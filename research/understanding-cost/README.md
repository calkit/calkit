# Understanding cost

<!-- TODO: needs human review -->

How much does it cost an agent to understand a research project, and to
extend it, depending on how the project connects its parts? Each trial
gives an agent one task in a fresh copy of one form of the same research,
then grades its answers and the project it leaves behind with
deterministic Python. Tokens read and written are the measure of cost, as
a proxy for the effort a person would spend.

The research is a lab's program of cognitive training trials, one study
per community cohort, each with its own data and scripts, pooled into one
manuscript. It comes in two sizes, 2 and 8 studies, since connections
should matter more as a project grows. The studies share a scoring module
and the protocol's settings, except where a study copied them: studies 2,
5, and 8 copied the scoring function, and 3 and 7 the age range. After the
manuscript was drafted, the shared scoring was fixed (item 4 is
reverse-scored, as the Methods always said), committed, and never rerun,
so the manuscript's results for every study using it, and the pooled
estimate, are out of date. Keeping connections intact while the parts keep
changing is the point.

## Forms

The same research, four ways:

- `paper`: the manuscript, its figures, and the data, without code, as a
  published paper with a data availability statement gives it
- `repo`: the paper plus its code in Git, with the manuscript typed by
  hand and a README saying which scripts to run; connected only implicitly
- `make`: the repo with a Makefile that runs everything, the manuscript
  written from a template with the results
- `calkit`: the repo as a Calkit project, with a pipeline, the manuscript
  written from a template, and a question per study whose answer is
  templated from its results; the agent gets the Calkit plugin

The repo, make, and calkit forms have the same code and history, so they
differ only in how the parts are connected.

## Tasks

- `understand` (`tasks/understand.txt`): a co-author's six questions,
  answered in `ANSWERS.json` without changing the project: which data
  files and which code the pooled effect depends on, which results are
  out of date, the target study's effect with the current code and data,
  which studies a change to the protocol's age range would reach, and
  which studies don't score the test as the Methods say. The paper form
  is graded only on the first and fourth, since it has no code to ask
  about; it gets the fourth only by reimplementing the Methods.
- `extend` (`tasks/extend.txt`): add years of education to the target
  study's model and update everything that depends on it, including the
  manuscript. Graded on the new effect, the manuscript's numbers for that
  study and for the pooled estimate, which is only right if every study
  out of date is rerun too, and damage to the data or other code.

The target study is the middle one (study 1 of 2, study 4 of 8), which
uses the shared code.

## Pipeline

Every result comes from a stage in `../calkit.yaml`:

| Stage                           | What it makes                                         |
| ------------------------------- | ----------------------------------------------------- |
| `build-understanding-templates` | `templates.tar.gz` and `templates.json`               |
| `build-understanding-reference` | `reference/size-<n>.json`: each size's answers        |
| `verify-understanding-graders`  | `verification/summary.json`: graders on known answers |
| `understanding-cost-batch-<b>`  | `runs/<b>/`: a batch of trials (frozen)               |
| `grade-understanding-<b>`       | `grades/<b>/`: each run's grade                       |
| `summarize-understanding-cost`  | `../results/understanding-cost.json` and `.md`        |

Trials run the way the agent reliability benchmark's do, reusing its
harness from `../agent-reliability/bench`: a headless Claude Code session
with project settings only, auto permissions, a scratch folder outside
the repo, and the Calkit plugin for the calkit form only.
