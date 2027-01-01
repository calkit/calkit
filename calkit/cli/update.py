"""CLI for updating objects."""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import raise_error, warn

if TYPE_CHECKING:
    import git

update_app = typer.Typer(no_args_is_help=True)


@update_app.command(name="devcontainer")
def update_devcontainer(
    wdir: Annotated[
        str | None,
        typer.Option(
            "--wdir",
            help=(
                "Working directory. "
                "By default will run current working directory."
            ),
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Do not create a Git commit for the updated devcontainer.",
        ),
    ] = False,
):
    """Update a project's devcontainer to match this version of Calkit's
    spec.
    """
    from calkit import resources as calkit_resources

    out_dir = os.path.join(wdir or ".", ".devcontainer")
    os.makedirs(out_dir, exist_ok=True)
    out_fpath = os.path.join(out_dir, "devcontainer.json")
    typer.echo(f"Writing to {out_fpath}")
    ck_info = calkit.load_calkit_info(wdir=wdir)
    with open(out_fpath, "w", encoding="utf-8") as f:
        f.write(calkit_resources.make_devcontainer_spec(ck_info, wdir=wdir))
    if not no_commit:
        repo = calkit.git.get_repo(wdir)
        rel_path = os.path.join(".devcontainer", "devcontainer.json")
        repo.git.add(rel_path)
        if repo.git.diff(["--staged", "--", rel_path]):
            repo.git.commit([rel_path, "-m", "Update devcontainer"])


@update_app.command(name="license")
def update_license(
    copyright_holder: Annotated[
        str | None,
        typer.Option(
            "--copyright-holder",
            "-c",
            help=(
                "Copyright holder, e.g., your full name. "
                "Defaults to Git's user.name config."
            ),
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Do not create a Git commit for the updated license.",
        ),
    ] = False,
):
    """Update license with a reasonable default
    (MIT for code, CC-BY-4.0 for other files).
    """
    if copyright_holder is None:
        # Git's user.name is the name it already knows them by
        from git.exc import InvalidGitRepositoryError

        try:
            user_name = (
                calkit.git.get_repo()
                .config_reader()
                .get_value("user", "name", default=None)
            )
        except InvalidGitRepositoryError:
            user_name = None
        copyright_holder = str(user_name) if user_name else None
        if copyright_holder is None:
            raise_error(
                "No copyright holder given and Git's user.name is not "
                "set; pass --copyright-holder"
            )
    with open("LICENSE", "w") as f:
        f.write(
            calkit.licenses.LICENSE_TEMPLATE_DUAL.format(
                year=calkit.utcnow().year, copyright_holder=copyright_holder
            )
        )
    repo = calkit.git.get_repo()
    repo.git.add("LICENSE")
    if not no_commit and repo.git.diff(["--staged", "--", "LICENSE"]):
        repo.git.commit(["LICENSE", "-m", "Update license"])


@update_app.command(name="release")
def update_release(
    name: Annotated[
        str | None, typer.Option("--name", "-n", help="Release name.")
    ] = None,
    use_latest: Annotated[
        bool, typer.Option("--latest", help="Update latest release.")
    ] = False,
    delete: Annotated[
        bool, typer.Option("--delete", help="Delete release.")
    ] = False,
    publish: Annotated[
        bool, typer.Option("--publish", help="Publish the release.")
    ] = False,
    reupload: Annotated[
        bool, typer.Option("--reupload", help="Reupload files.")
    ] = False,
    no_github: Annotated[
        bool,
        typer.Option("--no-github", help="Do not create a release on GitHub."),
    ] = False,
    no_push_tags: Annotated[
        bool,
        typer.Option(
            "--no-push-tags", help="Do not push Git tags to remote repository."
        ),
    ] = False,
    publish_drafts: Annotated[
        bool,
        typer.Option(
            "--publish-drafts",
            help=(
                "Publish every release drafted with "
                "'calkit new release --to github --draft', e.g., after "
                "merging their records. Takes no release name."
            ),
        ),
    ] = False,
    github_latest: Annotated[
        bool | None,
        typer.Option(
            "--github-latest/--no-github-latest",
            help=(
                "Whether GitHub draft is published as repo's latest "
                "release, in place of what it was drafted with. Only "
                "project release is by default."
            ),
        ),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose", "-v", help="Print verbose output when publishing."
        ),
    ] = False,
):
    """Update a release."""
    import calkit.pipeline
    import calkit.releases

    def check_pipeline(targets: list[str] | None = None) -> None:
        status = calkit.pipeline.get_status(
            ck_info=ck_info,
            targets=targets,
            check_environments=True,
            clean_notebooks=True,
            compile_to_dvc=True,
        )
        if status.errors:
            raise_error("Pipeline checks failed: " + "; ".join(status.errors))
        if status.failed_environment_checks:
            raise_error(
                "Pipeline environment checks failed for: "
                + ", ".join(status.failed_environment_checks)
            )
        if status.is_stale:
            raise_error(
                "Pipeline is not up-to-date; out-of-date stages: "
                + ", ".join(status.stale_stage_names)
            )

    def publish_github_draft(draft_name: str) -> None:
        import calkit.github

        draft = releases[draft_name]
        paths = [draft.get("path") or "."]
        if isinstance(paths[0], list):
            paths = paths[0]
        repo = calkit.git.get_repo()
        github_url = calkit.detect_project_github_url()
        if github_url is None:
            raise_error("Project has no GitHub remote to release to")
        # A tag already on the remote is this release published without its
        # record saying so, e.g., since the branch couldn't be pushed to, or
        # something else's
        remote_tag_shas = {}
        try:
            remote_refs = str(repo.git.ls_remote(["--tags", "origin"]))
        except Exception as e:
            raise_error(f"Couldn't read tags from origin: {e}")
        for line in remote_refs.splitlines():
            sha, _, ref = line.partition("\t")
            # An annotated tag's commit comes after it, marked ^{}
            remote_tag_shas[
                ref.removeprefix("refs/tags/").removesuffix("^{}")
            ] = sha
        if draft_name in remote_tag_shas:
            try:
                existing = calkit.github.get_release(
                    "/".join(str(github_url).rstrip("/").split("/")[-2:]),
                    draft_name,
                )
            except Exception as e:
                raise_error(f"Couldn't read release from GitHub: {e}")
            if existing is None:
                raise_error(
                    f"Tag {draft_name} is on origin with no release "
                    "published for it. If publishing was interrupted, delete "
                    "the tag and any draft of the release on GitHub, then "
                    "publish again."
                )
            url = str(existing["html_url"])
            git_rev = remote_tag_shas[draft_name]
            typer.echo(f"Release {draft_name} is already on GitHub")
        else:
            # What's released is what's committed, among what Git tracks
            changed = repo.git.status(
                ["--porcelain", "--untracked-files=no", "--", *paths]
            )
            if changed:
                raise_error(
                    f"Uncommitted changes in what release {draft_name} "
                    f"holds:\n{changed}"
                )
            # As when it's released without drafting, the whole pipeline
            # is checked if no stage makes what's released
            targets = None
            if paths != ["."]:
                stage_names = [
                    calkit.pipeline.get_stage_for_output(p, ck_info)
                    for p in paths
                ]
                targets = (
                    sorted({s for s in stage_names if s is not None}) or None
                )
            # And what's recorded for the commit it's tagged at
            try:
                calkit.releases.fetch_missing_paths(paths, targets)
            except Exception as e:
                raise_error(str(e))
            typer.echo(
                f"Checking pipeline is up-to-date for release {draft_name}"
            )
            check_pipeline(targets)
            git_rev = repo.head.commit.hexsha
            try:
                url = calkit.releases.publish_to_github(
                    draft_name,
                    paths,
                    ck_info,
                    kind=draft.get("kind"),
                    title=draft.get("title"),
                    description=draft.get("description"),
                    embed_kit=bool(draft.get("includes_kit")),
                    include_pipeline=bool(draft.get("includes_pipeline")),
                    make_latest=draft.get("github_latest")
                    if github_latest is None
                    else github_latest,
                    verbose=verbose,
                )
            except Exception as e:
                raise_error(str(e))
            typer.echo(f"Published GitHub release at: {url}")
        # Its record says it's published, so nothing needs the remote to
        # tell, and a copy of the repo without its tags won't publish it
        # again
        draft |= {
            "draft": False,
            "git_rev": git_rev,
            "url": url,
            "date": str(calkit.utcnow().date()),
        }
        calkit.save_calkit_info(ck_info)
        repo.git.add("calkit.yaml")
        repo.git.commit(
            ["-m", f"Publish release {draft_name}", "--", "calkit.yaml"]
        )
        if repo.head.is_detached:
            warn(
                f"Published release {draft_name}, but the commit recording "
                "it is on no branch; push it to the one it was published from"
            )
            return
        try:
            repo.git.push(["origin", repo.active_branch.name])
        except Exception as e:
            warn(
                f"Published release {draft_name}, but couldn't push the "
                f"commit recording it to {repo.active_branch.name}: {e}\n"
                "Push it, e.g., through a pull request if the branch is "
                "protected."
            )

    ck_info = calkit.load_calkit_info()
    releases = ck_info.get("releases", {})
    if publish_drafts:
        if (
            publish
            or name is not None
            or use_latest
            or delete
            or reupload
            or github_latest is not None
        ):
            raise_error("--publish-drafts takes no other release or action")
        draft_names = calkit.releases.get_github_draft_names(ck_info)
        if not draft_names:
            typer.echo("No draft releases to publish")
        # One that fails doesn't keep the rest from being published
        failed_names = []
        for draft_name in draft_names:
            try:
                publish_github_draft(draft_name)
            except typer.Exit:
                failed_names.append(draft_name)
        if failed_names:
            raise_error("Couldn't publish: " + ", ".join(failed_names))
        return
    if github_latest is not None and not publish:
        raise_error("--github-latest only applies with --publish")
    if name is None and not use_latest:
        raise_error("Release name or --latest must be specified")
    if delete and (publish or reupload):
        raise_error("Cannot delete release if reuploading or publishing")
    if name is not None and name not in releases:
        raise_error(f"Release '{name}' does not exist")
    if use_latest:
        latest_name = None
        latest_date = None
        for release_name, release in releases.items():
            release_date = release.get("date")
            try:
                release_date = datetime.fromisoformat(release_date)
            except Exception:
                raise_error(
                    f"Release '{release_name}' has invalid date "
                    f"'{release_date}'"
                )
            if latest_date is None or release_date > latest_date:
                latest_name = release_name
                latest_date = release_date
        if latest_name is None:
            raise_error("No releases found")
        name = latest_name
    release = releases[name]
    publisher = release.get("publisher")
    release_description = release.get("description")
    if publisher == "github" and not delete:
        if not publish or reupload:
            raise_error("A GitHub release can only be published or deleted")
        if not release.get("draft"):
            raise_error(f"Release '{name}' is already published")
        publish_github_draft(str(name))
        return
    if github_latest is not None:
        raise_error("--github-latest only applies to a GitHub release")
    project_name = calkit.detect_project_name()
    repo = calkit.git.get_repo()
    if publisher is None:
        raise_error("Release does not have a publisher")
    record_id = release.get("record_id")
    if record_id is None and not (delete and publisher == "github"):
        raise_error("Release has no record ID")
    if publish or reupload:
        typer.echo("Checking pipeline is up-to-date for release update")
        check_pipeline()
    if publish:
        try:
            calkit.invenio.post(
                f"/records/{record_id}/draft/actions/publish",
                service=publisher,
            )
        except Exception as e:
            raise_error(f"Failed to publish release: {e}")
        # Create a Git tag
        git_tag_message = release_description
        if git_tag_message is None:
            git_tag_message = f"Release {name}"
        repo.git.tag(["-a", name, "-m", git_tag_message])
        if not no_push_tags:
            typer.echo("Pushing Git tags to remote repository")
            repo.git.push("--tags")
        if not no_github:
            typer.echo("Creating GitHub release")
            release_body = ""
            doi = release.get("doi")
            if doi is not None:
                doi_base_url = calkit.releases.SERVICES[publisher]["url"]
                doi_md = (
                    f"[![DOI]({doi_base_url}/badge/DOI/{doi}.svg)]"
                    f"(https://handle.stage.datacite.org/{doi})"
                )
                release_body += doi_md + "\n\n"
            if release_description is not None:
                release_body += release_description
            resp = calkit.hub.post(
                f"/projects/{project_name}/github-releases",
                json=dict(
                    tag_name=name,
                    body=release_body,
                ),
            )
            typer.echo(f"Created GitHub release at: {resp['url']}")
    if delete and name is not None:
        from calkit.cli.delete import delete_release

        delete_release(name=name, no_commit=False)
    if reupload:
        # Regenerate archive data and reupload
        path = release["path"]
        release_type = release["kind"]
        # TODO: Enable reuploading artifact releases
        if path != "." or release_type != "project":
            raise_error("Can only handle updating project releases")
        release_dir = f".calkit/releases/{name}"
        release_files_dir = release_dir + "/files"
        os.makedirs(release_files_dir, exist_ok=True)
        # Save a metadata file with each DVC file's MD5 checksum
        dvc_md5s = calkit.releases.make_dvc_md5s(
            zipfile="archive.zip" if path == "." else None,
            paths=None if path == "." else [path],
        )
        dvc_md5s_path = release_dir + "/dvc-md5s.yaml"
        typer.echo(f"Saving DVC MD5 info to {dvc_md5s_path}")
        with open(dvc_md5s_path, "w") as f:
            calkit.ryaml.dump(dvc_md5s, f)
        # Create a README for the Invenio release
        typer.echo("Creating README.md for release")
        title = ck_info.get("title")
        if title is None:
            raise_error("Project has no title")
        readme_txt = f"# {title}\n"
        git_rev = repo.git.rev_parse(["--short", "HEAD"])
        readme_txt += (
            f"\nThis is a {release_type} release ({name}) generated with "
            f"Calkit v{calkit.__version__} from Git rev {git_rev}.\n"
        )
        readme_path = release_files_dir + "/README.md"
        with open(readme_path, "w") as f:
            f.write(readme_txt)
        zip_path = release_files_dir + "/archive.zip"
        all_paths = calkit.releases.ls_files()
        typer.echo(f"Adding files to {zip_path}")
        calkit.releases.zip_paths(zip_path, all_paths)
        typer.echo("Checking project release archive")
        try:
            calkit.releases.check_project_release_archive(zip_path)
        except Exception as e:
            raise_error(str(e))
        try:
            files_in_record = [
                entry["key"]
                for entry in calkit.invenio.get(
                    f"/records/{record_id}/draft/files",
                    service=publisher.lower(),
                )["entries"]
            ]
            typer.echo(f"Existing files in record: {files_in_record}")
        except Exception as e:
            raise_error(
                "Failed to get existing files in record: "
                f"{e.__class__.__name__}: {e}"
            )
        # Check size of files dir
        size = calkit.get_size(release_files_dir)
        typer.echo(f"Release size: {(size / 1e6):.1f} MB")
        files = os.listdir(release_files_dir)
        for filename in files:
            if filename in files_in_record:
                typer.echo(f"Deleting existing file {filename} from draft")
                calkit.invenio.delete(
                    f"/records/{record_id}/draft/files/{filename}",
                    service=publisher.lower(),  # type: ignore
                    as_json=False,  # We only get a 204 back
                )
            calkit.invenio.upload_file_with_progress(
                record_id,
                os.path.join(release_files_dir, filename),
                service=publisher.lower(),  # type: ignore
            )
    # TODO: Add ability to update metadata


@update_app.command(name="vscode-config")
def update_vscode_config(
    wdir: Annotated[
        str | None,
        typer.Option(
            "--wdir",
            help=(
                "Working directory. "
                "By default will run current working directory."
            ),
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Do not create a Git commit for the updated VS Code config.",
        ),
    ] = False,
):
    """Update a project's VS Code config to match this version of Calkit's
    recommendations.
    """
    from calkit import resources as calkit_resources

    out_dir = os.path.join(wdir or ".", ".vscode")
    os.makedirs(out_dir, exist_ok=True)
    repo = calkit.git.get_repo(wdir)
    for fname in calkit_resources.VSCODE_FNAMES:
        out_fpath = os.path.join(out_dir, fname)
        typer.echo(f"Writing to {out_fpath}")
        if fname == "settings.json":
            txt = calkit_resources.make_vscode_settings(wdir=wdir)
        else:
            txt = calkit_resources.read_text("vscode", fname)
        with open(out_fpath, "w", encoding="utf-8") as f:
            f.write(txt)
        repo.git.add(os.path.join(".vscode", fname))
    if not no_commit and repo.git.diff(["--staged", "--", ".vscode"]):
        repo.git.commit([".vscode", "-m", "Update VS Code config"])


@update_app.command(name="github-actions")
def update_github_actions(
    wdir: Annotated[
        str | None,
        typer.Option(
            "--wdir",
            help=(
                "Working directory. "
                "By default will run current working directory."
            ),
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Do not create a Git commit for the updated GitHub Actions.",
        ),
    ] = False,
    on: Annotated[
        list[str] | None,
        typer.Option(
            "--on",
            help=(
                "Event that runs the workflow, e.g., push or "
                "workflow_dispatch; repeat for more. "
                "An existing workflow's are kept if not given."
            ),
        ),
    ] = None,
):
    """Update a project's GitHub Actions to match this version of Calkit's
    recommendations.

    Every existing workflow that uses a Calkit action is updated in place,
    pinning the action to this version of Calkit, so this is safe to rerun
    after upgrading.
    A project without one that runs the pipeline gets one.
    """
    from calkit import resources as calkit_resources

    # Each workflow using a Calkit action is updated in place, rather than
    # writing another beside it, but only the pipeline's gets new triggers
    out_dir = os.path.join(wdir or ".", ".github", "workflows")
    found = calkit_resources.find_workflows(wdir)
    run_fnames = [
        fname for fname, txt in found if calkit_resources.uses_run_action(txt)
    ]
    workflows: list[tuple[str, str | None]] = list(found)
    if not run_fnames:
        fname = calkit_resources.RUN_WORKFLOW_FNAME
        if os.path.lexists(os.path.join(out_dir, fname)):
            raise_error(f"{fname} doesn't run the Calkit action")
        workflows.append((fname, None))
        run_fnames = [fname]
    on_fname = calkit_resources.get_pipeline_workflow_fname(run_fnames)
    if on is not None and on_fname is None:
        raise_error(
            calkit_resources.get_ambiguous_workflows_message(run_fnames)
        )
    os.makedirs(out_dir, exist_ok=True)
    rel_paths = []
    for fname, txt in workflows:
        on_this = on if fname == on_fname else None
        # A workflow that's still the example gets replaced outright,
        # picking up any other improvements to it, but one that's been
        # customized only has its action refs updated
        if txt is None or calkit_resources.is_default_github_actions_workflow(
            txt
        ):
            txt_out = calkit_resources.render_github_actions_workflow(
                on=on_this
            )
        else:
            txt_out = calkit_resources.set_action_ref(txt)
            if on_this is not None:
                txt_out = calkit_resources.set_workflow_triggers(
                    txt_out, on_this
                )
        out_fpath = os.path.join(out_dir, fname)
        typer.echo(f"Writing to {out_fpath}")
        with open(out_fpath, "w", encoding="utf-8") as f:
            f.write(txt_out)
        rel_paths.append(os.path.join(".github", "workflows", fname))
    if not no_commit:
        repo = calkit.git.get_repo(wdir)
        repo.git.add(rel_paths)
        if repo.git.diff(["--staged", "--"] + rel_paths):
            repo.git.commit(
                rel_paths + ["-m", "Update GitHub Actions workflows"]
            )


@update_app.command(name="notebook")
def update_notebook(
    notebook_path: Annotated[
        str,
        typer.Argument(
            help="Path to the notebook file (relative to workspace)"
        ),
    ],
    set_env: Annotated[
        str | None,
        typer.Option(
            "--set-env",
            help="Environment name to associate with the notebook",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output result as JSON."),
    ] = False,
):
    """Update notebook information.

    Updates the notebook's environment association in either the
    'notebooks' section or the appropriate 'pipeline' stage, depending on
    whether the notebook has a corresponding pipeline stage.
    """
    try:
        # TODO: Enable updating other things
        if set_env is None:
            raise ValueError("--set-env option is required")
        # Load the current configuration
        ck_info = calkit.load_calkit_info()
        # Normalize the notebook path
        notebook_path_normalized = notebook_path.replace("\\", "/")
        # Check if notebook is part of a pipeline stage first
        found_in_pipeline = False
        if "pipeline" in ck_info and "stages" in ck_info["pipeline"]:
            for stage_name, stage in ck_info["pipeline"]["stages"].items():
                if stage.get("notebook_path") == notebook_path_normalized:
                    stage["environment"] = set_env
                    found_in_pipeline = True
                    break
        # If not in pipeline, update in notebooks section
        if not found_in_pipeline:
            if "notebooks" not in ck_info:
                ck_info["notebooks"] = []
            # Find existing notebook entry or create new one
            notebooks = ck_info["notebooks"]
            found_index = None
            for i, nb in enumerate(notebooks):
                if nb.get("path") == notebook_path_normalized:
                    found_index = i
                    break
            if found_index is not None:
                notebooks[found_index]["environment"] = set_env
            else:
                notebooks.append(
                    {
                        "path": notebook_path_normalized,
                        "environment": set_env,
                    }
                )
        # Write the updated configuration
        calkit.save_calkit_info(ck_info)
        # Output result
        result = {
            "notebook_path": notebook_path_normalized,
            "environment": set_env,
            "location": "pipeline" if found_in_pipeline else "notebooks",
        }
        if json_output:
            typer.echo(json.dumps(result))
        else:
            location_text = (
                "pipeline stage" if found_in_pipeline else "notebooks section"
            )
            typer.echo(
                f"Updated notebook '{notebook_path_normalized}' with "
                f"environment '{set_env}' in {location_text}"
            )
    except Exception as e:
        raise_error(f"Failed to update notebook: {e}")


@update_app.command(name="markdown")
def update_markdown(
    paths: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "Markdown files to update. Defaults to those declared as "
                "markdown stages."
            )
        ),
    ] = None,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help=(
                "Change nothing, and fail if any file shows a value its "
                "results file no longer holds, text that's no longer what "
                "it includes, or an imported image that doesn't match its "
                "import."
            ),
        ),
    ] = False,
    allow_missing: Annotated[
        bool,
        typer.Option(
            "--allow-missing",
            help=(
                "Leave a file's values as they are if any can't be read, "
                "e.g., from results not made yet."
            ),
        ),
    ] = False,
) -> None:
    """Update Markdown files' values and included text, and check their
    imported images.

    What each include holds, e.g., between
    '<!-- calkit include path=README.md section=results -->' and
    '<!-- /calkit include -->', is rewritten from the section, fragment, or
    whole file it names, unless it was edited there, which that would undo.
    Each value marker's text, e.g., the 0.29 in
    '<!-- ckvalue results.json rms .2f -->0.29<!-- /ckvalue -->', is
    rewritten from the JSON, YAML, or TOML results file and key it names.
    A format written in brackets, 'ckvalue[.2f] ...', as LaTeX's \\ckvalue
    takes one, is moved after the key. Nothing else in the file changes.
    This is the update 'calkit run' makes after running
    the pipeline, for a project without one, e.g., one whose results are
    imported.

    Each local image a file shows that calkit.yaml records as imported,
    including one written from the project root like /images/fig.png, is
    checked against what the import fetched: it should exist and not have
    been edited since. Images are only checked, never changed; 'calkit
    sync import' is what brings in a newer version.
    """
    import calkit.markdown
    import calkit.provenance

    ck_info = calkit.load_calkit_info()
    locks = calkit.provenance.read_import_locks()
    if not paths:
        paths = sorted(
            set(calkit.markdown.get_markdown_stages(ck_info).values())
        )
    if not paths:
        raise_error(
            "No Markdown files given, and none are declared as markdown stages"
        )
    results = calkit.markdown.results_by_name(ck_info)
    # Values quoted from references come from calkit.yaml, so a check needs
    # no file, and the file Calkit writes them to is brought up to date
    import calkit.references.values

    refvals = calkit.references.values.get_values_data(ck_info)
    if not check:
        calkit.references.values.write_values_file(ck_info)
    stale = []
    problems = []
    for path in paths:
        if not os.path.isfile(path):
            raise_error(f"{path} does not exist")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for image in calkit.markdown.get_image_paths(text, path, rooted=True):
            found = calkit.provenance.find_artifact(ck_info, image)
            if found is None or not found[1].get("imported_from"):
                continue
            source = calkit.provenance.describe_source(
                found[1]["imported_from"]
            )
            if not os.path.isfile(image):
                problems.append(
                    f"{path} shows {image}, imported from {source}, which "
                    "does not exist; run 'calkit sync import' to fetch it"
                )
            elif calkit.provenance.local_edit(image, locks.get(image)):
                problems.append(
                    f"{path} shows {image}, which has been edited since it "
                    f"was imported from {source}"
                )
        try:
            new_text = calkit.markdown.fill_includes(text, path)
            try:
                new_text, _ = calkit.markdown.set_values(
                    new_text, path, results=results, data=refvals
                )
            except calkit.markdown.MarkdownParseError:
                if not allow_missing:
                    raise
        except calkit.markdown.MarkdownParseError as e:
            raise_error(str(e))
        if new_text == text:
            continue
        stale.append(path)
        # Say whether filling the values alone would have done it
        try:
            values_text, _ = calkit.markdown.set_values(
                text, path, results=results, data=refvals
            )
        except calkit.markdown.MarkdownParseError:
            values_text = text
        what = " and ".join(
            w
            for w, c in (
                ("included text", values_text != new_text),
                ("values", values_text != text),
            )
            if c
        )
        if check:
            verb = "is" if what == "included text" else "are"
            typer.echo(f"{what.capitalize()} in {path} {verb} out of date")
            continue
        calkit.markdown.write_filled(new_text, path)
        typer.echo(f"Updated {what} in {path}")
    for problem in problems:
        warn(problem)
    if check and (stale or problems):
        raise_error(
            f"{len(stale)} file(s) show out-of-date values or included "
            "text and "
            f"{len(problems)} imported image(s) don't match their imports"
        )


@update_app.command(name="agent-skills")
def update_agent_skills(
    copy: Annotated[
        bool,
        typer.Option(
            "--copy",
            help=(
                "Copy the skills to `~/.agents/skills` instead, for agents "
                "without Calkit's plugin."
            ),
        ),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option(
            "--quiet",
            "-q",
            help="Suppress non-essential output.",
        ),
    ] = False,
) -> None:
    """Update Calkit's plugin in each coding agent on this machine.

    Copies of the skills in `~/.agents/skills` are removed, since they
    shadow or duplicate the plugin's.
    """
    import re

    from calkit import install

    def fix_skill_name(dest_dir: str, prefixed_name: str) -> None:
        skill_md = os.path.join(dest_dir, "SKILL.md")
        if not os.path.isfile(skill_md):
            return
        with open(skill_md) as f:
            content = f.read()
        content = re.sub(
            r"^(name:\s*)(.+)$",
            f"\\g<1>{prefixed_name}",
            content,
            count=1,
            flags=re.MULTILINE,
        )
        with open(skill_md, "w") as f:
            f.write(content)

    # Find the skills, packaged or, in a dev install, in the repo
    source = resources.files("calkit").joinpath("agent_skills")
    source_repo = os.path.abspath(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "agent-plugin",
            "skills",
        )
    )
    use_packaged = source.is_dir()
    if not use_packaged and not os.path.isdir(source_repo):
        raise_error("Bundled agent skills are missing from this installation")
    if use_packaged:
        skill_names = [e.name for e in source.iterdir() if e.is_dir()]
    else:
        skill_names = [
            name
            for name in os.listdir(source_repo)
            if os.path.isdir(os.path.join(source_repo, name))
        ]
    dest_root = os.path.join(os.path.expanduser("~"), ".agents", "skills")
    # Copy for agents without the plugin
    if copy:
        os.makedirs(dest_root, exist_ok=True)
        for name in skill_names:
            prefixed = f"calkit-{name}"
            dest = os.path.join(dest_root, prefixed)
            if use_packaged:
                with resources.as_file(source.joinpath(name)) as source_dir:
                    shutil.copytree(source_dir, dest, dirs_exist_ok=True)
            else:
                shutil.copytree(
                    os.path.join(source_repo, name), dest, dirs_exist_ok=True
                )
            fix_skill_name(dest, prefixed)
        if not quiet:
            typer.echo(f"Updated {len(skill_names)} skills in {dest_root}")
        return
    # Update the plugin in each agent found
    n_found = 0
    updated = []
    for agent in install.AGENT_PLUGIN_CMDS:
        binary_path = install.find(agent)
        if binary_path is None:
            continue
        n_found += 1
        if not install.is_agent_logged_in(agent, binary_path):
            warn(
                f"'{agent}' not logged in, so its Calkit plugin can't be "
                f"updated; run '{agent} auth login'"
            )
            continue
        if not quiet:
            typer.echo(f"Updating Calkit plugin in '{agent}'")
        if install.update_agent_plugin(agent, binary_path):
            updated.append(agent)
        else:
            warn(f"Failed to update Calkit plugin in '{agent}'")
    if n_found and not updated:
        raise_error("Failed to update Calkit plugin in any coding agent")
    if not updated:
        warn(
            "No coding agents updated; install one with, e.g., "
            "'calkit install claude', or use '--copy' for other agents"
        )
        return
    # Remove copies, which only now have a plugin to stand in for them, in
    # an agent that reads them
    if not set(updated) & set(install.AGENTS_READING_SKILL_COPIES):
        return
    n_removed = 0
    for name in skill_names:
        copy_path = os.path.join(dest_root, f"calkit-{name}")
        if os.path.isdir(copy_path):
            shutil.rmtree(copy_path)
            n_removed += 1
    if n_removed and not quiet:
        typer.echo(f"Removed {n_removed} copied skills from {dest_root}")


def _load_env(env_name: str) -> tuple[dict, dict]:
    """Load calkit.yaml and return (ck_info, env_dict), including an
    environment a switch defines in place, e.g., 'tex.1'.
    """
    from calkit.environments import get_env

    ck_info = calkit.load_calkit_info()
    env = get_env(env_name, ck_info.get("environments") or {})
    if not isinstance(env, dict):
        raise_error(f"Environment '{env_name}' does not exist")
    return ck_info, env


@update_app.command(name="uv-env")
def update_uv_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    add: Annotated[
        list[str],
        typer.Option("--add", help="Add a package."),
    ] = [],
    remove: Annotated[
        list[str],
        typer.Option("--remove", "--rm", help="Remove a package."),
    ] = [],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Skip checking (syncing) the environment after updating.",
        ),
    ] = False,
) -> None:
    """Update a uv environment."""
    import subprocess

    ck_info, env = _load_env(env_name)
    if env.get("kind") not in ("uv", "uv-venv"):
        raise_error(f"Environment '{env_name}' is not a uv environment")
    spec_path = env.get("path", "pyproject.toml")
    env_dir = os.path.dirname(spec_path) or "."
    if add:
        res = subprocess.run(["uv", "add"] + list(add), cwd=env_dir)
        if res.returncode != 0:
            raise_error("Failed to add packages")
    if remove:
        res = subprocess.run(["uv", "remove"] + list(remove), cwd=env_dir)
        if res.returncode != 0:
            raise_error("Failed to remove packages")
    typer.echo(f"Updated uv environment '{env_name}'")
    if not no_check:
        typer.echo(f"Checking environment '{env_name}'")
        from calkit.cli.check import check_environment

        check_environment(env_name=env_name)


@update_app.command(name="pixi-env")
def update_pixi_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    add: Annotated[
        list[str],
        typer.Option("--add", help="Add a conda package."),
    ] = [],
    remove: Annotated[
        list[str],
        typer.Option("--remove", "--rm", help="Remove a conda package."),
    ] = [],
    add_pip: Annotated[
        list[str],
        typer.Option("--add-pip", help="Add a PyPI package."),
    ] = [],
    remove_pip: Annotated[
        list[str],
        typer.Option(
            "--remove-pip", "--rm-pip", help="Remove a PyPI package."
        ),
    ] = [],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Skip checking (syncing) the environment after updating.",
        ),
    ] = False,
) -> None:
    """Update a pixi environment."""
    import subprocess

    import toml

    ck_info, env = _load_env(env_name)
    if env.get("kind") != "pixi":
        raise_error(f"Environment '{env_name}' is not a pixi environment")
    # Packages may live under a pixi feature named after the environment, or in
    # the default tables; only target a feature if that table actually exists
    feature = env.get("name", env_name)
    spec_path = env.get("path", "pixi.toml")
    feature_args = []
    try:
        with open(spec_path) as f:
            pixi_cfg = toml.load(f)
        if feature in pixi_cfg.get("feature", {}):
            feature_args = ["--feature", feature]
    except FileNotFoundError:
        pass
    # Build one pixi command per add/remove so a single failure is reported
    commands = []
    for pkg in remove:
        commands.append((["pixi", "remove"] + feature_args + [pkg], pkg))
    for pkg in add:
        commands.append((["pixi", "add"] + feature_args + [pkg], pkg))
    for pkg in remove_pip:
        commands.append(
            (["pixi", "remove", "--pypi"] + feature_args + [pkg], pkg)
        )
    for pkg in add_pip:
        commands.append(
            (["pixi", "add", "--pypi"] + feature_args + [pkg], pkg)
        )
    for cmd, pkg in commands:
        if subprocess.run(cmd).returncode != 0:
            raise_error(f"Failed to update package '{pkg}'")
    typer.echo(f"Updated pixi environment '{env_name}'")
    if not no_check:
        typer.echo(f"Checking environment '{env_name}'")
        from calkit.cli.check import check_environment

        check_environment(env_name=env_name)


@update_app.command(name="julia-env")
def update_julia_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    add: Annotated[
        list[str],
        typer.Option("--add", help="Add a package."),
    ] = [],
    remove: Annotated[
        list[str],
        typer.Option("--remove", "--rm", help="Remove a package."),
    ] = [],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Skip checking (syncing) the environment after updating.",
        ),
    ] = False,
) -> None:
    """Update a Julia environment."""
    import subprocess

    ck_info, env = _load_env(env_name)
    if env.get("kind") != "julia":
        raise_error(f"Environment '{env_name}' is not a Julia environment")
    spec_path = env.get("path", "Project.toml")
    env_dir = os.path.dirname(spec_path) or "."
    julia_version = env.get("julia")
    julia_bin = ["julia", f"+{julia_version}"] if julia_version else ["julia"]
    cmds = [f'Pkg.activate("{calkit.julia.escape_string(env_dir)}")']
    if add:
        pkg_list = "[" + ", ".join(f'"{p}"' for p in add) + "]"
        cmds.append(f"Pkg.add({pkg_list})")
    if remove:
        pkg_list = "[" + ", ".join(f'"{p}"' for p in remove) + "]"
        cmds.append(f"Pkg.rm({pkg_list})")
    if add or remove:
        cmd = julia_bin + [
            f"--project={env_dir}",
            "-e",
            "using Pkg; " + "; ".join(cmds),
        ]
        res = subprocess.run(cmd)
        if res.returncode != 0:
            raise_error("Failed to update Julia environment")
    typer.echo(f"Updated Julia environment '{env_name}'")
    if not no_check:
        typer.echo(f"Checking environment '{env_name}'")
        from calkit.cli.check import check_environment

        check_environment(env_name=env_name)


@update_app.command(name="conda-env")
def update_conda_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    add: Annotated[
        list[str],
        typer.Option("--add", help="Add a conda package."),
    ] = [],
    remove: Annotated[
        list[str],
        typer.Option("--remove", "--rm", help="Remove a conda package."),
    ] = [],
    add_pip: Annotated[
        list[str],
        typer.Option("--add-pip", help="Add a pip package."),
    ] = [],
    remove_pip: Annotated[
        list[str],
        typer.Option("--remove-pip", "--rm-pip", help="Remove a pip package."),
    ] = [],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Skip checking (syncing) the environment after updating.",
        ),
    ] = False,
) -> None:
    """Update a conda environment spec file."""
    ck_info, env = _load_env(env_name)
    if env.get("kind") != "conda":
        raise_error(f"Environment '{env_name}' is not a conda environment")
    spec_path = env.get("path", "environment.yml")
    with open(spec_path) as f:
        spec = calkit.ryaml.load(f)
    if spec is None:
        spec = {}
    deps = list(spec.get("dependencies") or [])
    # Edit conda (string) deps
    for pkg in remove:
        deps = [
            d
            for d in deps
            if not isinstance(d, str)
            or (d != pkg and not d.startswith(pkg + "="))
        ]
    for pkg in add:
        already = any(
            isinstance(d, str) and (d == pkg or d.startswith(pkg + "="))
            for d in deps
        )
        if not already:
            deps.append(pkg)
    # Edit pip sublist
    if add_pip or remove_pip:
        pip_dict = next(
            (d for d in deps if isinstance(d, dict) and "pip" in d), None
        )
        pip_list = list(pip_dict["pip"] if pip_dict else [])
        for pkg in remove_pip:
            pip_list = [
                p for p in pip_list if p != pkg and not p.startswith(pkg + "=")
            ]
        for pkg in add_pip:
            already = any(
                p == pkg or p.startswith(pkg + "==") or p.startswith(pkg + "=")
                for p in pip_list
            )
            if not already:
                pip_list.append(pkg)
        if pip_dict is not None:
            deps.remove(pip_dict)
        if pip_list:
            deps.append({"pip": pip_list})
    if deps:
        spec["dependencies"] = deps
    elif "dependencies" in spec:
        del spec["dependencies"]
    with open(spec_path, "w") as f:
        calkit.ryaml.dump(spec, f)
    typer.echo(f"Updated conda environment spec '{spec_path}'")
    if not no_check:
        typer.echo(f"Checking environment '{env_name}'")
        from calkit.cli.check import check_environment

        check_environment(env_name=env_name)


@update_app.command(name="docker-env")
def update_docker_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    image: Annotated[
        str | None,
        typer.Option("--image", help="Docker image name/tag."),
    ] = None,
    registry: Annotated[
        str | None,
        typer.Option(
            "--registry",
            help=(
                "Registry prefix to push images to and pull them from, or "
                "'ghcr.io' for the project's own namespace in the GitHub "
                "Container Registry, or 'none' to keep images local."
            ),
        ),
    ] = None,
    lock: Annotated[
        bool,
        typer.Option(
            "--lock",
            "--relock",
            help=(
                "Rebuild or repull the image and write fresh lock files for "
                "every architecture."
            ),
        ),
    ] = False,
) -> None:
    """Update a docker environment."""
    ck_info, env = _load_env(env_name)
    if env.get("kind") != "docker":
        raise_error(f"Environment '{env_name}' is not a docker environment")
    if image is None and registry is None and not lock:
        raise_error(
            "No updates specified. Use --image, --registry, or --lock."
        )
    if image is not None:
        env["image"] = image
    if registry is not None:
        if registry.lower() in ["none", "false"]:
            # A shell can't pass YAML's null, so this is how it's asked for,
            # but what belongs in calkit.yaml is the null itself
            env["registry"] = None
        else:
            env["registry"] = registry
    if image is not None or registry is not None:
        calkit.save_calkit_info(ck_info)
        typer.echo(f"Updated docker environment '{env_name}'")
    if lock:
        calkit.environments.relock(env_name=env_name, env=env)


@update_app.command(name="latex-image")
def update_latex_image() -> None:
    """Point LaTeX environments at Calkit's pinned LaTeX image.

    Updates Docker environments that use Calkit or TeX Live's LaTeX images,
    including ones a switch defines in place, then relocks them.
    """
    import calkit.docker
    from calkit.environments import SWITCH_KIND, get_env
    from calkit.latex import DEFAULT_LATEX_IMAGE

    def is_outdated_latex(env: dict | None) -> bool:
        # One built from a Dockerfile names the image it builds, not its base
        return (
            isinstance(env, dict)
            and env.get("kind") == "docker"
            and not env.get("path")
            and calkit.docker.get_repo_from_ref(str(env.get("image", "")))
            in repos
            and env.get("image") != DEFAULT_LATEX_IMAGE
        )

    repos = {
        "ghcr.io/calkit/latex",
        "texlive/texlive",
        "docker.io/texlive/texlive",
    }
    envs = calkit.load_calkit_info().get("environments") or {}
    # A switch's option defined in place is named after the switch and its
    # position, e.g., 'tex.1'
    candidates = list(envs)
    for name, env in envs.items():
        if isinstance(env, dict) and env.get("kind") == SWITCH_KIND:
            candidates += [
                f"{name}.{n}"
                for n, option in enumerate(env.get("switch") or [], start=1)
                if isinstance(option, dict)
                and isinstance(option.get("use"), dict)
            ]
    names = [n for n in candidates if is_outdated_latex(get_env(n, envs))]
    if not names:
        typer.echo(f"No LaTeX environments to update to {DEFAULT_LATEX_IMAGE}")
        return
    # Relocked too, since a lock left behind would pull the old image back
    # by its digest
    for name in names:
        old_image = (get_env(name, envs) or {}).get("image")
        typer.echo(
            f"Updating '{name}' from {old_image} to {DEFAULT_LATEX_IMAGE}"
        )
        update_docker_env(env_name=name, image=DEFAULT_LATEX_IMAGE, lock=True)


@update_app.command(name="slurm-env")
def update_slurm_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    host: Annotated[
        str | None,
        typer.Option("--host", help="SLURM host."),
    ] = None,
    add_default_option: Annotated[
        list[str],
        typer.Option(
            "--add-default-option", help="Add a default sbatch option."
        ),
    ] = [],
    rm_default_option: Annotated[
        list[str],
        typer.Option(
            "--rm-default-option", help="Remove a default sbatch option."
        ),
    ] = [],
    set_default_options: Annotated[
        list[str],
        typer.Option(
            "--set-default-options", help="Replace default options list."
        ),
    ] = [],
    add_default_setup: Annotated[
        list[str],
        typer.Option(
            "--add-default-setup", help="Add a default setup command."
        ),
    ] = [],
    rm_default_setup: Annotated[
        list[str],
        typer.Option(
            "--rm-default-setup", help="Remove a default setup command."
        ),
    ] = [],
    set_default_setup: Annotated[
        list[str],
        typer.Option(
            "--set-default-setup", help="Replace default setup list."
        ),
    ] = [],
    max_concurrent_jobs: Annotated[
        int | None,
        typer.Option(
            "--max-concurrent-jobs",
            help=(
                "Maximum number of this project's jobs allowed in the queue "
                "at once, or 0 to remove the limit."
            ),
        ),
    ] = None,
) -> None:
    """Update a SLURM environment."""
    ck_info, env = _load_env(env_name)
    if env.get("kind") != "slurm":
        raise_error(f"Environment '{env_name}' is not a slurm environment")
    if host is not None:
        env["host"] = host
    if set_default_options:
        opts = [o for o in set_default_options if o]
    else:
        opts = list(env.get("default_options") or [])
        opts = [o for o in opts if o not in rm_default_option]
        for o in add_default_option:
            if o not in opts:
                opts.append(o)
    if opts:
        env["default_options"] = opts
    elif "default_options" in env:
        del env["default_options"]
    if set_default_setup:
        cmds = [c for c in set_default_setup if c]
    else:
        cmds = list(env.get("default_setup") or [])
        cmds = [c for c in cmds if c not in rm_default_setup]
        for c in add_default_setup:
            if c not in cmds:
                cmds.append(c)
    if cmds:
        env["default_setup"] = cmds
    elif "default_setup" in env:
        del env["default_setup"]
    if max_concurrent_jobs is not None:
        if max_concurrent_jobs < 0:
            raise_error("--max-concurrent-jobs cannot be negative")
        # 0 is the way to clear the limit, since omitting the option means
        # "leave it alone" rather than "unlimited".
        if max_concurrent_jobs == 0:
            env.pop("max_concurrent_jobs", None)
        else:
            env["max_concurrent_jobs"] = max_concurrent_jobs
    calkit.save_calkit_info(ck_info)
    typer.echo(f"Updated slurm environment '{env_name}'")


@update_app.command(name="environment")
@update_app.command(name="env")
def update_environment(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Name of the environment to update"),
    ],
    add_packages: Annotated[
        list[str] | None,
        typer.Option(
            "--add",
            "--add-package",
            help=(
                "Package to add to the environment. Repeat the flag for "
                "multiple packages."
            ),
        ),
    ] = None,
    lock: Annotated[
        bool,
        typer.Option(
            "--lock",
            "--relock",
            help=(
                "Rebuild the environment from its spec and lock it again, "
                "taking the newest versions the spec allows, or for a "
                "system environment, lock it to this machine. Reruns every "
                "stage that depends on it."
            ),
        ),
    ] = False,
) -> None:
    """Update an environment.

    Supports relocking any environment, and adding packages to Julia and
    Nix (flake) envs.
    """
    from calkit.cli.main import run_in_env

    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    found = calkit.environments.get_env(env_name, envs)
    if found is None:
        raise_error(f"Environment '{env_name}' does not exist")
    if lock:
        if add_packages:
            raise_error(
                "Use --lock or --add, not both: re-locking records this "
                "machine for a system environment, and --add changes the "
                "spec of an environment that has packages, which no system "
                "environment does"
            )
        env = found
        kind = env.get("kind")
        if kind not in ("system", calkit.environments.SWITCH_KIND):
            calkit.environments.relock(env_name=env_name, env=env)
            return
        # A switch's lock describes the machine its pick runs on
        machine_name, machine_env = env_name, env
        if kind == calkit.environments.SWITCH_KIND:
            try:
                picked = calkit.environments.resolve_switch(env_name, envs)
            except ValueError as e:
                raise_error(str(e))
            if picked is None:
                raise_error(
                    calkit.environments.describe_switch_no_match(env_name, env)
                )
            machine_name, machine_env = (
                picked,
                (calkit.environments.get_env(picked, envs) or {}),
            )
            env = calkit.environments.switch_machine_lock_env(env)
        if not calkit.environments.system_env_locks_anything(env):
            raise_error(
                f"Environment '{env_name}' locks no machine properties, so "
                "there is nothing to re-lock; add them under 'lock' in "
                "calkit.yaml"
            )
        # An unreadable lock is a reason to relock, so it must not stop it
        try:
            before = calkit.environments.read_system_env_lock(
                env_name=env_name, env=env
            )
        except ValueError:
            before = None
        # A remote env is locked to the far end, which is what the gate
        # in 'calkit xenv' compares against
        try:
            system_info = calkit.environments.picked_machine_info(
                machine_name, machine_env, ck_info, lock=env.get("lock")
            )
        except ValueError as e:
            raise_error(str(e))
        machine = "this machine"
        if system_info is not None:
            machine = f"'{machine_env.get('host')}'"
        try:
            lock_fpath = calkit.environments.write_system_env_lock(
                env_name=env_name,
                env=env,
                system_info=system_info,
                relock=True,
            )
        except ValueError as e:
            raise_error(f"Environment '{env_name}': {e}")
        calkit.environments.stage_calkit_files()
        after = calkit.environments.read_system_env_lock(
            env_name=env_name, env=env
        )
        if before == after:
            typer.echo(
                f"Environment '{env_name}' was already locked to {machine}; "
                "nothing changed"
            )
            return
        typer.echo(f"Locked environment '{env_name}' to {machine}")
        for prop in sorted(after or {}):
            was = (before or {}).get(prop)
            now = (after or {})[prop]
            if was != now:
                typer.echo(f"  {prop}: {was!r} -> {now!r}")
        typer.echo(
            f"\nStages depending on {lock_fpath} will rerun. Commit it so "
            "the project records which machine its results came from."
        )
        return
    if add_packages is None:
        raise_error(
            "No updates specified. Use --add to specify packages to add, or "
            "--lock to relock the environment."
        )
    env = found
    assert isinstance(add_packages, list)
    kind = env.get("kind")
    if kind == "julia":
        # Adding to a Julia env is just a Pkg.add call inside the env.
        add_packages_str = ", ".join(
            [f'"{pkg.strip()}"' for pkg in add_packages]
        )
        julia_cmd = ["-e", f"using Pkg; Pkg.add([{add_packages_str}])"]
        run_in_env(env_name=env_name, cmd=julia_cmd)
    elif kind == "nix":
        import platform as _platform
        import subprocess

        from calkit.environments import add_packages_to_nix_flake

        flake_path = env.get("path")
        if not flake_path or not os.path.isfile(flake_path):
            raise_error(
                f"Nix flake not found at '{flake_path}' for env '{env_name}'"
            )
        try:
            added = add_packages_to_nix_flake(flake_path, add_packages)
        except ValueError as e:
            raise_error(str(e))
        if not added:
            typer.echo(
                f"All requested packages are already in {flake_path}; "
                "nothing to do."
            )
            return
        typer.echo(f"Added to {flake_path}: {', '.join(added)}")
        # ``nix flake lock`` ignores files that aren't tracked by Git
        # when run inside a Git repo. Stage the modified flake first so
        # the lock step sees our edits even if the flake was previously
        # untracked.
        try:
            _repo_for_lock = calkit.git.get_repo()
        except calkit.git.InvalidGitRepositoryError:
            _repo_for_lock = None
        if _repo_for_lock is not None:
            _repo_for_lock.git.add(flake_path)
        # Best-effort lock refresh: skip with a warning when nix isn't on
        # PATH so the flake edit + commit still go through (e.g. on a
        # machine where the user only edits configs).
        env_dir = os.path.dirname(flake_path) or "."
        if shutil.which("nix") is None:
            if _platform.system() == "Windows":
                from calkit.cli import warn

                warn(
                    "Nix is not available natively on Windows; skipping "
                    "'nix flake lock'. Run Calkit inside WSL2 to refresh "
                    "flake.lock."
                )
            else:
                from calkit.cli import warn

                warn(
                    "The 'nix' command was not found; skipping "
                    "'nix flake lock'. Install it with "
                    "'calkit install nix' to refresh flake.lock."
                )
        else:
            res = subprocess.run(
                [
                    "nix",
                    "--extra-experimental-features",
                    "nix-command flakes",
                    "flake",
                    "lock",
                ],
                cwd=env_dir,
            )
            if res.returncode != 0:
                raise_error("Failed to refresh flake.lock")
        # Commit the updated flake + lock so the change is captured.
        repo = calkit.git.get_repo()
        repo.git.add(flake_path)
        lock_path = os.path.join(env_dir, "flake.lock")
        if os.path.exists(lock_path):
            repo.git.add(lock_path)
        if repo.git.diff("--staged"):
            repo.git.commit(
                [
                    "-m",
                    f"Add {', '.join(added)} to nix env {env_name}",
                ]
            )
    else:
        raise_error(
            "Adding packages is currently supported only for "
            "julia and nix environments"
        )
    typer.echo(f"Updated environment '{env_name}'")


def _make_sign_off(notes: str | None, with_ai: list[str] | None = None) -> Any:
    """A record of someone vouching for something, by their Git name and
    email, now.
    """
    import git
    from ruamel.yaml.comments import CommentedMap

    def git_config(key: str) -> str | None:
        try:
            return git.Git().config("--get", key).strip() or None
        except git.GitCommandError:
            return None

    email = git_config("user.email") or ""
    if not email:
        if not calkit.core.is_tty():
            raise_error(
                "A sign-off is recorded with your Git email; set it with "
                "'git config user.email'."
            )
        typer.echo(
            "Git has no email for you, which is needed to record who signed "
            "off. It will be saved in this repo's Git config."
        )
        while "@" not in email:
            email = typer.prompt("Enter your email").strip()
        try:
            git.Git().config("--local", "user.email", email)
        except git.GitCommandError as e:
            warn(f"Couldn't save the email in Git's config: {e.stderr}")
    by = CommentedMap()
    if name := git_config("user.name"):
        by["name"] = name
    by["email"] = email
    if with_ai:
        by["with_ai"] = with_ai[0] if len(with_ai) == 1 else with_ai
    now = datetime.now().astimezone().replace(microsecond=0)
    sign_off = CommentedMap(by=by, date=now)
    if notes:
        sign_off["notes"] = notes
    return sign_off


@update_app.command(name="stage")
def update_stage(
    names: Annotated[
        list[str],
        typer.Argument(
            help="Stage name. With --mark-repro, can be several, or items "
            "of an iterated stage, e.g., 'stage@item'.",
            metavar="NAME...",
        ),
    ],
    environment: Annotated[
        str | None,
        typer.Option("--environment", "-e", help="Set environment."),
    ] = None,
    add_input: Annotated[
        list[str],
        typer.Option("--add-input", help="Add an input path."),
    ] = [],
    rm_input: Annotated[
        list[str],
        typer.Option("--rm-input", help="Remove an input path."),
    ] = [],
    set_inputs: Annotated[
        list[str],
        typer.Option("--set-inputs", help="Replace the inputs list."),
    ] = [],
    set_outputs: Annotated[
        list[str],
        typer.Option(
            "--set-outputs",
            help="Replace DVC outputs list (paths only, storage=dvc).",
        ),
    ] = [],
    set_outputs_git: Annotated[
        list[str],
        typer.Option(
            "--set-outputs-git",
            help="Replace Git-tracked outputs list.",
        ),
    ] = [],
    add_output: Annotated[
        list[str],
        typer.Option("--add-output", help="Add a DVC-tracked output path."),
    ] = [],
    rm_output: Annotated[
        list[str],
        typer.Option("--rm-output", help="Remove an output path."),
    ] = [],
    mark_repro: Annotated[
        str | None,
        typer.Option(
            "--mark-repro",
            help=(
                "Vouch that running the stage now would reproduce the outputs "
                "that are here, so it's up to date without a run, and say "
                "why, e.g., 'Only renamed a variable.'"
            ),
        ),
    ] = None,
) -> None:
    """Update a pipeline stage in calkit.yaml, or mark it up to date.

    Marking a stage up to date is recorded with your Git name and email, the
    time, and what was out of date, in .calkit/stage-runs.json, until the
    stage is next run. Use it for outputs made before the stage was added to
    the pipeline, or for a change that can't affect them.
    """
    if mark_repro is not None and not mark_repro.strip():
        raise_error("Say why running the stage would change nothing.")
    with open("calkit.yaml") as f:
        ck_info = calkit.ryaml.load(f)
    if ck_info is None:
        ck_info = {}
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    has_updates = environment is not None or any(
        [
            add_input,
            rm_input,
            set_inputs,
            set_outputs,
            set_outputs_git,
            add_output,
            rm_output,
        ]
    )
    attestation = {}
    if mark_repro is not None:
        attestation = dict(_make_sign_off(mark_repro.strip()))
        attestation["by"] = dict(attestation["by"])
        # In UTC, as runs' times are, so they compare as text
        attestation["date"] = (
            attestation["date"].astimezone(timezone.utc).isoformat()
        )
        if not has_updates:
            if not _mark_stages_reproduced(names, attestation):
                raise_error(f"{', '.join(names)} already up to date")
            return
    if len(names) > 1:
        raise_error("Only --mark-repro can be used with several stages.")
    name = names[0]
    if name not in stages:
        raise_error(f"Stage '{name}' not found in calkit.yaml.")
    stage = stages[name]
    if environment is not None:
        stage["environment"] = environment or None
    # Inputs
    if set_inputs:
        inputs_list = [i for i in set_inputs if i]
    else:
        inputs_list = list(stage.get("inputs") or [])
        inputs_list = [i for i in inputs_list if i not in rm_input]
        for i in add_input:
            if i not in inputs_list:
                inputs_list.append(i)
    if inputs_list:
        stage["inputs"] = inputs_list
    elif "inputs" in stage:
        del stage["inputs"]

    # Outputs — support both plain string (DVC) and {path, storage} dict entries
    def _out_path(o) -> str:
        return o["path"] if isinstance(o, dict) else o

    if set_outputs or set_outputs_git:
        # Full replacement: rebuild from both lists
        dvc_paths = [o for o in set_outputs if o]
        git_paths = [o for o in set_outputs_git if o]
        outputs_list: list = list(dvc_paths)
        for p in git_paths:
            outputs_list.append({"path": p, "storage": "git"})
    else:
        existing = list(stage.get("outputs") or [])
        rm_set = set(rm_output)
        outputs_list = [o for o in existing if _out_path(o) not in rm_set]
        existing_paths = {_out_path(o) for o in outputs_list}
        for o in add_output:
            if o not in existing_paths:
                outputs_list.append(o)
    if outputs_list:
        stage["outputs"] = outputs_list
    elif "outputs" in stage:
        del stage["outputs"]
    before = Path("calkit.yaml").read_bytes()
    calkit.save_calkit_info(ck_info)
    if mark_repro is not None:
        try:
            _mark_stages_reproduced([name], attestation)
        except BaseException:
            Path("calkit.yaml").write_bytes(before)
            raise


def _mark_stages_reproduced(names: list[str], attestation: dict) -> bool:
    """Mark stages up to date without running them, saying what was, and
    return whether any weren't already.
    """
    import git

    import calkit.file_parts
    import calkit.git
    from calkit.cli.main.core import _store_git_outputs
    from calkit.pipeline import get_shown_stage_name as get_shown_name

    try:
        marked, missing, current = calkit.pipeline.mark_stages_reproduced(
            names, attestation
        )
    except ValueError as e:
        raise_error(str(e))
    for stage_name in current:
        typer.echo(f"'{get_shown_name(stage_name)}' was already up to date")
    for stage_name, record in marked.items():
        overrode = record["attestation"].get("overrode") or {}
        changed = calkit.file_parts.describe(
            overrode.get("modified_inputs", [])
            + overrode.get("modified_outputs", [])
        )
        if overrode.get("modified_command"):
            changed.insert(0, "its command")
        if overrode.get("unrecorded_changes"):
            changed.append("dvc.lock that no run made")
        details = []
        if overrode.get("never_run"):
            details.append("never run here")
        if changed:
            details.append("despite changes to " + ", ".join(changed))
        if unmet := overrode.get("unmet_requirements"):
            details.append("last run with " + ", ".join(unmet))
        shown_name = get_shown_name(stage_name)
        typer.echo(", ".join([f"Marked '{shown_name}' up to date"] + details))
    for stage_name, paths in missing.items():
        warn(
            f"Left '{get_shown_name(stage_name)}' as it was, since it's missing "
            + ", ".join(paths)
        )
    if not marked:
        return bool(missing)
    try:
        _store_git_outputs(calkit.git.get_repo(), set(marked))
    except git.InvalidGitRepositoryError:
        pass
    except Exception as e:
        warn(f"Couldn't check where the stages' outputs are stored: {e}")
    return True


def _resolve_imported_from(source: str, date: str | None = None) -> dict:
    """Read a source written as one string into an ``imported_from``.

    A URL, a DOI, a Git clone URL, a forge file link, or a Calkit project
    path is recognized for what it is. Anything else is recorded as a
    description: someone answering "where did this come from?" in words
    has still answered it, and storing that under ``url`` would make the
    entry claim something it can't deliver.
    """
    from pydantic import TypeAdapter

    from calkit.models.core import ImportedFromType
    from calkit.provenance import source_from_location

    try:
        parsed = source_from_location(source)
    except ValueError:
        parsed = {"description": source}
    if date is not None:
        parsed["date"] = date
    return (
        TypeAdapter(ImportedFromType)
        .validate_python(parsed)
        .model_dump(exclude_none=True)
    )


@update_app.command(name="figure")
def update_figure(
    path: Annotated[str, typer.Argument(help="Path to the figure file.")],
    imported_from: Annotated[
        str | None,
        typer.Option(
            "--imported-from",
            help=(
                "Where this came from, as a URL, a DOI, a Git clone URL, a "
                "Calkit project path, or, failing all of those, a "
                "description in words. Which one it is is worked out from "
                "how it's written."
            ),
        ),
    ] = None,
    imported_from_url: Annotated[
        str | None,
        typer.Option(
            "--imported-from-url",
            help="URL the figure was imported from.",
        ),
    ] = None,
    stage: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that produces this figure.",
        ),
    ] = None,
    created_by_email: Annotated[
        str | None,
        typer.Option(
            "--created-by-email",
            help="Email of whoever made this figure, for one drawn by hand rather than produced by a stage.",
        ),
    ] = None,
    created_by_name: Annotated[
        str | None,
        typer.Option(
            "--created-by-name", help="Name of whoever made this figure."
        ),
    ] = None,
    created_by_orcid: Annotated[
        str | None,
        typer.Option(
            "--created-by-orcid", help="ORCID of whoever made this figure."
        ),
    ] = None,
    created_with_ai: Annotated[
        list[str],
        typer.Option(
            "--created-with-ai",
            help=(
                "Generative AI tool they used, e.g. 'Claude Opus 5'. "
                "Repeat for several."
            ),
        ),
    ] = [],
) -> None:
    """Update a figure entry in calkit.yaml."""
    from pydantic import ValidationError

    from calkit.cli.new import _person_from_options
    from calkit.models.core import Figure

    if imported_from is not None and imported_from_url is not None:
        raise_error(
            "--imported-from says where this came from on its own, so it "
            "can't be combined with --imported-from-url."
        )
    created_by = _person_from_options(
        "created-by",
        created_by_email,
        created_by_orcid,
        created_with_ai,
        name=created_by_name,
    )
    if (
        imported_from is None
        and imported_from_url is None
        and stage is None
        and created_by is None
    ):
        raise_error("No updates specified.")
    source_dict = None
    if imported_from is not None:
        source_dict = _resolve_imported_from(imported_from)
    elif imported_from_url is not None:
        source_dict = {"url": imported_from_url}
    ck_info = calkit.load_calkit_info()
    figures = ck_info.get("figures", [])
    for fig in figures:
        if fig.get("path") == path:
            break
    else:
        fig = {"path": path}
        figures.append(fig)
        ck_info["figures"] = figures
    if source_dict is not None:
        fig["imported_from"] = source_dict
    if stage is not None:
        fig["stage"] = stage
    if created_by is not None:
        fig["created_by"] = created_by
    try:
        Figure.model_validate(fig)
    except ValidationError as e:
        raise_error(
            "Invalid figure: "
            + "; ".join(str(err["msg"]) for err in e.errors())
        )
    calkit.save_calkit_info(ck_info)


@update_app.command(name="question")
def update_question(
    question: Annotated[
        str,
        typer.Argument(
            help=(
                "The question's 1-based position, as 'calkit list questions' "
                "numbers it, or its name."
            )
        ),
    ],
    hypothesis: Annotated[
        str | None, typer.Option("--hypothesis", help="New hypothesis.")
    ] = None,
    approach: Annotated[
        str | None,
        typer.Option(
            "--approach",
            help="One sentence on how the question is answered.",
        ),
    ] = None,
    answer: Annotated[
        str | None,
        typer.Option(
            "--answer",
            help=(
                "New answer. One that picks its wording from the evidence is "
                "written in calkit.yaml."
            ),
        ),
    ] = None,
    notes: Annotated[
        str | None, typer.Option("--notes", help="New notes on the question.")
    ] = None,
    verify: Annotated[
        str | None,
        typer.Option(
            "--verify",
            help=(
                "Sign off that the pipeline stages behind the evidence "
                "implement the approach correctly, with what you checked, "
                "e.g., 'fit.py fits both models as stated.'"
            ),
        ),
    ] = None,
    validate: Annotated[
        str | None,
        typer.Option(
            "--validate",
            help=(
                "Sign off that the approach suits the question and the "
                "evidence justifies the answer, with what you checked, e.g., "
                "'The linear fit's residuals curve.'"
            ),
        ),
    ] = None,
    with_ai: Annotated[
        list[str] | None,
        typer.Option(
            "--with-ai",
            help=(
                "A generative AI tool used in verifying or validating, e.g., "
                "'Claude Opus 5'. Can be given more than once."
            ),
        ),
    ] = None,
) -> None:
    """Update a question in calkit.yaml, or verify or validate it.

    A sign-off is recorded with your Git name and email and the time,
    replaces any earlier one of yours of the same kind, and applies to the
    question as updated by this command.
    """
    from ruamel.yaml.comments import CommentedMap

    from calkit.questions import question_index

    sign_offs = {
        k: v
        for k, v in [("verifications", verify), ("validations", validate)]
        if v is not None
    }
    if with_ai and not sign_offs:
        raise_error(
            "--with-ai discloses tools used in signing off; add --verify or "
            "--validate."
        )
    updates = {
        k: v
        for k, v in [
            ("hypothesis", hypothesis),
            ("approach", approach),
            ("answer", answer),
            ("notes", notes),
        ]
        if v is not None
    }
    if not updates and not sign_offs:
        raise_error("No updates specified.")
    ck_info = calkit.load_calkit_info()
    questions = ck_info.get("questions") or []
    try:
        index = question_index(questions, question)
    except ValueError as e:
        raise_error(str(e))
    entry = questions[index]
    if isinstance(entry, str):
        entry = CommentedMap(question=entry)
        questions[index] = entry
    # New fields go where they'd be written by hand, not at the end
    order = ["question", "name", "hypothesis", "approach", "answer", "notes"]
    for key, value in updates.items():
        if key not in entry:
            later = [
                n
                for n, k in enumerate(entry)
                if k not in order or order.index(k) > order.index(key)
            ]
            entry.insert(later[0] if later else len(entry), key, value)
        else:
            entry[key] = value
    # Each needs the thing it signs off on
    if "verifications" in sign_offs and not entry.get("approach"):
        raise_error(
            "A verification checks the code against the approach; "
            "add one with --approach."
        )
    if "validations" in sign_offs and not entry.get("answer"):
        raise_error("A validation checks the answer; add one with --answer.")
    for field, sign_off_notes in sign_offs.items():
        new = _make_sign_off(sign_off_notes, with_ai=with_ai)
        # One per person: signing off again replaces their earlier one
        entry[field] = [
            r
            for r in entry.get(field) or []
            if (r.get("by") or {}).get("email") != new["by"]["email"]
        ] + [new]
    ck_info["questions"] = questions
    calkit.save_calkit_info(ck_info)


@update_app.command(name="path-storage")
def update_path_storage(
    paths: Annotated[
        list[str],
        typer.Argument(help="Files or directories to move, from the project."),
    ],
    to: Annotated[
        str,
        typer.Option("--to", "-t", help="Where to store them: git or dvc."),
    ],
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit changes to repo."),
    ] = False,
) -> None:
    """Move paths between Git and DVC storage without rerunning anything.

    A pipeline output's storage is changed where the pipeline declares it,
    e.g., an output's 'storage' or a LaTeX stage's 'pdf_storage', and a file
    added on its own is added again with the other system. Either way it's
    untracked from where it was, so it isn't left in both. The changes are
    committed, leaving out anything else already staged. With --no-commit,
    the tracking changes are staged, and calkit.yaml and dvc.yaml are left to
    commit.
    """
    import posixpath
    from pathlib import Path

    from git.exc import GitCommandError
    from ruamel.yaml.comments import CommentedMap

    import calkit.dvc
    import calkit.dvc.zip
    import calkit.git
    import calkit.pipeline
    from calkit.models.pipeline import Pipeline

    def storage_key(stage_name: str, stage: dict, path: str) -> str | None:
        # The key in a stage's definition that sets this path's storage, if
        # the stage produces it, whether declared or implied by its kind
        def here(stage_path: str) -> str:
            # A stage's paths are relative to its working directory
            joined = os.path.join(stage.get("wdir") or "", stage_path)
            return Path(os.path.normpath(joined)).as_posix()

        for n, out in enumerate(stage.get("outputs") or []):
            out_path = out if isinstance(out, str) else out.get("path")
            if out_path is None or here(out_path) != path:
                continue
            if isinstance(out, dict) and out.get("storage") == "dvc-zip":
                raise_error(f"{path} is stored zipped, which can't move yet")
            return f"outputs.{n}"
        for n, out in enumerate(stage.get("cell_outputs") or []):
            if out.get("output_path") and here(out["output_path"]) == path:
                return f"cell_outputs.{n}"
        try:
            model = Pipeline.model_validate(
                {"stages": {stage_name: stage}}
            ).stages[stage_name]
        except Exception:
            return None
        log = model.scheduler_log_output
        if log is not None and here(log.path) == path:
            raise_error(
                f"{path} is the scheduler log of '{stage_name}', which can't "
                "move yet; set its log_storage in calkit.yaml"
            )
        implied = {
            "pdf_path": "pdf_storage",
            "cleaned_notebook_path": "cleaned_ipynb_storage",
            "executed_notebook_path": "executed_ipynb_storage",
            "html_path": "html_storage",
            "output_dir": "output_storage",
        }
        for attr, key in implied.items():
            value = getattr(model, attr, None)
            if (
                key in type(model).model_fields
                and isinstance(value, str)
                and here(value) == path
            ):
                return key
        return None

    def set_storage(stage_name: str, stage: dict, key: str) -> None:
        if key.startswith("cell_outputs."):
            stage["cell_outputs"][int(key.split(".")[1])]["storage"] = to
            return
        # Back to the default rather than spelled out where it can be
        if key.startswith("outputs."):
            n = int(key.split(".")[1])
            out = stage["outputs"][n]
            if isinstance(out, str):
                out = CommentedMap(path=out)
            out["storage"] = to
            if to == "dvc" and set(out) <= {"path", "storage"}:
                out = out["path"]
            stage["outputs"][n] = out
            return
        model = Pipeline.model_validate({"stages": {stage_name: stage}})
        field = type(model.stages[stage_name]).model_fields[key]
        if field.default == to:
            stage.pop(key, None)
        else:
            stage[key] = to

    # Git runs from the repo root, which may be above the project, so it's
    # given absolute paths
    def in_git(path: str) -> bool:
        return bool(repo.git.ls_files("--", os.path.abspath(path)).strip())

    def dvc(*args: str) -> None:
        if calkit.dvc.run_dvc_command(list(args)) != 0:
            raise_error(f"'dvc {' '.join(args)}' failed")

    if to not in ["git", "dvc"]:
        raise_error(f"Storage must be git or dvc, not '{to}'")
    repo = calkit.git.get_repo()
    ck_info = calkit.load_calkit_info()
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    # Each path with the stage and key that declare its storage, if any
    outputs: dict[str, tuple[str, str]] = {}
    others: list[str] = []
    zipped = calkit.dvc.zip.get_zip_path_map()
    # What DVC tracks, and the stage producing each, if any, to catch a path
    # inside one, or from a stage whose storage calkit.yaml doesn't declare
    dvc_repo = calkit.dvc.get_dvc_repo()
    dvc_outs = [
        (
            Path(out.fs_path).resolve(),
            None if out.stage.is_data_source else out.stage.addressing,
        )
        for out in dvc_repo.index.outs
    ]
    dvc_repo.close()
    for raw in paths:
        path = Path(os.path.normpath(raw)).as_posix()
        if not os.path.exists(path):
            raise_error(f"{path} isn't here; run 'calkit pull' first")
        for stage_name, stage in stages.items():
            key = (
                storage_key(stage_name, stage, path)
                if isinstance(stage, dict)
                else None
            )
            if key is not None:
                if stage.get("iterate_over"):
                    raise_error(
                        f"{path} comes from '{stage_name}', which iterates; "
                        "set its storage in calkit.yaml instead"
                    )
                outputs[path] = (stage_name, key)
                break
        else:
            if path in zipped:
                raise_error(f"{path} is stored zipped, which can't move yet")
            abs_path = Path(path).resolve()
            for out_path, producer in dvc_outs:
                out_rel = Path(os.path.relpath(out_path)).as_posix()
                if abs_path == out_path and producer is not None:
                    raise_error(
                        f"{path} comes from DVC stage '{producer}', whose "
                        "storage can't be set here"
                    )
                if abs_path != out_path and (
                    abs_path.is_relative_to(out_path)
                    or out_path.is_relative_to(abs_path)
                ):
                    raise_error(
                        f"{path} overlaps {out_rel}, which DVC tracks as a "
                        "whole; move that instead"
                    )
            others.append(path)
    gitignores = calkit.git.get_dirty_gitignores(repo)
    # Recording an output in DVC records its stage's inputs too, which would
    # pass off a stage that's out of date as current, so the pipeline as
    # calkit.yaml has it now must be known to be up to date
    if outputs and to == "dvc":
        status = calkit.pipeline.get_status(
            ck_info=ck_info,
            check_environments=False,
            clean_notebooks=False,
            preprocess_stages=False,
        )
        if status.errors:
            raise_error(
                "Couldn't tell whether the stages producing these are up "
                "to date: " + "; ".join(status.errors)
            )
        stale = {name.split("@")[0] for name in status.stale_stage_names}
        for path, (stage_name, _) in outputs.items():
            if stage_name in stale:
                raise_error(
                    f"Stage '{stage_name}', which produces {path}, is out "
                    "of date; run it first"
                )
    if outputs:
        for path, (stage_name, key) in outputs.items():
            set_storage(stage_name, stages[stage_name], key)
        calkit.save_calkit_info(ck_info)
        calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    for path, (stage_name, _) in outputs.items():
        if to == "dvc":
            if in_git(path):
                repo.git.rm(
                    "-r", "-q", "--cached", "--", os.path.abspath(path)
                )
        else:
            calkit.git.ensure_path_is_not_ignored(repo, os.path.abspath(path))
            repo.git.add("--", os.path.abspath(path))
    if to == "dvc":
        # Into the cache, and ignored by Git, without running anything
        for stage_name in dict.fromkeys(s for s, _ in outputs.values()):
            dvc("commit", "-f", "-q", stage_name)
    for path in others:
        pointer = f"{path}.dvc"
        if to == "dvc":
            # Which also repairs a file DVC tracks that Git does too
            if in_git(path):
                repo.git.rm(
                    "-r", "-q", "--cached", "--", os.path.abspath(path)
                )
            if os.path.isfile(pointer):
                calkit.git.ensure_path_is_ignored(repo, os.path.abspath(path))
            else:
                dvc("add", "-q", path)
            repo.git.add("--", os.path.abspath(pointer))
        else:
            if os.path.isfile(pointer):
                tracked = in_git(pointer)
                dvc("remove", "-q", pointer)
                if tracked:
                    repo.git.add("-A", "--", os.path.abspath(pointer))
            calkit.git.ensure_path_is_not_ignored(repo, os.path.abspath(path))
            repo.git.add("--", os.path.abspath(path))
    for message in calkit.git.stage_gitignores(repo, gitignores):
        warn(message)
    system = "Git" if to == "git" else "DVC"
    for path in [*outputs, *others]:
        typer.echo(f"{path} is now stored in {system}")
    moved = [*outputs, *others]
    # Git refuses to commit only some paths mid-merge, and committing them
    # alone would end the merge without the rest
    merging = any(
        os.path.exists(os.path.join(repo.git_dir, head))
        for head in ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"]
    )
    if merging and not no_commit:
        warn("Not committing since a merge is in progress")
    if no_commit or merging:
        if outputs:
            typer.echo(
                "Commit calkit.yaml and dvc.yaml along with the staged changes"
            )
    else:
        repo_root = Path(str(repo.working_dir)).resolve()

        def from_root(path: str) -> str:
            return Path(
                os.path.relpath(Path(path).resolve(), repo_root)
            ).as_posix()

        own = {from_root(path) for path in moved}
        own |= {from_root(f"{path}.dvc") for path in others}
        if outputs:
            written = ["calkit.yaml", "dvc.yaml"]
            # Recording an output in DVC writes its hash
            if to == "dvc":
                written.append("dvc.lock")
            written = [from_root(p) for p in written if os.path.isfile(p)]
            repo.git.add("--", *written)
            own.update(written)
        # Anything else staged isn't part of the move, including a
        # .gitignore that already had changes. A removal is listed even if
        # Git sees it as a rename to something else that's staged.
        staged: str = repo.git.diff(
            "--staged", "--name-only", "--no-renames", "-z"
        )
        to_commit = [
            path
            for path in staged.split("\0")
            if path in own
            or any(path.startswith(f"{p}/") for p in own)
            or (
                posixpath.basename(path) == ".gitignore"
                and path not in gitignores
            )
        ]
        if to_commit:
            what = moved[0] if len(moved) == 1 else f"{len(moved)} paths"
            try:
                calkit.git.commit_staged(
                    repo, to_commit, f"Move {what} to {system}"
                )
            except GitCommandError as e:
                raise_error(
                    f"Git commit failed: {(e.stderr or str(e)).strip()}"
                )
            typer.echo("Committed changes")
        else:
            typer.echo("No changes to commit")
    if to == "dvc":
        typer.echo(
            "Run 'calkit push' to send them to the project's DVC remote"
        )


@update_app.command(name="dataset")
def update_dataset(
    path: Annotated[str, typer.Argument(help="Path to the dataset file.")],
    imported_from: Annotated[
        str | None,
        typer.Option(
            "--imported-from",
            help=(
                "Where this came from, as a URL, a DOI, a Git clone URL, a "
                "Calkit project path, or, failing all of those, a "
                "description in words. Which one it is is worked out from "
                "how it's written."
            ),
        ),
    ] = None,
    imported_from_url: Annotated[
        str | None,
        typer.Option(
            "--imported-from-url",
            help="URL the dataset was imported from.",
        ),
    ] = None,
    imported_from_doi: Annotated[
        str | None,
        typer.Option(
            "--imported-from-doi",
            help="DOI the dataset was imported from, e.g. 10.5281/zenodo.1.",
        ),
    ] = None,
    imported_from_git_url: Annotated[
        str | None,
        typer.Option(
            "--imported-from-git-url",
            help="Clone URL of the Git repo the dataset was imported from.",
        ),
    ] = None,
    imported_from_git_ref: Annotated[
        str | None,
        typer.Option(
            "--imported-from-git-ref",
            help=(
                "Branch, tag, or commit to follow, e.g. 'main'. The commit "
                "it resolves to is recorded in .calkit/imports.json by "
                "'calkit sync import', not here."
            ),
        ),
    ] = None,
    imported_from_git_rev: Annotated[
        str | None,
        typer.Option(
            "--imported-from-git-rev",
            hidden=True,
            help=(
                "Deprecated; the resolved commit lives in "
                ".calkit/imports.json. Use --imported-from-git-ref to say "
                "what to follow."
            ),
        ),
    ] = None,
    imported_from_git_path: Annotated[
        str | None,
        typer.Option(
            "--imported-from-git-path",
            help="Path within that repo, if it isn't the whole thing.",
        ),
    ] = None,
    imported_from_date: Annotated[
        datetime | None,
        typer.Option(
            "--imported-from-date",
            formats=["%Y-%m-%d"],
            help="Date it was downloaded, as YYYY-MM-DD.",
        ),
    ] = None,
    stage: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that produces this dataset.",
        ),
    ] = None,
    created_by_email: Annotated[
        str | None,
        typer.Option(
            "--created-by-email",
            help="Email of whoever collected this data, for one collected for the project rather than imported or computed.",
        ),
    ] = None,
    created_by_name: Annotated[
        str | None,
        typer.Option(
            "--created-by-name", help="Name of whoever collected this data."
        ),
    ] = None,
    created_by_orcid: Annotated[
        str | None,
        typer.Option(
            "--created-by-orcid", help="ORCID of whoever collected this data."
        ),
    ] = None,
    created_with_ai: Annotated[
        list[str],
        typer.Option(
            "--created-with-ai",
            help=(
                "Generative AI tool they used, e.g. 'Claude Opus 5'. "
                "Repeat for several."
            ),
        ),
    ] = [],
) -> None:
    """Update a dataset entry in calkit.yaml."""
    from pydantic import ValidationError

    from calkit.cli.new import _person_from_options
    from calkit.models.core import (
        Dataset,
        _ImportedFromDoi,
        _ImportedFromGit,
        _ImportedFromUrl,
    )

    # One source, since the entry records where the data came from rather
    # than every place it could be found
    source_options = {
        "--imported-from-url": imported_from_url,
        "--imported-from-doi": imported_from_doi,
        "--imported-from-git-url": imported_from_git_url,
    }
    sources_given = [k for k, v in source_options.items() if v is not None]
    if imported_from is not None:
        if sources_given:
            raise_error(
                "--imported-from says where this came from on its own, so "
                "it can't be combined with " + ", ".join(source_options) + "."
            )
        sources_given = ["--imported-from"]
    if len(sources_given) > 1:
        raise_error("Specify only one of " + ", ".join(source_options) + ".")
    if not sources_given and (
        imported_from_git_ref is not None
        or imported_from_git_rev is not None
        or imported_from_git_path is not None
        or imported_from_date is not None
    ):
        raise_error(
            "--imported-from-git-ref, --imported-from-git-path, and "
            "--imported-from-date go with one of "
            + ", ".join(source_options)
            + "."
        )
    if imported_from_git_rev is not None:
        warn(
            "--imported-from-git-rev is deprecated; the resolved commit is "
            "recorded in .calkit/imports.json by 'calkit sync import'. Use "
            "--imported-from-git-ref to say what to follow."
        )
    created_by = _person_from_options(
        "created-by",
        created_by_email,
        created_by_orcid,
        created_with_ai,
        name=created_by_name,
    )
    if not sources_given and stage is None and created_by is None:
        raise_error("No updates specified.")
    source_dict: dict | None = None
    if sources_given:
        date = imported_from_date.date() if imported_from_date else None
        try:
            source: (
                _ImportedFromUrl | _ImportedFromDoi | _ImportedFromGit | None
            ) = None
            if imported_from is not None:
                source_dict = _resolve_imported_from(
                    imported_from, date.isoformat() if date else None
                )
            elif imported_from_url is not None:
                source = _ImportedFromUrl(url=imported_from_url, date=date)
            elif imported_from_doi is not None:
                source = _ImportedFromDoi(doi=imported_from_doi, date=date)
            else:
                source = _ImportedFromGit(
                    git_repo_url=calkit.normalize_git_url(
                        imported_from_git_url or ""
                    ),
                    git_ref=imported_from_git_ref,
                    git_rev=imported_from_git_rev,
                    path=imported_from_git_path,
                    date=date,
                )
        except ValidationError as e:
            raise_error(
                "Invalid import source: "
                + "; ".join(str(err["msg"]) for err in e.errors())
            )
        if source is not None:
            source_dict = source.model_dump(exclude_none=True)
    ck_info = calkit.load_calkit_info()
    datasets = ck_info.get("datasets", [])
    for ds in datasets:
        if ds.get("path") == path:
            break
    else:
        ds = {"path": path}
        datasets.append(ds)
        ck_info["datasets"] = datasets
    if source_dict is not None:
        ds["imported_from"] = source_dict
    if stage is not None:
        ds["stage"] = stage
    if created_by is not None:
        ds["created_by"] = created_by
    # Checked as a whole, so an import added to a dataset someone collected
    # is refused here rather than left for the next validation to find
    try:
        Dataset.model_validate(ds)
    except ValidationError as e:
        raise_error(
            "Invalid dataset: "
            + "; ".join(str(err["msg"]) for err in e.errors())
        )
    calkit.save_calkit_info(ck_info)


def _adopt_hub_history(repo: git.Repo) -> None:
    """Make the first push of an existing project fast-forward.

    A hub that doesn't know to leave a new repo empty scaffolds it with
    commits of its own, which share no history with the project, so the
    push is rejected. Everything the hub wrote the project already has in
    its own form, so its commits are joined without taking any of their
    content, i.e., merged with the ``ours`` strategy.
    """
    if "origin" not in [r.name for r in repo.remotes]:
        return
    try:
        branch = repo.active_branch.name
        repo.git.fetch(["origin", branch])
    except Exception:
        # Nothing there yet, or no branch of that name: nothing to join
        return
    remote_ref = f"origin/{branch}"
    try:
        repo.git.merge_base(["--is-ancestor", remote_ref, "HEAD"])
        return
    except Exception:
        pass
    typer.echo("Joining the commits the hub made when creating the repo")
    repo.git.merge(
        [
            "-s",
            "ours",
            "--allow-unrelated-histories",
            "-m",
            "Join the hub's initial commits",
            remote_ref,
        ]
    )


def is_connected_to_hub() -> bool:
    """Whether this project already has somewhere to push code and data.

    Both halves have to be there: a Git remote without DVC storage leaves
    data with nowhere to go, and storage without a Git remote leaves the
    code behind.
    """
    import calkit.dvc

    try:
        has_git_remote = bool(calkit.git.get_repo().remotes)
    except Exception:
        return False
    if not has_git_remote:
        return False
    try:
        remotes = calkit.dvc.get_remotes(include_implied=False)
    except Exception:
        return False
    return any(
        calkit.dvc.detect_calkit_remote_type(name, url) is not None
        for name, url in remotes.items()
    )


def get_repo_url_and_path(
    ck_info: dict,
) -> tuple[str | None, str | None]:
    """Return the Git repo URL the hub knows this project by, and its
    folder in that repo, None at the repo root.

    The URL is whatever the project already pushes to, so the hub adopts
    that repo instead of creating a second one for the same work. Raises
    ``ValueError`` if that's ambiguous.
    """
    from pathlib import Path

    try:
        repo = calkit.git.get_repo()
        top_dir = repo.working_tree_dir
        remotes = list(repo.remotes)
    except Exception:
        top_dir = None
        remotes = []
    repo_path = (
        Path(os.getcwd()).resolve().relative_to(Path(top_dir).resolve())
        if top_dir is not None
        else Path(".")
    ).as_posix()
    project_path = None if repo_path == "." else repo_path
    git_repo_url = ck_info.get("git_repo_url")
    if git_repo_url is None:
        # A project with one remote pushes there, whatever it's called
        remote = next((r for r in remotes if r.name == "origin"), None)
        if remote is None and len(remotes) == 1:
            remote = remotes[0]
        if remote is None and remotes:
            raise ValueError(
                "This project has several Git remotes and none named "
                "'origin'; set 'git_repo_url' in calkit.yaml to the one to "
                "connect"
            )
        if remote is not None:
            # The hub identifies repos by their https URL, without any
            # credentials a remote carries
            git_repo_url = calkit.normalize_git_url(remote.url)
            git_repo_url = git_repo_url.removesuffix(".git")
    return git_repo_url, project_path


def hub_project_is_here(
    info: dict, git_repo_url: str | None, project_path: str | None
) -> bool:
    """Whether a project on the hub is this one, i.e., the same repo and
    folder, rather than another that has the same owner and name.

    The folder can differ if the project was moved, and either the hub hasn't
    seen that yet, so its folder is one that had a project here before, or
    this is an older branch, so this folder is one the hub had it in before.
    """

    import re

    def normalize(url: object) -> str:
        # A local path on Windows, e.g., in tests, can come back from Git's
        # config with its backslashes doubled, and URLs have none
        url = re.sub(r"\\+", "/", str(url or ""))
        url = calkit.normalize_git_url(url)
        return url.lower().rstrip("/").removesuffix(".git")

    if normalize(info.get("git_repo_url")) != normalize(git_repo_url):
        return False
    hub_path = info.get("path") or None
    if hub_path == project_path:
        return True
    if hub_path is None or project_path is None:
        return False
    if project_path in (info.get("former_paths") or []):
        return True
    try:
        repo = calkit.git.get_repo()
        fpath = f"{hub_path}/calkit.yaml"
        return not os.path.isfile(
            os.path.join(repo.working_dir, fpath)
        ) and bool(repo.git.log("-1", "--format=%H", "HEAD", "--", fpath))
    except Exception:
        return False


def find_hub_project(
    git_repo_url: str | None, project_path: str | None
) -> dict | None:
    """Return the project the hub has for this repo and folder, or None if
    it has none, or it couldn't be asked, e.g., offline.
    """
    import calkit.hub

    if git_repo_url is None or not git_repo_url.startswith(
        "https://github.com/"
    ):
        return None
    try:
        found = calkit.hub.get(
            "/projects",
            params=dict(
                github_repo=git_repo_url.removeprefix("https://github.com/")
            ),
            max_retries=1,
        )
    except Exception:
        return None
    # A repo can hold a project in each of its folders
    return next(
        (
            p
            for p in found.get("data") or []
            if (p.get("path") or None) == project_path
        ),
        None,
    )


@update_app.command(name="remote", help="Alias for 'hub'.")
@update_app.command(name="hub")
def update_hub(
    hub: Annotated[
        str | None,
        typer.Argument(
            help=(
                "Hub to connect this project to, e.g., 'calkit.io'. "
                "Defaults to the one already set for the project, else the "
                "'default_hub' config value, else calkit.io."
            ),
        ),
    ] = None,
    public: Annotated[
        bool,
        typer.Option("--public", help="Create the project as public."),
    ] = False,
    create_repo: Annotated[
        bool,
        typer.Option(
            "--create-repo",
            help=(
                "Let the hub create a Git repository without asking, for "
                "a project that has no remote. Asked about interactively "
                "when not given."
            ),
        ),
    ] = False,
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit the changes."),
    ] = False,
) -> None:
    """Connect this project to a Calkit hub.

    Creates the project on the hub if it isn't there, then points DVC at
    the hub's storage so data and outputs have somewhere to go. This is
    what 'calkit new project --hub' does at creation time, for a project
    that was created without it.

    A project that already has a Git remote keeps it: the hub adopts that
    repository rather than creating a second one for the same work. One
    with no remote is offered a new repository, since otherwise there is
    nowhere to push code, unless it's in a folder of a larger repo, which
    has to get a remote of its own first.
    """
    import posixpath
    import subprocess

    from git.exc import InvalidGitRepositoryError

    import calkit.hub
    from calkit.dvc import configure_remote, set_remote_auth

    ck_info = calkit.load_calkit_info()
    # A subproject is on the hub as part of its superproject, unless it was
    # made a project of its own there
    try:
        hub_name = calkit.hub.get_project_name()
    except Exception:
        hub_name = ""
    if "~" in hub_name:
        try:
            on_hub = find_hub_project(*get_repo_url_and_path(ck_info))
        except ValueError:
            on_hub = None
        if on_hub is None or "~" in str(on_hub.get("name", "~")):
            raise_error(
                "This is a subproject, so it's on the hub with its "
                "superproject; connect that one instead"
            )
    # Connecting a project that is already connected is nothing to do, so
    # running this a second time costs no requests and changes no files.
    # Naming a hub is how someone asks to move, which is a real change.
    if hub is None and is_connected_to_hub():
        typer.echo(
            f"Already connected to {calkit.hub.get_hub_url()}; name a hub "
            "to connect to a different one"
        )
        return
    # The project has to be named before it can be created anywhere, and
    # the directory name is what 'calkit new project' would have used
    name = ck_info.get("name") or os.path.basename(
        os.path.abspath(os.getcwd())
    )
    try:
        git_repo_url, project_path = get_repo_url_and_path(ck_info)
    except ValueError as e:
        raise_error(str(e))
    # A new repo would hold only this folder, cut off from the rest
    if git_repo_url is None and project_path is not None:
        raise_error(
            f"This project is in '{project_path}' of a Git repo with no "
            "remote; add one to the repo and the hub will use it"
        )
    # Only a repo the hub creates can hold commits of its own to join
    hub_makes_repo = git_repo_url is None
    if git_repo_url is None and not create_repo:
        from calkit.core import is_tty

        if not is_tty():
            raise_error(
                "This project has no Git repository, so there would be "
                "nowhere to push its code. Add a remote, or pass "
                "--create-repo to have the hub create one."
            )
        typer.echo(
            "This project has no Git repository, so there is nowhere to "
            "push its code."
        )
        answer = typer.prompt(
            f"Create one on {calkit.hub.get_hub_url()}? [Y/n]",
            default="y",
            show_default=False,
        )
        if answer.strip().lower() not in ("", "y", "yes"):
            raise_error("Nothing to connect to; add a Git remote first")
        create_repo = True
    if hub is not None:
        ck_info["hub"] = hub
    hub_url = calkit.hub.get_hub_url()
    typer.echo(f"Connecting '{name}' to {hub_url}")
    # Logging in is asked about here, not started by the lookup itself, so
    # someone can decline it
    try:
        user = calkit.hub.get("/user", allow_login=False)
    except Exception as e:
        from calkit.core import is_tty

        # No token raises ValueError; a rejected one, 401 or 403
        status_code = getattr(getattr(e, "response", None), "status_code", 0)
        if not isinstance(e, ValueError) and status_code not in (401, 403):
            raise_error(f"Failed to reach {hub_url}: {e}")
        if not is_tty() or not calkit.hub.is_interactive_login_allowed():
            raise_error(
                f"Not logged in to {hub_url}; run 'calkit hub login' ({e})"
            )
        typer.echo(f"Not logged in to {hub_url}")
        answer = typer.prompt(
            "Log in now? [Y/n]", default="y", show_default=False
        )
        if answer.strip().lower() not in ("", "y", "yes"):
            raise_error("Not logged in; run 'calkit hub login' first")
        try:
            calkit.hub.run_device_flow()
            user = calkit.hub.get("/user", allow_login=False)
        except Exception as e:
            raise_error(f"Failed to log in to {hub_url}: {e}")
    owner = ck_info.get("owner") or user.get("github_username")
    # A project that already exists on the hub, e.g., one created there
    # for this repo, is connected to rather than created again, which the
    # hub would refuse since a repo belongs to one project
    project = None
    if git_repo_url is not None and git_repo_url.startswith(
        "https://github.com/"
    ):
        project = find_hub_project(git_repo_url, project_path)
    elif owner is not None:
        try:
            project = calkit.hub.get(
                f"/projects/{owner}/{name}", max_retries=1
            )
        except Exception:
            pass
        # Found by name, the same name on another repo or folder is another
        # project, whose storage this one's data must not go to
        if project is not None and not hub_project_is_here(
            project, git_repo_url, project_path
        ):
            raise_error(
                f"'{owner}/{name}' on {hub_url} is another project; give "
                "this one a different 'name' in calkit.yaml"
            )
    # Creating it is the step that can already be done, so a project that
    # exists is not an error: the point is to end up connected
    resp = None
    try:
        if project is not None:
            raise RuntimeError("Project already exists")
        resp = calkit.hub.post(
            "/projects",
            json=dict(
                name=name,
                title=ck_info.get("title") or name,
                description=ck_info.get("description"),
                git_repo_url=git_repo_url,
                git_repo_exists=git_repo_url is not None,
                is_public=public,
                # This project already has its own history to push, which
                # a repo the hub scaffolded would reject
                empty_repo=git_repo_url is None,
            )
            | ({"path": project_path} if project_path is not None else {}),
        )
        typer.echo("Created project on the hub")
    except Exception as e:
        if "already used" in str(e).lower():
            raise_error(
                f"'{owner}/{name}' on {hub_url} is another project; give "
                "this one a different 'name' in calkit.yaml"
            )
        if "already exists" not in str(e).lower():
            raise_error(f"Failed to create the project on the hub: {e}")
        # Its folder of the repo already has a project, e.g., one a push
        # added, which this connects to only if it's the same
        if project is None:
            project = find_hub_project(git_repo_url, project_path)
            if project is None:
                raise_error(
                    f"{hub_url} already has a project for this folder of "
                    "the repo, but it couldn't be found"
                )
        typer.echo("Project already exists on the hub")
    # A repository the hub made for us is no use until the project points
    # at it, and this is the only moment we know its URL
    if isinstance(resp, dict) and resp.get("git_repo_url"):
        git_repo_url = resp["git_repo_url"]
        repo = calkit.git.get_repo()
        if not repo.remotes:
            typer.echo(f"Adding Git remote: {git_repo_url}")
            repo.git.remote(["add", "origin", git_repo_url])
        ck_info["git_repo_url"] = git_repo_url
    # The hub decides who owns the project, e.g., an org's repo belongs to
    # the org, under an account name that's lowercase even when the Git
    # remote's isn't
    for info in (project, resp):
        if isinstance(info, dict) and info.get("owner_account_name"):
            owner = info["owner_account_name"]
            name = info.get("name") or name
    if owner is not None and ck_info.get("owner") != owner:
        ck_info["owner"] = owner
    if ck_info.get("name") != name:
        ck_info["name"] = name
    if ck_info.get("hub") is None:
        ck_info["hub"] = hub_url
    # The DVC remote is named from calkit.yaml, so it has to be written first
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    try:
        remote_name = configure_remote()
        set_remote_auth(remote_name=remote_name)
    except subprocess.CalledProcessError:
        if not os.path.isfile(".dvc/config"):
            raise_error(
                "DVC remote config failed; have you run 'calkit init'?"
            )
        raise_error("Failed to configure DVC remote; check DVC config")
    except InvalidGitRepositoryError:
        raise_error("Current directory is not a Git repository")
    except (ValueError, RuntimeError) as e:
        raise_error(f"Failed to set up DVC remote: {e}")
    paths = [".dvc/config", "calkit.yaml"]
    # The hub would have written one, and a repo it didn't scaffold has none
    if not os.path.isfile("README.md"):
        with open("README.md", "w") as f:
            f.write(f"# {ck_info.get('title') or name}\n")
            if ck_info.get("description"):
                f.write(f"\n{ck_info['description']}\n")
        paths.append("README.md")
    if not no_commit:
        repo = calkit.git.get_repo()
        # Git takes paths from the top of the repo, not this folder
        paths = [posixpath.join(project_path or "", p) for p in paths]
        repo.git.add(paths)
        staged = calkit.git.get_staged_files()
        to_commit = [p for p in paths if p in staged]
        if to_commit:
            typer.echo("Committing changes")
            repo.git.commit(to_commit + ["-m", f"Connect to {hub_url}"])
        # Joining an existing repo's history this way would drop whatever
        # was pushed to it that this clone doesn't have yet
        if hub_makes_repo and resp is not None:
            _adopt_hub_history(repo)
    calkit.echo(f"✅ Connected; project is at {hub_url}/{owner}/{name}")


@update_app.command(name="comment")
def update_comment(
    path: Annotated[
        str | None,
        typer.Argument(help="File the thread is in, if not found by --id."),
    ] = None,
    id: Annotated[
        str | None,
        typer.Option(
            "--id",
            help="ID of the thread, which finds it in any of the project's documents.",
        ),
    ] = None,
    line: Annotated[
        int | None,
        typer.Option("--line", "-l", help="Number of any line in the thread."),
    ] = None,
    reply: Annotated[
        str | None, typer.Option("--reply", "-r", help="Reply to the thread.")
    ] = None,
    resolve: Annotated[
        bool, typer.Option("--resolve", help="Mark the thread resolved.")
    ] = False,
    reopen: Annotated[
        bool, typer.Option("--reopen", help="Mark the thread open again.")
    ] = False,
    author: Annotated[
        str | None,
        typer.Option("--author", help="Defaults to Git's user.name."),
    ] = None,
    email: Annotated[
        str | None,
        typer.Option("--email", help="Defaults to Git's user.email."),
    ] = None,
) -> None:
    """Reply to, resolve, or reopen a review comment thread, printing its
    ID."""
    from calkit.cli.latex import comment_entry, edit_comment
    from calkit.cli.quarto import edit_comment as edit_quarto_comment
    from calkit.cli.quarto import find_comment_file

    if resolve and reopen:
        raise_error("Specify only one of --resolve or --reopen")
    if reply is None and not resolve and not reopen:
        raise_error("Specify --reply, --resolve, or --reopen")
    entry = None if reply is None else comment_entry(reply, author, email)

    def edit(tc: calkit.latex.TexComment) -> None:
        if entry is not None:
            tc.entries.append(entry)
        if resolve or reopen:
            tc.resolved = resolve

    qmd_path = find_comment_file(path, id)
    if qmd_path is not None:
        resolved = True if resolve else False if reopen else None
        comment = edit_quarto_comment(
            qmd_path, id, line, reply=entry, resolved=resolved
        )
        typer.echo(comment.id)
        return
    typer.echo(edit_comment(path, id, line, edit).id)
