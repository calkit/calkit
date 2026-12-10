# High performance computing

Calkit projects can help simplify working on high performance computing (HPC)
clusters and their job schedulers.
In general, what you'll want to do is clone the project there,
run your pipeline (perhaps only certain stages), commit the results,
then push them up to the hub.

This is different from a more ad hoc workflow where you might copy a few
files to the cluster, run some jobs, then copy the results back manually.
In the Calkit workflow, we are keeping track of all of the inputs and outputs,
so we retain a complete history of how all outputs were produced.
This can come in handy later on when it's time to do more iterations,
e.g., after journal article reviews come back.

<!-- prettier-ignore -->
!!! tip
    Use VS Code's "remote host" feature to connect to your cloned project
    folder on the HPC.

Calkit supports defining both SLURM and PBS job schedulers as environment
kinds in which to run pipeline stages.

```yaml
environments:
  cluster1:
    kind: slurm # Or `pbs`
    host: cluster.myuni.edu # Optional
    default_options: # Optional
      - --gpus=1
    default_setup: # Optional
      - module purge
      - module load something/cool
    max_concurrent_jobs: 2 # Optional; see "Limiting queue usage"
  my-conda-env:
    kind: conda
    path: environment.yml
```

The `host` for a cluster scheduler environment is optional.
It can be useful to define for the sake of documentation,
to ensure certain pipeline stages only run on certain clusters,
or to invalidate cached outputs if the host changes.

`shell-script`, `shell-command`, and `command` stages can run directly in
`slurm` or `pbs` environments, e.g.,:

```yaml
pipeline:
  stages:
    my-script:
      kind: shell-script
      environment: cluster1
      script_path: scripts/run-job.sh
      args:
        - my-case
        - --steps=1
      inputs:
        - config/simulation.txt
      outputs:
        - path: results/raw
          storage: null # If the results are too large to push to the hub
```

It's also possible to use a nested environment, e.g., if you want to run
a Python script in a Conda inner environment with a SLURM or PBS outer
environment:

```yaml
pipeline:
  stages:
    my-python-script:
      kind: python-script
      script_path: scripts/run.py
      environment: cluster1:my-conda-env # Note the `:` between env names
      inputs:
        - results/raw
      outputs:
        - results/summary.csv
```

In this case, Calkit will first ensure the Conda environment matches its spec
and/or lock file, then run the Python script with the job scheduler.

It's generally a good idea to run the pipeline with something like `tmux`,
but it's also okay to log off and return to rerun `calkit run`.
Job status will be saved so they are not resubmitted.
If a job has finished and the pipeline is up-to-date, it won't be rerun.
On the other hand, if something failed or one of the input files has changed,
you'll be able to see that with `calkit status`.

<!-- TODO: needs human review -->

## Connecting to a cluster

When `host` names another machine, e.g., a cluster's login node,
`calkit run` submits that environment's jobs there over SSH,
so it has to answer without a prompt.
`calkit new slurm-env` and `calkit new pbs-env` check that when given a
`--host`.
If it can't be reached, at a terminal they offer to add an entry for it to
`~/.ssh/config`, asking for its address and your username there.
They never change an entry that's already there.

Many clusters ask for a second factor, e.g., Duo, every time you log in,
which no SSH key gets past.
For those, accept the offer to share one connection,
which adds the `Control*` options to the entry:

```text
Host cluster1
    HostName login.cluster.myuni.edu
    User me
    ControlMaster auto
    ControlPath ~/.ssh/cm-%C
    ControlPersist 8h
```

Then open a connection, answering its prompts,
which later ones reuse until it's been unused for 8 hours:

```sh
ssh cluster1
```

Calkit offers to run that for you and checks again after.
Without a terminal, it only warns, saying what to add and run,
and `--no-check-host` skips the check.

<!-- TODO: needs human review -->

`calkit run` checks each host once, before running anything,
when a stage that submits jobs there would run,
so it doesn't connect for stages that are up to date.
At a terminal it offers the same setup,
and otherwise stops, saying what to add and run.
It doesn't check with `CALKIT_MOCK_SCHEDULER` set.

## Options and setup

Default job options and setup commands can be defined at the environment
level, and these can be ignored, replaced, or extended (via merging)
for individual pipeline stages as shown
in the example below.

Note that `options` sit under `scheduler`, since they only mean something
to a scheduler, while `setup` sits on the stage itself:
a stage on a [`system` environment](environments.md#setup-commands) has
setup commands and no scheduler at all.
Setup commands written under `scheduler` are still read, so an existing
project keeps working.

```yaml
pipeline:
  stages:
    my-python-script:
      kind: python-script
      script_path: scripts/run.py
      environment: cluster1:my-conda-env
      scheduler:
        env_default_options: replace # Default; can also be `ignore` or `merge`
        options:
          - --account=mylab
          - --gpus=2
          - --time=120
      env_default_setup: replace # Default; can also be `ignore` or `merge`
      setup:
        - module purge
        - module load something/else
      inputs:
        - results/raw
      outputs:
        - results/summary.csv
```

## Running jobs in parallel

By default, Calkit submits scheduler jobs one at a time, waiting for each to
finish before submitting the next.
This keeps execution predictable for ordinary stages.

The exception is a stage that uses `iterate_over` to sweep over a list of
values.
Because each iteration is an independent job, Calkit submits them all at once
and lets the cluster's own scheduler queue them according to available
resources---the scheduler, not Calkit, decides how many actually run at the
same time.

```yaml
pipeline:
  stages:
    sweep:
      kind: shell-script
      environment: cluster1
      script_path: scripts/run-case.sh
      args:
        - "--Re={Re}"
      iterate_over:
        - arg_name: Re
          values: [1000, 2000, 4000, 8000]
      outputs:
        - results/Re-{Re}.csv
```

The four `Re` cases above are submitted together rather than back-to-back.
Each iteration is still cached independently, so if one job fails you can
simply rerun `calkit run` to pick up where it left off: the cases that
succeeded are skipped and only the failed one is resubmitted.
(`calkit run --force` re-runs every case serially instead, since it ignores
the cache; just editing a script invalidates the affected cases without
`--force`, so they still re-run concurrently.)

<!-- TODO: needs human review -->

## Several commands in one job

A stage runs one command,
so when two steps need the same job,
e.g., processing a case and then a step that reads what it wrote,
use a `shell-command` stage with `commands` rather than chaining them
inside a script.
The commands run in order in one job, in the stage's environment,
stopping at the first that fails,
and each iteration's values are filled into every command.
For example, to average satellite data for a site and time window,
then add measured emissions to the hourly winds it wrote,
as one job per window:

```yaml
pipeline:
  stages:
    average-rotated:
      kind: shell-command
      environment: cluster:main # SLURM outer, uv inner
      commands:
        - >-
          python run_avgs.py --run --only rotated --sites {site}
          --window {start} {end}
        - >-
          python backfill_cems.py --dir tempo_output
          --match {site}_{start}_{end}_windrotated_wind_hours.csv
      iterate_over:
        - arg_name: [site, start, end]
          values:
            - [NEW_MADRID, "2024-12-01", "2024-12-15"]
            - [NEW_MADRID, "2024-12-15", "2025-01-01"]
      inputs:
        - run_avgs.py
        - backfill_cems.py
      outputs:
        - tempo_output/{site}_{start}_{end}_windrotated.nc
        - tempo_output/{site}_{start}_{end}_windrotated_wind_hours.csv
```

Changing any of the commands reruns the stage,
as changing a `command` does.

## Limiting queue usage

Submitting every iteration at once is fine when you have the cluster to
yourself, but on a shared cluster a long sweep can take up a large share of
the queue.
Exactly what that costs depends on the scheduler's policy: with fair-share
scheduling it mostly delays your own later jobs, and on a first-come,
first-served queue it delays everyone else's too.
Set `max_concurrent_jobs` on the environment to cap how many of the project's
jobs may be in the queue---running or pending---at any one time:

```yaml
environments:
  cluster1:
    kind: slurm
    max_concurrent_jobs: 2
```

With the sweep above, only two `Re` cases are submitted at first; the third is
submitted when one of them finishes, and so on.
The pipeline still runs to completion, it just takes a smaller share of the
queue while it does.

Only jobs Calkit submitted for the current project count toward the limit, so
it caps what one project's pipeline takes, not everything you have running.

The limit affects when jobs are submitted, never what they compute, so
changing it does not invalidate cached results---you can turn it on partway
through a long sweep without losing the cases that already finished.

## Monitoring

Inside a project folder, you can check on any of the current project's jobs
running on the cluster with:

```sh
calkit scheduler queue
```

Or with the abbreviated command:

```sh
ck sch q
```

You can also view the job output logs with:

```sh
ck sch logs
```

See the `--help` output of each command for arguments and options.

## Testing locally without a scheduler

To develop or test a scheduler-based pipeline on a machine that has no SLURM or
PBS installation, set the `CALKIT_MOCK_SCHEDULER` environment variable.
Calkit then runs each job as a regular local process---writing to the same log
files and showing up in `calkit scheduler queue`---as if it had been submitted
to a real cluster:

```sh
CALKIT_MOCK_SCHEDULER=1 calkit run
```

<!-- prettier-ignore -->
!!! tip
    Add `--dry` to preview the exact commands Calkit would run before executing
    anything, then drop it to actually run them locally:

    ```sh
    CALKIT_MOCK_SCHEDULER=1 calkit run --dry
    ```

Mock job state lives under `.calkit/local/`, which is always ignored by Git,
so it never makes its way into your project history.
