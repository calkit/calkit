# Releasing/archiving projects and artifacts

When the project has reached an important milestone, e.g.,
a journal article is ready for submission,
a release should be created to archive the relevant artifacts
with a persistent identifier like a digital object identifier (DOI).
The archived release should then be cited in the article
so readers can follow the citation back to the project
files in order to reproduce or reuse the results.

<!-- TODO: needs human review -->

To share one figure or document along the way,
e.g., in a chat or email,
a [kit](kits.md) is lighter:
a copy of the file that carries what made it.
Each kit is recorded as a Git tag at the commit it came from,
so it's clear which version of the project made it
and what's changed since,
with nothing to archive.

## Integrating with Zenodo

Calkit can archive whole projects or individual artifacts to
[Zenodo](https://zenodo.org).
To enable this functionality,
you will either need to connect your Zenodo account with the hub or
create a Zenodo personal access token (PAT) and set it
in your machine's Calkit config or as an environmental variable.

### Option 1: Connecting to the hub

Visit the [hub user settings page](https://calkit.io/settings)
and click the connect button to authorize the Calkit app to upload to
Zenodo on your behalf.

![Connect to Zenodo](img/connect-zenodo.png){ width="500px" }
/// caption
The hub user settings page.
///

### Option 2: Using a Zenodo PAT

If you don't already have a Zenodo PAT,
first create one in your
[Zenodo account settings](https://zenodo.org/account/settings/applications/),
then call:

```sh
calkit config set zenodo_token {paste Zenodo token here}
```

Alternatively,
you may set your token as either the `ZENODO_TOKEN` or `CALKIT_ZENODO_TOKEN`
environmental variable.

## Creating a release of the project

To create a new release of the entire project, execute:

```sh
calkit new release --name submitted-paper
```

The release name (`submitted-paper` above)
should accurately and descriptively identify the release.
For a research project, it might be better to use names of milestones
rather than simple `v1`, `v2`, etc.,
You can also use the `--description` flag to add more details.

When this is called, Calkit will:

<!-- TODO: needs human review -->

- Check the project's [requirements](requirements.md) are met,
  offering to install missing apps as `calkit run` does,
  and that the pipeline is up-to-date,
  before anything is archived.
- Compress all files kept in Git and DVC,
  extract the archive and run its pipeline to check it reproduces on its
  own,
  then upload it to an archival service like Zenodo,
  which will produce a DOI,
  ensuring the release can be accessed even if the repo is relocated.
- Create a Git tag. This can be used to create a release on GitHub if desired.
- Save the MD5 checksums of files kept in DVC in
  `.calkit/releases/{release_name}/dvc-md5s.yaml`.
  These can be used to populate the DVC cache from Zenodo later on.
- Create a `CITATION.cff` file to make the project easier to cite.
- Add a badge to the project's `README.md` file showing the release's DOI.
- Add the release to the `releases` section of the `calkit.yaml` file.
- Add a BibTeX entry for the release to a references file
  (`references.bib` by default).
- Archive the images of any Docker environments built from a Dockerfile in
  the project (see [Archiving Docker images](#archiving-docker-images)).
- Create a GitHub release with a link to the Zenodo record.

Releasing the same path again creates a **new version** of the same Zenodo
record rather than a separate one,
so all versions share a concept DOI and cite as one thing.
Calkit works out which record to add a version to by looking up the previous
release in the `releases` section of `calkit.yaml`.

<!-- prettier-ignore -->
!!! warning

    This means the release record has to make it back to the branch you
    release from.
    If you skip committing it with `--no-commit`,
    or commit it to a branch that never gets merged,
    the next release won't find the earlier record
    and will mint a brand new Zenodo record instead of a new version of the
    existing one.
    Zenodo has no way to merge two records after the fact.

## Archiving Docker images

A registry makes no promise to keep an image forever,
and an image built from a Dockerfile can't be rebuilt to the same bytes once
the packages it installs have moved on,
so a project release carries its Docker images itself.

For each environment whose image is built in the project,
Calkit exports the image with `docker save`
and uploads it to the record alongside the project archive as
`docker-image-{environment_name}.tar.gz`.
An environment named after someone else's image is left out,
since it can be pulled from wherever it came from,
and images like TeX Live's would add gigabytes to every release
for something the project doesn't own.
The images are uploaded as their own files rather than being folded into
`archive.zip`, so that a reader who only wants the data doesn't have to
download several gigabytes of image, and vice versa.

Calkit also writes
`.calkit/releases/{release_name}/docker-images.yaml`,
which is committed to Git,
recording for each image its SHA-256 ID, the environment and image name,
the file it was uploaded as, its architecture, and its layers:

```yaml
sha256:928d7b8bd38205143f...:
  environment: blsim
  image: blsim
  path: docker-image-blsim.tar.gz
  architecture: arm64
  os: linux
  layers:
    - sha256:...
    - sha256:...
  repo_digests:
    - ghcr.io/someone/some-project/blsim@sha256:...
```

This is what lets a checkout of the project find its way back to the image
later, described in
[Fetching images](environments.md#how-images-are-fetched).

The archive is a gzipped tarball written by `docker save`.
Its contents follow the
[OCI image layout](https://github.com/opencontainers/image-spec/blob/main/image-layout.md)
--- an `oci-layout` marker, an `index.json`, and content-addressed blobs
under `blobs/sha256/` --- so it can be read by any OCI-aware tool, not only
Docker, with a legacy `manifest.json` written alongside for older versions
of Docker to load.
Note that this format comes from the Docker daemon rather than from Calkit:
a daemon using the containerd image store writes an OCI layout, while one
using the legacy image store writes the older Docker image format instead.
Either loads with `docker load`.

<!-- prettier-ignore -->
!!! note

    Images are archived for whole-project releases published to Zenodo or
    CaltechDATA. Releases of a single artifact don't include them, and
    neither do internal (local) releases. Pass `--no-docker-images` to skip
    them, e.g., if an image is large and already published somewhere durable.
    `docker save` exports the image for the platform it's run on, so a
    multi-platform image is archived for one platform only.

## Licenses and authors

The archived record needs both license and author metadata.

Calkit detects the project's license(s) automatically from a `LICENSE` file
(common names like `LICENSE.txt`, `LICENSE.md`, and `COPYING` are also
recognized), supporting common licenses such as MIT, Apache-2.0, the BSD
family, the GPL family, CC-BY-4.0, and others.
If no license is found, you'll be prompted to generate a sensible default
(MIT for code, CC-BY-4.0 for other content).
You can also specify license(s) explicitly with one or more `--license`
options using [SPDX identifiers](https://spdx.org/licenses), e.g.,
`--license mit`.

Authors are stored in the project's `CITATION.cff` file, which is the single
source of truth for citation authors and is itself created/updated by Calkit
on each project release.
When creating a release, Calkit reads the authors from `CITATION.cff`; if
none are defined yet, it will prompt you to enter them and write them to
`CITATION.cff` (existing author entries are always preserved).

The first author is prefilled with your own details, so that releasing your
own work only takes pressing Enter.
These come from your Calkit config, which you can set ahead of time with:

```sh
calkit config set first_name Ada
calkit config set last_name Lovelace
calkit config set affiliation "Analytical Engines"
calkit config set orcid 0000-0002-1825-0097
```

If they aren't set, the name is taken from Git's `user.name`, and whatever
you enter for the first author can be saved to the config for next time.

## Releasing other types of artifacts individually

To release only one artifact, e.g., a dataset or publication,
execute:

```sh
calkit new release \
    --name my-publication-v1 \
    --kind publication \
    path/to/the/publication.pdf
```

<!-- TODO: needs human review -->

If `calkit.yaml` doesn't declare the path as that kind of artifact yet,
e.g., under `publications`, the release adds it.
Without `--kind`, Calkit works the kind out from `calkit.yaml` or the path,
and a file it can't tell the kind of is released with none.

Files the project's storage has for the current commit but this machine
doesn't are fetched first,
both what's released and what checking its pipeline stages reads,
so there's no need to pull before releasing.

### Including what reproduces the artifact

By default this releases the artifact on its own.
In a project that builds more than one thing,
you may want to ship a single publication together with everything
needed to rebuild it,
and nothing else.
Adding the `--pipeline` option does that:

```sh
calkit new release \
    --name my-publication-v1 \
    --kind publication \
    --pipeline \
    path/to/the/publication.pdf
```

Calkit finds the pipeline stage that produces the path,
walks back through the stages it depends on,
and archives the artifact alongside those stages,
their inputs and environments,
and a `calkit.yaml`, `dvc.yaml`, and `dvc.lock` pruned to match.
Stages that have nothing to do with the artifact are left out.
Before the release goes out,
the archive is extracted and run to check it reproduces on its own.

<!-- TODO: needs human review -->

Since running it needs the project's requirements met,
those are checked first, before anything is archived.

<!-- prettier-ignore -->
!!! note

    The pipeline must be up-to-date before releasing,
    since the release records the state that produced the artifact.

<!-- TODO: needs human review -->

To release the artifact as a single file that carries what makes it,
use `--kit` instead, which embeds a [kit](kits.md) in the released
copy.

## Releasing to CaltechDATA

[CaltechDATA](https://data.caltech.edu/)
is an instance of the
[InvenioRDM](https://inveniosoftware.org/products/rdm/)
software that powers Zenodo,
so archiving there is a similar process.

First, set your CaltechDATA PAT with:

```sh
calkit config set caltechdata_token {paste CaltechDATA token here}
```

Then, in the `new release` command, simply add the `--to caltechdata`
option.
Large files are uploaded in parts straight to CaltechDATA's storage, since a
single request that big would be refused by the proxy in front of its API.

## Releasing to GitHub

<!-- TODO: needs human review -->

To keep a version of something without archiving it,
e.g., a draft of a paper going out for internal review,
release it to the project's GitHub repo with `--to github`:

```sh
calkit new release --name paper-v1 --to github --kit paper/paper.pdf
```

This creates a GitHub release named for its tag,
with each file attached for download and each folder zipped,
and records it in `calkit.yaml` with the project's other releases.
`--kit` and `--pipeline` work as they do for any release of a file:
the first embeds what makes the file in the copy that's attached,
and the second attaches an archive of what builds it beside it.

Several paths can be released at once, but not with `--kit` or `--pipeline`,
e.g., a paper and its dataset with no code,
for a challenge to train a better model on the data:

```sh
calkit new release \
    --name challenge-v1 \
    --to github \
    paper/paper.pdf data/train.parquet
```

On GitHub the release is titled with its name,
or, if `calkit.yaml` gives what's released a title, that title and the name,
e.g., "My project v0.1.1".
`--title` gives it another.

A GitHub release has no DOI,
so nothing is added to the references or `CITATION.cff`,
and no authors or license are asked for.
When there's something to cite, e.g., at submission,
release to an archival service as above.
Only a release of the whole project, i.e., with `.` as the path,
is marked as the repo's latest release.
`--github-latest` marks any other, and `--no-github-latest` leaves a
project release unmarked.
A release of several paths is recorded with no kind,
as is any release of a file Calkit can't tell the kind of,
unless `--kind` gives one.

The release's tag is pushed, then the commit recording it in `calkit.yaml`
is pushed to the current branch.
If that branch only takes pull requests, draft the release instead,
as described below.

Calkit uses the GitHub token from `calkit config set github_token`,
the `GITHUB_TOKEN` environment variable,
or your connection to the hub.

On the hub, the **GitHub** option in a project's new release dialog
does the same for files up to 100 MB each.

### Keeping a large file in a release

<!-- TODO: needs human review -->

A release can also be where a large file that never changes is kept,
e.g., test data, so the project needs no other storage for it:

```sh
calkit add --to dvc -m "Add test data" data/big.bin
calkit new release --name test-data-v1 --to github data/big.bin
```

From then on, `calkit pull` and `calkit clone` download the file from the
release into its place in the project wherever it's missing,
with no sign-in if the repo is public, e.g., in a GitHub Actions workflow.
A download is only kept if it matches the version the project records,
so if the file changes, release it again under a new name.
This works for a file released as it is,
not a folder or a copy released with `--kit`.

### Reviewing a release before it's published

<!-- TODO: needs human review -->

To have a release reviewed before anything goes to GitHub,
e.g., in a pull request, draft it:

```sh
calkit new release --name paper-v1 --to github --draft paper/paper.pdf
```

A draft is only a record in `calkit.yaml`, committed to the current branch,
saying what will be released and how it's described.
Once that record is merged, publish the release from the branch it was
merged into:

```sh
calkit update release --name paper-v1 --publish
```

This tags the commit it's run from and attaches the files as they are there,
after checking that they have no uncommitted changes
and that their pipeline stages are up to date.
It then commits the release's address to its record and pushes that,
so run it from the branch the record was merged into, with that pulled.
`calkit update release --publish-drafts` publishes every release
drafted for GitHub this way at once.

A project that runs its pipeline with the
[Calkit GitHub Action](https://github.com/calkit/calkit/tree/main/actions/run)
needs neither command:
on a push to the default branch, the action publishes every draft
not yet published, if its workflow grants `contents: write`.
A workflow created before this can be brought up to date with
`calkit update github-actions`.

`calkit delete release` removes a draft that won't be published.
