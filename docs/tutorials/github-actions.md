# Running Calkit in GitHub Actions

A project can be set up to automatically run the pipeline every time a
change is pushed, either to the main branch or on a pull request,
using GitHub Actions.
The latter allows for inspection of outputs before merging into main.

Add a Calkit GitHub Actions workflow to the project with:

```sh
calkit update github-actions
```

Note that this command can be run at any time to update to the latest
recommended workflow configuration.
The action is pinned to the version of Calkit that wrote the workflow,
so after upgrading Calkit, rerun the command to move the pin.
If the workflow has been customized, only the action's version is updated,
and everything else in it is left alone.

<!-- TODO: needs human review -->

If more than one workflow runs the action, e.g., one that also deploys a
website, the Calkit Hub runs the pipeline with `run-calkit.yml`.

Inside `.github/workflows/run-calkit.yml` you'll then see something like
the following,
where `vX.Y.Z` is the version of Calkit that wrote it, e.g., `v0.55.5`:

```yaml
name: Run pipeline

on:
  push:
    branches:
      - main
  pull_request:
  workflow_dispatch:

permissions:
  contents: write
  id-token: write
  # Lets Docker environments configured with a registry push the images they
  # build to the GitHub Container Registry, so later runs pull instead of
  # rebuilding
  packages: write

# Make sure we only ever run one per branch so we don't have issues pushing
# after running the pipeline
concurrency:
  group: calkit-run-${{ github.ref }}
  cancel-in-progress: false

jobs:
  main:
    name: Run
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          # For PRs, checkout the head ref to avoid detached HEAD
          ref: ${{ github.head_ref || github.ref_name }}
          token: ${{ secrets.GITHUB_TOKEN }}
      - name: Configure Git credentials
        run: |
          git config user.name github-actions[bot]
          git config user.email 41898282+github-actions[bot]@users.noreply.github.com
      # This action automatically runs necessary setup steps based on environments
      - name: Run Calkit
        uses: calkit/calkit/actions/run@vX.Y.Z
```

<!-- TODO: needs human review -->

The workflow has no setup steps of its own.
The action installs Calkit,
reads the project's environments,
and sets up what they need that the machine doesn't already have,
e.g., uv, Python, Miniconda, Pixi, juliaup (for Julia),
R (and rig, to get the R version an environment was locked with),
MATLAB, and Docker Buildx.
Docker is installed by default on the `ubuntu-latest` machine.
The action has no setup for some environment kinds,
e.g., `ssh`, `slurm`, `pbs`, and `nix`,
and the run notes any it finds.

By default, the Calkit GitHub Action will run the pipeline and save results.
This is why the workflow needs write permissions and configures Git
credentials to act as the GitHub Actions bot.
The workflow also limits concurrency so multiple jobs don't attempt to push
to the same branch at the same time.

<!-- TODO: needs human review -->

The `id-token` permission lets the action sign in to the Calkit Hub
as whoever started the run, without needing a saved token,
and `packages` lets Docker environments push the images they build to the
GitHub Container Registry
(set the action's `login_ghcr` input to `"false"` to skip that sign-in).

Pushes and manual runs on the default branch can use all of your projects.
Other runs, e.g., scheduled ones and those for pull requests,
can only pull and push the projects in the same repo.
If they use other private projects, e.g., as submodules,
create a Calkit token with "API" as its purpose,
save it as a secret in the repo, e.g., `CALKIT_TOKEN`,
and give it to the action:

```yaml
- name: Run Calkit
  uses: calkit/calkit/actions/run@main
  with:
    dvc_token: ${{ secrets.CALKIT_TOKEN }}
```

Anyone who can push to a repo can use its secrets,
so only do this if you trust them with your projects,
and set the token to expire.

It's possible to configure the action to not save results, e.g., if you
just want to check that the pipeline can run without errors.
See the
[documentation](https://github.com/calkit/calkit/tree/main/actions/run)
for all available options.
