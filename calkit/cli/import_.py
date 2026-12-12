"""CLI for importing objects."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import ntpath
import os
import re
import shutil
from copy import deepcopy
from typing import Annotated

import typer

import calkit
from calkit.cli import raise_error, warn

import_app = typer.Typer(no_args_is_help=True)


@import_app.command(name="dataset")
def import_dataset(
    src_path: Annotated[
        str,
        typer.Argument(
            help=(
                "Location of dataset, including project owner and name, e.g., "
                "someone/some-project/data/some-data.csv"
            )
        ),
    ],
    dest_path: Annotated[
        str | None,
        typer.Argument(help="Output path at which to save."),
    ] = None,
    filter_paths: Annotated[
        list[str] | None,
        typer.Option(
            "--filter-paths",
            help="Filter paths in target dataset if it's a folder.",
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit changes to repo."),
    ] = False,
    no_dvc_pull: Annotated[
        bool,
        typer.Option(
            "--no-dvc-pull", help="Do not pull imported dataset with DVC."
        ),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Force adding the dataset even if it already exists.",
        ),
    ] = False,
    http: Annotated[
        bool,
        typer.Option(
            "--http",
            help=(
                "Use the legacy HTTP URL for the imported project's DVC "
                "remote instead of ck://."
            ),
        ),
    ] = False,
):
    """Import a dataset.

    Currently only supports datasets kept in DVC, not Git, and only ones
    the source project declares; 'calkit import path' imports any path.
    """
    import requests
    from tqdm import tqdm

    from calkit.dvc import run_dvc_command
    from calkit.models.core import _ImportedFromProject

    # Ensure we don't already have a dataset at this path
    path_split = src_path.split("/")
    owner_name = path_split[0]
    project_name = path_split[1]
    path = "/".join(path_split[2:])
    if dest_path is None:
        ds_dest_path = path
    else:
        ds_dest_path = dest_path
    ck_info = calkit.load_calkit_info()
    datasets = ck_info.get("datasets", [])
    ds_paths = [ds["path"] for ds in datasets]
    if not overwrite and ds_dest_path in ds_paths:
        raise_error("A dataset already exists in this project at this path")
    elif overwrite and ds_dest_path in ds_paths:
        datasets = [ds for ds in datasets if ds["path"] != ds_dest_path]
    repo = calkit.git.get_repo()
    # Obtain, save, and commit the .dvc file for the dataset, or if this is
    # kept in Git, just download the files and commit them here
    typer.echo("Fetching import info")
    params = None
    if filter_paths is not None:
        params = {"filter_paths": filter_paths}
    try:
        resp = calkit.hub.get(
            f"/projects/{owner_name}/{project_name}/datasets/{path}",
            params=params,
        )
    except Exception as e:
        hint = ""
        # The hub only knows the datasets a project declares
        if "404" in str(e):
            hint = (
                "; 'calkit import path' imports a path the project doesn't "
                "declare as a dataset, with --kind dataset to record it as one"
            )
        raise_error(f"Failed to fetch dataset info from the hub: {e}{hint}")
    dvc_import, git_import = resp["dvc_import"], resp["git_import"]
    if dest_path is not None:
        typer.echo(f"Importing to destination path: {dest_path}")
    if dvc_import is not None:
        if dest_path is not None and len(dvc_import["outs"]) > 1:
            raise_error(
                "Cannot specify destination path when importing multiple "
                "DVC files"
            )
        # Ensure we have a DVC remote corresponding to this project, and that we
        # have a token set for that remote
        typer.echo("Adding new DVC remote")
        remote = calkit.dvc.add_external_remote(
            owner_name=owner_name,
            project_name=project_name,
            use_ck=not http,
        )
        repo.git.add(".dvc/config")
        # Import this data with DVC
        dvc_fpath = ds_dest_path + ".dvc"
        dvc_dir = os.path.dirname(dvc_fpath)
        os.makedirs(dvc_dir, exist_ok=True)
        # Update paths in .dvc file so they are relative to the DVC file
        if len(dvc_import["outs"]) > 1:
            for n, out in enumerate(dvc_import["outs"]):
                dvc_import["outs"][n]["path"] = os.path.relpath(
                    out["path"], dvc_dir
                )
                dvc_import["outs"][n]["remote"] = remote["name"]
        else:
            dvc_import["outs"][0]["path"] = os.path.basename(
                dvc_import["outs"][0]["path"]
            )
            dvc_import["outs"][0]["remote"] = remote["name"]
        typer.echo("Saving .dvc file")
        with open(dvc_fpath, "w") as f:
            calkit.ryaml.dump(dvc_import, f)
        repo.git.add(dvc_fpath)
        # Add to .gitignore
        typer.echo("Checking .gitignore")
        if os.path.isfile(".gitignore"):
            with open(".gitignore") as f:
                gitignore = f.read()
        else:
            gitignore = ""
        if ds_dest_path not in gitignore.split("\n"):
            typer.echo(f"Adding {ds_dest_path} to .gitignore")
            gitignore = gitignore.rstrip() + "\n" + ds_dest_path + "\n"
            with open(".gitignore", "w") as f:
                f.write(gitignore)
            repo.git.add(".gitignore")
    elif git_import is not None:
        typer.echo("Fetching files directly since they're kept in Git")
        files = git_import["files"]
        if dest_path is not None:
            os.makedirs(dest_path, exist_ok=True)
        for f in tqdm(files):
            # Fetch content from API
            resp_i = calkit.hub.get(
                f"/projects/{owner_name}/{project_name}/contents/{f}"
            )
            content = resp_i.get("content")
            fname = os.path.basename(f)
            dirname = os.path.dirname(f) if dest_path is None else dest_path
            os.makedirs(dirname, exist_ok=True)
            out_path = os.path.join(dirname, fname)
            if content is not None:
                # Decode base64 content and save locally
                with open(out_path, "wb") as f:
                    f.write(base64.b64decode(content))
            else:
                url = resp_i.get("url")
                if url is None:
                    raise_error(f"Could not fetch {f}")
                # Download from URL
                resp_dl = requests.get(url, stream=True)
                try:
                    resp_dl.raise_for_status()
                except Exception as e:
                    raise_error(f"Failed to download {f} from {url}: {e}")
                with open(out_path, "wb") as f:
                    for chunk in resp_dl.iter_content(chunk_size=8192):
                        f.write(chunk)
            repo.git.add(out_path)
    else:
        raise_error("Could not fetch import info from the hub")
    # Add to datasets in calkit.yaml
    typer.echo("Adding dataset to calkit.yaml")
    new_ds = calkit.models.ImportedDataset(
        path=ds_dest_path,
        title=resp.get("title"),
        description=resp.get("description"),
        stage=None,
        imported_from=_ImportedFromProject(
            project=f"{owner_name}/{project_name}",
            path=path,
            git_rev=resp.get("git_rev"),
            filter_paths=filter_paths,
        ),
    )
    # Nulls left out, so the entry reads as what was recorded rather than as
    # a form with most of its fields blank
    datasets.append(new_ds.model_dump(exclude_none=True))
    ck_info["datasets"] = datasets
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.add("calkit.yaml")
    if not no_commit:
        # Commit any necessary changes
        typer.echo("Committing changes")
        repo.git.commit(["-m", f"Import dataset {src_path}"])
    if not no_dvc_pull and dvc_import is not None:
        # Run dvc pull
        typer.echo("Running dvc pull")
        result = run_dvc_command(["pull", dvc_fpath])
        if result != 0:
            raise_error("Failed to pull from DVC")


# Shared by the commands that import a single file
_SrcPathArg = Annotated[
    str,
    typer.Argument(
        help=(
            "Where to get the file: a URL, including a GitHub or GitLab link "
            "to a file or a link to a file on the Calkit hub, e.g., "
            "calkit.io/someone/some-project/figures/plot.png, an SSH clone "
            "URL like git@github.com:owner/repo/path, a DOI, a Calkit "
            "project path like someone/some-project/scripts/setup.sh, or a "
            "path inside the repo named by --git-repo."
        )
    ),
]
_DestPathArg = Annotated[
    str | None,
    typer.Argument(
        help=(
            "Path at which to save it in this project. Defaults to the "
            "path within the source project for a Calkit project source, "
            "and to the file's name for a Git repo, a URL, or anything else "
            "that has no project-relative path."
        )
    ),
]
_GitRepoOpt = Annotated[
    str | None,
    typer.Option(
        "--git-repo",
        help=(
            "Clone URL of a Git repo to take the file from, for a repo that "
            "isn't a Calkit project, over HTTPS or SSH."
        ),
    ),
]
_GitRefOpt = Annotated[
    str | None,
    typer.Option(
        "--git-ref",
        help=(
            "Branch, tag, or commit to follow, recorded so 'calkit sync "
            "import' knows where to look next time, and overriding one read "
            "out of the URL. Needed for a URL whose branch name contains a "
            "slash. Defaults to the default branch. Either way, the commit "
            "fetched is recorded in .calkit/imports.json."
        ),
    ),
]
_TitleOpt = Annotated[
    str | None,
    typer.Option(
        "--title",
        help=(
            "Title for the entry. Defaults to the source project's, for a "
            "Calkit project source."
        ),
    ),
]
_DescriptionOpt = Annotated[
    str | None,
    typer.Option(
        "--description",
        help=(
            "Description for the entry. Defaults to the source project's, "
            "for a Calkit project source."
        ),
    ),
]
_OverwriteOpt = Annotated[
    bool,
    typer.Option(
        "--overwrite",
        "-f",
        help="Replace an existing file or entry at this path.",
    ),
]
_NoCommitOpt = Annotated[
    bool, typer.Option("--no-commit", help="Do not commit changes to repo.")
]


@import_app.command(name="path")
def import_path(
    src_path: _SrcPathArg,
    dest_path: _DestPathArg = None,
    kind: Annotated[
        str,
        typer.Option(
            "--kind",
            help=(
                "What kind of artifact this is: 'dataset', 'figure', "
                "'publication', or 'misc' (default), which is where a path "
                "that isn't one of the typed artifacts belongs."
            ),
        ),
    ] = "misc",
    git_repo: _GitRepoOpt = None,
    git_ref: _GitRefOpt = None,
    title: _TitleOpt = None,
    description: _DescriptionOpt = None,
    overwrite: _OverwriteOpt = False,
    no_commit: _NoCommitOpt = False,
) -> None:
    """Import a file or folder from elsewhere, recording where it came from.

    For anything maintained outside this project, e.g., a site setup script
    shared between projects, or data another project produces, whether or
    not that project declares it as a dataset. A copy is committed here, so
    the project stays self-contained and the pipeline can depend on it;
    the entry records the source so it can be refreshed with 'calkit
    sync import' and so the file isn't one whose origin nobody knows.

    What the source keeps in DVC, e.g., an output of its pipeline, is
    imported with DVC instead: its '.dvc' file is committed, and the data
    is pulled from the source's DVC remote rather than stored again in this
    project's.

    The address of a Git repo on GitHub, GitLab, Bitbucket, or Codeberg is
    recorded in its HTTPS form however it was written, and whichever of
    HTTPS and SSH works on a machine is used to read it.
    """
    from pydantic import TypeAdapter

    from calkit.models.core import ImportedFromType
    from calkit.provenance import (
        artifact_kind_to_list,
        get_importable_artifact_kinds,
    )

    importable = get_importable_artifact_kinds()
    if kind not in importable:
        raise_error(
            f"Invalid --kind '{kind}'; expected one of {', '.join(importable)}"
        )
    # Kinds are singular where a person types one; the lists are plural
    kind_list = artifact_kind_to_list(kind)
    # Where it came from, in the shape the entry records it. 'git_rev' is
    # filled in from what the fetch actually checked out, so a source
    # naming a branch still ends up pinned to a commit.
    try:
        imported_from = calkit.provenance.source_from_location(
            src_path, git_repo=git_repo, ref=git_ref
        )
    except ValueError as e:
        raise_error(str(e))
    if dest_path is None:
        dest_path = calkit.provenance.default_dest_path(imported_from)
    if not dest_path:
        raise_error(
            f"Cannot tell what to call the file imported from '{src_path}'; "
            "give a destination path"
        )
    # Checked before anything is written or fetched: this path is written
    # to and then handed to 'git add', so one pointing out of the project
    # would clobber a file elsewhere and then fail confusingly
    problem = calkit.provenance.check_project_path(dest_path)
    if problem:
        raise_error(problem[0].upper() + problem[1:])
    ck_info = calkit.load_calkit_info()
    # Checked across every list and on disk, since either would be
    # clobbered
    found = calkit.provenance.find_artifact(ck_info, dest_path)
    if found is not None and not overwrite:
        raise_error(
            f"A {found[0]} entry already exists at '{dest_path}'; pass "
            "--overwrite to replace it, or use 'calkit sync import' to "
            "refresh it from where it came from"
        )
    # Its .dvc file too, since something DVC tracks may not be pulled
    dvc_tracked = os.path.isfile(dest_path + ".dvc")
    if (os.path.exists(dest_path) or dvc_tracked) and not overwrite:
        raise_error(
            f"'{dest_path}' already exists; pass --overwrite to replace it"
        )
    if dvc_tracked and calkit.dvc.read_repo_import(dest_path) is None:
        raise_error(
            f"'{dest_path}' is tracked by DVC but wasn't imported with it; "
            f"remove it with 'calkit dvc remove {dest_path}.dvc' first"
        )
    typer.echo(f"Fetching {calkit.provenance.describe_source(imported_from)}")
    source_entry: dict = {}
    repo = calkit.git.get_repo()
    # What the .gitignore files already had, so a rule DVC adds for this
    # path can be staged without committing unrelated changes
    gitignores = calkit.git.get_dirty_gitignores(repo)
    try:
        imported_from, lock = calkit.provenance.fetch(
            imported_from, dest_path=dest_path, source_entry=source_entry
        )
    except ValueError as e:
        raise_error(str(e))
    title = title or source_entry.get("title")
    description = description or source_entry.get("description")
    # Read over whichever of SSH and HTTPS was given, but recorded without
    # saying which, since the next person may sign in the other way
    if imported_from.get("git_repo_url"):
        imported_from["git_repo_url"] = calkit.git.get_canonical_url(
            str(imported_from["git_repo_url"])
        )
    # Validated the same way it would be reading calkit.yaml back, so a
    # rev that isn't a commit hash, or a DOI that isn't one, is caught
    # here rather than on the next load
    try:
        source = TypeAdapter(ImportedFromType).validate_python(imported_from)
    except Exception as e:
        raise_error(f"Failed to record where this came from: {e}")
    entry: dict = {"path": dest_path}
    if title:
        entry["title"] = title
    if description:
        entry["description"] = description
    entry["imported_from"] = source.model_dump(exclude_none=True)
    if found is not None:
        ck_info[found[0]].remove(found[1])
    ck_info.setdefault(kind_list, []).append(entry)
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # What the fetch resolved to goes in the lock file rather than the
    # entry, and is committed with it: the entry says what to follow, the
    # lock says where following it led
    lock_fpath = calkit.provenance.write_import_lock(dest_path, lock)
    for message in calkit.git.stage_gitignores(repo, gitignores):
        warn(message)
    # Only its .dvc file if it's kept in DVC, which Git ignores the data for
    paths = calkit.provenance.get_git_paths(dest_path, gitignores)
    paths += ["calkit.yaml", lock_fpath]
    repo.git.add(paths)
    if os.path.isfile(dest_path + ".dvc"):
        typer.echo(f"Imported to {dest_path} with DVC")
    else:
        typer.echo(f"Imported to {dest_path}")
    if not no_commit:
        typer.echo("Committing changes")
        # Scoped, so unrelated staged work isn't swept into a commit
        # claiming to be about this import
        repo.git.commit(paths + ["-m", f"Import {dest_path}"])


@import_app.command(name="figure")
def import_figure(
    src_path: _SrcPathArg,
    dest_path: _DestPathArg = None,
    git_repo: _GitRepoOpt = None,
    git_ref: _GitRefOpt = None,
    title: _TitleOpt = None,
    description: _DescriptionOpt = None,
    overwrite: _OverwriteOpt = False,
    no_commit: _NoCommitOpt = False,
) -> None:
    """Import a figure from elsewhere, e.g., another Calkit project.

    The same as 'calkit import path --kind figure'.
    """
    import_path(
        src_path=src_path,
        dest_path=dest_path,
        kind="figure",
        git_repo=git_repo,
        git_ref=git_ref,
        title=title,
        description=description,
        overwrite=overwrite,
        no_commit=no_commit,
    )


@import_app.command(name="environment")
def import_environment(
    src: Annotated[
        str,
        typer.Argument(
            help=(
                "Environment location and name, e.g., "
                "someone/some-project:env-name. If not present, the Calkit "
                "API will be queried."
            )
        ),
    ],
    dest_path: Annotated[
        str | None,
        typer.Option("--path", help="Output path at which to save."),
    ] = None,
    dest_name: Annotated[
        str | None,
        typer.Option(
            "--name", "-n", help="Name to use in the destination project."
        ),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Force adding the dataset even if it already exists.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Import an environment from another project."""
    raise_error(
        "This command is not yet implemented; "
        "please thumbs-up this issue if you'd like to see "
        "it finished: https://github.com/calkit/calkit/issues/239"
    )
    try:
        project, env_name = src.split(":")
    except ValueError:
        raise_error("Invalid source environment specification")
    if os.path.isdir(project):
        typer.echo(f"Importing from local project directory: {project}")
        src_ck_info = dict(calkit.load_calkit_info(wdir=project))
        environments = src_ck_info.get("environments", {})
        if env_name not in environments:
            raise_error(f"Environment {env_name} not found in project")
        src_env = environments[env_name]
        if "path" in src_env:
            env_path = src_env["path"]  # noqa: F841 TODO: Use this variable
        try:
            src_project_name = calkit.detect_project_name(project)
        except Exception as e:
            raise_error(f"Could not detect source project name: {e}")
    else:
        typer.echo("Importing from hub project")
        try:
            resp = calkit.hub.get(  # noqa: F841 TODO: Use this variable
                f"/projects/{project}/environments/{env_name}"
            )
        except Exception as e:
            raise_error(f"Failed to fetch environment info from the hub: {e}")
        src_project_name = project
        # TODO: Parse information we need from the response
    # Write environment into current Calkit info
    ck_info = calkit.load_calkit_info()
    environments = ck_info.get("environments", {})
    # Check if an environment with this name already exists
    if dest_name is None:
        dest_name = env_name
    if dest_name in environments and not overwrite:
        raise_error("An environment with this name already exists")
    # If source env is imported, don't update that field
    new_env = deepcopy(src_env)
    if "imported_from" not in new_env:
        new_env["imported_from"]["project"] = src_project_name
    if dest_path is not None and "path" in new_env:
        new_env["path"] = dest_path
    # TODO: Write the environment content to file if necessary
    new_env = dict(imported_from=dict(project=project))
    environments[dest_name] = new_env
    ck_info["environments"] = environments
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo = calkit.git.get_repo()
    repo.git.add("calkit.yaml")
    if not no_commit and calkit.git.get_staged_files():
        repo.git.commit(["-m", f"Import environment {src}"])


@import_app.command(name="zenodo")
def import_from_zenodo(
    src: Annotated[str, typer.Argument(help="Source URL or DOI.")],
    dest_dir: Annotated[
        str,
        typer.Argument(
            help="Destination folder. Will be created if it doesn't exist"
        ),
    ],
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            "-k",
            help=(
                "What kind of artifact is being imported, "
                "e.g., a figure, dataset, publication."
            ),
        ),
    ] = None,
    name_like: Annotated[
        list[str],
        typer.Option(
            "--name-like",
            help="Filter for file names like this. Glob patterns accepted.",
        ),
    ] = [],
    name_not_like: Annotated[
        list[str],
        typer.Option(
            "--name-not-like",
            help="Exclude names matching pattern.",
        ),
    ] = [],
    storage: Annotated[
        str | None,
        typer.Option(
            "--storage",
            help="Storage backend to use (Git or DVC). "
            "If not specified, will be chosen based on size.",
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit changes to project."),
    ] = False,
):
    """Import files from a Zenodo record."""
    import requests

    from calkit.dvc import run_dvc_command

    # A trailing slash, e.g., from tab completion, would put the .dvc file
    # inside the folder rather than beside it
    dest_dir = dest_dir.rstrip("/\\") or dest_dir
    problem = calkit.provenance.check_project_path(dest_dir)
    if problem:
        raise_error(problem[0].upper() + problem[1:])
    # A symlink can't be removed on a failed download, so its target would
    # keep the partial files
    if os.path.islink(dest_dir):
        raise_error(f"Destination {dest_dir} can't be a symbolic link")
    # Ensure destination directory either doesn't exist or is empty
    if os.path.isdir(dest_dir):
        if os.listdir(dest_dir):
            raise_error("Destination directory exists and is not empty")
    if kind is not None and kind not in ["figure", "dataset", "publication"]:
        raise_error(
            "Invalid kind; must be one of 'figure', 'dataset', or "
            "'publication'"
        )
    if storage is not None:
        storage = storage.lower()
        if storage not in ["git", "dvc"]:
            raise_error("Invalid storage option; must be 'git' or 'dvc'")
    # Read the record ID out of the DOI the source names, since Zenodo's
    # version DOI is its record ID
    try:
        doi = calkit.provenance.source_from_location(src).get("doi", "")
    except ValueError:
        doi = ""
    doi_match = re.fullmatch(r"10\.5281/zenodo\.(\d+)", doi, flags=re.I)
    if doi_match is None:
        raise_error("Source must be a Zenodo record URL or DOI")
    record_id = int(doi_match.group(1))
    typer.echo(f"Fetching info for Zenodo record {record_id}")
    try:
        record = calkit.invenio.get(
            f"/records/{record_id}", service="zenodo", auth=False
        )
    except Exception as e:
        raise_error(f"Could not fetch record info from Zenodo: {e}")
    # Filter files
    files = []
    for file in record.get("files") or []:
        fname = file["key"]
        if name_like:
            if not any(
                fnmatch.fnmatch(fname, pattern) for pattern in name_like
            ):
                continue
        if name_not_like:
            if any(
                fnmatch.fnmatch(fname, pattern) for pattern in name_not_like
            ):
                continue
        # A name with a drive or a '..' would be written outside dest_dir
        parts = fname.replace("\\", "/").split("/")
        if ntpath.splitdrive(fname)[0] or any(
            part in ["", ".", ".."] for part in parts
        ):
            raise_error(f"Unsafe file name in record: {fname}")
        files.append(file)
    if not files:
        if name_like or name_not_like:
            raise_error("No files matched the specified name filters")
        raise_error("Record has no public files")
    # Download files, checking each against the MD5 Zenodo lists for it.
    # On any failure, leave dest_dir as it was, so the import can be run
    # again.
    dest_existed = os.path.isdir(dest_dir)
    try:
        for file in files:
            fname = file["key"]
            url = file["links"]["self"]
            out_path = os.path.join(dest_dir, fname)  # May include subdirs
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            typer.echo(f"Downloading {fname} to {out_path}")
            md5 = hashlib.md5()
            try:
                with requests.get(
                    url, stream=True, timeout=calkit.invenio.get_timeout()
                ) as resp:
                    resp.raise_for_status()
                    with open(out_path, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=8192):
                            f.write(chunk)
                            md5.update(chunk)
            except requests.RequestException as e:
                raise_error(f"Failed to download {fname} from {url}: {e}")
            expected = file.get("checksum") or ""
            checksum = f"md5:{md5.hexdigest()}"
            if expected.startswith("md5:") and expected != checksum:
                raise_error(
                    f"MD5 mismatch for {fname}: expected {expected}, "
                    f"got {checksum}"
                )
    except BaseException:
        # BaseException, so Ctrl-C cleans up too
        shutil.rmtree(dest_dir, ignore_errors=True)
        if dest_existed:
            os.makedirs(dest_dir, exist_ok=True)
        raise
    # Decide if this should be stored in Git or DVC
    if storage is None:
        too_big = calkit.get_size(dest_dir) > calkit.DVC_SIZE_THRESH_BYTES
        storage = "dvc" if too_big else "git"
    repo = calkit.git.get_repo()
    if storage == "dvc":
        # What the .gitignore files already had, so DVC's rule for this
        # folder can be staged without committing unrelated changes
        gitignores = calkit.git.get_dirty_gitignores(repo)
        if run_dvc_command(["add", dest_dir]) != 0:
            raise_error("Failed to DVC add")
        for message in calkit.git.stage_gitignores(repo, gitignores):
            warn(message)
        commit_paths = [dest_dir + ".dvc"]
        # DVC ignores the folder in its parent's .gitignore, unless the
        # folder was already ignored, in which case it writes nothing
        gitignore_path = os.path.join(os.path.dirname(dest_dir), ".gitignore")
        if (
            os.path.isfile(gitignore_path)
            and os.path.normpath(gitignore_path).replace(os.sep, "/")
            not in gitignores
        ):
            commit_paths.append(gitignore_path)
    else:
        commit_paths = [dest_dir]
    # Determine if we should put this in one of the calkit.yaml categories
    if kind is not None:
        ck_info = calkit.load_calkit_info()
        items = ck_info.get(kind + "s", [])
        # A record without a DOI (not every one has been minted one) is still
        # somewhere in particular, so fall back to its URL rather than
        # writing ``doi: null``, which nothing would then accept
        doi = calkit.invenio.extract_doi(record)
        if doi is not None:
            imported_from: dict = {"doi": doi}
        else:
            imported_from = {
                "url": record.get("links", {}).get("self_html")
                or f"https://zenodo.org/records/{record_id}"
            }
        item_record = {
            "path": dest_dir,
            "imported_from": imported_from,
        }
        title = record.get("metadata", {}).get("title")
        if title:
            item_record["title"] = title
        items.append(item_record)
        ck_info[kind + "s"] = items
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)
        commit_paths.append("calkit.yaml")
    # What this import resolved to, alongside every other import's, keyed
    # by where it landed. Earlier versions appended to a list here, which
    # nothing ever read.
    imports_fpath = calkit.provenance.write_import_lock(
        dest_dir,
        {
            "from": "zenodo",
            # The version fetched, since a concept ID resolves to the latest
            # one, and the API it came from, since some environments use
            # Zenodo's sandbox
            "record_id": record.get("id", record_id),
            "api_url": calkit.invenio.get_base_url(service="zenodo"),
            "src": src,
            "fetched": calkit.utcnow().isoformat(),
            "kind": kind,
            "storage": storage,
            "name_like": list(name_like),
            "name_not_like": list(name_not_like),
        },
    )
    commit_paths.append(imports_fpath)
    # Stage everything either way, and commit if desired
    repo.git.add(commit_paths)
    if not no_commit:
        if repo.git.diff(["--staged", "--"] + commit_paths):
            repo.git.commit(
                commit_paths
                + ["-m", f"Import {src} from Zenodo to {dest_dir}"]
            )


GoogleUrl = Annotated[str, typer.Argument(help="Its URL.")]
GoogleOutputs = Annotated[
    list[str],
    typer.Option(
        "--output",
        "-o",
        help="File to export it to, by extension, e.g., "
        "'figures/setup.png' or 'poster/poster.pdf'.",
    ),
]
GoogleStageName = Annotated[
    str | None,
    typer.Option(
        "--stage",
        help="Name of the stage that exports it. Defaults to 'export-' "
        "and the first output's name.",
    ),
]


# One command per Google app, as for 'calkit export'
@import_app.command(name="google-slides")
def import_google_slides(
    url: GoogleUrl,
    outputs: GoogleOutputs,
    stage_name: GoogleStageName = None,
    figures: Annotated[
        list[str],
        typer.Option(
            "--figure",
            help="Project figure to put in it, a PNG, JPEG, or GIF.",
        ),
    ] = [],
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Kind of presentation, either 'slides' or 'poster'.",
        ),
    ] = None,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
) -> None:
    """Add a Google Slides presentation to the project, with a stage that
    exports it, its PDFs as presentations.
    """
    from calkit.google import import_file

    import_file(
        url,
        "presentation",
        outputs,
        stage_name=stage_name,
        figures=figures,
        presentation_kind=kind,
        no_commit=no_commit,
    )


@import_app.command(name="google-drawings")
def import_google_drawings(
    url: GoogleUrl,
    outputs: GoogleOutputs,
    stage_name: GoogleStageName = None,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
) -> None:
    """Add a Google Drawings drawing to the project, with a stage that
    exports it, its exports as figures.
    """
    from calkit.google import import_file

    import_file(
        url, "drawing", outputs, stage_name=stage_name, no_commit=no_commit
    )


@import_app.command(name="google-docs")
def import_google_docs(
    url: GoogleUrl,
    outputs: GoogleOutputs,
    stage_name: GoogleStageName = None,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
) -> None:
    """Add a Google Docs document to the project, with a stage that exports
    it.
    """
    from calkit.google import import_file

    import_file(
        url, "document", outputs, stage_name=stage_name, no_commit=no_commit
    )


@import_app.command(name="google-sheets")
def import_google_sheets(
    url: GoogleUrl,
    outputs: GoogleOutputs,
    stage_name: GoogleStageName = None,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
) -> None:
    """Add a Google Sheets spreadsheet to the project, with a stage that
    exports it.
    """
    from calkit.google import import_file

    import_file(
        url,
        "spreadsheet",
        outputs,
        stage_name=stage_name,
        no_commit=no_commit,
    )
