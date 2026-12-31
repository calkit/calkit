# Manual steps

Sometimes there are steps in a pipeline that are too cumbersome to
automate,
but are not complex enough to warrant defining an entire
[procedure](../tutorials/procedures.md).
Or maybe they will not need to be iterated much,
so automation would not be worth the trouble.

<!-- TODO: needs human review -->

For example,
imagine you want to save a mesh snapshot image from a CFD simulation using
[ParaView](https://www.paraview.org/).
You can add a `manual-step` stage to the pipeline in `calkit.yaml`,
which pauses the pipeline,
opens ParaView,
and displays a message with instructions:

```yaml
# In calkit.yaml
pipeline:
  stages:
    save-mesh-snapshot-isometric:
      kind: manual-step
      message: >-
        In ParaView, save isometric mesh image to
        figures/rans-mesh-snapshot-isometric.png
      open:
        app: ParaView
        path: sim/cases/k-epsilon-ny-40/case.foam
      inputs:
        - sim/cases/k-epsilon-ny-40/constant/polyMesh
      outputs:
        - figures/rans-mesh-snapshot-isometric.png
```

<!-- TODO: needs human review -->

The step only runs when its inputs change,
e.g., when the mesh is regenerated.
`open` always names the app,
since the default app for a file differs between machines,
and `path` is the file to open in it, which must already exist.
The outputs are kept in place while the step runs,
since they're what you replace.
After you press Enter,
Calkit checks that each output exists and has changed,
asks whether to keep any that are unchanged,
and then continues with the rest of the pipeline.
Since a manual step needs someone there to do it,
it fails rather than waiting when the pipeline runs unattended,
e.g., in CI.

<!-- TODO: needs human review -->

The stage runs the `calkit manual-step` command,
which you can also call from a stage written by hand in `dvc.yaml`.
See `calkit manual-step --help` for its options.
