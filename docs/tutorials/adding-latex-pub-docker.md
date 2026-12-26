# Adding a LaTeX publication from a template

<!-- TODO: needs human review -->

Have you ever wanted to collaborate with a team on a LaTeX article,
but have ran into roadblocks getting everyone on the team to install the
correct dependencies?
This can be especially difficult if different team members are using different
operating systems.
However, this is a perfect use case for building the paper in a
TeX Live environment,
which Calkit installs the same way on every machine.
Here's how to do that by creating a publication in your project
and specifying a LaTeX template and environment in which to build it,
all with one command:

```sh
calkit new publication \
    --title "This is the title" \
    --description "This is the description of the paper." \
    --kind journal-article \
    --template latex/article \
    --environment latex \
    --stage build-paper \
    ./paper
```

<!-- TODO: needs human review -->

What happens when we do this:

1. A new publication is added to `calkit.yaml`.
1. A new TeX Live environment called `latex` is added to `calkit.yaml`.
   The pipeline stage depends on that environment's specification,
   so if our environment changes, that stage will be rerun.
1. Files from a LaTeX template called "article" are copied into the `./paper`
   directory.
1. A new `latex` stage called `build-paper` is added to the pipeline in
   `calkit.yaml`.
   Its inputs are the files the document reads from `./paper`,
   e.g., its class, style, and bibliography files,
   and its output is the PDF built from the template's target file.
   Note that you can add more inputs to the resulting pipeline stage
   with the `--dep` and `--deps-from-stage-outs` options.
1. A Git commit is made automatically to add all of these files to the repo.
   Note this can be disabled with the `--no-commit` option.

<!-- TODO: needs human review -->

You usually won't need to add inputs to the stage later.
Figures and other files the document includes with Calkit's commands,
e.g., `\ckfigure`,
are picked up whenever the pipeline runs.
For anything else, e.g., a file the document reads some other way,
add it to the stage's `inputs` in `calkit.yaml`.
See [LaTeX inputs](../latex.md#inputs) for details.
