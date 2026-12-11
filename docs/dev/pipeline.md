# Design notes: the pipeline

<!-- prettier-ignore -->
!!! note
    This document was written by Anthropic's Claude Code.

<!-- TODO: needs human review -->

Why stages are judged out of date the way they are.
Not user-facing.

## A run counts wherever it happened

A stage's outputs are kept with the project,
so a run on one machine stands for every other one,
including CI, which can check them rather than run the stage again.
That's what makes distributed compute worth it:
a stage expensive enough to cache is run once, on whatever machine,
and everyone else uses its outputs.
It's only trustworthy if what a run depended on is declared,
what it actually had is recorded,
and the record can be checked against the declaration anywhere,
from the project's files,
without building an environment or asking the machine anything.

## Contract and evidence

What a stage declares it needs is its contract:

- its environments' specs, e.g., an `environment.yml`,
  or the properties a `system` environment locks, e.g., `gcc-version`
- its environments' setup commands, e.g., `module load` on a cluster
- the requirements of the stage and of its environments,
  e.g., an app, an environment variable, or a setup step

An environment is a requirement Calkit fulfills itself, by building it.
Other requirements are fulfilled by whoever runs the stage,
with Calkit offering to install what it can.

What a run had is its evidence:

- the lock of each environment,
  and a hash of the spec it was made from
- the setup commands in the compiled command it depends on
- the value found for each requirement, recorded with the run

A stage is out of date when its evidence no longer meets its contract,
as well as when its inputs or command changed.

## How evidence is judged

An environment spec is judged by equality:
any edit to it makes its stages out of date,
for the kinds that record what their lock was made from;
see [what an environment records](#what-an-environment-records).
Whether a lock still satisfies an edited spec would take a solve,
e.g., by conda, which is too slow to do on every status,
so a changed spec is taken as an unmet one.

An app requirement is judged by whether its recorded version satisfies
the spec, e.g., `pandoc>=3.8`.
A spec is a range, so any version in it is as good as another,
and moving between machines with different versions in the range doesn't
make a stage out of date.
Making versions inputs would,
so a run on a developer's machine would never count in CI.
Tightening a spec beyond what a run had does make it out of date.

A version is recorded for every app requirement, not only those with a
spec, but only when a stage runs, so a slow one, e.g., MATLAB,
costs time then and not on every status.
Without a spec, it isn't judged, but it says why outputs differ between
machines, or why a stage failed on one.

A spec is for when any version in a range will do.
When results depend on the exact version of a tool Calkit doesn't manage,
a `system` environment locks it instead,
e.g., `gcc-version`, or `gcc-version-minor` to ignore patch releases,
which is judged by equality like any other lock.
The lock is read on the machine the environment names,
so it's also the evidence for a stage that runs on another machine,
whose requirements are checked there but not recorded.

## Environment variables only enable a stage

An environment variable a stage requires is meant to let it work,
e.g., a token, not to change what it makes.
So by default a run records only that each was set,
never its value or a hash of it,
since a hash of a weak secret can be checked against guesses.
A requirement can opt in to recording its value, or a hash of it,
which is evidence for diagnosis only, never judged,
since a recorded value that triggered reruns would be a second kind of
input.
A value that changes outputs is declared as an input,
or better, a parameter or an input file, where it's kept with the project.

Calkit loads all of `.env` before a run, so every stage sees every
variable in it, declared or not, and one can change outputs without
anything recording it.
Only documentation guards against that today;
giving each stage only the `.env` variables it declares would make it
structural.

## What each command does

<!-- TODO: needs human review -->

<!-- prettier-ignore -->
!!! note
    This section is the plan, not how the commands behave yet.
    Today `calkit status` checks environments unless run with
    `--no-env-check`, which can build one, need the network,
    and print an installer's command,
    and it doesn't say when an up-to-date stage's environment can't be
    built on this machine.
    `calkit run` passes on a tool's error when it can't build offline.

Each command does only what its moment in the workflow needs,
so the cheap, frequent ones stay cheap and never surprise anyone.

`calkit status` only reads.
It's fast, works offline, never builds an environment,
and never prompts or installs.
It says which stages are out of date and why:

- DVC sees their inputs, command, or outputs changed
- an environment's spec changed since it was locked
- a run had an app version its requirements no longer allow

For a stage that's out of date, it also says whether this machine can
run it, from lookups that are quick and local,
e.g., `can't run here: needs R 4.4.1`.
For stages that are up to date, it says once per environment if this
machine couldn't build it, e.g.,
`stages using 'r' can't run on this machine: needs R 4.4.1`,
so nobody finds out only when they need to run one.
It names what's needed, e.g., the language, never a tool that installs
it or a command to run, since installing is offered where it's done.

`calkit run` does the work:
it builds and relocks environments, which may need the network,
and offers to install what's missing, on a terminal.
When something can't be done, e.g., building an environment offline,
it says what and why in its own words, e.g.,
`building environment 'py' needs the internet`,
rather than passing on a tool's error.

`calkit check env` and `calkit check reqs` are the explicit checks,
which do everything an environment or requirement needs,
including building, and say how each is met.

## What an environment records

<!-- TODO: needs human review -->

<!-- prettier-ignore -->
!!! note
    This section is the plan too.
    Today only conda and venv environments record what their lock was made
    from, in `.calkit/env-spec-hashes.json`,
    so only their specs are judged without checking the environment.

Status can only judge an environment without checking it if every kind
records, when it's locked, what the lock was made from,
in a file committed with the project.
Each kind says what its spec is:
for conda, the environment file;
for a uv project, its `pyproject.toml`, which `uv.lock` is resolved from;
for Docker, the image it names and its Dockerfile.
A spec that's changed since its lock was written puts the environment's
stages out of date, as editing an input would.
