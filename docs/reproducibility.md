# Reproducibility

```mermaid
graph LR
    A[Inputs] --> B[Process definitions]
    B --> C[Outputs]
```

Reproducibility can be defined as:

> Given the inputs and process definitions, it's possible to generate the
> same outputs.

Basically this means that if you have the code and data and run them,
you get the same figures, tables, numerical results, etc.

Inputs are not limited to code and data, however.
They may include, but are not limited to:

- Raw data files
- Source code
- Configuration files
- Text files, e.g., for a manuscript
- Diagrams created with drawing tools like Inkscape
- Computational environment specifications
- Word documents
- CAD files
- Computational meshes, if created manually/interactively

In other words, the inputs are _primary artifacts_.
They were created from nothing or acquired from elsewhere,
either by humans or AI agents.

The main output of a research project is the article itself,
which is typically in PDF form.
This output is typically composed of the text input and some intermediate
outputs or _secondary artifacts_
like figures, tables, and numerical results.

Process definitions describe how to turn the inputs into the outputs.
For example:

> Run the analysis script with these arguments.

> Create the computational environment from the requirements.txt file.

> Compile the LaTeX source file to generate the PDF.

## Measuring reproducibility

A more measurable definition of reproducibility would be:

> The inverse of the time it takes to verify that the outputs
> truly reflect the inputs and process definitions.

One way to verify a project's reproducibility is to rerun all the processes
and compare the outputs to those published.
However, this can take a long time for projects with computationally
expensive steps.

Thankfully,
this definition leaves open the possibility of not needing to rerun expensive
processes by having some sort of traceability on the outputs,
e.g., a `dvc.lock` file in a Calkit project.
If we can trace through the entire path,
we can know the exact [provenance](provenance.md).

With this measurement methodology,
a study that shares no code and data will be very hard to reproduce,
if not impossible.
One that shares data but no code will be a little better.

The gold standard is sharing code, environment lock files, and a
fully-automated pipeline with file content-based tracking.
Barring misconduct,
a single command (`calkit status` for a Calkit project) is then enough to
tell whether every derived output is up-to-date with respect to its
declared inputs.
Note that this does not by itself establish where those inputs came from,
which is why primary artifacts declare their own origins
(see [provenance](provenance.md)).

## AI agents and provenance

AI coding agents can accelerate research workflows,
but they must be used carefully to preserve provenance.
The key rule: agents create primary artifacts;
the pipeline creates secondary ones.

An agent should write or modify source code, configuration, and
`calkit.yaml`—inputs that humans could also produce.
It must not run scripts in
its own session and commit the results,
though it can run them for debugging purposes.
If an agent executes a script and saves
the output figure directly, there is no reproducible record of the environment
or inputs used,
and `calkit status` will not flag the output as stale when those
inputs change.

The correct pattern is identical to what a human should do:

1. The agent writes or edits code and defines pipeline stages in `calkit.yaml`
2. The agent, a human, or a CI check runs `calkit run`, which executes the
   pipeline and produces all derived outputs with full provenance saved

See [Use with AI tools](ai-tools.md) for setup instructions for specific tools.

## Consequences of poor reproducibility

One obvious consequence of poor reproducibility is that
the research may not be trustworthy.
The steps claimed to have been taken to produce evidence to back up a
conclusion may not have actually been taken as described.
This could simply be due to a lack of knowledge or memory,
or the steps may have been described imprecisely.
Peer review is supposed to catch these sorts of instances in theory,
but doing a reproducibility check is often a large undertaking.

Furthermore,
poor reproducibility indicates inefficient and error-prone project management
practices.
If multiple scripts/notebooks/commands need to be rerun to verify all outputs
are up-to-date,
it's more likely that they will be skipped,
especially if they are expensive.
The project may therefore end up in an inconsistent state,
which may lead to publication of incorrect results.
When iteration is slow and/or painful,
fewer iterations will be done,
and more iterations typically produce higher quality results.
It is therefore important to automate research projects,
i.e., to keep them highly reproducible throughout their life cycles.
