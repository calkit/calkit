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

The release was created with `--latest=false`, so the CLI's release stays
marked as the latest:

```sh
gh release create workshop/caltech-2026 --latest=false \
    --title "Caltech workshop, 2026" \
    training/caltech-2026/starter-paper.zip \
    training/caltech-2026/starter-analysis.zip
```
