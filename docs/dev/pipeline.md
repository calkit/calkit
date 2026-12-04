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

- its environments' specs, e.g., an `environment.yml`
- the requirements of the stage and of its environments,
  e.g., an app, an environment variable, or a setup step

An environment is a requirement Calkit fulfills itself, by building it.
Other requirements are fulfilled by whoever runs the stage,
with Calkit offering to install what it can.

What a run had is its evidence:

- the lock of each environment,
  and a hash of the spec it was made from
- the value found for each requirement, recorded with the run

A stage is out of date when its evidence no longer meets its contract,
as well as when its inputs or command changed.

## How evidence is judged

An environment spec is judged by equality:
any edit to it makes its stages out of date.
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
Locked system environments may take that over someday.

## Environment variables only enable a stage

An environment variable a stage requires is meant to let it work,
e.g., a token, not to change what it makes.
So a run records only that each was set, never its value or a hash of it,
since a hash of a weak secret can be checked against guesses.
A value that changes outputs belongs in a parameter or an input file,
where it's tracked.
