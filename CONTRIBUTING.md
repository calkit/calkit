# Contributing to Calkit

Thank you for considering contributing to Calkit!
We welcome contributions of all kinds, including code, documentation,
bug reports, and feature suggestions.
This guide will help you get started.

## 🛠 How to contribute

### 1. Find an issue to work on

- Check the **[backlog](https://github.com/orgs/calkit/projects/1/views/1)**
  for issues that are ready to be worked on.
- Look for issues labeled `good first issue` if you're new.
- If you have an idea, open a new issue and discuss it before coding.

### 2. Set up your development environment

1. [**Fork** the repository](https://github.com/calkit/calkit/fork).
1. **Clone** your fork locally:
   ```bash
   git clone https://github.com/{your-username}/calkit.git
   cd calkit
   ```
1. **Install system-level dependencies:**
   - [Docker](https://docker.com),
     usable without `sudo`, e.g., on Linux, by joining the `docker` group
   - [Miniforge](https://conda-forge.org/download/)
   - [uv](https://docs.astral.sh/uv/getting-started/installation/)
   - [Pixi](https://pixi.sh/latest/)
   - [Juliaup](https://github.com/JuliaLang/juliaup)
   - [R](https://www.r-project.org/)
   - [Node.js](https://nodejs.org/en/download)
   - [gh](https://github.com/cli/cli/blob/trunk/docs/install_linux.md)
   - make: `sudo apt install make`
1. **Create the virtual environment:**
   ```bash
   uv sync --all-packages
   ```
   This repo is a uv workspace: the hub backend is a member, and both it
   and the `calkit` package share a single `.venv` at the repo root.
   Always pass `--all-packages`, since a bare `uv sync` installs only one
   member and uninstalls the other's dependencies, leaving either the
   `calkit` CLI or the hub backend unable to import its dependencies.
1. **Run some tests** to ensure everything is working:
   ```bash
   uv run pytest calkit/tests/test_core.py
   ```
   While iterating, run only the tests for the code you're changing,
   e.g., `uv run pytest calkit/tests/cli/test_new.py -k julia`.
   The full suite runs in GitHub Actions on every pull request.
   Locally, tests that need Docker, Juliaup, or Chrome are skipped
   when those aren't available.
1. Install the Calkit CLI in dev mode:
   ```sh
   uv tool install -e .
   ```
   Dev installs aren't upgraded automatically.
   To pull the latest changes on the current branch and reinstall,
   picking up any new dependencies, run `calkit upgrade`.
   To install from another branch, run `calkit dev upgrade <branch>`.
1. Install the JupyterLab extension in development mode
   (if working on the JupyterLab extension):
   ```sh
   uv run jupyter-builder develop . --overwrite
   ```
1. Start the JupyterLab extension TypeScript compiler in watch mode
   (if working on the JupyterLab extension):
   ```sh
   make jlab-dev
   ```
1. Start JupyterLab:
   ```sh
   uv run jupyter lab
   ```
1. **Set up pre-commit hooks** to auto-enforce code style standards:
   ```bash
   uv tool install prek
   prek install
   ```
   This will run automated checks before each commit.

### 3. Make your changes

- Create a new branch:
  ```bash
  git checkout -b your-feature-name
  ```
- Fix automatically-checked formatting issues:
  ```bash
  make format
  ```
- Follow style guidelines not automatically checked:
  - No blank lines inside functions/methods
  - Type hints required for all functions
  - NumPy-style docstrings
  - A subclass lives in the module of the class it extends, unless that
  class is written to be subclassed, e.g., `calkit.models.base.Model`,
  or comes from another package
  <!-- TODO: needs human review -->
  - Keep hierarchies shallow, e.g., CLI commands, modules, and doc pages,
    unless a level helps people understand or find things:
    `calkit myst`, not `calkit doc myst`, is where someone looks first.
    The docs nav can group pages without moving their files.
    [`docs/dev/cli.md`](docs/dev/cli.md) has the CLI's reasons.
- Commit your changes
  (use the imperative mood and capitalize the first letter,
  but don't use punctuation):
  ```bash
  git add .
  git commit -m "Short description of your change"
  ```
- Push your branch:
  ```bash
  git push origin your-feature-name -u
  ```

### 4. Submit a pull request (PR)

- Open a **Pull request** on GitHub.
- Link the PR to the issue it resolves by adding "resolves #{issue number}"
  to the description.
- Wait for a review and make necessary changes.

## Releasing the browser extension

Publishing a GitHub release tagged `browser-ext/vX.Y.Z` builds and tests the
extension, stamps that version into `manifest.json` and `package.json`,
strips source maps, and attaches a store-ready zip to the release.
The version comes from the tag because the Chrome Web Store rejects an
upload whose manifest version isn't higher than the last one, and a version
kept in sync by hand eventually isn't.
Uncheck "set as the latest release" for these, since they aren't
calkit-python releases.

The same workflow uploads to the Chrome Web Store once the
`CHROME_EXTENSION_ID` repository variable is set, using the
`CHROME_CLIENT_ID`, `CHROME_CLIENT_SECRET`, and `CHROME_REFRESH_TOKEN`
secrets (an OAuth client for the Web Store API, authorized for the
publishing account).
Until that variable exists the upload step is skipped and the zip on the
release is uploaded by hand.

<!-- TODO: needs human review -->

It also submits the release to Firefox Add-ons, with the source archive
attached to the release (Firefox Add-ons reviews bundled code against its
source), once the `AMO_API_KEY` repository variable (the JWT issuer) and
`AMO_API_SECRET` secret are set.
Firefox Add-ons refuses a version it already has, so each release needs a
new one there too.

`make browser-ext` builds and packages the same zip locally.
The packaged manifest drops the local development hub's host permission,
which is why it is built from a staged copy rather than from `dist`, the
directory loaded unpacked during development.
The store listing's text lives in `browser-ext/store/listing.md`, and its
screenshots are generated from `docs/img/browser-ext` by
`browser-ext/scripts/store-screenshots.py`.

## Releasing the assistant

Publishing a GitHub release tagged `assistant/vX.Y.Z` builds the Windows
executable with PyInstaller and attaches it to the release as
`calkit-assistant-X.Y.Z-windows.exe`.
As with the extensions, uncheck "set as the latest release" for these.
Pull requests that touch `assistant/` run its offscreen smoke test on all
three platforms and a Windows build, so a broken build is caught before a
release is cut.
`make assistant` runs the app locally and `make test-assistant` runs the
same smoke test.

## 💡 Other ways to contribute

- **Report bugs**: Open an issue with detailed reproduction steps.
- **Improve documentation**: Help us make Calkit's docs better.
- **Suggest features**: Share your ideas for improvements.

## 🎉 Join the community

- Participate in **[GitHub Discussions](https://github.com/calkit/discussions)**.
- Join our [**Discord**](https://discord.gg/m2MBC79HzD) for real-time collaboration.
- Follow our updates on [**LinkedIn**](https://linkedin.com/company/calkit).

We appreciate your help in making Calkit better! 🚀
