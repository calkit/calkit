# Caltech workshop, 2026

<!-- TODO: needs human review -->

Materials for the Caltech workshop on making an Overleaf paper reproducible,
which follows the [Overleaf paper tutorial](../../docs/tutorials/overleaf-paper.md).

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
