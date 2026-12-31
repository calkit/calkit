# Running and logging

When the pipeline is run with the `calkit run` command,
Calkit will first compile the pipeline into a DVC pipeline
with its dependencies set based on [environment](../environments.md)
lock files, such that a change in an environment causes a rerun.

Before running, and before `calkit status` checks the pipeline,
Calkit also prepares files the stages depend on that aren't stored in the
project.
It checks environments and writes their lock files,
and cleans the outputs out of notebooks.
While turning each `latex` stage into a DVC stage, it also copies the
components the document includes with
[Calkit's commands](../latex.md#including-project-components) beside it.
These steps are quick when nothing has changed, so they run every time.

Each successfully completed stage is recorded in
`.calkit/stage-runs.json`, which is intended to be committed
to the project's Git repository.
This records when it ran, in which environment
(and which option any `switch` environment used),
with which version of Calkit,
and on which machine.
A stage that runs an app no environment pins,
e.g., an Inkscape export,
also records which version of that app it ran.
The entry is replaced each time the stage runs,
so the file describes how the current outputs were made,
and its Git history is the stage's run history.
It also records the commit the run started from,
whether there were uncommitted changes,
and a checksum of the stage's `dvc.lock` entry after it ran.
`calkit check stage-runs` reports any stage whose `dvc.lock` entry
doesn't match its recorded run,
e.g., after `dvc commit` of an edited output.

If the `--log` option is specified,
DVC logs will be sent into `.calkit/logs` while the run is executing,
and after it's complete, run metadata,
including system information such as foundational dependency versions,
will be saved to a JSON file in `.calkit/runs`.
Again, these can be helpful for traceability and
diagnosing reproducibility issues down
the road, e.g., if the project is being run on multiple machines and
the results are different between them.
Without `--log`, these are saved in `.calkit/local`, which is kept out
of version control.

The run metadata can be queried and analyzed, for example,
with [DuckDB](https://duckdb.org):

```python
import duckdb

duckdb.sql(
    """
        select
            system.node_id,
            system.calkit_version,
            cast(end_time as timestamp)
                - cast(start_time as timestamp) duration,
            status
            from '.calkit/runs/*.json'
            where dvc_args = '[]'
    """
)
```

```
┌─────────────────┬────────────────┬─────────────────┬───────────┐
│     node_id     │ calkit_version │    duration     │  status   │
│      int64      │    varchar     │    interval     │  varchar  │
├─────────────────┼────────────────┼─────────────────┼───────────┤
│ 138587250590302 │ 0.26.0         │ 00:00:02.481729 │ completed │
│ 138587250590302 │ 0.26.0         │ 00:00:02.57566  │ completed │
│ 138587250590302 │ 0.26.0         │ 00:00:04.728486 │ completed │
│ 138587250590302 │ 0.26.0         │ 00:00:08.676203 │ completed │
└─────────────────┴────────────────┴─────────────────┴───────────┘
```

<!-- TODO: needs human review -->

### Marking stages up to date without running them

Sometimes you know that running a stage again would change nothing,
e.g., after renaming a variable,
or when adding a stage to the pipeline for results it has already made.
To say so rather than wait for an expensive run:

```sh
calkit update stage simulate --mark-repro "Only renamed a variable"
```

This can take several stages,
and items of an iterated stage, e.g., `simulate@baseline`.
Items whose outputs aren't on this machine are left as they were.
If any can't be recorded, none are.
If a stage uses `detect_inputs`, its inputs are detected again first,
which doesn't run it.
A notebook run outside the pipeline, e.g., in Jupyter,
can be marked if it was saved with the outputs of running all of its cells
once, in order, without an error.
Calkit can't tell if a cell was edited after it was run,
so check that none were.
If the notebook shows something other than the copy from its last run,
you're asked to say which one you mean by removing the other,
since either could be newer.

Your Git name and email, the time, your reason,
and what was out of date are recorded in `.calkit/stage-runs.json`,
along with the last recorded run
and anyone else's word since then.
If Git has no email for you, you're asked for one,
which is saved in the repo's Git config.
`calkit check stage-runs` lists each stage that rests on someone's word,
as does `calkit describe file` for what it made.
Running the stage again replaces this with a record of the run.

Prefer this to `dvc commit`,
which leaves no record of who decided the outputs were current or why,
and saves them for DVC to bring back later as if a run had made them.
