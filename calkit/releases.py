"""Functionality related to releases.

For more information on the citation file format, see:
https://github.com/citation-file-format/citation-file-format
"""

import gzip
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Literal

import calkit
import calkit.dvc.zip

SERVICES = {
    "caltechdata": {"name": "CaltechDATA", "url": "https://data.caltech.edu"},
    "zenodo": {"name": "Zenodo", "url": "https://zenodo.org"},
}

BIBTEX_TEMPLATE = """
@misc{{{entry_key},
  author       = {{{authors}}},
  title        = {{{title}}},
  month        = {month},
  year         = {{{year}}},
  publisher    = {{{service}}},
  doi          = {{{doi}}},
  url          = {{https://doi.org/{doi}}},
}}
""".strip()


def _sanitize_bibtex_key(value: str) -> str:
    """Return a BibTeX-safe key fragment."""
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-")
    return safe or "release"


def _escape_bibtex_value(value: str | int | None) -> str:
    """Escape braces and backslashes to keep generated entries parseable."""
    if value is None:
        return ""
    value = str(value)
    return value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def create_bibtex(
    authors: list[dict],
    release_date: str,
    title: str | None,
    doi: str | None,
    record_id: int | str | None,
    service: Literal["zenodo", "caltechdata"] = "zenodo",
) -> str:
    """Create a BibTeX entry for a release."""
    first_author_last_name = authors[0]["last_name"]
    authors_string = f"{authors[0]['last_name']}, {authors[0]['first_name']}"
    if len(authors) > 1:
        for author in authors[1:]:
            authors_string += (
                f" and {author['last_name']}, {author['first_name']}"
            )
    year, month, _ = release_date.split("-")
    month = int(month)
    year = int(year)
    if record_id is None:
        record_id = "draft"
    if doi is None:
        doi = "10.0000/dry-run"
    entry_key = (
        f"{_sanitize_bibtex_key(first_author_last_name)}"
        f"{year}_{_sanitize_bibtex_key(str(record_id))}"
    )
    return BIBTEX_TEMPLATE.format(
        entry_key=entry_key,
        authors=_escape_bibtex_value(authors_string),
        title=_escape_bibtex_value(title),
        doi=_escape_bibtex_value(doi),
        month=month,
        year=year,
        service=SERVICES[service]["name"],
    )


def create_release_readme(
    release_kind: str | None,
    name: str,
    git_rev: str,
    title: str | None = None,
) -> str:
    """Describe a release and what produced it, for whoever opens it later.

    A project's releases and its Git tags are the same thing, so point back
    at the release by name and let the revision it resolves to ride along
    for anyone wanting to get to exactly this state.
    """
    # "the project from project release x" reads badly, so only name the
    # artifact separately when the release is of something more specific
    if release_kind == "project":
        what = f"This is project release {name}"
    elif release_kind is None:
        what = f"This is from project release {name}"
    else:
        what = f"This is the {release_kind} from project release {name}"
    return (
        f"# {title or name}\n\n"
        f"{what} (Git rev: {git_rev}), "
        f"generated with Calkit v{calkit.__version__}.\n"
    )


def parse_bibtex(text: str) -> list[dict]:
    """Parse BibTeX text into a list of entries.

    bibtexparser 2 dropped ``loads`` for ``parse_string`` and returns objects
    instead of dicts, so normalize whichever version is installed to the
    shape version 1 produced: a dict of fields per entry, with the citation
    key under ``ID`` and the entry type under ``ENTRYTYPE``. Entry types
    BibTeX doesn't define but biblatex does, e.g., ``@software``, are kept,
    which version 1 drops by default.
    """
    import bibtexparser  # type: ignore[import-untyped]

    if hasattr(bibtexparser, "loads"):
        from bibtexparser.bparser import (  # type: ignore[import-untyped]
            BibTexParser,
        )

        parser = BibTexParser(ignore_nonstandard_types=False)
        return list(bibtexparser.loads(text, parser=parser).entries)
    entries = []
    for entry in bibtexparser.parse_string(text).entries:
        fields = {field.key: field.value for field in entry.fields}
        fields["ID"] = entry.key
        fields["ENTRYTYPE"] = entry.entry_type
        entries.append(fields)
    return entries


def _find_bibtex_entry_span(
    text: str, entry_id: str
) -> tuple[int, int] | None:
    """Locate the raw character span of a BibTeX entry by its citation key.

    Returns ``(start, end)`` offsets into ``text`` where ``end`` is exclusive
    (just past the entry's closing brace), or ``None`` if no entry with that
    key is found.
    """
    # Match e.g. ``@misc{the-key,`` allowing arbitrary surrounding whitespace
    pattern = re.compile(
        r"@\w+\s*\{\s*" + re.escape(entry_id) + r"\s*,", re.IGNORECASE
    )
    match = pattern.search(text)
    if match is None:
        return None
    # Walk from the entry's opening brace to its matching close, counting depth
    depth = 0
    i = text.index("{", match.start())
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return match.start(), i + 1
        i += 1
    return None


def remove_bibtex_entries(text: str, entry_ids: list[str]) -> str:
    """Remove BibTeX entries by citation key, leaving the rest as written."""
    # Last-to-first so earlier spans stay valid as we splice. De-duplicate
    # spans in case a key matched more than once.
    spans = set()
    for entry_id in entry_ids:
        span = _find_bibtex_entry_span(text, entry_id)
        if span is not None:
            spans.add(span)
    for start, end in sorted(spans, reverse=True):
        # Consume any trailing newlines so we don't leave a gap behind
        while end < len(text) and text[end] in "\r\n":
            end += 1
        text = text[:start] + text[end:]
    return text


def add_bibtex_entry(
    existing_text: str, new_entry: str, replace_ids: list[str] | None = None
) -> str:
    """Append a BibTeX entry to existing references without reformatting them.

    Any entries whose citation keys are in ``replace_ids`` are removed first
    (so a re-released version replaces its prior entry); all other existing
    content is preserved byte-for-byte. ``new_entry`` is appended at the end.
    """
    text = remove_bibtex_entries(existing_text, replace_ids or [])
    # Append the new entry, leaving the existing content untouched and adding
    # only the separator newlines needed for exactly one blank line between the
    # last existing entry and the new one
    if not text.strip():
        return new_entry.strip() + "\n"
    if text.endswith("\n\n"):
        separator = ""
    elif text.endswith("\n"):
        separator = "\n"
    else:
        separator = "\n\n"
    return text + separator + new_entry.strip() + "\n"


def create_doi_badge(doi: str, service: str) -> str:
    """Create the Markdown for a README's DOI badge."""
    return (
        f"[![DOI]({SERVICES[service]['url']}/badge/DOI/{doi}.svg)]"
        f"(https://doi.org/{doi})"
    )


def add_doi_badge_to_readme(
    readme_text: str, badge: str, title: str | None
) -> str:
    """Insert (or refresh) a DOI badge near the top of a README.

    The badge is placed directly beneath the title with exactly one blank line
    on either side. Any pre-existing DOI badge line is replaced rather than
    duplicated, the title is never duplicated, and all other existing content
    is preserved.
    """
    # Drop any existing DOI badge line(s); the current badge is re-added below
    lines = [
        line
        for line in (readme_text.split("\n") if readme_text else [])
        if not line.startswith("[![DOI")
    ]
    # The first non-blank line is treated as the title; synthesize one from the
    # project title if the README has no content yet
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines:
        title_line = lines[0]
        rest = lines[1:]
    else:
        title_line = f"# {title}"
        rest = []
    # Drop leading blank lines from the remaining content so the spacing around
    # the badge is controlled entirely here
    while rest and not rest[0].strip():
        rest.pop(0)
    new_lines = [title_line, "", badge]
    if rest:
        new_lines += [""] + rest
    return "\n".join(new_lines)


CITATION_CFF_TEMPLATE = """
cff-version: 1.2.0
message: If you use this software, please cite it using these metadata.
title: My Research Software
abstract: This is my awesome research software. It does many things.
authors:
  - family-names: Druskat
    given-names: Stephan
    orcid: "https://orcid.org/1234-5678-9101-1121"
  - name: "The Research Software project"
version: 0.11.2
date-released: "2021-07-18"
identifiers:
  - description: This is the collection of archived snapshots of all versions of My Research Software
    type: doi
    value: "10.5281/zenodo.123456"
  - description: This is the archived snapshot of version 0.11.2 of My Research Software
    type: doi
    value: "10.5281/zenodo.123457"
license: Apache-2.0
repository-code: "https://github.com/citation-file-format/my-research-software"
""".strip()


def to_cff_author(author: dict) -> dict:
    """Convert a Calkit author dict to a CITATION.cff author entry."""
    cff_author = {
        "family-names": author["last_name"],
        "given-names": author.get("first_name", ""),
    }
    if author.get("affiliation"):
        cff_author["affiliation"] = author["affiliation"]
    orcid = author.get("orcid")
    if orcid:
        # CITATION.cff expects the ORCID as a full URL
        if not str(orcid).startswith("http"):
            orcid = f"https://orcid.org/{orcid}"
        cff_author["orcid"] = orcid
    return cff_author


def set_cff_authors(
    authors: list[dict],
    ck_info: dict | None = None,
    path: str = "CITATION.cff",
) -> dict:
    """Write authors into a CITATION.cff file, creating it if necessary.

    Existing content (and any fields we don't manage) is preserved. Returns
    the resulting CITATION.cff content.
    """
    content: dict = {}
    if os.path.isfile(path):
        with open(path) as f:
            loaded = calkit.ryaml.load(f)
        if isinstance(loaded, dict):
            content = loaded
    content.setdefault("cff-version", "1.2.0")
    content.setdefault(
        "message",
        "If you use these files, please cite them using these metadata.",
    )
    if ck_info is not None and ck_info.get("title") is not None:
        content.setdefault("title", ck_info.get("title"))
    content["authors"] = [to_cff_author(a) for a in authors]
    with open(path, "w") as f:
        calkit.ryaml.dump(content, f)
    return content


def create_citation_cff(
    ck_info: dict,
    release_name: str,
    release_date: str,
    authors: list[dict] | None = None,
    path: str = "CITATION.cff",
) -> dict:
    """Create content to put in a CITATION.cff file.

    CITATION.cff is the single source of truth for authors, so if a file
    already exists its ``authors`` block is preserved as-is. Only when no
    authors are present is the provided ``authors`` list (in Calkit format)
    used to populate them.
    """
    content: dict = {}
    if os.path.isfile(path):
        with open(path) as f:
            loaded = calkit.ryaml.load(f)
        if isinstance(loaded, dict):
            content = loaded
    content["cff-version"] = "1.2.0"
    content.setdefault(
        "message",
        "If you use these files, please cite them using these metadata.",
    )
    if ck_info.get("title") is not None:
        content["title"] = ck_info.get("title")
    if ck_info.get("description") is not None:
        content["abstract"] = ck_info.get("description")
    content["version"] = release_name
    content["date-released"] = str(release_date)
    if ck_info.get("git_repo_url") is not None:
        content["repository-code"] = ck_info.get("git_repo_url")
    # Preserve existing authors (the source of truth); otherwise populate
    # from the provided Calkit-format author list
    if not content.get("authors"):
        content["authors"] = [to_cff_author(a) for a in (authors or [])]
    # Get DOIs from ck_info releases
    ids = []
    for rname, release in ck_info.get("releases", {}).items():
        if release.get("kind") == "project" and release.get("doi"):
            ids.append(
                {
                    "description": f"Release {rname}",
                    "type": "doi",
                    "value": release["doi"],
                }
            )
    content["identifiers"] = ids
    return content


def read_authors_from_cff(path: str = "CITATION.cff") -> list[dict]:
    """Read authors from a ``CITATION.cff`` file into Calkit author dicts.

    The citation file format stores names as ``given-names``/``family-names``
    and ORCIDs as full URLs, whereas Calkit uses ``first_name``/``last_name``
    and bare ORCID identifiers, so values are normalized here.
    Authors without a family name (e.g., entity authors that only have a
    ``name`` field) are skipped because they cannot be expressed as a
    personal creator.
    """
    if not os.path.isfile(path):
        return []
    with open(path) as f:
        cff = calkit.ryaml.load(f)
    if not isinstance(cff, dict):
        return []
    authors = []
    for cff_author in cff.get("authors", []) or []:
        if not isinstance(cff_author, dict):
            continue
        last_name = cff_author.get("family-names")
        if not last_name:
            # Entity authors only have a "name"; skip since we can't build a
            # personal creator from them
            continue
        author = {
            "first_name": cff_author.get("given-names", ""),
            "last_name": last_name,
        }
        affiliation = cff_author.get("affiliation")
        if affiliation:
            author["affiliation"] = affiliation
        orcid = cff_author.get("orcid")
        if orcid:
            # CFF stores ORCID as a full URL; store the bare identifier
            author["orcid"] = re.sub(r"^https?://orcid\.org/", "", str(orcid))
        authors.append(author)
    return authors


def remove_draft(name: str) -> list[str]:
    """Delete a release that was never published, from its archival service
    and from the project, returning the paths changed.

    The service is asked whether the record was published, since a draft
    can be published from its website, and a published record is kept for
    good.
    """
    import shutil

    from requests.exceptions import HTTPError

    import calkit.invenio

    def is_missing(e: HTTPError) -> bool:
        return e.response is not None and e.response.status_code == 404

    ck_info = calkit.load_calkit_info()
    releases = ck_info.get("releases") or {}
    if name not in releases:
        raise ValueError(f"Release '{name}' does not exist")
    release = releases[name]
    publisher = release.get("publisher")
    record_id = release.get("record_id")
    # One drafted for GitHub is only its record until it's published
    if publisher == "github":
        if not release.get("draft"):
            raise ValueError(f"Release '{name}' is published on GitHub")
        releases.pop(name)
        calkit.save_calkit_info(ck_info)
        return ["calkit.yaml"]
    if release.get("internal") or publisher is None or record_id is None:
        raise ValueError(
            f"Release '{name}' is not a draft on an archival service"
        )
    # Only a published record is served without /draft
    try:
        calkit.invenio.get(f"/records/{record_id}", service=publisher)
        is_published = True
    except HTTPError as e:
        if not is_missing(e):
            raise
        is_published = False
    if is_published:
        publisher_name = SERVICES.get(publisher, {}).get("name", publisher)
        raise ValueError(
            f"Release '{name}' is published on {publisher_name}, "
            "which keeps published records"
        )
    try:
        calkit.invenio.delete(
            f"/records/{record_id}/draft", service=publisher, as_json=False
        )
    except HTTPError as e:
        # Already deleted, e.g., from the service's website
        if not is_missing(e):
            raise
    releases.pop(name)
    calkit.save_calkit_info(ck_info)
    paths = ["calkit.yaml"]
    doi = release.get("doi")
    # The latest project release left is what the README and CITATION.cff
    # go back to citing
    project_releases = [
        (n, r)
        for n, r in releases.items()
        if r.get("kind") == "project"
        and r.get("doi")
        and r.get("publisher") in SERVICES
    ]
    latest_name, latest = (
        project_releases[-1] if project_releases else ("", {})
    )
    for collection in ck_info.get("references") or []:
        ref_path = collection.get("path")
        if not doi or not ref_path or not os.path.isfile(ref_path):
            continue
        with open(ref_path) as f:
            text = f.read()
        try:
            entry_ids = [
                e["ID"] for e in parse_bibtex(text) if e.get("doi") == doi
            ]
        except Exception:
            entry_ids = []
        if entry_ids:
            new_text = remove_bibtex_entries(text, entry_ids)
            # An entry at the end leaves the blank line that was before it
            if new_text.endswith("\n\n") and not text.endswith("\n\n"):
                new_text = new_text[:-1]
            with open(ref_path, "w") as f:
                f.write(new_text)
            paths.append(ref_path)
    if doi and os.path.isfile("README.md"):
        with open("README.md") as f:
            lines = f.read().split("\n")
        badge_lines = [
            i
            for i, line in enumerate(lines)
            if line.startswith("[![DOI") and doi in line
        ]
        if badge_lines:
            i = badge_lines[0]
            if latest:
                lines[i] = create_doi_badge(latest["doi"], latest["publisher"])
            else:
                lines.pop(i)
                # One of the blank lines that surrounded the badge
                if 0 < i < len(lines) and not (
                    lines[i].strip() or lines[i - 1].strip()
                ):
                    lines.pop(i)
            with open("README.md", "w") as f:
                f.write("\n".join(lines))
            paths.append("README.md")
    if release.get("kind") == "project" and os.path.isfile("CITATION.cff"):
        with open("CITATION.cff") as f:
            cff = calkit.ryaml.load(f)
        if isinstance(cff, dict):
            ids = [
                i
                for i in cff.get("identifiers") or []
                if i.get("value") != doi
            ]
            if ids:
                cff["identifiers"] = ids
            else:
                cff.pop("identifiers", None)
            if cff.get("version") == name:
                cff.pop("version")
                cff.pop("date-released", None)
                if latest:
                    cff["version"] = latest_name
                if latest.get("date"):
                    cff["date-released"] = str(latest["date"])
            with open("CITATION.cff", "w") as f:
                calkit.ryaml.dump(cff, f)
            paths.append("CITATION.cff")
    release_dir = get_release_dir(name)
    if os.path.isdir(release_dir):
        shutil.rmtree(release_dir)
        # Paths in a project are written with forward slashes everywhere
        paths.append(release_dir.replace(os.sep, "/"))
    return paths


def ls_files() -> list[str]:
    """List all files to be released."""
    repo = calkit.git.get_repo()
    git_files = repo.git.ls_files(".", recurse_submodules=True).splitlines()
    dvc_files = calkit.dvc.list_paths(recursive=True)
    cache_files: list[str] = []
    cache_root = os.path.join(".dvc", "cache")
    if os.path.isdir(cache_root):
        for root, _, files in os.walk(cache_root):
            for filename in files:
                fpath = os.path.join(root, filename)
                if os.path.isfile(fpath):
                    cache_files.append(Path(fpath).as_posix())
    # Include files from unzipped dvc-zip workspace folders, which are
    # ignored by both Git and DVC and would otherwise be missing from the
    # release archive
    dvc_zip_files: list[str] = []
    repo_root = Path(repo.working_dir).resolve()
    zip_path_map = calkit.dvc.zip.get_zip_path_map()
    for workspace_path in zip_path_map:
        abs_workspace = (repo_root / workspace_path).resolve()
        if not abs_workspace.is_relative_to(repo_root):
            raise ValueError(
                f"dvc-zip workspace path {workspace_path!r} is not within "
                "the repository root; this may indicate a bug or tampering "
                "with .calkit/zip/paths.json"
            )
        if abs_workspace.is_dir():
            for root, _, files in os.walk(abs_workspace):
                for filename in files:
                    abs_fpath = Path(root) / filename
                    if abs_fpath.is_file():
                        dvc_zip_files.append(
                            abs_fpath.relative_to(repo_root).as_posix()
                        )
        elif abs_workspace.exists():
            raise ValueError(
                f"dvc-zip workspace path {workspace_path!r} exists but is "
                "not a directory; this may indicate a bug or tampering with "
                ".calkit/zip/paths.json"
            )
    zip_files = {Path(p).as_posix() for p in zip_path_map.values()}
    return [
        f
        for f in dict.fromkeys(
            git_files + dvc_files + cache_files + dvc_zip_files
        )
        if Path(f).as_posix() not in zip_files
    ]


def find_artifact(path: str, ck_info: dict) -> tuple[str | None, dict | None]:
    """Find a project artifact by path.

    Returns a ``(kind, artifact)`` tuple, where ``kind`` is the singular
    release kind (e.g. ``"dataset"``) and ``artifact`` is its definition from
    ``calkit.yaml``. Returns ``(None, None)`` if no artifact matches the path.
    """
    collections = {
        "publications": "publication",
        "datasets": "dataset",
        "figures": "figure",
        "presentations": "presentation",
        "software": "software",
    }
    target = os.path.normpath(path)
    for collection, kind in collections.items():
        for artifact in ck_info.get(collection, []):
            if not isinstance(artifact, dict):
                continue
            if os.path.normpath(artifact.get("path", "")) == target:
                return kind, artifact
    return None, None


def get_default_title(
    name: str, paths: list[str], ck_info: dict
) -> str | None:
    """Title a release for where it's published, when none was given, with
    the title ``calkit.yaml`` gives what's released and the release's name,
    e.g., "My project v0.1.1".

    Returns ``None`` if nothing titles what's released, e.g., several paths.
    """
    if paths == ["."]:
        title = ck_info.get("title")
    elif len(paths) == 1:
        title = (find_artifact(paths[0], ck_info)[1] or {}).get("title")
    else:
        title = None
    return f"{title} {name}" if title else None


def get_github_draft_names(ck_info: dict) -> list[str]:
    """Get the names of releases drafted for GitHub and not yet published.

    Only those recorded as drafts, since a record with nothing else to say
    it's published can be one brought in from GitHub.
    """
    return [
        name
        for name, release in (ck_info.get("releases") or {}).items()
        if release.get("publisher") == "github" and release.get("draft")
    ]


def publish_to_github(
    name: str,
    paths: list[str],
    ck_info: dict,
    kind: str | None = None,
    title: str | None = None,
    description: str | None = None,
    embed_kit: bool = False,
    include_pipeline: bool = False,
    make_latest: bool | None = None,
    dry_run: bool = False,
    verbose: bool = False,
) -> str:
    """Tag the current commit and release paths from it to the project's
    GitHub repo, returning the release's URL.

    Files go up as they are, or carrying a kit, and folders zipped, with
    what builds the one path beside it if its pipeline is included. A dry
    run only checks what would go up.

    If anything fails, or it's interrupted or stopped, e.g., by a canceled
    workflow run, the tag is removed and no release is left on GitHub.
    """
    import signal
    import threading

    import typer

    import calkit.git
    import calkit.github
    import calkit.kits
    import calkit.pipeline

    def stop(signum: int, frame: object) -> None:
        raise KeyboardInterrupt

    github_url = calkit.detect_project_github_url()
    if github_url is None:
        raise ValueError("Project has no GitHub remote to release to")
    repo = calkit.git.get_repo()
    project_name = calkit.detect_project_name(prepend_owner=False)
    path = paths[0]
    readme = create_release_readme(
        release_kind=kind,
        name=name,
        git_rev=repo.git.rev_parse(["--short", "HEAD"]),
        title=ck_info.get("title"),
    )
    with tempfile.TemporaryDirectory() as asset_dir:
        asset_paths: dict[str, str] = {}
        for release_path in paths:
            if release_path == "." or os.path.isdir(release_path):
                asset_name = (
                    f"{project_name}-{name}".replace("/", "-")
                    if release_path == "."
                    else os.path.basename(os.path.normpath(release_path))
                ) + ".zip"
                asset_path = os.path.join(asset_dir, asset_name)
                if not dry_run:
                    typer.echo(f"Archiving {release_path} to {asset_name}")
                    zip_paths(
                        asset_path,
                        ls_files() if release_path == "." else [release_path],
                        overrides={"CALKIT-RELEASE.md": readme},
                    )
            elif os.path.isfile(release_path):
                asset_name = os.path.basename(release_path)
                asset_path = release_path
                if embed_kit:
                    asset_path = os.path.join(asset_dir, asset_name)
                    if not dry_run:
                        typer.echo(f"Embedding kit in {asset_name}")
                        calkit.kits.write_copy(
                            release_path,
                            asset_path,
                            up_to_date=True,
                            ck_info=ck_info,
                            allow_uncommitted=False,
                        )
            else:
                raise ValueError(
                    f"Release path '{release_path}' does not exist"
                )
            if asset_name in asset_paths:
                raise ValueError(
                    "More than one released path would be named "
                    f"'{asset_name}' on GitHub"
                )
            asset_paths[asset_name] = asset_path
        # What builds the path goes up beside it, checked by running it
        if include_pipeline:
            asset_name = f"{project_name}-{name}".replace("/", "-") + ".zip"
            if asset_name in asset_paths:
                raise ValueError(
                    f"'{path}' and its pipeline would both be named "
                    f"'{asset_name}' on GitHub"
                )
            asset_path = os.path.join(asset_dir, asset_name)
            if not dry_run:
                stage_name = calkit.pipeline.get_stage_for_output(
                    path, ck_info
                )
                typer.echo(f"Pruning project to what builds {path}")
                try:
                    overrides, pipeline_paths = prune_for_stage(
                        ck_info, str(stage_name)
                    )
                except Exception as e:
                    raise RuntimeError(
                        f"Failed to prune project for stage '{stage_name}': "
                        f"{e}"
                    )
                typer.echo(f"Archiving pipeline to {asset_name}")
                zip_paths(
                    asset_path,
                    pipeline_paths,
                    overrides=overrides | {"CALKIT-RELEASE.md": readme},
                )
                typer.echo("Checking extracted release archive")
                check_project_release_archive(asset_path, verbose=verbose)
            asset_paths[asset_name] = asset_path
        if dry_run:
            typer.echo(
                f"GitHub release {name} would have: " + ", ".join(asset_paths)
            )
            return f"{github_url}/releases/tag/{name}"
        # The tag goes up first, for GitHub to make the release from, and
        # comes back down if that fails
        repo.git.tag(["-a", name, "-m", description or f"Release {name}"])
        tag_pushed = False
        # Being stopped cleans up like an interrupt
        handles_stop = threading.current_thread() is threading.main_thread()
        if handles_stop:
            previous_handler = signal.signal(signal.SIGTERM, stop)
        try:
            repo.git.push(["origin", f"refs/tags/{name}"])
            tag_pushed = True
            typer.echo("Creating GitHub release")
            release = calkit.github.create_release(
                "/".join(str(github_url).rstrip("/").split("/")[-2:]),
                name,
                body=description or "",
                asset_paths=asset_paths,
                title=title or get_default_title(name, paths, ck_info),
                # A file's release isn't the project's latest version,
                # unless that's asked for
                make_latest=path == "."
                if make_latest is None
                else make_latest,
            )
            return str(release["html_url"])
        except BaseException as e:
            repo.git.tag(["-d", name])
            # A tag already on the remote, which the push above was refused
            # for, isn't this release's to remove
            if tag_pushed:
                try:
                    repo.git.push(["origin", f":refs/tags/{name}"])
                except Exception:
                    typer.echo(
                        f"Couldn't remove tag {name} from the remote; "
                        "delete it before trying again",
                        err=True,
                    )
            # An interrupt cleans up like a failure, then stops
            if not isinstance(e, Exception):
                raise
            raise RuntimeError(f"Failed to create GitHub release: {e}")
        finally:
            if handles_stop:
                signal.signal(signal.SIGTERM, previous_handler)


def fetch_dvc_paths(
    paths: list[str] | None = None, ck_info: dict | None = None
) -> list[str]:
    """Fetch DVC-tracked files that aren't on this machine from the releases
    that have them, returning the paths fetched.

    With no paths given, every file that's missing is looked for. A file is
    only taken from a release if its checksum is the one the project records
    for the current commit, and goes into the DVC cache and the workspace,
    as if pulled. Anything else is left for the project's DVC remote.

    Only a file attached as it is to a GitHub release is found, so not a
    folder, which is zipped there, or a copy carrying a kit.
    """
    import functools
    from urllib.parse import quote, urlsplit

    import requests
    import typer
    from dvc.fs import localfs
    from dvc_data.hashfile.hash import hash_file

    import calkit.dvc
    import calkit.github

    def normalize_path(path: str) -> str:
        return posixpath.normpath(path.replace("\\", "/"))

    @functools.cache
    def get_github_token() -> str | None:
        try:
            return calkit.github.get_token(allow_login=False)
        except Exception:
            return None

    def get_github_response(url: str, asset_name: str) -> requests.Response:
        timeout = (10, 120)
        # Anyone can download from a public repo
        resp = requests.get(
            url.replace("/releases/tag/", "/releases/download/", 1)
            + "/"
            + quote(asset_name),
            stream=True,
            timeout=timeout,
        )
        if resp.status_code == 200:
            return resp
        resp.close()
        reason = f"{resp.status_code} {resp.reason}"
        if resp.status_code not in [401, 403, 404]:
            raise requests.HTTPError(reason)
        # A private one needs a token, which only goes to GitHub's API,
        # and only for a release on GitHub, since the URL can name any host
        url_parts = urlsplit(url)
        api_parts = urlsplit(calkit.github.get_base_url())
        url_match = re.fullmatch(
            r"/([^/]+)/([^/]+)/releases/tag/(.+)", url_parts.path
        )
        if url_match is None or not (
            url_parts.netloc == "github.com" or url_parts[:2] == api_parts[:2]
        ):
            raise requests.HTTPError(reason)
        token = get_github_token()
        if token is None:
            raise requests.HTTPError(reason)
        owner_name, repo_name, tag_name = url_match.groups()
        headers = {"Authorization": f"Bearer {token}"}
        github_release = calkit.github.get(
            f"/repos/{owner_name}/{repo_name}/releases/tags/{tag_name}",
            headers=headers,
            timeout=timeout,
        )
        asset_ids = [
            asset["id"]
            for asset in github_release.get("assets") or []
            if asset.get("name") == asset_name
        ]
        if not asset_ids:
            raise requests.HTTPError(reason)
        asset_resp: requests.Response = calkit.github.get(
            f"/repos/{owner_name}/{repo_name}/releases/assets/{asset_ids[0]}",
            headers=headers | {"Accept": "application/octet-stream"},
            as_json=False,
            stream=True,
            timeout=timeout,
        )
        return asset_resp

    if ck_info is None:
        ck_info = calkit.load_calkit_info(read_only=True)
    releases = ck_info.get("releases") or {}
    # The releases that could have each missing path, newest first
    release_names: dict[str, list[str]] = {}
    wanted = None if paths is None else {normalize_path(p) for p in paths}
    for name in reversed(list(releases)):
        release = releases[name]
        if (
            not isinstance(release, dict)
            or release.get("publisher") != "github"
            or release.get("includes_kit")
            or not isinstance(release.get("url"), str)
        ):
            continue
        release_paths = release.get("path") or []
        if isinstance(release_paths, str):
            release_paths = [release_paths]
        for release_path in release_paths:
            release_path = normalize_path(str(release_path))
            if (
                wanted is None or release_path in wanted
            ) and not os.path.exists(release_path):
                release_names.setdefault(release_path, []).append(name)
    if not release_names:
        return []
    try:
        repo = calkit.dvc.get_dvc_repo()
    except Exception:
        # E.g., a project that keeps everything in Git
        return []
    fetched = []
    try:
        # A folder's files aren't attached one by one
        outs = {
            out_path: out
            for out_path, out in (
                (str(out).replace(os.sep, "/"), out) for out in repo.index.outs
            )
            if out_path in release_names
            and out.use_cache
            and out.hash_info
            and not out.hash_info.isdir
            and not out.cache.exists(out.hash_info.value)
        }
        if not outs:
            return []
        # A draft has nothing on GitHub until it's published
        draft_names: list[str] = []
        if any(
            not releases[name].get("git_rev")
            for out_path in outs
            for name in release_names[out_path]
        ):
            try:
                draft_names = get_github_draft_names(ck_info)
            except Exception:
                # E.g., no remote to ask, so the checksum decides
                pass
        # Downloaded beside the cache, where there's room for a large file
        if repo.tmp_dir:
            os.makedirs(repo.tmp_dir, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=repo.tmp_dir) as tmp_dir:
            for n, (out_path, out) in enumerate(outs.items()):
                # One each, in case the cache links to what it's given
                tmp_path = os.path.join(tmp_dir, f"asset-{n}")
                # GitHub puts a dot where a file's name has a space
                asset_name = posixpath.basename(out_path).replace(" ", ".")
                for name in release_names[out_path]:
                    if name in draft_names:
                        continue
                    # Another kind of source, e.g., an archived release,
                    # would get its response here
                    try:
                        resp = get_github_response(
                            releases[name]["url"], asset_name
                        )
                    except Exception as e:
                        typer.echo(
                            f"Couldn't fetch {out_path} from GitHub release "
                            f"{name}: {e}"
                        )
                        continue
                    # One of another size isn't worth downloading to check
                    content_length = resp.headers.get("Content-Length", "")
                    is_same = (
                        out.meta.size is None
                        or not content_length.isdigit()
                        or "Content-Encoding" in resp.headers
                        or int(content_length) == out.meta.size
                    )
                    try:
                        if is_same:
                            typer.echo(
                                f"Fetching {out_path} from GitHub release "
                                f"{name}"
                            )
                            with open(tmp_path, "wb") as f:
                                for chunk in resp.iter_content(2**20):
                                    f.write(chunk)
                            _, hash_info = hash_file(
                                tmp_path, localfs, out.hash_name
                            )
                            is_same = hash_info.value == out.hash_info.value
                    except requests.RequestException as e:
                        typer.echo(f"Couldn't fetch {out_path}: {e}")
                        continue
                    finally:
                        resp.close()
                    if not is_same:
                        typer.echo(
                            f"GitHub release {name} has another version of "
                            f"{out_path}; skipped"
                        )
                        continue
                    out.cache.add(tmp_path, localfs, out.hash_info.value)
                    fetched.append(out_path)
                    break
        if fetched:
            with calkit.dvc.dvc_lock_timeout(
                calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT
            ):
                repo.checkout(targets=fetched)
    finally:
        repo.close()
    return fetched


def fetch_missing_paths(
    paths: list[str], stage_names: list[str] | None = None
) -> list[str]:
    """Fetch what the project's storage, or one of its releases, has for the
    current commit but this machine doesn't, among the released paths and
    what checking the given stages reads, returning the paths fetched.

    With no stages given, the whole pipeline is checked, so everything
    missing is fetched.

    Only those are touched: a zipped folder that wasn't fetched is left as it
    is, since syncing it here could take a zip nobody fetched for deleted.
    """
    import typer

    import calkit.dvc
    import calkit.dvc.zip
    import calkit.pipeline

    released = [Path(p).as_posix().rstrip("/") for p in paths]
    workspace_paths = {
        zip_path: workspace_path
        for workspace_path, zip_path in (
            calkit.dvc.zip.get_zip_path_map().items()
        )
    }
    try:
        repo = calkit.dvc.get_dvc_repo()
    except Exception:
        # E.g., a project that keeps everything in Git
        return []
    try:
        missing = {
            out_path: workspace_paths.get(out_path, out_path)
            for out_path in (
                str(out).replace(os.sep, "/")
                for out in repo.index.outs
                if out.use_cache and out.hash_info
            )
            # A zipped folder that's here without its zip is left alone
            if not os.path.exists(out_path)
            and not os.path.exists(workspace_paths.get(out_path, out_path))
            # One in a repo shared with other projects isn't this one's
            and not out_path.startswith("../")
        }
        # Checking a stage reads what it and everything before it takes
        # in and makes
        stage_paths: set[str] = set()
        addresses = [s.addressing for s in repo.index.stages]
        for name in stage_names or []:
            dvc_names = calkit.pipeline.find_dvc_stage_names(name, addresses)
            for dvc_name in dvc_names or [name]:
                try:
                    stages = repo.stage.collect(dvc_name, with_deps=True)
                except Exception:
                    continue
                stage_paths.update(
                    str(out).replace(os.sep, "/")
                    for stage in stages
                    for out in stage.outs
                )
    finally:
        repo.close()
    fetched = {
        out_path: workspace_path
        for out_path, workspace_path in missing.items()
        if stage_names is None
        or out_path in stage_paths
        or any(
            workspace_path == r
            or workspace_path.startswith(r + "/")
            or r.startswith(workspace_path + "/")
            for r in released
        )
    }
    if not fetched:
        return []
    typer.echo(
        "Fetching files that aren't on this machine: "
        + ", ".join(fetched.values())
    )
    # Those a release has need no DVC remote
    from_releases = fetch_dvc_paths(list(fetched))
    pulled = [p for p in fetched if p not in from_releases]
    if pulled:
        for remote_name, url in calkit.dvc.get_remotes(
            include_implied=False
        ).items():
            if (
                calkit.dvc.detect_calkit_remote_type(remote_name, url)
                == "http"
            ):
                calkit.dvc.set_remote_auth(remote_name=remote_name)
        result = calkit.dvc.run_dvc_command(
            ["pull", *pulled],
            lock_timeout=calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT,
        )
        if result != 0:
            raise RuntimeError(
                "Couldn't fetch files the project records for this commit: "
                + ", ".join(fetched[p] for p in pulled)
                + "\nPush them from a machine that has them, or run the "
                "pipeline to make them again."
            )
    calkit.dvc.zip.sync_some(
        [w for z, w in fetched.items() if z != w], direction="to-workspace"
    )
    return list(fetched.values())


def get_storage_for_path(path: str, ck_info: dict | None = None) -> str | None:
    """Determine how a path is stored: ``git``, ``dvc``, or ``dvc-zip``.

    Returns ``None`` if it can't be determined, leaving the decision to
    ``calkit add``'s auto-detection.
    """
    import calkit.pipeline

    if path == ".":
        return None
    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    posix_path = Path(path).as_posix()
    storage_map = calkit.pipeline.get_output_storage_map(ck_info=ck_info)
    if posix_path in storage_map:
        return storage_map[posix_path]
    try:
        if posix_path in calkit.dvc.list_paths():
            return "dvc"
    except Exception:
        pass
    try:
        if calkit.git.get_repo().git.ls_files(path):
            return "git"
    except Exception:
        pass
    return None


def make_dvc_md5s(
    zipfile: str | None = None, paths: list[str] | None = None
) -> dict:
    """Create a dictionary of DVC tracked files for a release, keyed by MD5
    so we can iterate through them and populate the cache from a release
    archive.
    """
    dvc_files = calkit.dvc.list_files()
    resp = {}
    for f in dvc_files:
        if paths and f["path"] not in paths:
            continue
        resp[f["md5"]] = dict(path=f["path"], zipfile=zipfile)
    return resp


def zip_paths(
    zip_path: str, paths: list[str], overrides: dict[str, str] | None = None
) -> None:
    """Create a compressed ZIP from a list of file or directory paths."""
    if overrides is None:
        overrides = {}
    written = set()
    with zipfile.ZipFile(
        zip_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as zipf:
        for path in paths:
            if os.path.isdir(path):
                fpaths = [
                    os.path.join(root, filename)
                    for root, _, files in os.walk(path)
                    for filename in files
                ]
            else:
                fpaths = [path]
            for fpath in fpaths:
                posix_path = Path(fpath).as_posix()
                if posix_path in written:
                    continue
                written.add(posix_path)
                if posix_path in overrides:
                    zipf.writestr(posix_path, overrides[posix_path])
                else:
                    zipf.write(fpath)
        # Write any overrides for paths that weren't in the list, e.g., a
        # pruned dvc.lock in a project that doesn't track one
        for posix_path, content in overrides.items():
            if posix_path not in written:
                zipf.writestr(posix_path, content)


def populate_dvc_cache():
    """Populate DVC cache from releases."""
    ck_info = calkit.load_calkit_info()
    releases = ck_info.get("releases", {})
    for name, _ in releases.items():
        md5s_fpath = f".calkit/releases/{name}/dvc-md5s.yaml"
        with open(md5s_fpath) as f:
            md5s = calkit.ryaml.load(f)
        # TODO: If we don't have MD5s, create them
        for md5, obj in md5s.items():
            dvc_cache_fpath = f".dvc/cache/files/md5/{md5[:2]}/{md5[2:]}"
            if not os.path.isfile(dvc_cache_fpath):
                # TODO: Download file from Zenodo and save in the cache
                release_fpath = f".calkit/releases/{name}/files/{obj['path']}"
                print(release_fpath)
                zip_file = obj.get("zipfile")
                if zip_file is not None:
                    zip_fpath = f".calkit/releases/{name}/files/{zip_file}"
                    print(zip_fpath)
                # Extract out of ZIP file if necessary
                # TODO: Check MD5 before inserting into the cache


def check_project_release_archive(
    zip_path: str, verbose: bool = False
) -> None:
    """Ensure an extracted project release archive can run cleanly."""
    # ignore_cleanup_errors avoids spurious failures on Windows, where files
    # created by the inner `calkit run` (e.g., a freshly built virtual
    # environment) can still be locked when the temporary directory is
    # removed.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        with zipfile.ZipFile(zip_path) as zipf:
            zipf.extractall(tmpdir)
        ck_info = calkit.load_calkit_info(wdir=tmpdir)
        has_pipeline = bool(ck_info.get("pipeline")) or os.path.isfile(
            os.path.join(tmpdir, "dvc.yaml")
        )
        if not has_pipeline:
            return
        cmd = [sys.executable, "-m", "calkit", "run"]
        if verbose:
            cmd.append("--verbose")
        try:
            subprocess.run(cmd, cwd=tmpdir, check=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(
                "Released project archive failed pipeline checks: "
                "`calkit run` failed."
            ) from e


DOCKER_IMAGES_FNAME = "docker-images.yaml"


def get_release_dir(name: str, wdir: str | None = None) -> str:
    """Return the directory holding a release's metadata."""
    base = os.path.join(wdir, ".calkit") if wdir else ".calkit"
    return os.path.join(base, "releases", name)


def save_docker_images(
    release_files_dir: str, wdir: str | None = None
) -> dict:
    """Export a project's Docker images into a release's upload directory.

    Registries make no promise to keep an image forever, and an image built
    from a Dockerfile can't be rebuilt to the same bytes once its upstream
    dependencies have moved on, so a release that's meant to stand on its own
    has to carry the image itself.

    Only images built from the project's own Dockerfile are archived. An
    environment named after someone else's image is one anyone can pull, and
    images like TeX Live's run to gigabytes, which would bloat every release
    a project makes for something it doesn't own.

    Returns breadcrumbs keyed by image ID, which the environment check reads
    to fetch an image back out of a release when no registry can serve it.
    """
    from calkit.environments import docker as env_docker

    ck_info = calkit.load_calkit_info(wdir=wdir)
    resp = {}
    for env_name, env in (ck_info.get("environments") or {}).items():
        if not isinstance(env, dict) or env.get("kind") != "docker":
            continue
        if not env.get("path"):
            continue
        try:
            image = env_docker.get_image_name(env_name, env, wdir=wdir)
        except ValueError:
            continue
        info = calkit.docker.inspect_image(image)
        if info is None:
            from calkit.cli import warn

            warn(
                f"Docker environment '{env_name}' has no local image "
                f"({image}) to archive; run pipeline"
            )
            continue
        fname = f"docker-image-{env_name}.tar.gz"
        fpath = os.path.join(release_files_dir, fname)
        proc = subprocess.Popen(
            ["docker", "save", image], stdout=subprocess.PIPE
        )
        assert proc.stdout is not None
        with gzip.open(fpath, "wb") as f:
            shutil.copyfileobj(proc.stdout, f)
        proc.stdout.close()
        if proc.wait() != 0:
            raise RuntimeError(f"Failed to save Docker image {image}")
        image_id = info.get("Id")
        if not image_id:
            continue
        resp[image_id] = dict(
            environment=env_name,
            image=image,
            path=fname,
            architecture=info.get("Architecture"),
            os=info.get("Os"),
            layers=(info.get("RootFS") or {}).get("Layers") or [],
            repo_digests=info.get("RepoDigests") or [],
        )
    return resp


def find_archived_docker_image(
    layers: list[str], wdir: str | None = None
) -> tuple[str, str, dict] | None:
    """Find the newest release that archived an image with these layers.

    Layers identify the image's content exactly, so a match means the release
    holds the image a lock file calls for, whatever it happens to be named.
    Returns the release name, the image ID, and its breadcrumb.
    """
    if not layers:
        return None
    ck_info = calkit.load_calkit_info(wdir=wdir)
    releases = ck_info.get("releases") or {}
    for name in reversed(list(releases)):
        release = releases[name]
        if not isinstance(release, dict) or not release.get("record_id"):
            continue
        fpath = os.path.join(
            get_release_dir(name, wdir=wdir), DOCKER_IMAGES_FNAME
        )
        if not os.path.isfile(fpath):
            continue
        with open(fpath) as f:
            images = calkit.ryaml.load(f) or {}
        for image_id, entry in images.items():
            if isinstance(entry, dict) and entry.get("layers") == layers:
                return name, image_id, entry
    return None


def fetch_archived_docker_image(
    release_name: str, entry: dict, wdir: str | None = None
) -> bool:
    """Download an image archived in a release and load it into Docker."""
    import urllib.request
    from typing import cast

    from calkit.invenio import ServiceName

    ck_info = calkit.load_calkit_info(wdir=wdir)
    release = (ck_info.get("releases") or {}).get(release_name) or {}
    record_id = release.get("record_id")
    service = cast(ServiceName, release.get("publisher") or "zenodo")
    if not record_id:
        return False
    try:
        urls = calkit.invenio.get_download_urls(
            record_id, service=service, auth=False
        )
    except Exception:
        try:
            urls = calkit.invenio.get_download_urls(
                record_id, service=service, auth=True
            )
        except Exception:
            return False
    url = urls.get(entry.get("path", ""))
    if url is None:
        return False
    # Keep the download out of version control and off the pipeline's radar,
    # since it's a machine-local cache of something already published
    cache_dir = os.path.join(
        calkit.ensure_local_dir(wdir=wdir), "container-images"
    )
    os.makedirs(cache_dir, exist_ok=True)
    fpath = os.path.join(cache_dir, f"{release_name}-{entry['path']}")
    if not os.path.isfile(fpath):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                with open(fpath + ".part", "wb") as f:
                    shutil.copyfileobj(resp, f)
            os.replace(fpath + ".part", fpath)
        except Exception:
            if os.path.isfile(fpath + ".part"):
                os.remove(fpath + ".part")
            return False
    try:
        subprocess.check_output(
            ["docker", "load", "-i", fpath], stderr=subprocess.STDOUT
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False
    return True


def prune_for_stage(
    ck_info: dict, stage_name: str
) -> tuple[dict[str, str], list[str]]:
    """Prune a project down to what's needed to reproduce one stage.

    Returns ``(overrides, paths)``, where ``paths`` are the files to put in
    the release archive and ``overrides`` maps a path to replacement content
    for the project files that describe the pipeline, since those need their
    dropped stages removed rather than being copied verbatim.
    """
    import copy
    import io

    import calkit.pipeline

    # Only the archive's copy of the project is pruned, not the caller's
    ck_info = copy.deepcopy(ck_info)
    required_stages = calkit.pipeline.get_upstream_stages(stage_name)

    def is_required(name: str) -> bool:
        # Foreach/matrix stages are keyed by base name in calkit.yaml but
        # generated as "stage@item" in dvc.yaml and dvc.lock, or "stage[item]"
        # when they find paths
        return (
            name in required_stages
            or calkit.pipeline.get_calkit_stage_name(name) in required_stages
        )

    # Drop the stages we don't need, along with any environment that only
    # those stages used
    stages = ck_info.get("pipeline", {}).get("stages", {})
    kept_stages = {k: v for k, v in stages.items() if is_required(k)}
    if "pipeline" in ck_info:
        ck_info["pipeline"]["stages"] = kept_stages
    used_envs = {
        v.get("environment")
        for v in kept_stages.values()
        if isinstance(v, dict)
    }
    all_envs = ck_info.get("environments") or {}
    kept_envs = {k: v for k, v in all_envs.items() if k in used_envs}
    if "environments" in ck_info:
        ck_info["environments"] = kept_envs
    overrides = {}
    buf = io.StringIO()
    calkit.ryaml.dump(ck_info, buf)
    overrides["calkit.yaml"] = buf.getvalue()
    # Regenerate dvc.yaml from the pruned project so the release ships a
    # pipeline matching its calkit.yaml
    buf = io.StringIO()
    calkit.ryaml.dump({"stages": calkit.pipeline.to_dvc(ck_info=ck_info)}, buf)
    overrides["dvc.yaml"] = buf.getvalue()
    # Prune dvc.lock to match, so the released pipeline is already
    # up-to-date and `calkit run` in the archive is a no-op
    dir_md5s = set()
    if os.path.isfile("dvc.lock"):
        with open("dvc.lock") as f:
            dvc_lock = calkit.ryaml.load(f)
        if isinstance(dvc_lock, dict) and "stages" in dvc_lock:
            dvc_lock["stages"] = {
                k: v for k, v in dvc_lock["stages"].items() if is_required(k)
            }
            for stage in dvc_lock["stages"].values():
                for key in ["deps", "outs"]:
                    for item in stage.get(key) or []:
                        md5 = (
                            item.get("md5") if isinstance(item, dict) else None
                        )
                        if md5 and md5.endswith(".dir"):
                            dir_md5s.add(md5)
            buf = io.StringIO()
            calkit.ryaml.dump(dvc_lock, buf)
            overrides["dvc.lock"] = buf.getvalue()
    # Work out which files the kept stages actually touch, on top of the
    # project-level files any release needs to stand on its own
    needed = {
        "calkit.yaml",
        "dvc.yaml",
        "dvc.lock",
        "README.md",
        "CITATION.cff",
        "LICENSE",
        ".gitignore",
        ".dvcignore",
        ".dvc",
        ".calkit",
    }
    for env in kept_envs.values():
        env_path = env.get("path") if isinstance(env, dict) else None
        if env_path:
            needed.add(Path(env_path).as_posix())
    dvc_repo = calkit.dvc.get_dvc_repo()
    root = dvc_repo.root_dir
    for stage in dvc_repo.index.stages:
        name = getattr(stage, "name", None)
        if not name or not is_required(name):
            continue
        for item in list(stage.deps) + list(stage.outs):
            try:
                needed.add(Path(item.fs_path).relative_to(root).as_posix())
            except ValueError:
                # Outside the repo, so it can't go in the archive anyway
                pass
    # Pointer files for what was added with DVC, and the .gitignore files
    # that keep DVC-tracked files out of Git, or a copy would commit them
    for n in list(needed):
        needed.add(n + ".dvc")
        parent = posixpath.dirname(n)
        while parent:
            needed.add(parent + ".dvc")
            needed.add(posixpath.join(parent, ".gitignore"))
            parent = posixpath.dirname(parent)
    # The cache is shared across the whole project, so keep only the objects
    # backing the files we're shipping; without them DVC can't restore the
    # outputs on the other end
    cache_md5s = set(dir_md5s)
    for dvc_file in calkit.dvc.list_files():
        fpath = Path(dvc_file["path"]).as_posix()
        if any(fpath == n or fpath.startswith(n + "/") for n in needed):
            if dvc_file.get("md5"):
                cache_md5s.add(dvc_file["md5"])
    cache_paths = {
        f".dvc/cache/files/md5/{md5[:2]}/{md5[2:]}" for md5 in cache_md5s
    }
    cache_prefix = ".dvc/cache/"
    paths = []
    for p in ls_files():
        p_posix = Path(p).as_posix()
        if p_posix.startswith(cache_prefix):
            if p_posix in cache_paths:
                paths.append(p)
        elif any(p_posix == n or p_posix.startswith(n + "/") for n in needed):
            paths.append(p)
    return overrides, paths


def _prompt_optional(text: str, default: str | None) -> str | None:
    """Prompt for a value that can be left out.

    With no default, a blank answer leaves it out. With one, Enter keeps the
    default, and a ``-`` leaves it out.
    """
    import typer

    if default:
        answer = typer.prompt(f"{text} ('-' for none)", default=default)
    else:
        answer = typer.prompt(
            f"{text} (blank for none)", default="", show_default=False
        )
    answer = answer.strip()
    return None if answer in ["", "-"] else answer


def prompt_authors(save_user: bool = True) -> list[dict]:
    """Prompt for a release's authors.

    The first author defaults to the user, as recorded in the Calkit config,
    or failing that their name from Git, since it's usually them releasing
    their own work. With ``save_user``, what they enter there can be saved to
    the config, so the next release only needs Enter pressed.
    """
    import typer

    from calkit.core import normalize_orcid

    me = calkit.config.get_user_author()
    authors = []
    n = 0
    while True:
        n += 1
        author: dict = {}
        author["first_name"] = typer.prompt(
            f"Enter the first name of author {n}",
            default=me["first_name"] if n == 1 else None,
        )
        author["last_name"] = typer.prompt(
            f"Enter the last name of author {n}",
            default=me["last_name"] if n == 1 else None,
        )
        # The user's affiliation and ORCID only prefill when author 1 is
        # still them, not someone else whose name was typed over theirs
        is_me = n == 1 and (author["first_name"], author["last_name"]) == (
            me["first_name"],
            me["last_name"],
        )
        affiliation = _prompt_optional(
            f"Enter the affiliation of author {n}",
            default=me["affiliation"] if is_me else None,
        )
        if affiliation:
            author["affiliation"] = affiliation
        while True:
            orcid = _prompt_optional(
                f"Enter the ORCID of author {n}",
                default=me["orcid"] if is_me else None,
            )
            if orcid is None:
                break
            try:
                # Releases want the bare identifier, which CITATION.cff
                # turns back into a URL
                author["orcid"] = normalize_orcid(orcid).removeprefix(
                    "https://orcid.org/"
                )
                break
            except ValueError as e:
                typer.echo(str(e))
        authors.append(author)
        # Author 1 isn't always the person releasing, so ask before saving
        if (
            n == 1
            and save_user
            and calkit.config.differs_from_user_author(author)
            and typer.confirm(
                "Save author 1 as you, to prefill future releases?",
                default=True,
            )
        ):
            calkit.config.save_user_author(author)
        if not typer.confirm(
            "Are there more authors to enter?", default=False
        ):
            break
    return authors
