# Caltech workshop, 2026

<!-- TODO: needs human review -->

Materials for the Caltech workshop on making an Overleaf paper reproducible,
which follows the [Overleaf paper tutorial](../../docs/tutorials/overleaf-paper.md).

## Agenda

<!-- TODO: needs human review -->

The goal is to connect every figure, table, and number in the starter paper
to the code and data that make it, and to find and fix the mistakes planted
in it: a number updated in one place but not another, a method the text
describes inaccurately, and two references that don't check out.
That's verification; validation is out of scope.

The workshop is 2 hours: 1.5 hours of content, then lunch.
The times are estimates, not yet tried, and assume everything under the
tutorial's Setup is installed before people arrive.

| Minutes | Part                                                             |
| ------- | ---------------------------------------------------------------- |
| 0–10    | Why: stale results and forgotten origins; the goal               |
| 10–25   | Get the starter files, connect the paper to the analysis         |
| 25–50   | Connect the components, including the diagram; find stale number |
| 50–60   | Read the code behind the number; fix the sentence                |
| 60–70   | Change the diagram and watch the paper react                     |
| 70–80   | Check the references; have an agent add something                |
| 80–90   | Release, data availability statement, wrap up                    |
| 90–120  | Lunch; own papers and questions                                  |

The tutorial's "Add something new", VS Code, and agent sections are one part
here.

## Starter files

The `caltech-2026-starter` stage makes the starters the tutorial links to with
`make-starter.py`: `starter-paper.zip`, the Overleaf project, and
`starter-analysis.zip`, the analysis folder and the spectrophotometer's
folder next to it.
They're downloaded from the `workshop/caltech-2026` release, so after
changing them, run the pipeline and update the release's files:

```sh
calkit run caltech-2026-starter
gh release upload workshop/caltech-2026 --clobber \
    training/caltech-2026/starter-paper.zip \
    training/caltech-2026/starter-analysis.zip
```

The release was created with `calkit new release`, which titles it with its
tag, leaves the CLI's release marked as the latest,
and records it in `calkit.yaml`.
That record is a commit on the current branch,
so run it from a branch and open a pull request for it:

```sh
calkit new release --name workshop/caltech-2026 --to github \
    training/caltech-2026/starter-paper.zip \
    training/caltech-2026/starter-analysis.zip
```
