"""Main routes for projects."""

import base64
import concurrent.futures
import hashlib
import io
import json
import logging
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from copy import deepcopy
from datetime import date as date_type
from datetime import datetime, timedelta
from fnmatch import fnmatch
from io import StringIO
from pathlib import Path, PurePosixPath
from typing import (
    Annotated,
    Any,
    Literal,
    NamedTuple,
    Optional,
    cast,
    get_args,
)
from urllib.parse import quote, urlparse

import bibtexparser
import filelock
import git
import requests
import sqlalchemy
import yaml
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import RedirectResponse, StreamingResponse
from git.exc import GitCommandError
from pydantic import (
    BaseModel,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, and_, col, func, not_, or_, select
from TexSoup import TexSoup

import app.google_docs
import app.imports
import app.index
import app.projects
import app.storage
import app.tasks
import calkit
import calkit.core
import calkit.detect
import calkit.environments
import calkit.environments.texlive
import calkit.git
import calkit.google
import calkit.latex
import calkit.myst
import calkit.pipeline
import calkit.provenance
import calkit.quarto
import calkit.questions
import calkit.references.values
import calkit.resources
import calkit.syncs
import calkit.templates
import calkit.typst
from app import (
    arxiv,
    cache,
    github,
    mixpanel,
    orgs,
    pdftext,
    users,
    zotero,
)
from app import thumbnails as thumbnails_mod
from app.api.deps import (
    CurrentUser,
    CurrentUserOptional,
    SessionDep,
)
from app.api.routes.orgs import OrgPost, post_org
from app.api.routes.projects.access import revoke_link
from app.config import settings
from app.core import (
    CATEGORIES_PLURAL_TO_SINGULAR,
    CATEGORIES_SINGULAR_TO_PLURAL,
    INVALID_ACCOUNT_NAMES,
    get_cli_env,
    get_title_from_text,
    load_yaml_fast,
    normalize_artifact_path,
    params_from_url,
    ryaml,
    title_from_path,
    utcnow,
)
from app.dvc import (
    expand_dvc_lock_outs,
    find_md5_object,
    make_mermaid_diagram,
    output_from_pipeline,
    run_dvc_command,
)
from app.git import (
    OVERLEAF_SESSION_REJECTED,
    RepoTree,
    expire_shared_read_clone,
    get_ck_info,
    get_ck_info_from_repo,
    get_commit_history,
    get_default_branch,
    get_file_history,
    get_overleaf_repo,
    get_path_at_ref,
    get_project_dir,
    get_repo,
    get_repo_tree_for_ref,
    get_zip_path_map_from_repo,
    iter_blobs,
    push_and_expire,
    read_overleaf_title,
    record_project_update,
    resolve_commit_sha,
    search_refs,
    seed_shared_read_clone,
)
from app.models import (
    Account,
    ContentsItem,
    Dataset,
    DatasetForImport,
    DatasetPublic,
    Document,
    Figure,
    FileLock,
    GitRef,
    GoogleComponent,
    GoogleComponentKind,
    GoogleComponentsPut,
    GoogleComponentsPutResponse,
    GoogleDocument,
    GoogleDocumentComment,
    GoogleDocumentEditsPost,
    GoogleFigurePut,
    GoogleFile,
    GoogleSlides,
    GoogleSlideTagsPost,
    GoogleSlideTagsResponse,
    LatexComponents,
    LatexComponentsRequest,
    Message,
    MiscArtifact,
    MystComponents,
    MystComponentsRequest,
    Notebook,
    Notification,
    Org,
    OrgSubscription,
    OverleafLink,
    Pipeline,
    PipelinePut,
    PipelineStage,
    PipelineStageEdit,
    PipelineStageEdited,
    PipelineStagePut,
    PipelineYaml,
    Presentation,
    PresentationKind,
    Project,
    ProjectAccessLink,
    ProjectComment,
    ProjectCommentPatch,
    ProjectCommentPost,
    ProjectPost,
    ProjectPublic,
    ProjectsPublic,
    Publication,
    PublicationComponent,
    PublicationComponents,
    PublicationKind,
    QuartoComponents,
    QuartoComponentsRequest,
    Question,
    QuestionEvidence,
    QuestionEvidenceValue,
    QuestionPublic,
    QuestionPut,
    QuestionSignOff,
    Result,
    StageStatus,
    Table,
    Todo,
    TypstComponents,
    TypstComponentsRequest,
    User,
    UserOrgMembership,
    UserProjectAccess,
)
from app.models.core import (
    ROLE_IDS,
    SUBPROJECT_SEP,
    ArtifactComponent,
)
from app.models.projects import (
    Showcase,
    ShowcaseAppInput,
    ShowcaseFigure,
    ShowcaseFigureInput,
    ShowcaseInput,
    ShowcaseMarkdown,
    ShowcaseMarkdownFileInput,
    ShowcaseNotebook,
    ShowcaseNotebookInput,
    ShowcasePublication,
    ShowcasePublicationInput,
    ShowcaseText,
    ShowcaseYaml,
    ShowcaseYamlFileInput,
)
from app.pipeline import StageStatus as PipelineStageStatus
from app.pipeline import (
    calc_overall_pipeline_status,
    color_mermaid_by_status,
    compute_stage_statuses,
    find_frozen_tainted_stages,
    find_stage_for_path,
    pipeline_at_ref,
)
from app.storage import (
    ProjectStorage,
    get_project_object_url,
    get_project_storage,
    put_project_objects,
    remove_gcs_content_type,
)
from calkit.models import ProjectStatus
from calkit.models.core import (
    DOCUMENT_FOLDER_NAMES,
    FOLDER_DOCUMENT_EXTENSIONS,
    is_detected_document,
)
from calkit.models.core import Dataset as CkDataset
from calkit.models.core import Figure as CkFigure
from calkit.models.core import ImportedDataset as CkImportedDataset
from calkit.models.io import InputsFromStageOutputs
from calkit.models.pipeline import LatexStage as CkLatexStage
from calkit.models.pipeline import Pipeline as CkPipeline
from calkit.models.pipeline import Stage as CkStage
from calkit.models.pipeline import get_document_paths
from calkit.reproducibility import ReproCheck, check_reproducibility

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter()

DEFAULT_REPO_TTL = 60  # Seconds
FULL_HISTORY_REPO_TTL = 10 * 60  # Seconds; history changes infrequently

FIGURE_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".gif", ".pdf"}
FIGURE_DIRS = {"figures", "figure", "figs", "fig", "plots", "images"}

# A result is an object-like file in a results-style directory; data in
# rows is a table
RESULT_EXTS = {".json", ".yaml", ".yml", ".toml"}
RESULT_DIRS = {"results", "result"}


def _normalize_artifact_file_path(path: str) -> str:
    """Normalize a client-declared artifact file path, checking it's in-repo.

    For artifacts that name a file inside the repo, e.g. a figure or a
    publication. Callers join the result onto ``repo.working_dir`` to write
    that file, so an absolute or traversing path would land outside the
    project, and one that normalizes to the repo root, e.g. "./", names a
    directory rather than a file. Not for project-scoped paths like a
    release's, where "." legitimately means the project itself.
    """
    # A path declared as "./paper/main.pdf" would never match its
    # "paper/main.pdf" DVC out, so clean it up before it reaches calkit.yaml
    path = normalize_artifact_path(path)
    if not path:
        raise HTTPException(400, "Path must name a file in the project")
    if posixpath.isabs(path):
        raise HTTPException(400, "Absolute paths are not allowed")
    if ".." in path.split("/"):
        raise HTTPException(400, "Path traversal is not allowed")
    return path


# Table auto-detection. A table is recognized by living in a tables- or
# results-style directory with a tabular file format, mirroring how figures
# and results are detected. HTML tables (great_tables and friends) are
# deliberately left out for now: they are a rendered document rather than
# data, so they need a different viewer than the row/column one.
TABLE_EXTS = {".csv", ".tsv", ".jsonl", ".ndjson", ".parquet", ".h5", ".hdf5"}
# Read by the dataset viewer's paged endpoints rather than inlined as text
BINARY_TABLE_EXTS = {".parquet", ".h5", ".hdf5"}
TABLE_DIRS = {"tables", "table"}
# Where data files usually live; tables only directly in one, and not .tex
DATA_DIRS = {"data"}
# A .tex file only counts if it actually contains a tabular environment, so
# unlike the extensions above it's detected by content rather than name.
# ``\begin{table}`` is deliberately not here: a table float can hold a
# figure, a listing, or nothing tabular at all, and only the environments
# below are ones the reader can be shown as rows and columns.
TEX_TABLE_ENVS = (
    # Covers tabular, tabular*, and tabularx
    "\\begin{tabular",
    "\\begin{longtable",
    "\\begin{tabu}",
)
# Reading a .tex blob to look for one of those is only worth it for files
# small enough to be a table rather than a whole paper.
TEX_TABLE_SIZE_LIMIT = 1_000_000


def _is_standalone_tex_table(text: str) -> bool:
    """Whether a .tex file is a table in its own file, rather than a
    document that happens to contain one.

    A paper is not a table. Pulling the first tabular out of one would
    present a fragment of a document nobody declared as a table, under a
    title invented from its file name. What counts is a bare fragment --
    what ``to_latex`` and friends write, with no preamble -- or a document
    whose class is ``standalone``, which exists for exactly this.
    """
    if not any(env in text for env in TEX_TABLE_ENVS):
        return False
    match = re.search(r"\\documentclass\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", text)
    if match is None:
        # No preamble at all: a fragment, unless it somehow opens a document
        return "\\begin{document}" not in text
    return match.group(1).strip() == "standalone"


PRESENTATION_EXTS = {".pdf", ".pptx", ".ppt", ".key", ".odp"}
PRESENTATION_DIRS = {
    "slides",
    "slide",
    "presentation",
    "presentations",
    "talks",
    "talk",
    "decks",
    "deck",
}


@router.get("/projects")
def get_projects(
    session: SessionDep,
    current_user: CurrentUserOptional,
    limit: int = 100,
    offset: int = 0,
    search_for: str | None = None,
    owner_name: str | None = None,
    github_repo: str | None = None,
    min_access_level: Literal["read", "write"] = "read",
) -> ProjectsPublic:
    if current_user is None:
        if min_access_level != "read":
            raise HTTPException(403, "User is not authenticated")
        where_clause = Project.is_public
    elif min_access_level == "write":
        # GitHub-derived access is only present once it has been resolved
        # and cached for this user, so a GitHub collaborator who has never
        # opened the project won't appear until they do.
        where_clause = app.projects.writable_project_clause(current_user)
    else:
        where_clause = app.projects.readable_project_clause(current_user)
    if owner_name is not None:
        where_clause = and_(
            where_clause,
            Project.owner_account.has(Account.name == owner_name.lower()),  # type: ignore
        )
    repo_clause = None
    if github_repo is not None:
        # An exact repo lookup, e.g. for resolving the project behind a
        # GitHub page. The repo URL is stored with or without the .git
        # suffix depending on how the project was created.
        repo_url = f"https://github.com/{github_repo.strip('/')}"
        repo_clause = or_(
            func.lower(Project.git_repo_url) == repo_url.lower(),
            func.lower(Project.git_repo_url) == f"{repo_url.lower()}.git",
        )
        where_clause = and_(where_clause, repo_clause)
    else:
        # Subprojects nested in another are listed on its page, not here;
        # a lookup by repo still finds them, so a folder's is recognized
        where_clause = and_(where_clause, app.projects.top_level_clause())
    if search_for is not None:
        search_for = f"%{search_for}%"
        where_clause = and_(
            where_clause,
            or_(
                Project.name.ilike(search_for),  # type: ignore
                Project.title.ilike(search_for),  # type: ignore
                Project.description.ilike(search_for),  # type: ignore
                Project.git_repo_url.ilike(search_for),  # type: ignore
            ),
        )
    count_query = (
        select(func.count())
        .select_from(Project)
        .distinct()
        .join(Project.user_access_records, isouter=True)  # type: ignore
        .where(where_clause)
    )
    count = session.exec(count_query).one()
    select_query = (
        select(Project)
        .distinct()
        .join(Project.user_access_records, isouter=True)  # type: ignore
        .where(where_clause)
        # Most recently active first; a project never touched since
        # creation sorts by when it was made
        .order_by(
            sqlalchemy.desc(Project.updated).nulls_last(),  # type: ignore
            sqlalchemy.desc(Project.created),  # type: ignore
        )
        .limit(limit)
        .offset(offset)
    )
    projects = session.exec(select_query).all()
    if repo_clause is not None and current_user is not None and not projects:
        # GitHub-derived access is only in the clause above once it's been
        # cached, so a collaborator who has never opened the project has it
        # resolved here rather than being told the repo has no project
        project = session.exec(select(Project).where(repo_clause)).first()
        if project is not None:
            try:
                project = app.projects.get_project(
                    session=session,
                    owner_name=project.owner_account_name,
                    project_name=project.address,
                    current_user=current_user,
                    min_access_level=min_access_level,
                )
                projects = [project]
                count = 1
            except HTTPException:
                pass
    return ProjectsPublic(data=projects, count=count)  # type: ignore


# A project small enough to arrive as a zip is the point; anything bigger
# belongs in Git and DVC rather than an upload form.
MAX_PROJECT_UPLOAD_BYTES = 50_000_000
# Guards against a zip that unpacks to far more than it claims.
MAX_PROJECT_UNPACKED_BYTES = 250_000_000


def _valid_project_upload_size(
    content_length: Annotated[int | None, Header()] = None,
) -> int | None:
    """Reject an oversized upload before buffering it.

    Optional because the browser sets this header itself, and requiring it
    would put it in the generated client's signature as something callers
    have to compute. The handler counts bytes as it reads regardless, so
    this is an early out rather than the actual guard.
    """
    if (
        content_length is not None
        and content_length > MAX_PROJECT_UPLOAD_BYTES
    ):
        raise HTTPException(
            413,
            f"Upload is larger than "
            f"{MAX_PROJECT_UPLOAD_BYTES // 1_000_000} MB.",
        )
    return content_length


def _inside(root: str, path: str) -> bool:
    """Whether ``path`` resolves to ``root`` itself or something beneath it.

    Both sides go through ``realpath``, so ``..`` segments and symlinks are
    judged by where they end up rather than how they're spelled. This is
    the one check behind every place a path from a request body, an
    archive, or a project's own calkit.yaml is joined under a clone on the
    server.
    """
    root_real = os.path.realpath(root)
    real = os.path.realpath(path)
    return real == root_real or real.startswith(root_real + os.sep)


def _iter_project_zip(
    archive: zipfile.ZipFile,
) -> list[tuple[zipfile.ZipInfo, str]]:
    """Pair each member worth extracting with its path inside the project.

    Every member is checked to land inside the destination: a zip can name
    ``../../etc/passwd``, and this runs on our server against a path we
    control. Anything Git owns is skipped, since the repo already exists and
    the upload is its contents, not its history. Declared sizes are summed
    against the cap here too, so a zip bomb is refused before anything is
    created for it.
    """
    # A single top-level folder is what most zips of a project look like, and
    # keeping it would nest the whole project one level deeper than intended.
    names = [n for n in archive.namelist() if not n.startswith("__MACOSX/")]
    tops = {n.split("/")[0] for n in names if n.strip("/")}
    strip = (
        f"{tops.pop()}/"
        if len(tops) == 1 and all(n.count("/") >= 1 for n in names if n)
        else ""
    )
    members = []
    declared = 0
    for info in archive.infolist():
        name = info.filename
        if name.startswith("__MACOSX/") or not name.strip("/"):
            continue
        if strip and name.startswith(strip):
            name = name[len(strip) :]
        if not name:
            continue
        parts = PurePosixPath(name).parts
        # The repo's own Git data is not the uploader's to replace.
        if ".git" in parts or ".dvc" in parts:
            continue
        # Judged from the name alone, since the destination doesn't exist
        # yet when this runs ahead of creating the project.
        if PurePosixPath(name).is_absolute() or ".." in parts:
            raise HTTPException(
                400, f"Archive contains a path outside the project: {name}"
            )
        if not info.is_dir():
            declared += info.file_size
            if declared > MAX_PROJECT_UNPACKED_BYTES:
                raise HTTPException(
                    400, "Archive unpacks to more than the size limit allows"
                )
        members.append((info, name))
    return members


def _open_project_zip(zip_bytes: bytes) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        raise HTTPException(400, "That file isn't a valid zip archive")


def _extract_project_zip(zip_bytes: bytes, dest: str) -> int:
    """Unpack an uploaded project zip into a repo working directory.

    The archive is validated again here even when it already was ahead of
    creating the project, since the check is the cheap half of the work
    and this is what actually writes to disk. Returns the bytes written.
    """
    extracted = 0
    archive = _open_project_zip(zip_bytes)
    dest_root = os.path.realpath(dest)
    for info, name in _iter_project_zip(archive):
        target = os.path.realpath(os.path.join(dest_root, name))
        # The archive-level check can't see symlinks already present in the
        # destination, so the resolved target is checked as well.
        if not _inside(dest_root, target):
            raise HTTPException(
                400, f"Archive contains a path outside the project: {name}"
            )
        if info.is_dir():
            os.makedirs(target, exist_ok=True)
            continue
        extracted += info.file_size
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with archive.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
    return extracted


def _push_dvc_cache_to_storage(
    repo_dir: str,
    target: ProjectStorage,
    owner_name: str,
    project_name: str,
    skip: set[str] | None = None,
) -> int:
    """Copy a repo's local DVC cache into the project's storage.

    Walking the cache rather than reading each .dvc file covers directory
    outputs and their .dir objects the same way single files are covered,
    which is the difference between a pointer that resolves and one that
    dangles. Objects in ``skip``, named like ``ab/cdef...``, e.g., those
    cached before something was added, aren't copied. Returns how many
    objects were written.
    """
    cache_dir = os.path.join(repo_dir, ".dvc", "cache", "files", "md5")
    if not os.path.isdir(cache_dir):
        return 0
    objects: list[tuple[str, str | bytes]] = []
    for idx in sorted(os.listdir(cache_dir)):
        idx_dir = os.path.join(cache_dir, idx)
        if not os.path.isdir(idx_dir):
            continue
        for rest in sorted(os.listdir(idx_dir)):
            src = os.path.join(idx_dir, rest)
            if not os.path.isfile(src) or f"{idx}/{rest}" in (skip or ()):
                continue
            objects.append((f"files/md5/{idx}/{rest}", src))
    put_project_objects(target, owner_name, project_name, objects)
    return len(objects)


@router.post(
    "/projects/upload", dependencies=[Depends(_valid_project_upload_size)]
)
def post_project_upload(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    title: Annotated[str, Form()],
    name: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    description: Annotated[str | None, Form()] = None,
    is_public: Annotated[bool, Form()] = False,
) -> ProjectPublic:
    """Create a project from an uploaded zip of an existing one.

    For work that isn't on GitHub yet, which is most of what "clean up a
    project in progress" means. The repo is created and scaffolded the same
    way an empty project is, then the archive is committed on top of it, so
    the first two commits read as "here's the scaffolding" and "here's what
    I had".
    """
    zip_bytes = file.file.read(MAX_PROJECT_UPLOAD_BYTES + 1)
    if len(zip_bytes) > MAX_PROJECT_UPLOAD_BYTES:
        raise HTTPException(
            413,
            f"Upload is larger than "
            f"{MAX_PROJECT_UPLOAD_BYTES // 1_000_000} MB.",
        )
    # The archive is checked in full before anything is created for it:
    # creating the project first and refusing the zip after would leave a
    # row and a GitHub repo behind for an upload that never landed.
    _iter_project_zip(_open_project_zip(zip_bytes))
    created = post_project(
        session=session,
        current_user=current_user,
        project_in=ProjectPost(
            name=name,
            title=title,
            description=description,
            is_public=is_public,
            template=None,
            git_repo_exists=False,
        ),
    )
    # post_project is declared as returning the public shape, so the row
    # itself is fetched back for the repo work below.
    project = app.projects.get_project(
        session=session,
        owner_name=created.owner_account_name,
        project_name=created.name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    _extract_project_zip(zip_bytes, str(repo.working_dir))
    # Ours are the project's identity on the hub, so they win over whatever
    # the archive happened to carry; everything else in its calkit.yaml is
    # the user's and is kept.
    ck_info = calkit.load_calkit_info(wdir=str(repo.working_dir))
    ck_info |= {
        "owner": project.owner_account_name,
        "name": project.address,
        "title": project.title,
        "description": project.description,
        "hub": settings.frontend_host,
        "git_repo_url": project.git_repo_url,
    }
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    # Which files belong in Git and which in DVC is a real decision (size,
    # extension, directories of many small files), and calkit already makes
    # it. Shelling out keeps that judgment in one place rather than growing
    # a second copy here that drifts.
    # Run as a module of this interpreter, the way app.dvc does, so it's
    # the calkit installed alongside the app and not whatever is on PATH.
    # `calkit add` only prompts when the directory isn't a Git repo, which
    # this one is, but a closed stdin makes any prompt fail rather than hang
    # the request.
    try:
        subprocess.check_call(
            [sys.executable, "-m", "calkit", "add", "."],
            cwd=str(repo.working_dir),
            stdin=subprocess.DEVNULL,
            env=get_cli_env(),
        )
    except subprocess.CalledProcessError as e:
        logger.exception(f"calkit add failed for uploaded project: {e}")
        raise HTTPException(
            500, "Failed to sort the uploaded files into Git and DVC"
        )
    # Everything DVC took is now in the local cache; copying it into object
    # storage is what `dvc push` would do, and the server is the remote.
    n_objects = _push_dvc_cache_to_storage(
        repo_dir=str(repo.working_dir),
        target=get_project_storage(session, project),
        owner_name=project.owner_account_name,
        project_name=project.address,
    )
    logger.info(f"Uploaded {n_objects} DVC objects for {project.address}")
    repo.git.add(["-A"])
    if repo.git.diff("--staged"):
        repo.git.commit(["-m", "Import existing project files"])
        push_and_expire(project, repo)
    mixpanel.user_uploaded_project(
        user=current_user,
        owner_name=project.owner_account_name,
        project_name=project.address,
        n_bytes=len(zip_bytes),
        n_dvc_objects=n_objects,
    )
    return created


@router.get("/projects/featured")
def get_featured_projects(
    session: SessionDep, current_user: CurrentUserOptional
) -> ProjectsPublic:
    """Return the hub's curated example projects, in configured order.

    Curated rather than newest-first, since the projects a first-time
    visitor should see are the ones that show what a finished Calkit
    project looks like, not whatever was created most recently.
    """
    slugs = settings.FEATURED_PROJECTS
    if not slugs:
        return ProjectsPublic(data=[], count=0)
    # A featured project is only ever shown to someone who could find it
    # anyway, so a slug that names a private project simply drops out.
    owner_names = {slug.split("/")[0] for slug in slugs}
    project_names = {slug.split("/")[1] for slug in slugs}
    query = (
        select(Project)
        .join(Project.owner_account)  # type: ignore
        .where(
            Project.is_public,
            Account.name.in_(owner_names),  # type: ignore
            Project.name.in_(project_names),  # type: ignore
        )
    )
    by_slug = {
        f"{project.owner_account_name}/{project.address}": project
        for project in session.exec(query).all()
    }
    # Sorting in Python keeps the configured order, which a SQL ORDER BY
    # can't express without a CASE over every slug.
    projects = [by_slug[slug] for slug in slugs if slug in by_slug]
    return ProjectsPublic(data=projects, count=len(projects))


@router.get("/user/projects")
def get_owned_projects(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    limit: int = 100,
    offset: int = 0,
    search_for: str | None = None,
) -> ProjectsPublic:
    where_clause = or_(
        Project.owner_account_id == current_user.account.id,
        # A native Calkit grant (role_id), e.g., an invite redemption, the
        # only access path for GitHub-less collaborators.
        Project.user_access_records.any(  # type: ignore
            and_(
                UserProjectAccess.user_id == current_user.id,
                UserProjectAccess.role_id.is_not(None),
            )
        ),
        Project.owner_account.has(  # type: ignore
            and_(
                Account.org_id.is_not(None),  # type: ignore
                select(UserOrgMembership)
                .where(
                    UserOrgMembership.user_id == current_user.id,
                    UserOrgMembership.org_id == Account.org_id,
                )
                .exists(),
            )
        ),
    )
    if search_for is not None:
        search_for = f"%{search_for}%"
        where_clause = and_(
            where_clause,
            or_(
                Project.name.ilike(search_for),  # type: ignore
                Project.title.ilike(search_for),  # type: ignore
                Project.description.ilike(search_for),  # type: ignore
                Project.git_repo_url.ilike(search_for),  # type: ignore
            ),
        )
    # Subprojects nested in another are listed on its page
    where_clause = and_(where_clause, app.projects.top_level_clause())
    count_statement = (
        select(func.count()).select_from(Project).where(where_clause)
    )
    count = session.exec(count_statement).one()
    statement = (
        select(Project)
        .where(where_clause)
        # Most recently worked on first, which is what a returning user is
        # looking for; creation order is the tie-breaker
        .order_by(
            sqlalchemy.desc(Project.updated).nulls_last(),  # type: ignore
            sqlalchemy.desc(Project.created),  # type: ignore
        )
        .offset(offset)
        .limit(limit)
    )
    projects = session.exec(statement).all()
    return ProjectsPublic(data=projects, count=count)  # type: ignore


def _resolve_project_template(
    session: Session, current_user: User, template: str
) -> tuple[Project | None, str, str | None]:
    """Work out which repo a new project should be started from.

    A template hosted here is preferred: being a project on this hub is
    what lets its outputs be copied into the new project's storage, so the
    figures and paper are there before the first run.

    Failing that, a template this package knows lives on its own hub, and
    its Git repo is readable from anywhere, so it can still be used --
    which is what makes the built-in templates work on a hub that doesn't
    host them, a local dev instance included.

    Returns the project if this hub has one, the Git repo URL to pull
    from either way, and the template's folder in that repo, if it's kept
    among others, e.g., one of Calkit's examples.
    """
    if template.count("/") != 1:
        raise HTTPException(
            422, "A template is named owner/project, e.g. calkit/example"
        )
    owner_name, project_name = template.split("/")
    try:
        template_project = app.projects.get_project(
            session=session,
            owner_name=owner_name,
            project_name=project_name,
            current_user=current_user,
            min_access_level="read",
        )
        return (
            template_project,
            template_project.git_repo_url,
            template_project.path or None,
        )
    except HTTPException as e:
        if e.status_code not in (403, 404):
            raise
    known = calkit.templates.find_project_template(template)
    if known is None:
        # The template came off a list this hub offered, so "Project not
        # found" reads as though the project being created is the one
        # missing. Say which template, and that it is the problem.
        raise HTTPException(
            404,
            f"Template {template} isn't available on this hub; "
            "pick another one",
        )
    logger.info(
        f"Template {template} isn't hosted here; using {known.git_repo_url}"
    )
    return None, known.git_repo_url, known.subdir


def _copy_template_dir(git_repo_url: str, subdir: str, dest: str) -> str:
    """Copy a template kept in a folder of its repo, e.g., one of Calkit's
    examples, into a new project's repo, returning the commit it's from.

    Only that folder is fetched, and none of the repo's history comes with
    it, which is of everything else in the repo too.
    """

    def get_links(folder: str, names: list[str]) -> list[str]:
        return [n for n in names if os.path.islink(os.path.join(folder, n))]

    with tempfile.TemporaryDirectory() as tmp_dir:
        template_repo = git.Repo.clone_from(
            git_repo_url, tmp_dir, depth=1, filter="blob:none", sparse=True
        )
        try:
            template_repo.git.sparse_checkout("set", subdir)
        except git.GitCommandError:
            # Not a folder, e.g., a link
            raise HTTPException(404, f"Template has no folder {subdir}")
        src = os.path.join(tmp_dir, subdir)
        # A real folder inside the clone, not a link out of it
        inside = os.path.realpath(src).startswith(
            os.path.realpath(tmp_dir) + os.sep
        )
        if not os.path.isdir(src) or os.path.islink(src) or not inside:
            raise HTTPException(404, f"Template has no folder {subdir}")
        # Links are left out, since copying one would bring in whatever it
        # points to on this server
        shutil.copytree(src, dest, dirs_exist_ok=True, ignore=get_links)
        return str(template_repo.head.commit.hexsha)


def _commit_new_project(session: Session) -> None:
    """Commit a new project, as a 409 if another request added one with its
    name or folder first.
    """
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            409, "A project with this name or folder was just added"
        )


@router.post("/projects")
def post_project(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_in: ProjectPost,
) -> ProjectPublic:
    """Create new project."""
    # Project owners must have a linked GitHub account until git hosting is
    # decoupled from GitHub. GitHub-less users can still collaborate.
    if current_user.account.github_name is None:
        raise HTTPException(
            403,
            "A linked GitHub account is required to create or own projects.",
        )
    project_in.name = project_in.name.lower()
    if SUBPROJECT_SEP in project_in.name:
        raise HTTPException(
            400,
            f"Project names can't contain '{SUBPROJECT_SEP}'",
        )
    # Starting from Overleaf, the title is in the paper already, so asking
    # for it again is asking the user to copy it across.
    if not project_in.title and project_in.overleaf_project_url:
        overleaf_id = project_in.overleaf_project_url.rstrip("/").split("/")[
            -1
        ]
        project_in.title = read_overleaf_title(
            user=current_user, session=session, overleaf_project_id=overleaf_id
        )
        if not project_in.title:
            raise HTTPException(
                400,
                "Could not read a title from that Overleaf project; please "
                "give one",
            )
    if not project_in.title:
        raise HTTPException(400, "A title is required")
    if project_in.git_repo_exists and project_in.git_repo_url is None:
        raise HTTPException(
            400, "Git repo URL must be specified if Git repo exists"
        )
    if project_in.git_repo_url is None:
        project_in.git_repo_url = (
            f"https://github.com/{current_user.account.name}/{project_in.name}"
        )
    if project_in.empty_repo and project_in.template is not None:
        raise HTTPException(
            400, "A project from a template can't have an empty repo"
        )
    # First check if template even exists, if specified
    template_project: Project | None = None
    template_git_repo_url: str | None = None
    template_subdir: str | None = None
    if project_in.template is not None:
        (
            template_project,
            template_git_repo_url,
            template_subdir,
        ) = _resolve_project_template(
            session=session,
            current_user=current_user,
            template=project_in.template,
        )
    # Validate the git repo URL is an https github.com repo, to prevent SSRF
    # and so it's safe to render as a link
    parsed_git_url = urlparse(project_in.git_repo_url)
    is_github = parsed_git_url.netloc.lower() in (
        "github.com",
        "www.github.com",
    )
    if parsed_git_url.scheme != "https" or not is_github:
        raise HTTPException(400, "Git repo URL must be on https://github.com")
    # Detect owner and repo name from Git repo URL
    # TODO: This should be generalized to not depend on GitHub?
    repo_match = re.fullmatch(
        r"/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?",
        parsed_git_url.path,
    )
    if repo_match is None or parsed_git_url.query or parsed_git_url.fragment:
        raise HTTPException(
            400, "Git repo URL must be https://github.com/<owner>/<repo>"
        )
    owner_name, repo_name = repo_match.groups()
    project_in.git_repo_url = f"https://github.com/{owner_name}/{repo_name}"
    try:
        project_in.path = app.projects.normalize_project_path(project_in.path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    # Creating one means scaffolding a calkit.yaml and DVC config, which
    # only know how to go at the repo root
    if project_in.path is not None and not project_in.git_repo_exists:
        raise HTTPException(
            400, "A project in a repo subfolder must be in an existing repo"
        )
    # Validate that the owner is either the current user or an org they belong
    # to before retrieving their GitHub token
    # This prevents users from using their token to make API calls for repos
    # they don't own
    is_user_org = False
    if owner_name != current_user.github_username:
        # Check if it's an org the user belongs to
        for membership in current_user.org_memberships:
            if (
                membership.org.account.github_name.lower()
                == owner_name.lower()
            ) and membership.role_name in ["owner", "admin", "write"]:
                is_user_org = True
                break
        # Adding an existing repo can instead rest on managing that repo on
        # GitHub, which is checked once it's fetched below
        if not is_user_org and not project_in.git_repo_exists:
            raise HTTPException(
                403,
                "Can only create projects for yourself or organizations you "
                "belong to",
            )
    # Check if this user has exceeded their private projects limit if this one
    # is private
    if not project_in.git_repo_exists and not project_in.is_public:
        logger.info(f"Checking private project count for {owner_name}")
        # is_user_org is the answer already worked out above, from the
        # GitHub username. Re-deriving it from the Calkit account name would
        # be wrong for anyone whose two names differ -- which is everyone
        # who linked GitHub to an account created some other way, since
        # linking deliberately leaves the account name alone. For them this
        # took the org branch and failed with "Could not fetch org from
        # GitHub" while creating a project for themselves.
        if not is_user_org:
            # Count private projects for user
            account_id = current_user.account.id
            subscription = current_user.subscription
        else:
            # Count private projects for an org
            # First check if this org exists in Calkit
            org = orgs.get_org_by_github_name(
                session=session, github_name=owner_name
            )
            if org is None:
                logger.info(f"Org '{owner_name}' does not exist in DB")
                # Try to create the org
                post_org(
                    req=OrgPost(github_name=owner_name),
                    session=session,
                    current_user=current_user,
                )
                org = orgs.get_org_by_github_name(
                    session=session, github_name=owner_name
                )
            assert isinstance(org, Org)
            account_id = org.account.id
            subscription = org.subscription
            if subscription is None:
                logger.info(f"Org '{owner_name}' does not have a subscription")
                # Give the org a free subscription
                org.subscription = OrgSubscription(
                    plan_id=0,
                    n_users=1,
                    price=0.0,
                    period_months=1,
                    subscriber_user_id=current_user.id,
                    org_id=org.id,
                )
                session.add(org.subscription)
                session.commit()
                session.refresh(org.subscription)
                subscription = org.subscription
        count_query = (
            select(func.count())
            .select_from(Project)
            .where(
                and_(
                    not_(Project.is_public),
                    Project.owner_account_id == account_id,
                )
            )
        )
        count = session.exec(count_query).one()
        limit = subscription.private_projects_limit  # type: ignore
        logger.info(f"{owner_name} has {count}/{limit} private projects")
        if limit is not None and count >= limit:
            raise HTTPException(400, "Private projects limit exceeded")
    # Check if this user already owns this repo on GitHub
    token = users.get_github_token(session=session, user=current_user)
    headers = {"Authorization": f"Bearer {token}"}
    repo_html_url = f"https://github.com/{owner_name}/{repo_name}"
    repo_api_url = f"https://api.github.com/repos/{owner_name}/{repo_name}"
    resp = requests.get(repo_api_url, headers=headers)
    # A project in a folder goes by the name in its own calkit.yaml, which is
    # how the CLI addresses it, over a form's guess from the folder or repo;
    # one not pushed yet, or sent another name, keeps the name it's sent,
    # e.g., from the CLI, which read it locally
    guesses = {
        posixpath.basename(project_in.path or "").lower(),
        repo_name.lower().removesuffix(".git"),
    }
    named_in = None
    if (
        project_in.path is not None
        and resp.status_code == 200
        and project_in.name in guesses
    ):
        try:
            ck_resp = requests.get(
                f"{repo_api_url}/contents/{project_in.path}/calkit.yaml",
                headers=headers | {"Accept": "application/vnd.github.raw"},
                timeout=15,
            )
            folder_ck_info = (
                load_yaml_fast(ck_resp.text)
                if ck_resp.status_code == 200
                else None
            )
        except Exception as e:
            logger.info(f"Can't read {project_in.path}/calkit.yaml: {e}")
            folder_ck_info = None
        if isinstance(folder_ck_info, dict):
            folder_name = folder_ck_info.get("name")
            if isinstance(folder_name, str) and len(folder_name.strip()) >= 3:
                named_in = f"{project_in.path}/calkit.yaml"
                project_in.name = folder_name.strip().lower()
                if SUBPROJECT_SEP in project_in.name:
                    raise HTTPException(
                        400,
                        f"Name in {named_in} can't contain '{SUBPROJECT_SEP}'",
                    )
                if len(project_in.name) > 255:
                    raise HTTPException(400, f"Name in {named_in} is too long")
    # A repo can hold several projects, e.g., examples in subfolders, but
    # each folder only one
    occupied = any(
        p.path == project_in.path
        for p in app.projects.get_repo_projects(session, repo_html_url)
    )
    if occupied:
        logger.info("Git repo folder is already occupied by another project")
        where = f"'{project_in.path}'" if project_in.path else "the repo root"
        raise HTTPException(409, f"A project already exists at {where}")
    # A name is in the project's URL, so its owner can use it only once
    if is_user_org:
        name_org = orgs.get_org_by_github_name(
            session=session, github_name=owner_name
        )
        name_account_id = name_org.account.id if name_org else None
    else:
        name_account_id = current_user.account.id
    if (
        name_account_id is not None
        and session.exec(
            select(Project).where(
                Project.owner_account_id == name_account_id,
                Project.name == project_in.name,
            )
        ).first()
    ):
        raise HTTPException(
            409,
            f"Name '{project_in.name}' is already used by another project"
            + (f"; rename it in {named_in}" if named_in else ""),
        )
    elif resp.status_code == 404:
        if project_in.git_repo_exists:
            raise HTTPException(404, "GitHub repo not found")
        # If not owned, create it
        logger.info(f"Creating GitHub repo for {owner_name}: {repo_name}")
        body = {
            "name": repo_name,
            "description": project_in.description,
            "homepage": (
                f"{settings.frontend_host}/{owner_name}/{project_in.name}"
            ),
            "private": not project_in.is_public,
            "has_discussions": True,
            "has_issues": True,
            "has_wiki": True,
        }
        # If creating from a template repo, we want it to be empty
        if project_in.template is None and not project_in.empty_repo:
            body["gitignore_template"] = "Python"
        if is_user_org:
            post_url = f"https://api.github.com/orgs/{owner_name}/repos"
        else:
            post_url = "https://api.github.com/user/repos"
        resp = requests.post(post_url, json=body, headers=headers)
        if not resp.status_code == 201:
            not_installed_message = (
                "Calkit GitHub App not enabled for this account or repo."
            )
            logger.warning(f"Failed to create: {resp.json()}")
            try:
                message = resp.json()["errors"][0]["message"].capitalize()
                # One the app couldn't see a moment ago, so it has no
                # access to it
                if message.lower().startswith("name already exists"):
                    message = (
                        f"GitHub repo '{owner_name}/{repo_name}' exists, "
                        "but Calkit GitHub App not enabled for it. "
                        "Give the app access to it, or select another name."
                    )
            except Exception:
                try:
                    message = resp.json()["message"]
                    if message.lower().startswith("resource not accessible"):
                        message = not_installed_message
                except Exception:
                    message = "Failed to create GitHub repo"
            raise HTTPException(resp.status_code, message)
        resp_json = resp.json()
        logger.info(f"Created GitHub repo with URL: {resp_json['html_url']}")
        # If this is an org, we need to get it's account ID
        if is_user_org:
            owner_org = orgs.get_org_by_github_name(
                session=session, github_name=owner_name
            )
            if owner_org is None:
                raise HTTPException(400, "Org not found")
            owner_account_id = owner_org.account.id
        else:
            owner_account_id = current_user.account.id
        add_info = {
            "owner_account_id": owner_account_id,
            "github_repo_id": resp_json.get("id"),
        }
        if template_project is not None:
            # Only a template hosted here can be a parent: the column is a
            # foreign key into this hub's projects.
            add_info["derived_from_project_id"] = template_project.id
        project = Project.model_validate(project_in, update=add_info)
        logger.info("Adding project to database")
        session.add(project)
        _commit_new_project(session)
        session.refresh(project)
        # The client pushes its own history, which already has everything
        # the scaffold below would write
        if project_in.empty_repo:
            return project
        try:
            # Clone the repo and set up the Calkit DVC remote
            repo = get_repo(
                project=project,
                session=session,
                user=current_user,
                fresh=True,
            )
            if project_in.template is not None and template_subdir:
                # Only a folder of its repo, so its files are copied, and
                # its history, which is the whole repo's, is left
                template_git_rev = _copy_template_dir(
                    str(template_git_repo_url),
                    template_subdir,
                    str(repo.working_dir),
                )
                _clear_template_pipeline_outputs(str(repo.working_dir))
                repo.git.add("-A")
                repo.git.commit(
                    ["-m", f"Start from template {project_in.template}"]
                )
            # If we have a template, set as upstream and pull from it
            elif project_in.template is not None:
                repo.git.remote(["add", "upstream", template_git_repo_url])
                repo.git.pull(["upstream", repo.active_branch.name])
                # Read off the remote-tracking ref while it is still here.
                # This is the revision the project was taken from, and it
                # costs nothing; cloning the template again to ask it was a
                # second full clone of a repo we just pulled.
                template_git_rev = repo.git.rev_parse(
                    f"upstream/{repo.active_branch.name}"
                )
                # Remove upstream remote so we don't have any confusion later
                repo.git.remote(["remove", "upstream"])
                # A new project hasn't run anything yet, and dvc.lock is how
                # that is known -- it records what the pipeline produced and
                # from what. Inheriting the template's would say this
                # project's results already exist, which is the one thing
                # someone starting from a template still has to do.
                _clear_template_pipeline_outputs(str(repo.working_dir))
                if not project_in.keep_template_history:
                    # The template's commits are its history, not this
                    # project's. Start from one commit holding its tree;
                    # `derived_from` in calkit.yaml records where it came
                    # from and at which revision.
                    branch = repo.active_branch.name
                    repo.git.checkout("--orphan", "calkit-fresh-start")
                    repo.git.add("-A")
                    repo.git.commit(
                        ["-m", f"Start from template {project_in.template}"]
                    )
                    repo.git.branch("-D", branch)
                    repo.git.branch("-m", branch)
            # Add a calkit.yaml file
            # First existing info, which is empty unless we're using a template
            ck_info = calkit.load_calkit_info(wdir=repo.working_dir)  # type: ignore
            # A template's questions are kept, as 'calkit new project' keeps
            # them: an example's question and the stages that answer it are
            # the working example, and the new project reproduces the answer
            ck_info |= {
                "owner": owner_name,
                "name": project.address,
                "title": project.title,
                "description": project.description,
                # The hub this project belongs to; makes bare ck:// paths
                # resolvable against a known instance
                "hub": settings.frontend_host,
                "git_repo_url": project.git_repo_url,
            }
            if project_in.template is not None:
                ck_info["derived_from"] = dict(
                    project=project_in.template,
                    git_repo_url=template_git_repo_url,
                    git_rev=template_git_rev,
                )
            ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
            repo.git.add("calkit.yaml")
            if project_in.template is None:
                # Create devcontainer spec from the one bundled with Calkit
                dc_dir = os.path.join(repo.working_dir, ".devcontainer")
                os.makedirs(dc_dir, exist_ok=True)
                dc_fpath = os.path.join(dc_dir, "devcontainer.json")
                with open(dc_fpath, "w", encoding="utf-8") as f:
                    f.write(
                        calkit.resources.make_devcontainer_spec(
                            ck_info, wdir=repo.working_dir
                        )
                    )
                repo.git.add(".devcontainer")
            # Create the README, or for a template's, which is its
            # instructions, and may be its pipeline, give it the project's
            # title and description
            readme_fpath = os.path.join(repo.working_dir, "README.md")
            if project_in.template is not None and os.path.isfile(
                readme_fpath
            ):
                logger.info("Updating README.md")
                with open(readme_fpath, encoding="utf-8") as f:
                    txt = calkit.update_readme_content(
                        f.read(),
                        project_title=project_in.title,
                        project_description=project_in.description,
                    )
            else:
                logger.info("Creating README.md")
                txt = f"# {project_in.title}\n\n"
                if project_in.description is not None:
                    txt += f"\n{project_in.description}\n"
            with open(readme_fpath, "w", encoding="utf-8") as f:
                f.write(txt)
            repo.git.add("README.md")
            # Setup the DVC remote
            logger.info("Running DVC init")
            run_dvc_command(
                ["init", "--force", "-q"],
                wdir=str(repo.working_dir),
                check=True,
            )
            logger.info("Enabling DVC autostage")
            run_dvc_command(
                ["config", "core.autostage", "true"],
                wdir=str(repo.working_dir),
                check=True,
            )
            logger.info("Setting up default DVC remote")
            calkit.dvc.configure_remote(
                wdir=str(repo.working_dir), use_ck=True
            )
            repo.git.add(".dvc")
            if project_in.template is not None:
                commit_msg = f"Create new project from {project_in.template}"
            else:
                commit_msg = "Create README.md, DVC config, and calkit.yaml"
            repo.git.commit(["-m", commit_msg])
            push_and_expire(project, repo)
            seed_shared_read_clone(project, repo)
        except Exception as e:
            # The project row is already committed, and it would block a retry
            # since a Git repo can only back one project, so remove it and let
            # the user try again with the repo that was created on GitHub.
            logger.exception(f"Failed to set up repo for new project: {e}")
            session.rollback()
            session.delete(project)
            session.commit()
            if isinstance(e, (HTTPException, GitCommandError)):
                raise
            raise HTTPException(
                500,
                (
                    "Failed to set up the project repo. The GitHub repo was "
                    "created, so try creating the project again as an "
                    "existing repo."
                ),
            )
    # Repo exists on GitHub
    elif resp.status_code == 200:
        logger.info(f"Repo exists on GitHub as {owner_name}/{repo_name}")
        if not project_in.git_repo_exists:
            raise HTTPException(400, "GitHub repo already exists")
        if project_in.template is not None:
            raise HTTPException(
                400, "Templates can only be used with new repos"
            )
        repo = resp.json()
        github_access: str | None = None
        if owner_name != current_user.github_username:
            # This is either an org repo, or someone else's that we shouldn't
            # be able to import
            if repo["owner"]["type"] != "Organization":
                raise HTTPException(400, "Non-user repos must be from an org")
            org = orgs.get_org_by_github_name(
                session=session, github_name=owner_name
            )
            role = None
            for membership in current_user.org_memberships:
                if org is not None and membership.org_id == org.id:
                    role = membership.role_name
            # A collaborator outside the org can be the one working in the
            # repo, and adding it writes nothing they couldn't push themselves
            permissions = repo.get("permissions") or {}
            if role not in ["owner", "admin"] and not permissions.get("push"):
                logger.info("User can't write to this org or repo")
                raise HTTPException(
                    403,
                    (
                        "Must be an owner or admin of an org, or have write "
                        "access to the repo, to create projects for it"
                    ),
                )
            if role not in ["owner", "admin"]:
                github_access = (
                    "admin" if permissions.get("admin") else "write"
                )
            if org is None:
                # An org named for one of the hub's pages can't have an account
                if owner_name.lower() in INVALID_ACCOUNT_NAMES:
                    raise HTTPException(422, "Invalid account name")
                # The app installed on the repo stands in for an org owner's
                # approval; the org has no members here until one claims it
                install_resp = requests.get(
                    f"{repo_api_url}/installation",
                    headers={
                        "Authorization": (
                            f"Bearer {github.create_app_token()}"
                        ),
                        "Accept": "application/vnd.github+json",
                    },
                    timeout=15,
                )
                if install_resp.status_code == 404:
                    raise HTTPException(
                        400,
                        "The Calkit GitHub App is not installed for this "
                        "repo; ask an owner of the org to install it by "
                        "visiting "
                        "https://github.com/apps/calkit/installations/"
                        "select_target",
                    )
                if install_resp.status_code != 200:
                    logger.warning(
                        "Could not look up the app installation for "
                        f"{owner_name}/{repo_name}: "
                        f"{install_resp.status_code}"
                    )
                    raise HTTPException(
                        502,
                        "Could not verify the GitHub App installation; "
                        "try again",
                    )
                logger.info(f"Adding org '{owner_name}' with no members")
                github_name = repo["owner"]["login"]
                org = Org(
                    account=Account(
                        name=github_name.lower(),
                        display_name=github_name,
                        github_name=github_name,
                        github_id=repo["owner"].get("id"),
                    ),
                    subscription=OrgSubscription(
                        plan_id=0,
                        n_users=1,
                        price=0.0,
                        period_months=1,
                        subscriber_user_id=current_user.id,
                    ),
                )
                session.add(org)
                session.commit()
                session.refresh(org)
            if org.subscription is None:
                logger.info(f"Org '{owner_name}' does not have a subscription")
                # Give the org a free subscription
                org.subscription = OrgSubscription(
                    plan_id=0,
                    n_users=1,
                    price=0.0,
                    period_months=1,
                    subscriber_user_id=current_user.id,
                    org_id=org.id,
                )
                session.add(org.subscription)
                session.commit()
                session.refresh(org.subscription)
            owner_account_id = org.account.id
        else:
            owner_account_id = current_user.account.id
        # A folder's calkit.yaml isn't checked for on GitHub: connecting
        # from the CLI comes before it's pushed to the default branch, and
        # the project's pages read it from the repo whenever it's there. But
        # what's there already has to be a folder, not, e.g., a symlink.
        if project_in.path:
            try:
                contents = requests.get(
                    f"{repo_api_url}/contents/{project_in.path}",
                    headers=headers,
                    timeout=15,
                )
            except requests.RequestException:
                contents = None
            if (
                contents is not None
                and contents.status_code == 200
                and not isinstance(contents.json(), list)
            ):
                raise HTTPException(
                    400, f"'{project_in.path}' isn't a folder in the repo"
                )
        # Make public visibility match that on GitHub
        project_in.is_public = not repo.get("private", True)
        # The project's calkit.yaml is the source of truth for what it's
        # called, over the form, which only guesses from the repo
        ck_yaml_path = (
            f"{project_in.path}/calkit.yaml"
            if project_in.path
            else "calkit.yaml"
        )
        try:
            ck_resp = requests.get(
                f"{repo_api_url}/contents/{ck_yaml_path}",
                headers={**headers, "Accept": "application/vnd.github.raw"},
                timeout=15,
            )
            ck_info = (
                load_yaml_fast(ck_resp.text)
                if ck_resp.status_code == 200
                else None
            )
        except Exception as e:
            logger.info(f"Can't read {ck_yaml_path} from GitHub: {e}")
            ck_info = None
        if isinstance(ck_info, dict):
            if isinstance(ck_info.get("title"), str) and ck_info["title"]:
                project_in.title = ck_info["title"]
            if isinstance(ck_info.get("description"), str):
                project_in.description = ck_info["description"] or None
        if not project_in.description:
            project_in.description = repo.get("description", None)
        # The owner's submodule nested under one of its projects, on the hub
        # only as part of that, becomes this project, keeping its data, if
        # whoever adds it runs that project, whose discussion it takes. One
        # nested under another owner's stays theirs.
        repo_key = github.parse_github_repo(project_in.git_repo_url)
        nested = (
            [
                p
                for p in session.exec(
                    select(Project)
                    .where(Project.owner_account_id == owner_account_id)
                    .where(col(Project.superproject_id).is_not(None))
                    .where(col(Project.path).is_(None))
                ).all()
                if github.parse_github_repo(p.git_repo_url) == repo_key
            ]
            if project_in.path is None
            else []
        )
        if len(nested) == 1:
            try:
                app.projects.get_project(
                    session=session,
                    owner_name=nested[0].root.owner_account_name,
                    project_name=nested[0].root.address,
                    current_user=current_user,
                    min_access_level="admin",
                )
            except HTTPException:
                nested = []
        if len(nested) == 1:
            project = nested[0]
            project.name = project_in.name
            project.subproject_name = None
            project.superproject_id = None
            project.title = project_in.title
            project.description = project_in.description
            project.is_public = project_in.is_public
            project.github_repo_id = repo.get("id")
            # Access worked out for it as a submodule, which it isn't now
            for access in session.exec(
                select(UserProjectAccess).where(
                    UserProjectAccess.project_id == project.id
                )
            ).all():
                session.delete(access)
        else:
            project = Project.model_validate(
                project_in,
                update={
                    "owner_account_id": owner_account_id,
                    "github_repo_id": repo.get("id"),
                },
            )
        logger.info("Adding project to database")
        session.add(project)
        _commit_new_project(session)
        session.refresh(project)
        # Recorded up front so a collaborator outside the org sees it listed
        if github_access is not None:
            session.add(
                UserProjectAccess(
                    project_id=project.id,
                    user_id=current_user.id,
                    github_access=github_access,
                )
            )
            session.commit()
        app.projects.scan_superprojects(session, project, headers)
    return project  # type: ignore


def _clear_template_pipeline_outputs(repo_dir: str) -> list[str]:
    """Strip a template's results out of a project just started from it.

    ``dvc.lock`` is the record of what the pipeline produced and from
    what, so a project carrying the template's says the work has already
    been done here. Running the pipeline is the one step starting from a
    template doesn't do for you, and the setup checklist reads this to
    know whether it has happened.

    The outputs the lock names go with it. Leaving them would show the
    template's figures and paper as though this project had made them,
    and the first run would overwrite them anyway. Only files actually
    in the tree are affected: a DVC-tracked output isn't in the clone to
    begin with. Returns what was removed.
    """
    lock_path = os.path.join(repo_dir, "dvc.lock")
    if not os.path.isfile(lock_path):
        return []
    removed: list[str] = []
    try:
        with open(lock_path) as f:
            lock = load_yaml_fast(f.read()) or {}
    except Exception as e:
        logger.warning(f"Could not read the template's dvc.lock: {e}")
        lock = {}
    for stage in (lock.get("stages") or {}).values():
        if not isinstance(stage, dict):
            continue
        for out in stage.get("outs") or []:
            out_path = out.get("path") if isinstance(out, dict) else None
            if not out_path:
                continue
            abs_path = _abs_path_within(repo_dir, str(out_path))
            if os.path.isdir(abs_path):
                shutil.rmtree(abs_path, ignore_errors=True)
                removed.append(str(out_path))
            elif os.path.isfile(abs_path):
                os.remove(abs_path)
                removed.append(str(out_path))
    os.remove(lock_path)
    removed.append("dvc.lock")
    logger.info(f"Cleared the template's pipeline outputs: {removed}")
    return removed


class SubprojectPublic(BaseModel):
    """A project's subproject, nested under it or a project of its own."""

    # Its folder from the top of its superproject's repo
    path: str | None = None
    # Its own name, without its superproject's
    name: str
    title: str
    description: str | None = None
    # As "owner/name", the name on the hub, which a nested one's page is at
    project: str
    # Whether it's nested under the superproject, rather than its own
    nested: bool


class ProjectOptionalExtended(ProjectPublic):
    calkit_info_keys: list[str] | None = None
    readme_content: str | None = None
    # As "owner/name", from the superproject's calkit.yaml; a project that
    # only shares a repo with others has neither
    superproject: str | None = None
    subprojects: list[SubprojectPublic] | None = None
    # As "owner/name", the project at the root of the repo this one is in a
    # folder of, if it's on the hub
    repo_project: str | None = None
    # Has access for more than it being public
    current_user_is_member: bool = False
    # Folders of the repo it was in before, so a checkout from before it was
    # moved is known to be it
    former_paths: list[str] = []


@router.get("/projects/{owner_name}/{project_name}")
def get_project(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    get_extended_info: bool = False,
    ref: str | None = None,
) -> ProjectOptionalExtended:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    resp = ProjectOptionalExtended.model_validate(project)
    resp.current_user_is_member = app.projects.user_is_member(
        session=session, project=project, user=current_user
    )
    resp.former_paths = sorted(
        {x.path for x in project.former_locations if x.path != project.path}
    )
    # Get some more information about the project, e.g., its status, what
    # attributes are defined in calkit.yaml, its README content, questions,
    # etc., so we don't need to make other calls for these?
    if get_extended_info:
        logger.info(f"Getting extended info for {owner_name}/{project_name}")
        repo = get_repo(
            project=project,
            user=current_user,
            session=session,
            ttl=DEFAULT_REPO_TTL,
            ref=ref,
            read_only=True,
        )
        # Read at the requested ref. get_repo only fetches a ref, it does
        # not check it out, so get_ck_info_from_repo (working tree) would
        # report the default branch's calkit.yaml keys instead.
        # Only the key names are wanted, so this takes the C loader rather
        # than ruamel's round-trip parser: on a large calkit.yaml that is
        # the difference between a few milliseconds and a quarter of a
        # second, and this request is what the whole project page waits on.
        ck_info = app.projects.get_ck_info_for_ref(
            project=project,
            repo=repo,
            ref=ref,
        )
        resp.calkit_info_keys = list(ck_info.keys())

        def get_readable_name(other: Project | None) -> str | None:
            # Named only to someone who can open it
            if other is None:
                return None
            try:
                app.projects.get_project(
                    session=session,
                    owner_name=other.owner_account_name,
                    project_name=other.address,
                    current_user=current_user,
                    min_access_level="read",
                )
            except HTTPException:
                return None
            return f"{other.owner_account_name}/{other.address}"

        if project.superproject is not None:
            resp.superproject = get_readable_name(project.superproject)
        if project.path is not None:
            resp.repo_project = get_readable_name(
                next(
                    (
                        p
                        for p in app.projects.get_repo_projects(
                            session, project.git_repo_url
                        )
                        if p.path is None
                    ),
                    None,
                )
            )
        # Nested ones first, then submodules that are projects of their own
        sha = repo.commit(ref).hexsha if ref else repo.head.commit.hexsha
        submodule_urls = app.projects.get_submodule_urls(repo, sha)
        # A nested submodule's row has no folder, being its own repo's root
        submodule_folders = {
            github.parse_github_repo(url): full
            for full, url in submodule_urls.items()
        }
        subprojects: list[SubprojectPublic] = []
        for other in session.exec(
            select(Project).where(Project.superproject_id == project.id)
        ).all():
            name = get_readable_name(other)
            if name is None or other.subproject_name is None:
                continue
            subprojects.append(
                SubprojectPublic(
                    path=(
                        other.path
                        if other.path is not None
                        else submodule_folders.get(
                            github.parse_github_repo(other.git_repo_url)
                        )
                    ),
                    name=other.subproject_name,
                    title=other.title,
                    description=other.description,
                    project=name,
                    nested=True,
                )
            )
        nested_folders = {sub.path for sub in subprojects}
        for folder, other in app.projects.get_submodule_subprojects(
            session, project, ck_info, submodule_urls
        ):
            # One nested before its repo was added to the hub is shown
            # instead, until it's deleted
            name = get_readable_name(other)
            if name is None or folder in nested_folders:
                continue
            subprojects.append(
                SubprojectPublic(
                    path=folder,
                    name=other.address,
                    title=other.title,
                    description=other.description,
                    project=name,
                    nested=False,
                )
            )
        resp.subprojects = sorted(
            subprojects, key=lambda sub: (not sub.nested, sub.path or "")
        )
        # Read status if present
        status_fpath = os.path.join(
            get_project_dir(repo, project.path), ".calkit", "status.csv"
        )
        if os.path.isfile(status_fpath):
            logger.info("Reading latest status")
            last_line = app.read_last_line_from_csv(status_fpath)
            if len(last_line) >= 3:
                # Insert status into database so it can be searched on
                logger.info("Updating status in database")
                updated = last_line[0]
                status = last_line[1]
                message = last_line[2]
                project.status = status
                project.status_updated = updated
                project.status_message = message
                session.commit()
                # TODO: Detect the Git email used to create the status?
    return resp


class ProjectPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    is_public: bool | None = None
    # Whether making it public lets anyone with their links view its Google
    # files too, whose speaker notes and skipped slides an export leaves out
    share_google_files: bool = False
    # Whether anyone who can read it and signs in with GitHub can comment or
    # suggest changes without being asked
    public_collab: Literal["off", "comment", "suggest"] | None = None


@router.patch("/projects/{owner_name}/{project_name}")
def patch_project(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    req: ProjectPatch,
) -> ProjectPublic:
    def restore_bucket_visibility(is_public: bool) -> None:
        try:
            app.storage.set_project_bucket_visibility(
                session, project, is_public
            )
        except Exception:
            logger.exception("Failed to change bucket visibility back")

    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    # calkit.yaml is the source of truth, so a new title or description is
    # committed there and pushed before the database follows. Only fields
    # sent count, so making a project public doesn't clear its description.
    edits = {
        key: getattr(req, key)
        for key in ("title", "description")
        if key in req.model_fields_set
        and not (key == "title" and req.title is None)
    }
    # A repo is public or private as a whole, so its visibility is set from
    # the project at its root, and every project on it follows
    changes_visibility = (
        req.is_public is not None and req.is_public != project.is_public
    )
    # Google files left public when the project was made private
    still_public: list[str] = []
    if changes_visibility and (project.path or project.superproject_id):
        root = next(
            (
                p
                for p in app.projects.get_repo_projects(
                    session, project.git_repo_url
                )
                if p.path is None
            ),
            None,
        )
        where = (
            f"on {root.owner_account_name}/{root.address}"
            if root is not None
            else "on its repo"
        )
        raise HTTPException(
            409,
            "Visibility is set for the whole repo this project is in; "
            f"change it {where}",
        )
    if edits:
        repo = get_repo(
            project=project, user=current_user, session=session, ttl=None
        )
        project_dir = get_project_dir(repo, project.path)
        if not os.path.isdir(project_dir):
            raise HTTPException(404, "Project folder not found in its repo")
        ck_info = app.projects.get_ck_info_from_repo(
            repo=repo, path=project.path
        )
        # An empty description is the same as none
        changed = [
            key
            for key, value in edits.items()
            if (ck_info.get(key) or None) != (value or None)
        ]
        if changed:
            for key in changed:
                if edits[key]:
                    ck_info[key] = edits[key]
                else:
                    ck_info.pop(key, None)
            ck_path = PurePosixPath(project.path or ".", "calkit.yaml")
            ryaml.dump(ck_info, Path(project_dir, "calkit.yaml"))
            repo.git.add(str(ck_path))
            repo.git.commit(["-m", f"Update {' and '.join(changed)}"])
            try:
                push_and_expire(project, repo, in_folder=True)
            except GitCommandError as e:
                logger.info(
                    f"Push of {project.address}'s calkit.yaml refused: {e}"
                )
                try:
                    repo.git.reset(["--hard", "@{u}"])
                except GitCommandError:
                    pass
                raise HTTPException(
                    409,
                    "The repo refused the push, e.g., since the branch is "
                    "protected or you can't push to it; edit calkit.yaml in "
                    "the repo instead",
                )
        for key, value in edits.items():
            setattr(project, key, value)
    if req.is_public is not None and req.is_public != project.is_public:
        was_public = project.is_public
        # Buckets dedicated to the project follow its visibility, and go
        # first, so one that can't be reached stops GitHub changing too
        try:
            n_buckets = app.storage.set_project_bucket_visibility(
                session, project, req.is_public
            )
        except app.storage.UnreachableStorageError as e:
            raise HTTPException(
                409,
                f"Can't reach Hugging Face bucket {e.resource.bucket}; "
                "reconnect Hugging Face first",
            )
        except Exception:
            logger.exception(
                f"Failed to change bucket visibility for {owner_name}/"
                f"{project_name}"
            )
            # Some may have changed before the failure
            restore_bucket_visibility(was_public)
            raise HTTPException(
                502, "Failed to change Hugging Face bucket visibility"
            )
        visibility = "public" if req.is_public else "private"
        # Make call to GitHub API to change repo visibility
        try:
            gh_owner, gh_repo = project.git_repo_url.split("/")[-2:]
            url = f"https://api.github.com/repos/{gh_owner}/{gh_repo}"
            token = users.get_github_token(session=session, user=current_user)
            headers = {"Authorization": f"Bearer {token}"}
            resp = requests.patch(
                url,
                json={"visibility": visibility},
                headers=headers,
                timeout=30,
            )
            if resp.status_code != 200:
                logger.warning(
                    "Failed to change repo visibility for "
                    f"{owner_name}/{project_name}: {resp.text}"
                )
                raise HTTPException(
                    resp.status_code, "Failed to change GitHub repo visibility"
                )
        except Exception as e:
            restore_bucket_visibility(was_public)
            if isinstance(e, HTTPException):
                raise
            logger.exception("Failed to change GitHub repo visibility")
            raise HTTPException(502, "Failed to change GitHub repo visibility")
        project.is_public = req.is_public
        repo_projects = app.projects.get_repo_projects(
            session, project.git_repo_url
        )
        # Links to parts of it were made while anyone could read it, some
        # by writers, who can't let others into a private project, so they
        # stop until an admin restores them
        if not req.is_public:
            for link in session.exec(
                select(ProjectAccessLink).where(
                    col(ProjectAccessLink.project_id).in_(
                        [p.id for p in repo_projects]
                    ),
                    col(ProjectAccessLink.role_id).is_(None),
                    col(ProjectAccessLink.revoked).is_(False),
                )
            ).all():
                revoke_link(session, link)
            # GitHub may have said they could read only since anyone could,
            # so it's asked again
            for access in session.exec(
                select(UserProjectAccess).where(
                    col(UserProjectAccess.project_id).in_(
                        [p.id for p in repo_projects]
                    ),
                    col(UserProjectAccess.role_id).is_(None),
                    UserProjectAccess.github_access == "read",
                )
            ).all():
                session.delete(access)
        for other in repo_projects:
            if other.is_public != req.is_public:
                other.is_public = req.is_public
                session.add(other)
        # A submodule nested under one is public only if its repo is too,
        # and the projects whose visibility changed have their files changed
        visibility_changed = list(repo_projects)
        for sub in session.exec(
            select(Project)
            .where(
                col(Project.superproject_id).in_([p.id for p in repo_projects])
            )
            .where(col(Project.path).is_(None))
        ).all():
            sub.is_public = bool(
                req.is_public
                and sub.github_repo
                and github.repo_is_public(sub.github_repo)
            )
            session.add(sub)
            if sub.is_public == req.is_public:
                visibility_changed.append(sub)
        if req.share_google_files or not req.is_public:
            failed = app.projects.set_project_google_files_public(
                session=session,
                projects=visibility_changed,
                is_public=req.is_public,
            )
            # Failing to share only leaves them as they were, but failing to
            # stop sharing leaves a private project's files public
            if not req.is_public:
                still_public = failed
        mixpanel.user_changed_project_visibility(
            current_user,
            owner_name,
            project_name,
            is_public=req.is_public,
            n_buckets=n_buckets,
        )
    # Opening a private project to its readers is an admin's call
    if req.public_collab is not None:
        if not project.is_public and project.current_user_access not in (
            "admin",
            "owner",
        ):
            raise HTTPException(403, "Admin access required")
        if req.public_collab != project.public_collab:
            mixpanel.user_changed_public_collab(
                current_user, project, req.public_collab
            )
        project.public_collab = req.public_collab
    session.commit()
    session.refresh(project)
    _raise_for_google_files_left_shared(
        still_public,
        "The project is private, but anyone with the link can still view",
        "set General access to Restricted",
    )
    return ProjectPublic.model_validate(project)


@router.delete("/projects/{owner_name}/{project_name}")
def delete_project(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    delete_hub_storage: bool = False,
) -> Message:
    """Delete a project, and optionally its DVC objects in the hub's own
    storage. Connected storage, e.g., an HF bucket, is left alone.
    """
    # Not by an address it used to have, since whoever asks may mean a project
    # left there
    project = app.projects.find_project(
        session, owner_name, project_name, former=False
    )
    if project is None:
        raise HTTPException(404)
    # Whoever owns a subproject's top-level project owns it, even a submodule
    # whose repo GitHub won't let them write to, since deleting it only
    # removes the hub's view of that
    if not current_user.is_superuser:
        app.projects.get_project(
            session=session,
            owner_name=owner_name,
            project_name=project.root.address,
            current_user=current_user,
            min_access_level="owner",
        )
    if delete_hub_storage:
        _delete_project_objects(session, project, current_user)
    mixpanel.user_deleted_project(
        current_user,
        project.owner_account_name,
        project.address,
        delete_hub_storage=delete_hub_storage,
        n_external_storage=len(project.storage_history),
    )
    _delete_with_subprojects(session, project)
    return Message(message="success")


def _raise_for_google_files_left_shared(
    file_ids: list[str], done: str, advice: str
) -> None:
    """Say which Google files Calkit couldn't stop sharing, after ``done``,
    e.g., removing someone, and what to do about it in Google Drive.
    """
    if not file_ids:
        return
    urls = ", ".join(
        f"https://drive.google.com/file/d/{file_id}"
        for file_id in dict.fromkeys(file_ids)
    )
    raise HTTPException(
        502,
        f"{done} these Google files: {urls}. In Google Drive, open each "
        f"one's Share settings and {advice}.",
    )


def _delete_with_subprojects(session: Session, project: Project) -> None:
    """Delete a project and the subprojects nested under it, first taking
    back the access Calkit gave to their Google files.

    Nested ones are only reachable through their superproject, so leaving
    them would hide them from every listing while they kept their folders.
    Their data is the superproject's, so it goes, or stays, with it.
    """
    nested: list[Project] = []
    queue = [project]
    while queue:
        parent = queue.pop(0)
        for child in session.exec(
            select(Project).where(Project.superproject_id == parent.id)
        ).all():
            nested.append(child)
            queue.append(child)
    failed = app.projects.unlink_google_files(
        session=session,
        links=[link for p in [project, *nested] for link in p.google_files],
    )
    for child in reversed(nested):
        session.delete(child)
    session.delete(project)
    session.commit()
    _raise_for_google_files_left_shared(
        failed,
        "The project was deleted, but Calkit couldn't stop sharing",
        "remove whoever shouldn't have access",
    )


def _delete_project_objects(
    session: Session, project: Project, current_user: User
) -> None:
    if project.superproject_id is not None:
        # A subproject's objects are its superproject's, so they stay
        if project.path is not None:
            return
        # A submodule's are its own, so they're for those who can write to it
        if not current_user.is_superuser:
            app.projects.get_project(
                session=session,
                owner_name=project.owner_account_name,
                project_name=project.address,
                current_user=current_user,
                min_access_level="write",
            )
    # Before the project itself, so a failure leaves it to try again
    try:
        app.storage.delete_project_objects(session, project)
    except Exception:
        logger.exception(f"Failed to delete storage for {project.address}")
        raise HTTPException(502, "Failed to delete project storage")


@router.delete("/projects/{project_id}")
def delete_project_by_id(
    project_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    delete_hub_storage: bool = False,
) -> Message:
    """Delete a project, and optionally its DVC objects in the hub's own
    storage. Connected storage, e.g., an HF bucket, is left alone.
    """
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    # TODO: Check for collaborator access
    if project.owner != current_user and not current_user.is_superuser:
        raise HTTPException(403)
    if delete_hub_storage:
        _delete_project_objects(session, project, current_user)
    mixpanel.user_deleted_project(
        current_user,
        project.owner_account_name,
        project.address,
        delete_hub_storage=delete_hub_storage,
        n_external_storage=len(project.storage_history),
    )
    _delete_with_subprojects(session, project)
    return Message(message="success")


@router.get("/projects/{owner_name}/{project_name}/git/repo")
def get_project_git_repo(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> dict:
    token = users.get_github_token(session=session, user=current_user)
    project = get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
    )
    repo_name = project.git_repo_url.removeprefix("https://github.com/")
    resp = requests.get(
        f"https://api.github.com/repos/{repo_name}",
        headers={"Authorization": f"Bearer {token}"},
    )
    return resp.json()


class GitRemoteHead(BaseModel):
    branch: str
    sha: str | None


@router.get("/projects/{owner_name}/{project_name}/git/remote-head")
def get_project_git_remote_head(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    branch: str | None = None,
) -> GitRemoteHead:
    """Return origin's current HEAD commit SHA for a branch.

    Lets the LaTeX editor detect that someone else has pushed (concurrent
    editing) by polling, without pulling or resetting the working tree. Uses
    ``git ls-remote`` (a cheap live query) on the cached clone, reusing its auth.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    # Someone signed out only reads, e.g., to edit a public project's
    # documents before signing in to save
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=FULL_HISTORY_REPO_TTL,
        read_only=current_user is None,
    )
    # The shared read-only checkout may not have a branch out
    branch_name = branch or (
        repo.active_branch.name if current_user else get_default_branch(repo)
    )
    try:
        out = repo.git.ls_remote(["origin", branch_name])
    except GitCommandError:
        out = ""
    sha = out.split()[0].strip() if out.strip() else None
    return GitRemoteHead(branch=branch_name, sha=sha)


@router.get("/projects/{owner_name}/{project_name}/git/refs")
def search_project_refs(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    q: Optional[str] = Query(None, description="Search query for refs"),
) -> list[GitRef]:
    """Get git refs (branches, tags, commits) in a project.

    Parameters
    ----------
    owner_name:
        Owner of the project.
    project_name:
        Name of the project.
    q:
        Optional search query to filter refs by branch name, tag name,
        commit message, or author.

    Returns
    -------
    list[GitRef]
        List of matching GitRef objects with name, kind, message, author,
        timestamp.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    # The shared checkout is the one push notifications expire, so it's
    # the one that learns about new branches
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=FULL_HISTORY_REPO_TTL,
        read_only=True,
    )
    refs = search_refs(repo, query=q)
    return cast(list[GitRef], refs)


@router.get("/projects/{owner_name}/{project_name}/git/history")
def get_project_history(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    limit: int = Query(
        50, le=200, description="Max number of commits to return"
    ),
    offset: int = Query(0, description="Number of commits to skip"),
    ref: Optional[str] = Query(
        None, description="Branch, tag, or commit to read history from"
    ),
) -> list[dict]:
    """Get paginated git commit history for a project.

    Parameters
    ----------
    limit:
        Maximum number of commits to return.
    offset:
        Number of commits to skip from the newest commit.
    ref:
        Optional branch, tag, or commit to read history from.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=FULL_HISTORY_REPO_TTL,
        read_only=True,
    )
    history = get_commit_history(repo, max_count=limit + offset, ref=ref)
    return history[offset : offset + limit]


@router.get("/projects/{owner_name}/{project_name}/git/commits/{commit_hash}")
def get_project_commit(
    owner_name: str,
    project_name: str,
    commit_hash: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
) -> dict:
    """Get details for a specific commit including changed files.

    Parameters
    ----------
    commit_hash:
        Full or short commit hash to inspect.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=FULL_HISTORY_REPO_TTL,
    )
    try:
        commit = repo.commit(commit_hash)
    except Exception:
        raise HTTPException(404, "Commit not found")
    # Cap response size so a single giant commit (e.g., a large generated
    # file or a wide merge) can't balloon memory or the JSON payload.
    MAX_FILES = 500
    MAX_PATCH_BYTES = 100_000
    changed_files: list[dict] = []
    files_truncated = False
    if commit.parents:
        parent = commit.parents[0]
        diff = parent.diff(commit, create_patch=True)
        for d in diff:
            if len(changed_files) >= MAX_FILES:
                files_truncated = True
                break
            change_type = d.change_type  # A, D, M, R, etc.
            patch_bytes = d.diff if d.diff else b""
            if not isinstance(patch_bytes, bytes):
                patch_bytes = str(patch_bytes).encode(
                    "utf-8", errors="replace"
                )
            # Binary files: skip decoding the patch entirely.
            is_binary = b"\x00" in patch_bytes[:8192]
            patch_truncated = False
            if is_binary:
                patch = None
            else:
                if len(patch_bytes) > MAX_PATCH_BYTES:
                    patch_bytes = patch_bytes[:MAX_PATCH_BYTES]
                    patch_truncated = True
                patch = patch_bytes.decode("utf-8", errors="replace")
            if patch is None:
                insertions = None
                deletions = None
            else:
                insertions = sum(
                    1
                    for line in patch.splitlines()
                    if line.startswith("+") and not line.startswith("+++")
                )
                deletions = sum(
                    1
                    for line in patch.splitlines()
                    if line.startswith("-") and not line.startswith("---")
                )
            changed_files.append(
                {
                    "path": d.b_path or d.a_path,
                    "old_path": d.a_path if change_type == "R" else None,
                    "change_type": change_type,
                    "insertions": insertions,
                    "deletions": deletions,
                    "patch": patch,
                    "is_binary": is_binary,
                    "patch_truncated": patch_truncated,
                }
            )
    else:
        # Initial commit--list all files
        for item in commit.tree.traverse():
            if len(changed_files) >= MAX_FILES:
                files_truncated = True
                break
            if item.type == "blob":  # type: ignore[union-attr]
                changed_files.append(
                    {
                        "path": item.path,  # type: ignore[union-attr]
                        "old_path": None,
                        "change_type": "A",
                        "insertions": None,
                        "deletions": None,
                        "patch": None,
                        "is_binary": False,
                        "patch_truncated": False,
                    }
                )
    message = (
        commit.message
        if isinstance(commit.message, str)
        else bytes(commit.message).decode("utf-8", errors="replace")
    )
    return {
        "hash": commit.hexsha,
        "short_hash": commit.hexsha[:7],
        "message": message,
        "summary": message.split("\n")[0],
        "author": commit.author.name,
        "author_email": commit.author.email,
        "timestamp": commit.committed_datetime.isoformat(),
        "parent_hashes": [p.hexsha[:7] for p in commit.parents],
        "changed_files": changed_files,
        "files_truncated": files_truncated,
    }


@router.get("/projects/{owner_name}/{project_name}/git/file-history")
def get_project_file_history(
    owner_name: str,
    project_name: str,
    path: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    limit: int = Query(
        100, le=200, description="Max number of commits to return"
    ),
    storage: Optional[Literal["git", "dvc", "dvc-zip"]] = Query(
        None,
        description=(
            "Artifact storage class; when supplied, limits the lookup to "
            "relevant sources (e.g., skips the dvc.lock scan for git files)."
        ),
    ),
) -> list[dict]:
    """Get git commit history for a specific file path.

    Returns commits that touched the file directly, its DVC pointer (.dvc),
    or dvc.lock (for pipeline outputs), so DVC-tracked artifacts are covered.
    Pass ``storage`` when the caller knows the artifact's storage class so
    irrelevant lookups are skipped.
    """
    # Prevent path traversal
    if os.path.isabs(path):
        raise HTTPException(400, "Absolute paths are not allowed")
    if ".." in path.split(os.sep):
        raise HTTPException(400, "Path traversal is not allowed")
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=FULL_HISTORY_REPO_TTL,
        read_only=True,
    )
    return get_file_history(repo, path=path, max_count=limit, storage=storage)


class GitItem(BaseModel):
    name: str
    path: str
    sha: str
    size: int
    url: str
    html_url: str
    git_url: str
    download_url: str | None
    type: str


class GitItemWithContents(GitItem):
    encoding: str
    content: str


@router.get("/projects/{owner_name}/{project_name}/git/contents/{path:path}")
@router.get("/projects/{owner_name}/{project_name}/git/contents")
def get_project_git_contents(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    path: str | None = None,
    astype: Literal["", ".raw", ".html", ".object"] = "",
    ref: str | None = None,
) -> list[GitItem] | GitItemWithContents | str:
    app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    token = users.get_github_token(session=session, user=current_user)
    url = f"https://api.github.com/repos/{owner_name}/{project_name}/contents"
    if path is not None:
        url += "/" + path
    logger.info(f"Making request to: {url}")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": f"application/vnd.github{astype}+json",
    }
    params = {"ref": ref} if ref is not None else None
    resp = requests.get(url, headers=headers, params=params)
    logger.info(f"Response status code from GitHub: {resp.status_code}")
    if resp.status_code >= 400:
        logger.info(f"GitHub API call failed: {resp.text}")
        if astype in ["", ".object"]:
            raise HTTPException(resp.status_code, resp.json()["message"])
    if astype in ["", ".object"]:
        return resp.json()
    else:
        return resp.text


@router.get("/projects/{owner_name}/{project_name}/contents/{path:path}")
@router.get("/projects/{owner_name}/{project_name}/contents")
def get_project_contents(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    path: str | None = None,
    ttl: int | None = DEFAULT_REPO_TTL,
    ref: str | None = None,
) -> ContentsItem:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    # Get the repo
    # TODO: Stop using a TTL and rely on latest commit hash
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=ttl,
        ref=ref,
        read_only=True,
    )
    item = ContentsItem.model_validate(
        app.projects.get_contents_from_repo(
            project=project,
            repo=repo,
            path=path,
            ref=ref,
            current_user=current_user,
        )
    )
    # With no ref, contents come from the live checkout, which is HEAD
    item.commit_sha = resolve_commit_sha(repo, ref)
    return item


class DvcOutput(BaseModel):
    """A DVC-tracked output as it stands at one Git ref."""

    path: str
    name: str
    type: str = "file"
    size: int | None = None
    md5: str | None = None
    storage: str = "dvc"
    # Presigned, and specific to this ref's version of the artifact. None
    # when the object was never pushed to storage, or for a directory.
    url: str | None = None


@router.get("/projects/{owner_name}/{project_name}/dvc-outputs")
def get_project_dvc_outputs(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    ref: str | None = None,
    ttl: int | None = DEFAULT_REPO_TTL,
) -> list[DvcOutput]:
    """List every DVC-tracked output in the project at a given ref.

    The contents endpoint lists one directory at a time, and only
    presigns a URL when asked for a single path. Comparing two refs --
    a pull request against its base -- would mean walking the whole tree
    twice and then fetching each artifact individually, so the whole set
    comes back here at once, each with the URL of that ref's version.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=ttl,
        ref=ref,
    )
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    outs = app.projects.dvc_outputs_from_tree(project=project, tree=tree)
    zip_path_map = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=tree
    ).zip_path_map
    storage_locations = app.projects.get_storage_locations_for_project(project)
    resp = []
    for path, out in sorted(outs.items()):
        md5 = out.get("md5") or ""
        is_dir = out.get("type") == "dir" or md5.endswith(".dir")
        url = None
        if md5 and not is_dir:
            found = find_md5_object(
                owner_name=project.owner_account_name,
                project_name=project.address,
                md5=md5,
                storage_locations=storage_locations,
            )
            if found is not None:
                url = get_project_object_url(
                    found[0], found[1], fname=os.path.basename(path)
                )
        resp.append(
            DvcOutput(
                path=path,
                name=os.path.basename(path),
                type="dir" if is_dir else "file",
                size=out.get("size"),
                md5=md5 or None,
                storage="dvc-zip" if path in zip_path_map else "dvc",
                url=url,
            )
        )
    return resp


@router.get("/projects/{owner_name}/{project_name}/dvc-outputs/text-diff")
def get_project_dvc_output_text_diff(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    path: str,
    base: str,
    head: str,
    ttl: int | None = DEFAULT_REPO_TTL,
) -> pdftext.TextDiff:
    """Compare the words in a PDF output at two refs.

    Looking at two builds of a paper side by side answers "did the
    figures move" well and "did the wording change" badly. This reads the
    text out of both and diffs it, which the browser can't do without
    shipping a PDF parser.
    """
    if not path.lower().endswith(".pdf"):
        raise HTTPException(422, "Only PDFs can be compared as text")
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )

    def read(ref: str) -> tuple[str, bool]:
        repo = get_repo(
            project=project,
            user=current_user,
            session=session,
            ttl=ttl,
            ref=ref,
        )
        try:
            data = app.projects.read_project_file(
                project,
                app.projects.get_repo_tree_for_ref(
                    repo, ref, path=get_path_at_ref(project, repo, ref)
                ),
                path,
                pdftext.MAX_PDF_BYTES,
                session=session,
                current_user=current_user,
                dvc_only=True,
            )
        except HTTPException as e:
            raise HTTPException(e.status_code, f"{e.detail} at {ref}")
        try:
            return pdftext.extract_text(data)
        except Exception as e:
            logger.warning(f"Failed to read text from {path} at {ref}: {e}")
            raise HTTPException(422, f"Could not read the text of '{path}'")

    base_text, base_truncated = read(base)
    head_text, head_truncated = read(head)
    diff = pdftext.diff(
        base=base_text,
        head=head_text,
        path=path,
        base_ref=base,
        head_ref=head,
    )
    diff.truncated = base_truncated or head_truncated
    return diff


@router.get("/projects/{owner_name}/{project_name}/contents-paths")
def get_project_content_paths(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    ref: str | None = None,
    ttl: int | None = DEFAULT_REPO_TTL,
) -> list[str]:
    """Flat list of all selectable file paths in the project.

    Powers fuzzy path search (e.g., the release path picker) without walking the
    tree one directory at a time. Includes Git-tracked files and DVC-tracked
    outputs, preferring an output's real path over its ``.dvc`` pointer file.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=ttl,
        ref=ref,
        read_only=True,
    )
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    dvc_lock_outs = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=tree
    ).dvc_lock_outs
    dvc_files = {
        p for p, obj in dvc_lock_outs.items() if obj.get("type") != "dir"
    }
    paths = set(dvc_files)
    for f in repo.git.ls_files().split("\n"):
        if not f or f.startswith(".dvc/"):
            continue
        # Prefer a DVC output's real path over its tracked ``.dvc`` pointer.
        if f.endswith(".dvc") and f[:-4] in dvc_files:
            continue
        paths.add(f)
    return sorted(paths)


def _valid_file_size(content_length: int = Header(lt=1_000_000)):
    """Check content length header.

    From https://github.com/fastapi/fastapi/issues/362#issuecomment-584104025
    """
    return content_length


@router.put(
    "/projects/{owner_name}/{project_name}/contents/{path:path}",
    dependencies=[Depends(_valid_file_size)],
)
def put_project_contents(
    owner_name: str,
    project_name: str,
    path: str,
    file: Annotated[UploadFile, File()],
    session: SessionDep,
    current_user: CurrentUser,
    message: Annotated[str | None, Form()] = None,
) -> ContentsItem:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    locked_paths = [lock.path for lock in project.file_locks]
    if path in locked_paths:
        raise HTTPException(400, "Path is currently locked")
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # Relative to the project, as reads are, which may be a folder of the
    # repo
    project_dir = get_project_dir(repo, project.path)
    fpath = os.path.join(project_dir, path)
    if (
        not path.strip("/")
        or ".git" in path.split("/")
        or not _inside(project_dir, fpath)
        or _inside(os.path.join(str(repo.working_dir), ".git"), fpath)
        or os.path.isdir(fpath)
    ):
        raise HTTPException(400, "Path must name a file in the project")
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    with open(fpath, "wb") as f:
        f.write(file.file.read())
    repo.git.add(fpath)
    if repo.git.diff(["--staged", fpath]):
        commit_message = message or f"Upload {path} from web"
        repo.git.commit(["-m", commit_message])
        push_and_expire(project, repo, in_folder=True)
    else:
        raise HTTPException(
            400,
            (
                "File is either not different or ignored by Git "
                "and/or tracked in DVC"
            ),
        )
    return ContentsItem(
        name=os.path.basename(path),
        path=path,
        type="file",
        size=os.path.getsize(fpath),
        in_repo=True,
    )


class ContentPatch(BaseModel):
    kind: (
        Literal[
            "figure", "dataset", "publication", "environment", "references"
        ]
        | None
    )
    attrs: dict = {}


@router.patch("/projects/{owner_name}/{project_name}/contents/{path:path}")
def patch_project_contents(
    owner_name: str,
    project_name: str,
    path: str,
    req: ContentPatch,
    session: SessionDep,
    current_user: CurrentUser,
) -> dict | None:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    if "path" in req.attrs:
        raise HTTPException(501, "Object path change not supported")
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_fpath = os.path.join(repo.working_dir, "calkit.yaml")
    if os.path.isfile(ck_fpath):
        with open(ck_fpath) as f:
            ck_info = ryaml.load(f)
    else:
        ck_info = {}
    # See if this path exists in any category, in case we are going to change
    # its category
    current_category = None
    current_object = None
    current_index = None
    updated = False
    for category, objlist in ck_info.items():
        if not isinstance(objlist, list):
            continue
        for obj in objlist:
            # TODO: We need a better way to say which categories have objects
            # with paths
            if not isinstance(obj, dict):
                continue
            if obj["path"] == path:
                current_category = category
                current_category_singular = CATEGORIES_PLURAL_TO_SINGULAR[
                    current_category
                ]
                current_index = objlist.index(obj)
                # If we're not changing categories, we can update in place
                if req.kind == current_category_singular:
                    obj |= req.attrs
                    current_object = obj
                    updated = True
                else:
                    current_object = objlist.pop(current_index)
                break
    if not updated and req.kind is not None:
        if current_object is None:
            current_object = dict(path=path)
        current_object |= req.attrs
        target_category = CATEGORIES_SINGULAR_TO_PLURAL[req.kind]
        if target_category in ck_info:
            ck_info[target_category].append(current_object)
        else:
            ck_info[target_category] = [current_object]
    # Now it's time to write and commit
    ryaml.dump(ck_info, Path(ck_fpath))
    git_diff = repo.git.diff("calkit.yaml")
    if not git_diff:
        logger.info("No changes to calkit.yaml detected")
        return current_object
    logger.info("Adding and committing changes to calkit.yaml")
    repo.git.add("calkit.yaml")
    if req.kind is None:
        message = f"Remove {path} from {current_category}"
    elif updated:
        message = f"Update {current_category_singular} {path}"
    else:
        message = f"Add {path} to {target_category}"
    repo.git.commit(["-m", message])
    logger.info("Pushing Git repo")
    push_and_expire(project, repo, repo.branches[0].name)
    return current_object


def _resolve_result_value(
    project: Project,
    repo: git.Repo,
    ref: str | None,
    path: str,
    key: str,
    cache: dict[tuple[str | None, str], dict | None],
    current_user: User | None,
) -> str | None:
    """Read a result file and return the value at ``key`` as a string.

    Supports JSON, YAML and TOML result files and keys as
    ``calkit.questions.resolve_key`` reads them, e.g., ``metrics.mean``. ``cache`` memoizes parsed files across evidence
    items, keyed by ref as well as path: two evidence entries can cite one
    file at two refs, and they are not the same file.
    Returns None if the file or key cannot be resolved.
    """
    cache_key = (ref, path)
    if cache_key not in cache:
        data: dict | None = None
        try:
            item = app.projects.get_contents_from_repo(
                project=project,
                repo=repo,
                path=path,
                ref=ref,
                current_user=current_user,
            )
            if item.content is not None:
                text = base64.b64decode(item.content).decode("utf-8")
                lower = path.lower()
                if lower.endswith(".json"):
                    data = json.loads(text)
                elif lower.endswith((".yaml", ".yml")):
                    data = ryaml.load(text)
                elif lower.endswith(".toml"):
                    import tomllib

                    data = tomllib.loads(text)
        except Exception as e:
            logger.warning(f"Failed to read result {path} at {ref}: {e}")
        cache[cache_key] = data if isinstance(data, dict) else None
    data = cache[cache_key]
    if data is None:
        return None
    # The CLI's lookup, so a key it resolves resolves here too, e.g., one
    # containing dots or indexing a list
    try:
        value = calkit.questions.resolve_key(data, key)
    except KeyError:
        return None
    if isinstance(value, (dict, list)):
        return None
    return str(value)


def _evidence_values(
    project: Project,
    repo: git.Repo,
    ref: str | None,
    evidence_ck: list,
    cache: dict[tuple[str | None, str], dict | None],
    current_user: User | None,
) -> dict[str, Any]:
    """What a question's templates can refer to, keyed by evidence name.

    The same values the evidence cards show, in the types the result files
    hold them in rather than as strings, so a spec like ``{speedup:,.0f}``
    has a number to format. Named by the entry's ``name``, falling back to
    its ``key``, which is how calkit.questions names them too.
    """
    values: dict[str, Any] = {}
    for ev in evidence_ck:
        if not isinstance(ev, dict):
            continue
        keys = calkit.questions.named_keys(ev)
        path = ev.get("path")
        if not keys or not isinstance(path, str):
            continue
        cache_key = (_evidence_ref(ev, ref), path)
        if cache_key not in cache:
            # _resolve_result_value fills the same cache; calling it here
            # for its side effect keeps one reader of these files.
            _resolve_result_value(
                project=project,
                repo=repo,
                ref=cache_key[0],
                path=path,
                key=next(iter(keys.values())),
                cache=cache,
                current_user=current_user,
            )
        data = cache.get(cache_key)
        if not isinstance(data, dict):
            continue
        for name, key in keys.items():
            try:
                values[name] = calkit.questions.resolve_key(data, key)
            except Exception:
                continue
    return values


def _render_template(
    text: str | dict[str, str] | None, values: dict[str, Any]
) -> str | None:
    """Fill a question's placeholders, leaving what can't be filled alone.

    This is for display: a template naming evidence that isn't there shows
    as written rather than breaking the page. ``calkit check questions`` is
    where an unfillable template is an error.
    """
    try:
        return calkit.questions.render(text, values)
    except (KeyError, ValueError, IndexError, TypeError):
        if isinstance(text, dict):
            return "; ".join(f"{k}: {v}" for k, v in text.items())
        return text


class _EvidenceLookups(NamedTuple):
    """What evidence resolves against, at one Git ref.

    Evidence can name a ref of its own, so there is one of these per
    distinct ref a question's evidence cites rather than one per request.
    """

    figures_by_path: dict[str, Figure]
    results_by_path: dict[tuple[str, str | None], Result]
    tables_by_path: dict[str, Result]
    publications_by_path: dict[str, Publication]
    # With its outs' paths relative to the project, not each stage's wdir
    dvc_lock: dict[str, Any]
    stage_statuses: dict[str, PipelineStageStatus]
    frozen_stages: set[str]
    # Cited documents, publications, and plain files present in the tree or
    # dvc.lock, since those need not be declared to be cited
    present_paths: set[str] = set()


def _declared_git_ref(ev: dict) -> str | None:
    """The ``git_ref`` an evidence entry declares, as a string.

    calkit.yaml is hand-written, and YAML reads an all-digit short SHA as an
    int. That's still a ref, so coerce rather than letting it fail validation
    and take the whole question with it.
    """
    git_ref = ev.get("git_ref")
    if git_ref is None or git_ref == "":
        return None
    return git_ref if isinstance(git_ref, str) else str(git_ref)


def _optional_str(value: Any) -> str | None:
    """A hand-written scalar as a string, e.g., a section YAML read as 4.2."""
    if value is None or value == "":
        return None
    return value if isinstance(value, str) else str(value)


def _evidence_ref(ev: dict, ref: str | None) -> str | None:
    """The ref an evidence entry resolves at.

    Its own ``git_ref`` when it names one, otherwise the ref being browsed.
    """
    return _declared_git_ref(ev) or ref


def _get_project_path(
    stage_name: str, path: str, stage_wdirs: dict[str, str]
) -> str:
    """A ``dvc.lock`` path, which is relative to its stage's ``wdir``, as a
    path relative to the project, like an evidence path."""
    wdir = stage_wdirs.get(str(stage_name).split("@")[0]) or ""
    return posixpath.normpath(posixpath.join(wdir, path)) if wdir else path


def _get_present_paths(
    paths: set[str],
    tree: Any,
    dvc_lock_outs: dict[str, Any],
    stage_wdirs: dict[str, str],
) -> set[str]:
    """The cited ``paths`` that are in the tree or DVC-tracked.

    ``dvc_lock_outs`` is expanded, so a file inside a DVC-tracked directory
    counts only if the directory's manifest lists it.
    """
    dvc_paths = {
        _get_project_path(str(out.get("stage") or ""), key, stage_wdirs)
        for key, out in dvc_lock_outs.items()
        if isinstance(out, dict)
    }
    return {
        path
        for path in paths
        if tree.is_file(path)
        or tree.is_file(path + ".dvc")
        or path in dvc_paths
    }


def _evidence_missing(item: QuestionEvidence, present_paths: set[str]) -> bool:
    """Whether the citation resolves to anything the reader can look at.

    Matches what the question modal would draw: a figure or publication that
    didn't resolve, or a cited value that couldn't be read, shows "nothing
    was found" there, whether the path is gone, the artifact was never
    pushed, or the ref it names doesn't exist. Keyless result and table
    evidence is left alone -- its content comes from the listings rather
    than from here, so not resolving a title says nothing about it.
    """
    if item.kind == "figure":
        return item.figure is None
    if item.kind == "publication":
        return item.publication is None and item.path not in present_paths
    if item.kind in ("document", None):
        return item.path not in present_paths
    # A value is the number itself, so without a key there's nothing to show
    if item.kind == "value":
        return item.value is None
    # Likewise each value a result names
    if item.values is not None:
        return any(v.value is None for v in item.values)
    return bool(item.key) and item.value is None


def _set_evidence_stage(
    item: QuestionEvidence, lookups: _EvidenceLookups
) -> None:
    """Attach the stage that produces the cited path, and what it's worth.

    The resolved artifact's own declaration wins, since a project that names
    a figure's stage knows better than a path match does; otherwise the path
    is matched against the pipeline's outs the way every other listing does
    it. Both are at the evidence's ref, so a citation pinned to an older
    commit reports the pipeline as it stood there.

    A frozen stage is the case staleness can't speak to: DVC won't re-run it
    whatever its inputs do, so it reports up to date forever, and so does
    everything built from its outputs. One that has moved from dvc.lock is
    flagged, unless a Git ref settles it -- the citation then refers to one
    version of the artifact rather than to whatever the frozen stage last
    happened to leave behind.
    """
    stage = (
        (item.figure.stage if item.figure else None)
        or (item.result.stage if item.result else None)
        or (item.publication.stage if item.publication else None)
        or find_stage_for_path(
            item.path,
            lookups.dvc_lock,
            valid_stages=set(lookups.stage_statuses),
        )
    )
    if stage is None:
        return
    item.stage = stage
    status = lookups.stage_statuses.get(stage)
    if status is not None:
        item.stage_status = StageStatus.model_validate(status.model_dump())
    if status is not None and status.status == "stale":
        item.stale_reason = "pipeline"
    elif stage in lookups.frozen_stages and not item.git_ref:
        item.stale_reason = "frozen"


def _resolve_explanation(explanation: Any) -> tuple[str | None, str | None]:
    """The text of an evidence explanation, or the file it is kept in.

    Written inline as a string, or as ``{path: ...}`` naming a file that
    holds it. The file is deliberately not read: an explanation kept in a
    document stays a citation of that document, linked rather than spliced
    into the card as though it had been written there.
    """
    if isinstance(explanation, str):
        return explanation, None
    if explanation is None:
        return None, None
    # The only other spelling is ``{path: <string>}``, exactly. A mapping
    # that is anything else isn't a citation we can follow, and guessing
    # at it would show the reader something nobody wrote.
    if (
        not isinstance(explanation, dict)
        or set(explanation) != {"path"}
        or not isinstance(explanation.get("path"), str)
        or not explanation["path"]
    ):
        logger.warning(
            f"Ignoring an explanation that is neither text nor "
            f"{{path: <string>}}: {explanation!r}"
        )
        return None, None
    return None, explanation["path"]


def _build_question_evidence(
    project: Project,
    repo: git.Repo,
    ref: str | None,
    evidence_ck: list,
    lookups_by_ref: dict[str | None, _EvidenceLookups],
    result_value_cache: dict[tuple[str | None, str], dict | None],
    current_user: User | None,
) -> list[QuestionEvidence]:
    """Turn calkit.yaml evidence entries into resolved QuestionEvidence.

    Each entry resolves at its own ``git_ref`` if it names one, so an answer
    can keep pointing at the figure it was written against after the branch
    has moved on. ``lookups_by_ref`` holds the artifacts for every ref the
    evidence cites; a ref missing from it is one that could not be read, and
    its evidence comes back unresolved rather than failing the question.
    """

    def lines_of(ev: dict[str, Any]) -> str | None:
        # As "8" or "8-12", or as written if it's neither, so it still shows
        lines = _optional_str(ev.get("lines"))
        if lines is None:
            return None
        try:
            first, last = calkit.questions.parse_lines(lines)
        except ValueError:
            return lines
        return str(first) if first == last else f"{first}-{last}"

    empty = _EvidenceLookups({}, {}, {}, {}, {}, {}, set(), set())
    evidence = []
    for ev in evidence_ck:
        if not isinstance(ev, dict):
            continue
        # No kind at all is a plain file, or a result written before results
        # had to say so
        kind = calkit.questions.get_evidence_kind(ev)
        if kind not in (
            "figure",
            "result",
            "value",
            "table",
            "publication",
            "document",
            None,
        ):
            continue
        path = ev.get("path", "")
        ev_ref = _evidence_ref(ev, ref)
        lookups = lookups_by_ref.get(ev_ref, empty)
        explanation, explanation_path = _resolve_explanation(
            ev.get("explanation")
        )
        item = QuestionEvidence(
            kind=kind,
            path=path,
            key=ev.get("key"),
            name=_optional_str(ev.get("name")),
            section=_optional_str(ev.get("section")),
            label=_optional_str(ev.get("label")),
            lines=lines_of(ev) if kind is None else None,
            explanation=explanation,
            explanation_path=explanation_path,
            # What the entry declares, not what it resolved at: this is the
            # field an edit writes back, so filling it in from the browsed
            # ref would pin every citation on the next save.
            git_ref=_declared_git_ref(ev),
        )
        if item.kind == "figure":
            item.figure = lookups.figures_by_path.get(path)
        elif item.kind == "publication":
            item.publication = lookups.publications_by_path.get(path)
        elif item.kind in ("result", "value", "table"):
            # A declared table answers table evidence first; a result at
            # the same path answers result evidence. Falling through to
            # results covers a table nobody declared, which is still worth
            # resolving from an auto-detected data file.
            #
            # For results, the exact (path, key) pair or nothing: falling
            # back to the whole-file result would put its title and
            # description on a value it says nothing about. Keyless
            # evidence already looks up (path, None).
            if item.kind == "table":
                item.result = lookups.tables_by_path.get(path)
            if item.result is None:
                item.result = lookups.results_by_path.get((path, item.key))
            if item.key:
                item.value = _resolve_result_value(
                    project=project,
                    repo=repo,
                    ref=ev_ref,
                    path=path,
                    key=item.key,
                    cache=result_value_cache,
                    current_user=current_user,
                )
            elif item.kind == "result" and isinstance(ev.get("values"), dict):
                item.values = [
                    QuestionEvidenceValue(
                        name=name,
                        key=key,
                        value=_resolve_result_value(
                            project=project,
                            repo=repo,
                            ref=ev_ref,
                            path=path,
                            key=key,
                            cache=result_value_cache,
                            current_user=current_user,
                        ),
                    )
                    for name, key in calkit.questions.named_keys(ev).items()
                ]
        _set_evidence_stage(item, lookups)
        # Last word: an answer resting on something nobody can see is worse
        # off than one resting on something merely out of date.
        if _evidence_missing(item, lookups.present_paths):
            item.stale_reason = "missing"
        evidence.append(item)
    return evidence


def _build_questions_public(
    project: Project,
    repo: git.Repo,
    session: Session,
    ref: str | None,
    ck_info: dict,
    current_user: User | None,
) -> list[QuestionPublic]:
    """Merge synced DB questions (for id/number) with the richer calkit.yaml
    question objects, resolving any figure/result evidence.
    """
    questions_ck = ck_info.get("questions", [])

    def _evidence_of(q: str | dict) -> list:
        return q.get("evidence") or [] if isinstance(q, dict) else []

    def check_sign_offs() -> list[tuple[list[Any], list[Any]]]:
        """Each question's verifications and validations, checked against
        the history up to ``ref``, cached by the commit it resolves to."""
        empty: list[tuple[list[Any], list[Any]]] = [
            ([], []) for _ in questions_ck
        ]
        if not any(
            isinstance(q, dict)
            and (q.get("verifications") or q.get("validations"))
            for q in questions_ck
        ):
            return empty
        try:
            sha = repo.git.rev_parse(f"{ref or 'HEAD'}^{{commit}}")
        except Exception:
            return empty
        # A branch or tag cited by evidence can move without the project's
        # commit changing, so where each points now is part of the key
        cited = sorted(
            {
                str(ev["git_ref"])
                for q in questions_ck
                for ev in _evidence_of(q)
                if isinstance(ev, dict) and ev.get("git_ref")
            }
        )
        resolved = []
        for cited_ref in cited:
            try:
                resolved.append(repo.git.rev_parse(f"{cited_ref}^{{commit}}"))
            except Exception:
                resolved.append("-")
        key = cache.make_key(
            "question-sign-offs", str(project.id), sha, *resolved
        )
        cached = cache.get_json(key)
        if isinstance(cached, list) and len(cached) == len(questions_ck):
            return [(v, a) for v, a in cached]
        wdir = str(repo.working_dir)
        history = calkit.questions.CalkitYamlHistory(repo, wdir, sha)
        # As committed, not as normalized for display, so it compares
        # cleanly with the history it's checked against
        raw = history.at(sha) or {}
        out: list[tuple[list[Any], list[Any]]] = []
        for q in raw.get("questions") or []:
            if not isinstance(q, dict):
                out.append(([], []))
                continue
            try:
                ver, val = calkit.questions.check_sign_offs(
                    q, raw, wdir, repo, history, ref=sha
                )
            except Exception as e:
                # Best-effort, like evidence staleness
                logger.warning(f"Could not check question sign-offs: {e}")
                ver, val = [], []
            out.append(
                (
                    [c.model_dump(mode="json") for c in ver],
                    [c.model_dump(mode="json") for c in val],
                )
            )
        if len(out) != len(questions_ck):
            return empty
        cache.set_json(key, out)
        return out

    def _build_lookups(
        ev_ref: str | None, entries: list[dict]
    ) -> _EvidenceLookups:
        """Resolve everything ``entries`` cites, all of it at ``ev_ref``."""
        kinds = {calkit.questions.get_evidence_kind(ev) for ev in entries}
        figures_by_path: dict[str, Figure] = {}
        if "figure" in kinds:
            # Only the figures actually cited as evidence need their content
            # resolved; resolving every figure in the project would make this
            # scale with the project rather than with the questions.
            evidence_fig_paths = {
                ev.get("path")
                for ev in entries
                if calkit.questions.get_evidence_kind(ev) == "figure"
            }
            fig_ctx = _discover_figures(project=project, repo=repo, ref=ev_ref)
            cited = [
                f for f in fig_ctx.figures if f["path"] in evidence_fig_paths
            ]
            figures_by_path = {
                fig.path: fig
                for fig in _resolve_figures(
                    project=project,
                    repo=repo,
                    session=session,
                    ref=ev_ref,
                    ctx=fig_ctx,
                    figures=cited,
                    current_user=current_user,
                )
            }
        results_by_path: dict[tuple[str, str | None], Result] = {}
        if kinds & {"result", "value", "table"}:
            # Keyed by (path, key), since several results can point at one
            # file. A keyless result lands under (path, None), which is what
            # keyless evidence resolves against; a keyed one must not stand in
            # for it, or evidence citing an undeclared key would show that
            # value under an unrelated result's title.
            for res in _build_results(project=project, repo=repo, ref=ev_ref):
                results_by_path[(res.path, res.key)] = res
        # Kept apart from results rather than merged into them. A project can
        # declare a table and a result at one path, and they are different
        # things with different titles: folding them into one lookup means
        # whichever is built second decides what the other one is called.
        tables_by_path: dict[str, Result] = {}
        if "table" in kinds:
            for tbl in _build_declared_tables(
                project=project, repo=repo, ref=ev_ref
            ):
                tables_by_path[tbl.path] = tbl
        publications_by_path: dict[str, Publication] = {}
        if "publication" in kinds:
            publications_by_path = {
                pub.path: pub
                for pub in _build_publications(
                    project=project, repo=repo, ref=ev_ref
                )
            }
        # Staleness is best-effort: never let it block the questions.
        dvc_lock: dict[str, Any] = {}
        dvc_yaml: dict[str, Any] = {}
        stage_statuses: dict[str, PipelineStageStatus] = {}
        frozen_stages: set[str] = set()
        try:
            tree = get_repo_tree_for_ref(
                repo, ev_ref, path=get_path_at_ref(project, repo, ev_ref)
            )
            if tree.is_file("dvc.lock"):
                dvc_lock = load_yaml_fast(tree.read_bytes("dvc.lock")) or {}
            if tree.is_file("dvc.yaml"):
                dvc_yaml = load_yaml_fast(tree.read_bytes("dvc.yaml")) or {}
            stage_statuses = compute_stage_statuses(
                dvc_yaml=dvc_yaml,
                dvc_lock=dvc_lock,
                tree=tree,
                owner_name=project.owner_account_name,
                project_name=project.address,
                storage_locations=app.projects.get_storage_locations_for_project(
                    project
                ),
                cache_token=resolve_commit_sha(repo, ev_ref),
            )
            frozen_stages = find_frozen_tainted_stages(
                dvc_yaml, dvc_lock, stage_statuses
            )
        except Exception as e:
            logger.warning(
                f"Failed to compute pipeline status for questions at "
                f"{ev_ref}: {e}"
            )
        # dvc.lock's paths are relative to each stage's wdir, which only
        # dvc.yaml records, and evidence paths to the project
        stage_wdirs = {
            str(name): str(st.get("wdir") or "")
            for name, st in (dvc_yaml.get("stages") or {}).items()
            if isinstance(st, dict)
        }
        evidence_lock = {
            "stages": {
                name: {
                    **st,
                    "outs": [
                        {
                            **out,
                            "path": _get_project_path(
                                name, str(out["path"]), stage_wdirs
                            ),
                        }
                        if isinstance(out, dict) and out.get("path")
                        else out
                        for out in st.get("outs") or []
                    ],
                }
                if isinstance(st, dict)
                else st
                for name, st in (dvc_lock.get("stages") or {}).items()
            }
        }
        present_paths: set[str] = set()
        cited_paths = {
            ev["path"]
            for ev in entries
            if calkit.questions.get_evidence_kind(ev)
            in ("document", "publication", None)
            and isinstance(ev.get("path"), str)
        }
        if cited_paths:
            try:
                tree = get_repo_tree_for_ref(
                    repo, ev_ref, path=get_path_at_ref(project, repo, ev_ref)
                )
                present_paths = _get_present_paths(
                    cited_paths,
                    tree,
                    app.projects.get_ck_info_and_dvc_outs_from_tree(
                        project, tree
                    ).dvc_lock_outs,
                    stage_wdirs,
                )
            except Exception as e:
                logger.warning(
                    f"Failed to find cited documents at {ev_ref}: {e}"
                )
        return _EvidenceLookups(
            figures_by_path=figures_by_path,
            results_by_path=results_by_path,
            tables_by_path=tables_by_path,
            publications_by_path=publications_by_path,
            dvc_lock=evidence_lock,
            stage_statuses=stage_statuses,
            frozen_stages=frozen_stages,
            present_paths=present_paths,
        )

    # Group the citations by the ref each resolves at, so a project whose
    # evidence all sits on the ref being browsed still reads its figures,
    # results and publications once, and one citing an older commit pays for
    # that commit only.
    entries_by_ref: dict[str | None, list[dict]] = {}
    for q_ck in questions_ck:
        for ev in _evidence_of(q_ck):
            if not isinstance(ev, dict):
                continue
            entries_by_ref.setdefault(_evidence_ref(ev, ref), []).append(ev)
    lookups_by_ref: dict[str | None, _EvidenceLookups] = {}
    for ev_ref, entries in entries_by_ref.items():
        try:
            lookups_by_ref[ev_ref] = _build_lookups(ev_ref, entries)
        except HTTPException as e:
            # A ref that isn't there is a stale citation, not a broken
            # project: leave its evidence unresolved and keep serving the
            # rest of the questions rather than failing the whole page.
            if e.status_code != 404 or ev_ref == ref:
                raise
            logger.warning(
                f"Could not resolve question evidence at ref {ev_ref}: "
                f"{e.detail}"
            )
    # By number rather than by position: the index is rebuilt after a push
    # rather than on this read, so it can be behind (or ahead of) what this
    # ref declares. Zipping the two would silently drop the questions past
    # wherever the shorter list ended.
    db_by_number = {q.number: q for q in project.questions}
    result_value_cache: dict[tuple[str | None, str], dict | None] = {}
    sign_offs = check_sign_offs()
    questions_public = []
    for number, q_ck in enumerate(questions_ck, start=1):
        hypothesis = q_ck.get("hypothesis") if isinstance(q_ck, dict) else None
        approach = q_ck.get("approach") if isinstance(q_ck, dict) else None
        answer = q_ck.get("answer") if isinstance(q_ck, dict) else None
        # Templates are filled from the question's own value evidence, so a
        # number in an answer is read out of the results file rather than
        # retyped into calkit.yaml and left to drift. The CLI already does
        # this; the page showed the raw `{name}` instead.
        values = _evidence_values(
            project=project,
            repo=repo,
            ref=ref,
            evidence_ck=_evidence_of(q_ck),
            cache=result_value_cache,
            current_user=current_user,
        )
        hypothesis = _render_template(hypothesis, values)
        approach = _render_template(approach, values)
        answer = _render_template(answer, values)
        evidence = _build_question_evidence(
            project=project,
            repo=repo,
            ref=ref,
            evidence_ck=_evidence_of(q_ck),
            lookups_by_ref=lookups_by_ref,
            result_value_cache=result_value_cache,
            current_user=current_user,
        )
        for item in evidence:
            item.explanation = _render_template(item.explanation, values)
        q_db = db_by_number.get(number)
        questions_public.append(
            QuestionPublic(
                id=(
                    q_db.id
                    if q_db is not None
                    else _unindexed_question_id(project.id, number)
                ),
                project_id=project.id,
                number=number,
                question=app.index.extract_question_text(q_ck),
                hypothesis=hypothesis,
                approach=approach,
                answer=answer,
                evidence=evidence,
                verifications=[
                    QuestionSignOff.model_validate(c)
                    for c in sign_offs[number - 1][0]
                ],
                validations=[
                    QuestionSignOff.model_validate(c)
                    for c in sign_offs[number - 1][1]
                ],
            )
        )
    return questions_public


def _unindexed_question_id(project_id: uuid.UUID, number: int) -> uuid.UUID:
    """A stable id for a question the index hasn't caught up with yet.

    Derived from what identifies the question -- its project and its
    position -- so it doesn't change between requests, and so a client
    using it to key a list doesn't see the row replaced once the warm job
    indexes it for real.
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, f"{project_id}/questions/{number}")


@router.get("/projects/{owner_name}/{project_name}/questions")
def get_project_questions(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[QuestionPublic]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    # Read at the requested ref. get_ck_info reads the working tree, which
    # get_repo never checks out to the ref, so it would return the default
    # branch's questions instead.
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    # Deliberately not indexed here. The index is for finding questions
    # across projects; this response is built from calkit.yaml at `ref`,
    # and writing rows on every read made a page load cost a transaction
    # per question. The warm job keeps the index up with the pushes.
    # TODO: Maybe questions don't belong in the Calkit file?
    return _build_questions_public(
        project=project,
        repo=repo,
        session=session,
        ref=ref,
        ck_info=ck_info,
        current_user=current_user,
    )


class QuestionPost(BaseModel):
    question: str
    # Optional so a question can be recorded alongside what the researcher
    # expects to find, which is what makes it worth writing down before the
    # analysis rather than after.
    hypothesis: str | None = None


@router.post("/projects/{owner_name}/{project_name}/questions")
def post_project_question(
    owner_name: str,
    project_name: str,
    req: QuestionPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> Question:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = app.projects.get_ck_info_from_repo(repo=repo, path=project.path)
    ck_questions = ck_info.get("questions", [])
    # A bare string is the compact form for a question with nothing else
    # attached; only expand to a mapping when there's a hypothesis to hold.
    if req.hypothesis:
        ck_questions.append(
            {"question": req.question, "hypothesis": req.hypothesis}
        )
    else:
        ck_questions.append(req.question)
    ck_info["questions"] = ck_questions
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", "Add question"])
    push_and_expire(project, repo)
    app.index.index_questions(
        session=session, project=project, ck_info=ck_info
    )
    mixpanel.user_added_question(
        user=current_user,
        owner_name=owner_name,
        project_name=project_name,
        has_hypothesis=bool(req.hypothesis),
    )
    return project.questions[-1]


def _apply_question_update(
    existing: str | dict,
    req: "QuestionPut",
    rendered_answer: str | None = None,
) -> str | dict:
    """Apply a QuestionPut to a calkit.yaml question entry.

    Normalizes the entry to object form, sets provided fields (dropping an
    empty hypothesis/answer/evidence so calkit.yaml stays clean), and collapses
    back to a bare string when only the question text remains.

    ``rendered_answer`` is what the editor was shown for a conditional
    answer; sending it back unchanged keeps the conditional rather than
    freezing it to the branch that currently holds.
    """
    if isinstance(existing, str):
        question: dict = {"question": existing}
    elif isinstance(existing, dict):
        question = dict(existing)
    else:
        raise HTTPException(422, "Invalid question entry")
    if req.question:
        question["question"] = req.question
    if req.hypothesis:
        question["hypothesis"] = req.hypothesis
    else:
        question.pop("hypothesis", None)
    if "approach" in req.model_fields_set:
        if req.approach:
            question["approach"] = req.approach
        else:
            question.pop("approach", None)
    unchanged = calkit.questions.is_conditional(question.get("answer")) and (
        req.answer == rendered_answer
    )
    if not req.answer:
        question.pop("answer", None)
    elif not unchanged:
        question["answer"] = req.answer
    evidence = []
    for ev in req.evidence:
        # A plain file is written without a kind, which is how it's spelled
        entry: dict = (
            {"path": ev.path}
            if ev.kind is None
            else {"kind": ev.kind, "path": ev.path}
        )
        if ev.kind == "result" and ev.values:
            entry["values"] = dict(ev.values)
        elif ev.kind in ("result", "value") and ev.key:
            entry["key"] = ev.key
        if ev.kind == "value" and ev.name:
            entry["name"] = ev.name
        if ev.kind in ("publication", "document") and ev.section:
            entry["section"] = ev.section
        if ev.kind == "publication" and ev.label:
            entry["label"] = ev.label
        if ev.kind is None and ev.lines:
            try:
                first, last = calkit.questions.parse_lines(ev.lines)
            except ValueError as e:
                raise HTTPException(422, str(e))
            # As it would be written by hand, e.g., 8 or 8-12
            entry["lines"] = first if first == last else f"{first}-{last}"
        if ev.explanation_path:
            entry["explanation"] = {"path": ev.explanation_path}
        elif ev.explanation:
            entry["explanation"] = ev.explanation
        if ev.git_ref:
            entry["git_ref"] = ev.git_ref
        evidence.append(entry)
    if evidence:
        question["evidence"] = evidence
    else:
        question.pop("evidence", None)
    # Collapse back to a bare string if nothing but the question text remains.
    if set(question.keys()) == {"question"}:
        return question["question"]
    return question


@router.put("/projects/{owner_name}/{project_name}/questions/{number}")
def put_project_question(
    owner_name: str,
    project_name: str,
    number: int,
    req: QuestionPut,
    current_user: CurrentUser,
    session: SessionDep,
) -> QuestionPublic:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = app.projects.get_ck_info_from_repo(repo=repo, path=project.path)
    ck_questions = ck_info.get("questions", [])
    if number < 1 or number > len(ck_questions):
        raise HTTPException(404, "Question not found")
    idx = number - 1
    existing = ck_questions[idx]
    rendered_answer = None
    if isinstance(existing, dict) and calkit.questions.is_conditional(
        existing.get("answer")
    ):
        rendered_answer = _render_template(
            existing["answer"],
            _evidence_values(
                project=project,
                repo=repo,
                ref=None,
                evidence_ck=existing.get("evidence") or [],
                cache={},
                current_user=current_user,
            ),
        )
    ck_questions[idx] = _apply_question_update(
        existing, req, rendered_answer=rendered_answer
    )
    ck_info["questions"] = ck_questions
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    if repo.is_dirty():
        repo.git.commit(["-m", f"Update question {number}"])
        push_and_expire(project, repo)
    app.index.index_questions(
        session=session, project=project, ck_info=ck_info
    )
    return _build_questions_public(
        project=project,
        repo=repo,
        session=session,
        ref=None,
        ck_info=ck_info,
        current_user=current_user,
    )[idx]


@router.delete("/projects/{owner_name}/{project_name}/questions/{number}")
def delete_project_question(
    owner_name: str,
    project_name: str,
    number: int,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = app.projects.get_ck_info_from_repo(repo=repo, path=project.path)
    ck_questions = ck_info.get("questions", [])
    if number < 1 or number > len(ck_questions):
        raise HTTPException(404, "Question not found")
    ck_questions.pop(number - 1)
    # Drop the key rather than leave an empty list behind
    if ck_questions:
        ck_info["questions"] = ck_questions
    else:
        ck_info.pop("questions", None)
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", f"Delete question {number}"])
    push_and_expire(project, repo)
    app.index.index_questions(
        session=session, project=project, ck_info=ck_info
    )
    return Message(message="success")


class _FigureContext(NamedTuple):
    """Everything needed to resolve figure content, computed once per request.

    ``figures`` holds every discovered figure entry (declared and
    auto-detected) with only the cheap tree-derived fields filled in. The
    expensive per-figure work happens in ``_resolve_figures``.
    """

    figures: list[dict[str, Any]]
    tree: RepoTree
    ck_info_full: dict[str, Any]
    dvc_lock_outs: dict[str, Any]
    zip_path_map: dict[str, Any]
    dvc_lock: dict[str, Any]


def _looks_like_figure(path: str) -> bool:
    """Whether ``path`` is a file we'd show as a figure without being told."""
    parts = path.split("/")
    if any(p.startswith(".") for p in parts):
        return False
    ext = "." + parts[-1].rsplit(".", 1)[-1] if "." in parts[-1] else ""
    dir_parts = [p.lower() for p in parts[:-1]]
    return ext.lower() in FIGURE_EXTS and any(
        d in FIGURE_DIRS for d in dir_parts
    )


def _tree_figure_paths(
    repo: git.Repo, ref: str | None, path: str | None = None
) -> list[str]:
    """Figure-looking paths in the tree, including via `.dvc` pointers.

    A full tree walk plus a YAML parse of every `.dvc` file, which is tens
    of milliseconds on a large project and the same answer for every viewer
    of a commit, so it is cached against that commit and warmed on push.
    """
    sha = resolve_commit_sha(repo, ref)
    key = cache.make_key("figpaths", sha, path or "") if sha else None
    if key is not None:
        cached = cache.get_json(key)
        if isinstance(cached, list):
            return cached
    paths: list[str] = []
    try:
        for blob_path, blob in iter_blobs(repo, ref, path):
            if _looks_like_figure(blob_path):
                paths.append(blob_path)
            # Figures stored via standalone `.dvc` pointer files (tracked
            # with `dvc add`, not via a pipeline stage).
            if not blob_path.endswith(".dvc"):
                continue
            actual_path = blob_path[:-4]
            try:
                dvc_data = yaml.safe_load(blob.data_stream.read())
                outs = (
                    dvc_data.get("outs")
                    if isinstance(dvc_data, dict)
                    else None
                )
                out = outs[0] if isinstance(outs, list) and outs else None
                out_path = out.get("path") if isinstance(out, dict) else None
                if isinstance(out_path, str) and out_path:
                    actual_path = os.path.normpath(
                        os.path.join(os.path.dirname(blob_path), out_path)
                    )
            except Exception:
                pass
            if actual_path and _looks_like_figure(actual_path):
                paths.append(actual_path)
    except Exception:
        return paths
    if key is not None:
        cache.set_json(key, paths)
    return paths


def _map_paths_outputs(ck_info: dict[str, Any]) -> list[str]:
    """The files and directories the project's map-paths stages write."""
    outs: list[str] = []
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, stage_map in stages.items():
        try:
            stage = _validate_ck_stage(stage_map, name)
        except HTTPException:
            continue
        if stage.kind == "map-paths":
            outs.extend(
                normalize_artifact_path(p) for p in stage.dvc_out_paths
            )
    return outs


def _under_any(path: str, roots: list[str]) -> bool:
    path = normalize_artifact_path(path)
    return any(
        path == root or path.startswith(root.rstrip("/") + "/")
        for root in roots
    )


def _discover_figures(
    project: Project,
    repo: git.Repo,
    ref: str | None,
) -> _FigureContext:
    """Find every project figure, declared and auto-detected, without
    resolving any content.

    Split out from content resolution so callers that only need a subset (a
    page of the listing, or the few figures a question cites as evidence)
    don't pay to download and base64-encode every figure in the project.
    """
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    figures = ck_info.get("figures", [])
    # Declared figures (from calkit.yaml) may omit a title; fill one in so
    # they validate against the Figure model.
    for fig in figures:
        if not fig.get("title"):
            fig["title"] = title_from_path(fig["path"])
    declared_paths = {fig["path"] for fig in figures}
    # Pre-compute calkit.yaml / dvc.lock metadata once for the tree so we
    # don't re-read and re-expand on every iteration.
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    (
        ck_info_full,
        dvc_lock_outs,
        zip_path_map,
        dvc_lock,
    ) = app.projects.get_ck_info_and_dvc_outs_from_tree(project, tree)
    # A map-paths stage's outputs are copies of figures found elsewhere,
    # e.g., into the paper's folder, so they aren't figures of their own
    copies = _map_paths_outputs(ck_info_full)

    def _maybe_add_figure(path: str) -> None:
        """Add `path` to figures if it looks like a figure and is not yet
        known.
        """
        if (
            _looks_like_figure(path)
            and path not in declared_paths
            and not _under_any(path, copies)
        ):
            figures.append({"path": path, "title": title_from_path(path)})
            declared_paths.add(path)

    for path in _tree_figure_paths(
        repo, ref, get_path_at_ref(project, repo, ref)
    ):
        _maybe_add_figure(path)
    # And images calkit.yaml says the origin of, wherever they are
    for path in calkit.pipeline.get_figure_paths_with_origins(ck_info_full):
        if path not in declared_paths:
            figures.append({"path": path, "title": title_from_path(path)})
            declared_paths.add(path)
    # Also auto-detect figures from DVC lock outs (files stored with DVC)
    for dvc_path, dvc_out in dvc_lock_outs.items():
        if dvc_out.get("type") == "dir":
            continue
        _maybe_add_figure(dvc_path)
    # dvc.lock comes back parsed (and cached) from the call above; a project
    # of any size keeps a megabyte of it, so parsing it twice per request is
    # most of the request.
    return _FigureContext(
        figures=figures,
        tree=tree,
        ck_info_full=ck_info_full,
        dvc_lock_outs=dvc_lock_outs,
        zip_path_map=zip_path_map,
        dvc_lock=dvc_lock,
    )


def _resolve_figures(
    project: Project,
    repo: git.Repo,
    session: Session,
    ref: str | None,
    ctx: _FigureContext,
    figures: list[dict[str, Any]],
    resolve_content: bool = True,
    thumbnails: bool = False,
    *,
    current_user: User | None,
) -> list[Figure]:
    """Resolve content, comment counts and stage status for ``figures``.

    ``figures`` is normally a slice of ``ctx.figures``. Content resolution
    hits object storage once per figure, so the figures are resolved
    concurrently rather than one at a time.

    ``resolve_content=False`` skips the object-storage work entirely and
    returns metadata only, for callers that just need to list or pick figures
    by path and never render them.
    """
    if not figures:
        return []
    tree = ctx.tree
    dvc_lock = ctx.dvc_lock
    # Warm every lazy-loading attribute the content resolution below reads,
    # here on the calling thread. Each of these is backed by a relationship
    # whose first access emits a query, and the Session behind them is not
    # safe to hit from the several threads that run `_resolve` -- so they
    # have to be loaded before the pool starts, not inside it.
    # `owner_account_name` is a computed field over `owner_account`;
    # `file_locks` is iterated by `get_contents_from_tree` for every path,
    # which also needs the project's storage locations. Those go first,
    # since refreshing a token for one commits, which expires the rest.
    storage_locations = app.projects.get_storage_locations_for_project(project)
    if resolve_content:
        app.projects.load_import_sources(
            session,
            tree,
            [fig["path"] for fig in figures],
            ctx.dvc_lock_outs,
            current_user,
        )
    _ = project.address
    _ = project.owner_account_name
    _ = len(project.file_locks)
    _ = current_user.id if current_user is not None else None
    # Build comment count map from DB, restricted to the figures we're
    # actually returning.
    paths = [fig["path"] for fig in figures]
    comment_counts = dict(
        session.exec(
            select(ProjectComment.artifact_path, func.count())
            .where(
                ProjectComment.project_id == project.id,
                ProjectComment.artifact_type == "figure",
                ProjectComment.parent_id == None,  # noqa: E711
                ProjectComment.resolved == None,  # noqa: E711
                col(ProjectComment.artifact_path).in_(paths),
            )
            .group_by(ProjectComment.artifact_path)
        ).all()
    )
    sha = resolve_commit_sha(repo, ref)
    # Staleness is best-effort: never let it block the figure listing.
    stage_statuses = {}
    try:
        dvc_yaml: dict[str, Any] = {}
        if tree.is_file("dvc.yaml"):
            dvc_yaml = load_yaml_fast(tree.read_bytes("dvc.yaml")) or {}
        stage_statuses = compute_stage_statuses(
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=storage_locations,
            cache_token=sha,
        )
    except Exception as e:
        logger.warning(f"Failed to compute pipeline status for figures: {e}")

    def _annotate(fig: dict[str, Any]) -> dict[str, Any]:
        """Attach the metadata that costs no I/O beyond what's already read."""
        fig["comment_count"] = comment_counts.get(fig["path"], 0)
        if not fig.get("stage"):
            auto_stage = find_stage_for_path(
                fig["path"], dvc_lock, valid_stages=set(stage_statuses)
            )
            if auto_stage is not None:
                fig["stage"] = auto_stage
        if fig.get("stage") and fig["stage"] in stage_statuses:
            fig["stage_status"] = stage_statuses[fig["stage"]].model_dump()
        return fig

    def _thumb_key(path: str) -> str | None:
        # By commit and path rather than by content hash: the content hash
        # is only knowable once the bytes are in hand, so keying on it means
        # downloading a full-size figure to discover we already have its
        # thumbnail. What lives at a path in a commit never changes, so this
        # answers before any download.
        #
        # Scoped to the project, not just the commit: a fork shares its
        # parent's commits but not its DVC storage, so a figure tracked by
        # DVC is a different file at the same commit and path. Without this
        # a public fork could be served a private parent's thumbnail.
        #
        # One imported from another project isn't shared either, since not
        # everyone who can read this one can read that one.
        if (
            not sha
            or project.id is None
            or app.projects.get_file_import_sources(
                tree, path, ctx.dvc_lock_outs
            )
        ):
            return None
        # Its folder can be one it's not in anymore until the hub follows it
        path_in_repo = posixpath.join(tree.folder or "", path)
        return cache.make_key("figthumb", str(project.id), sha, path_in_repo)

    def _resolve(fig: dict[str, Any]) -> dict[str, Any]:
        key = _thumb_key(fig["path"]) if thumbnails else None
        if key is not None:
            hit = cache.get_json(key)
            if isinstance(hit, dict) and hit.get("thumbnail"):
                # The grid renders the thumbnail and nothing else, so the
                # bytes it would otherwise download go unread.
                fig["thumbnail"] = hit["thumbnail"]
                fig["storage"] = hit.get("storage")
                fig["content"] = None
                fig["url"] = None
                return _annotate(fig)
        item = app.projects.get_contents_from_tree(
            project=project,
            tree=tree,
            path=fig["path"],
            ck_info=ctx.ck_info_full,
            dvc_lock_outs=ctx.dvc_lock_outs,
            zip_path_map=ctx.zip_path_map,
            storage_locations=storage_locations,
            current_user=current_user,
        )
        fig["content"] = item.content
        fig["url"] = item.url
        fig["storage"] = item.storage
        if thumbnails:
            # A figure over the inline limit comes back as a URL with no
            # bytes, so read it from the tree instead; one that lives only in
            # object storage has neither, and keeps its URL.
            raw: bytes | None = None
            if item.content is not None:
                raw = base64.b64decode(item.content)
            elif tree.is_file(fig["path"]):
                raw = tree.read_bytes(fig["path"])
            if raw is not None:
                fig["thumbnail"] = thumbnails_mod.get_thumbnail_b64(
                    raw, fig["path"]
                )
            # The full-size bytes are what this call was avoiding sending.
            if fig.get("thumbnail"):
                fig["content"] = None
                if key is not None:
                    cache.set_json(
                        key,
                        {
                            "thumbnail": fig["thumbnail"],
                            "storage": item.storage,
                        },
                    )
        return _annotate(fig)

    if not resolve_content:
        resolved = [_annotate(fig) for fig in figures]
    elif len(figures) > 1:
        # Each figure's content is an independent object-storage download, so
        # fan them out. The cap keeps a single request from monopolizing
        # object-storage connections. Git reads inside `get_contents_from_tree`
        # are serialized by the tree itself (see `GitTree`/`odb_lock`); it's
        # the storage round trips that actually overlap here.
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(8, len(figures))
        ) as pool:
            resolved = list(pool.map(_resolve, figures))
    else:
        resolved = [_resolve(figures[0])]
    return [Figure.model_validate(fig) for fig in resolved]


class FiguresPage(BaseModel):
    """A page of project figures, with the total available for paging."""

    items: list[Figure]
    total: int
    limit: int
    offset: int


@router.get("/projects/{owner_name}/{project_name}/figures")
def get_project_figures(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
    limit: int = Query(
        20, ge=1, le=100, description="Max number of figures to return"
    ),
    offset: int = Query(0, ge=0, description="Number of figures to skip"),
    q: str | None = Query(
        None,
        description=(
            "Filter figures by path, title or description. Applied across "
            "the whole project, before paging."
        ),
    ),
    include_content: bool = Query(
        True,
        description=(
            "Inline each figure's content. Set false for a metadata-only "
            "listing that skips object storage entirely."
        ),
    ),
    thumbnails: bool = Query(
        False,
        description=(
            "Send a small WebP preview in `thumbnail` instead of the "
            "full-size bytes in `content`. This is what a grid of previews "
            "wants: a page of figures is otherwise megabytes of base64 to "
            "draw images a couple of hundred pixels tall."
        ),
    ),
) -> FiguresPage:
    """Get a page of the project's figures.

    Figure content is downloaded from object storage and inlined, so this is
    paginated: a project with hundreds of figures would otherwise take
    minutes and return a payload measured in hundreds of megabytes. Callers
    that only need paths and titles should pass ``include_content=false``,
    which skips that download entirely.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ctx = _discover_figures(project=project, repo=repo, ref=ref)
    # Filter before paging, so search covers every figure in the project
    # rather than whichever page the client happens to be on, and `total`
    # describes the match count being paged through.
    needle = (q or "").strip().lower()
    matched = [
        fig
        for fig in ctx.figures
        if not needle
        or needle in fig["path"].lower()
        or needle in (fig.get("title") or "").lower()
        or needle in (fig.get("description") or "").lower()
    ]
    page = matched[offset : offset + limit]
    items = _resolve_figures(
        project=project,
        repo=repo,
        session=session,
        ref=ref,
        ctx=ctx,
        figures=page,
        resolve_content=include_content or thumbnails,
        thumbnails=thumbnails,
        current_user=current_user,
    )
    return FiguresPage(
        items=items,
        total=len(matched),
        limit=limit,
        offset=offset,
    )


def _build_results(
    project: Project,
    repo: git.Repo,
    ref: str | None,
) -> list[Result]:
    """Build the list of project results, declared and auto-detected.

    An undeclared result is an object-like file, e.g., JSON, under a
    results-style directory, or named ``results.<ext>``. Results carry no
    base64 content.
    """
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    results = []
    for res in ck_info.get("results") or []:
        if not isinstance(res, dict) or not res.get("path"):
            continue
        res = dict(res)
        if not res.get("title"):
            # A result's name is a better title than its path, since several
            # results can share one file and only the name tells them apart.
            # Both go through the same tidying, since a name is a key like
            # ``r_squared_quadratic`` rather than something written to read.
            res["title"] = title_from_path(res.get("name") or res["path"])
        results.append(res)
    declared_paths = {res["path"] for res in results}

    def _maybe_add_result(path: str) -> None:
        if path in declared_paths:
            return
        parts = path.split("/")
        if any(p.startswith(".") for p in parts):
            return
        name = PurePosixPath(path)
        if name.suffix.lower() not in RESULT_EXTS:
            return
        dir_parts = [p.lower() for p in parts[:-1]]
        if any(d in RESULT_DIRS for d in dir_parts) or name.stem == "results":
            results.append({"path": path, "title": title_from_path(path)})
            declared_paths.add(path)

    # Auto-detect results from the project's folder in the repo
    try:
        for path, _ in iter_blobs(
            repo, ref, get_path_at_ref(project, repo, ref)
        ):
            _maybe_add_result(path)
    except Exception as e:
        logger.warning(f"Failed to auto-detect results from the tree: {e}")
    # Also from DVC lock outs (files stored with DVC)
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    dvc_lock_outs = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project, tree
    ).dvc_lock_outs
    for dvc_path, dvc_out in dvc_lock_outs.items():
        if dvc_out.get("type") != "dir":
            _maybe_add_result(dvc_path)
    return [Result.model_validate(res) for res in results]


def _build_declared_tables(
    project: Project,
    repo: git.Repo,
    ref: str | None,
) -> list[Result]:
    """Tables the project declares, shaped like results.

    Table evidence resolves through the same lookup results do, since that
    is the field the response carries. Without this a declared table is
    never found there -- ``_build_results`` only knows about results, and
    auto-detection does not treat a tables directory as one -- so its title
    and description never reach the reader.
    """
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    tables = []
    for tbl in ck_info.get("tables") or []:
        if not isinstance(tbl, dict) or not tbl.get("path"):
            continue
        tbl = dict(tbl)
        if not tbl.get("title"):
            tbl["title"] = title_from_path(tbl["path"])
        tables.append(
            Result.model_validate(
                {
                    k: v
                    for k, v in tbl.items()
                    if k in {"path", "title", "description", "stage"}
                }
            )
        )
    return tables


def _is_table_path(path: str) -> bool:
    """Whether ``path`` looks like a table by name alone.

    TeX tables aren't decided here: a .tex file is only a table if it
    contains a tabular environment, which takes reading it.
    """
    parts = path.split("/")
    if any(p.startswith(".") for p in parts):
        return False
    if PurePosixPath(path).suffix.lower() not in TABLE_EXTS:
        return False
    dir_parts = [p.lower() for p in parts[:-1]]
    # Only directly in a data folder: a subfolder there is a collection of
    # raw files, e.g., one per download, not tables to list one by one
    return any(d in TABLE_DIRS or d in RESULT_DIRS for d in dir_parts) or bool(
        dir_parts and dir_parts[-1] in DATA_DIRS
    )


def _build_tables(
    project: Project,
    repo: git.Repo,
    session: Session,
    ref: str | None,
    resolve_content: bool = True,
    *,
    current_user: User | None,
) -> list[Table]:
    """Build the list of project tables, declared and auto-detected.

    Declared tables come first, then ones only cited as question evidence,
    then whatever auto-detection finds, so the tables somebody took the
    trouble to describe lead the listing.

    Content is inlined like a figure's, since a table is unreadable without
    its rows. ``resolve_content=False`` skips the object-storage work for
    callers that only need paths and titles.
    """
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    tables: list[dict[str, Any]] = []
    known_paths: set[str] = set()
    for tbl in ck_info.get("tables") or []:
        if not isinstance(tbl, dict) or not tbl.get("path"):
            continue
        tbl = {
            k: v
            for k, v in tbl.items()
            if k in {"path", "title", "description", "stage"}
        }
        if not tbl.get("title"):
            tbl["title"] = title_from_path(tbl["path"])
        tables.append(tbl)
        known_paths.add(tbl["path"])
    # Evidence declares what it points at inline, so a question can cite a
    # table nobody listed up top. That's still a table, and this page is
    # where a reader goes looking for it.
    #
    # Evidence naming a ref of its own is the exception: this listing is of
    # one ref, and that table lives at another, where the path may not exist
    # at all. It's reachable from the question that cites it, which is the
    # only place it's a table.
    for question in ck_info.get("questions") or []:
        if not isinstance(question, dict):
            continue
        for ev in question.get("evidence") or []:
            if not isinstance(ev, dict) or ev.get("kind") != "table":
                continue
            if _evidence_ref(ev, ref) != ref:
                continue
            path = ev.get("path")
            if path and path not in known_paths:
                tables.append({"path": path, "title": title_from_path(path)})
                known_paths.add(path)
    auto: list[dict[str, Any]] = []
    # Copies a map-paths stage makes, e.g., into the paper's folder
    copies = _map_paths_outputs(ck_info)

    def _maybe_add_table(path: str, tex_text: str | None = None) -> None:
        if path in known_paths or _under_any(path, copies):
            return
        if PurePosixPath(path).suffix.lower() == ".tex":
            # Only Git-tracked TeX is checked; reading a DVC-tracked one
            # means a storage round trip per candidate file, which isn't
            # worth it when declaring the table says so directly.
            if tex_text is None or not _is_standalone_tex_table(tex_text):
                return
            parts = path.split("/")
            if any(p.startswith(".") for p in parts):
                return
            dir_parts = [p.lower() for p in parts[:-1]]
            if not any(d in TABLE_DIRS or d in RESULT_DIRS for d in dir_parts):
                return
        elif not _is_table_path(path):
            return
        auto.append({"path": path, "title": title_from_path(path)})
        known_paths.add(path)

    # Auto-detect from the repo tree
    try:
        for blob_path, blob in iter_blobs(
            repo, ref, get_path_at_ref(project, repo, ref)
        ):
            tex_text = None
            if (
                blob_path.lower().endswith(".tex")
                and blob.size <= TEX_TABLE_SIZE_LIMIT
            ):
                try:
                    tex_text = blob.data_stream.read().decode(
                        "utf-8", errors="ignore"
                    )
                except Exception:
                    tex_text = None
            _maybe_add_table(blob_path, tex_text=tex_text)
    except Exception as e:
        logger.warning(f"Failed to auto-detect tables from the tree: {e}")
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    (
        ck_info_full,
        dvc_lock_outs,
        zip_path_map,
        dvc_lock,
    ) = app.projects.get_ck_info_and_dvc_outs_from_tree(project, tree)
    # Also auto-detect tables from DVC lock outs (files stored with DVC)
    for dvc_path, dvc_out in dvc_lock_outs.items():
        if dvc_out.get("type") == "dir":
            continue
        _maybe_add_table(dvc_path)
    tables += sorted(auto, key=lambda t: t["path"])
    if not tables:
        return []
    # Resolved here, since the Session isn't safe to use from the pool below,
    # storage locations first, since refreshing a token for one commits
    storage_locations = app.projects.get_storage_locations_for_project(project)
    if resolve_content:
        app.projects.load_import_sources(
            session,
            tree,
            [tbl["path"] for tbl in tables],
            dvc_lock_outs,
            current_user,
        )
    _ = project.address
    _ = project.owner_account_name
    _ = len(project.file_locks)
    _ = current_user.id if current_user is not None else None
    # Staleness is best-effort: never let it block the listing.
    stage_statuses = {}
    try:
        dvc_yaml: dict[str, Any] = {}
        if tree.is_file("dvc.yaml"):
            dvc_yaml = load_yaml_fast(tree.read_bytes("dvc.yaml")) or {}
        stage_statuses = compute_stage_statuses(
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=storage_locations,
            cache_token=resolve_commit_sha(repo, ref),
        )
    except Exception as e:
        logger.warning(f"Failed to compute pipeline status for tables: {e}")

    def _resolve(tbl: dict[str, Any]) -> dict[str, Any]:
        if not tbl.get("stage"):
            auto_stage = find_stage_for_path(
                tbl["path"], dvc_lock, valid_stages=set(stage_statuses)
            )
            if auto_stage is not None:
                tbl["stage"] = auto_stage
        if tbl.get("stage") and tbl["stage"] in stage_statuses:
            tbl["stage_status"] = stage_statuses[tbl["stage"]].model_dump()
        if not resolve_content:
            return tbl
        try:
            item = app.projects.get_contents_from_tree(
                project=project,
                tree=tree,
                path=tbl["path"],
                ck_info=ck_info_full,
                dvc_lock_outs=dvc_lock_outs,
                zip_path_map=zip_path_map,
                storage_locations=storage_locations,
                current_user=current_user,
            )
        except Exception as e:
            # A declared table can point at a path that no longer exists at
            # this ref. It still belongs in the listing, just without rows.
            logger.warning(f"Failed to read table {tbl['path']}: {e}")
            return tbl
        if PurePosixPath(tbl["path"]).suffix.lower() not in BINARY_TABLE_EXTS:
            tbl["content"] = item.content
        tbl["url"] = item.url
        tbl["storage"] = item.storage
        return tbl

    if resolve_content and len(tables) > 1:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(8, len(tables))
        ) as pool:
            resolved = list(pool.map(_resolve, tables))
    else:
        resolved = [_resolve(tbl) for tbl in tables]
    return [Table.model_validate(tbl) for tbl in resolved]


@router.get("/projects/{owner_name}/{project_name}/tables")
def get_project_tables(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
    include_content: bool = Query(
        True,
        description=(
            "Inline each table's content. Set false for a metadata-only "
            "listing that skips object storage entirely."
        ),
    ),
) -> list[Table]:
    """Get the project's tables, declared and auto-detected."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    return _build_tables(
        project=project,
        repo=repo,
        session=session,
        ref=ref,
        resolve_content=include_content,
        current_user=current_user,
    )


def _build_publications(
    project: Project,
    repo: git.Repo,
    ref: str | None,
) -> list[Publication]:
    """Build the list of declared project publications (path/title/type),
    without base64 content, for resolving question evidence.
    """
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    publications = ck_info.get("publications", [])
    return [
        Publication.model_validate(pub)
        for pub in publications
        if isinstance(pub, dict) and pub.get("path")
    ]


@router.get("/projects/{owner_name}/{project_name}/results")
def get_project_results(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[Result]:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    results = _build_results(project=project, repo=repo, ref=ref)
    # Whether each is out of date, like a figure or table
    pipeline = pipeline_at_ref(
        repo,
        ref,
        project.owner_account_name,
        project.address,
        storage_locations=app.projects.get_storage_locations_for_project(
            project
        ),
        project_path=get_path_at_ref(project, repo, ref),
    )
    for result in results:
        result.stage = result.stage or find_stage_for_path(
            result.path, pipeline.dvc_lock, valid_stages=set(pipeline.statuses)
        )
        status = pipeline.statuses.get(result.stage) if result.stage else None
        if status is not None:
            result.stage_status = StageStatus.model_validate(
                status.model_dump()
            )
    return results


# ``figure_path`` takes the path convertor because figures live in nested
# directories ("figures/sub/plot.png"); without it the route only matches
# single-segment names, whether or not the client percent-encodes slashes.
@router.get("/projects/{owner_name}/{project_name}/figures/{figure_path:path}")
def get_project_figure(
    owner_name: str,
    project_name: str,
    figure_path: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ttl: int | None = DEFAULT_REPO_TTL,
    ref: str | None = None,
) -> Figure:
    """Get a single figure, declared or auto-detected.

    Discovery runs the same way it does for the listing, so this resolves
    every figure the listing would show -- not just the ones declared in
    calkit.yaml -- and returns them with the same comment counts and stage
    status attached.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=ttl,
        ref=ref,
        read_only=True,
    )
    ctx = _discover_figures(project=project, repo=repo, ref=ref)
    matched = [fig for fig in ctx.figures if fig["path"] == figure_path]
    if not matched:
        raise HTTPException(404, "Figure not found")
    return _resolve_figures(
        project=project,
        repo=repo,
        session=session,
        ref=ref,
        ctx=ctx,
        figures=matched[:1],
        current_user=current_user,
    )[0]


@router.post("/projects/{owner_name}/{project_name}/figures")
def post_project_figure(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    path: Annotated[str, Form()],
    title: Annotated[str, Form()],
    description: Annotated[str, Form()],
    stage: Optional[Annotated[str, Form()]] = Form(None),
    file: Optional[Annotated[UploadFile, File()]] = Form(None),
    # Who made an uploaded figure. A figure that didn't come out of a stage
    # has no other provenance, so the person uploading it stands behind it.
    created_by: Optional[Annotated[str, Form()]] = Form(None),
    created_by_name: Optional[Annotated[str, Form()]] = Form(None),
    created_with_ai: Optional[Annotated[str, Form()]] = Form(None),
) -> Figure:
    path = _normalize_artifact_file_path(path)
    if file is not None and stage is None and not created_by:
        raise HTTPException(
            422,
            "An uploaded figure needs someone to stand behind it: say who "
            "created it (created_by), or name the stage that produces it",
        )
    file_data: bytes | None = None
    full_fig_path: str | None = None
    if file is not None:
        logger.info(
            f"Received figure file {path} with content type: "
            f"{file.content_type}"
        )
    else:
        logger.info(f"Received request to create figure from {path}")
    if file is not None and stage is not None:
        raise HTTPException(
            400, "DVC outputs should be uploaded with `dvc push`"
        )
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # Handle projects that aren't yet Calkit projects
    ck_fpath = os.path.join(repo.working_dir, "calkit.yaml")
    if os.path.isfile(ck_fpath):
        ck_info = ryaml.load(Path(ck_fpath))
    else:
        ck_info = {}
    figures = ck_info.get("figures", [])
    # Make sure a figure with this path doesn't already exist
    figpaths = [fig["path"] for fig in figures]
    if path in figpaths:
        raise HTTPException(400, "A figure already exists at this path")
    if file is not None:
        # Add the file to the repo(s)
        # Save the file to the desired path
        os.makedirs(
            os.path.join(repo.working_dir, os.path.dirname(path)),
            exist_ok=True,
        )
        file_data = file.file.read()
        full_fig_path = os.path.join(repo.working_dir, path)
        with open(full_fig_path, "wb") as f:
            f.write(file_data)
        # Either git add {path} or dvc add {path}
        # If we DVC add, we'll get output like
        # To track the changes with git, run:

        #         git add figures/.gitignore figures/my-figure.png.dvc

        # To enable auto staging, run:

        #         dvc config core.autostage true
        # Initialize DVC if it's never been
        if not os.path.isdir(os.path.join(repo.working_dir, ".dvc")):
            logger.info("Calling dvc init since .dvc directory is missing")
            run_dvc_command(["init"], wdir=str(repo.working_dir), check=True)
        logger.info(f"Running dvc add {path}")
        run_dvc_command(["add", path], wdir=str(repo.working_dir), check=True)
        files_to_stage = [path + ".dvc"]
        gitignore = os.path.join(os.path.dirname(path), ".gitignore")
        if os.path.isfile(os.path.join(repo.working_dir, gitignore)):
            files_to_stage.append(gitignore)
        logger.info(f"Git-adding {files_to_stage}")
        repo.git.add(files_to_stage)
    elif not os.path.isfile(os.path.join(repo.working_dir, path)):
        raise HTTPException(
            400, "File must exist in repo if not being uploaded"
        )
    # Update figures
    fig_entry: dict[str, Any] = dict(
        path=path, title=title, description=description, stage=stage
    )
    if stage is None:
        fig_entry.pop("stage")
    if created_by and stage is None:
        person: dict[str, Any] = dict(email=created_by.strip())
        if created_by_name and created_by_name.strip():
            person["name"] = created_by_name.strip()
        if created_with_ai and created_with_ai.strip():
            person["with_ai"] = created_with_ai.strip()
        fig_entry["created_by"] = person
        try:
            CkFigure.model_validate(fig_entry)
        except ValidationError as e:
            raise HTTPException(422, f"Invalid figure: {e}")
    figures.append(fig_entry)
    ck_info["figures"] = figures
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    # Make a commit
    repo.git.commit(["-m", f"Add figure {path}"])
    # Push to GitHub, and optionally DVC remote if we used it
    push_and_expire(project, repo, repo.branches[0].name)
    url = None
    if file is not None:
        if file_data is None or full_fig_path is None:
            raise HTTPException(500, "Figure upload data missing")
        # If using the DVC remote, we can just put it in the expected location
        # since we'll have the md5 hash in the dvc file
        with open(os.path.join(repo.working_dir, path + ".dvc")) as f:
            dvc_yaml = yaml.safe_load(f)
        md5 = dvc_yaml["outs"][0]["md5"]
        # New objects go to the project's current storage
        target = get_project_storage(session, project)
        fpath = target.make_project_path(
            owner_name, project_name, f"files/md5/{md5[:2]}/{md5[2:]}"
        )
        with target.fs.open(fpath, "wb") as f:
            f.write(file_data)  # type: ignore[arg-type]
        if target.backend == "gcs" and settings.ENVIRONMENT != "local":
            remove_gcs_content_type(fpath)
        url = get_project_object_url(
            target, fpath, fname=os.path.basename(path)
        )
        # Finally, remove the figure from the cached repo
        os.remove(full_fig_path)
    return Figure(
        path=path,
        title=title,
        description=description,
        stage=stage,
        content=None,
        url=url,
    )


class CommentReply(BaseModel):
    body: str


@router.get("/projects/{owner_name}/{project_name}/comments")
def get_project_comments(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    artifact_type: str | None = None,
    artifact_path: str | None = None,
) -> list[ProjectComment]:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    query = select(ProjectComment).where(
        ProjectComment.project_id == project.id
    )
    if artifact_type is not None:
        query = query.where(ProjectComment.artifact_type == artifact_type)
    if artifact_path is not None:
        query = query.where(ProjectComment.artifact_path == artifact_path)
    # Ones moved into a LaTeX document's source are kept there now, along
    # with any replies to them
    moved = select(ProjectComment.id).where(
        ProjectComment.project_id == project.id,
        col(ProjectComment.moved_to_source).is_not(None),
    )
    query = query.where(col(ProjectComment.moved_to_source).is_(None)).where(
        or_(
            col(ProjectComment.parent_id).is_(None),
            col(ProjectComment.parent_id).not_in(moved),
        )
    )
    comments = list(session.exec(query).all())
    _sync_github_issue_resolutions(session, comments, current_user)
    return comments


def comment_artifact_label(
    artifact_type: str | None, artifact_path: str
) -> str:
    """How the artifact a comment is about reads in a sentence.

    A path names itself. A question doesn't have one -- it's identified by
    its number -- so say what the number is, or "commented on 3" is the
    whole notification.
    """
    if artifact_type == "question":
        return f"question {artifact_path}"
    return artifact_path


def comment_artifact_route(
    artifact_type: str | None, artifact_path: str
) -> str:
    """Project-relative route to the artifact a comment is about.

    Releases live at a path segment (``releases/{name}``); other artifacts
    use a ``?path=`` query on their section page. There is no comments page
    of its own, so this is where a link to a comment has to land.
    """
    # Encode so paths/names with spaces, #, ?, /, etc. don't break the link.
    encoded = quote(artifact_path, safe="")
    if artifact_type == "release":
        return f"releases/{encoded}"
    # A question has a page of its own, addressed by number.
    if artifact_type == "question":
        return f"questions/{encoded}"
    route_map = {
        "figure": "figures",
        "publication": "publications",
        "presentation": "presentations",
        "notebook": "notebooks",
        "references": "references",
        "file": "files",
    }
    route = route_map.get(artifact_type or "", "files")
    return f"{route}?path={encoded}"


def _make_comment_artifact_link(
    owner_name: str,
    project_name: str,
    artifact_type: str | None,
    artifact_path: str,
) -> str:
    """Frontend-relative deep link to the artifact a comment is about."""
    route = comment_artifact_route(artifact_type, artifact_path)
    return f"/{owner_name}/{project_name}/{route}"


@router.post("/projects/{owner_name}/{project_name}/comments")
def post_project_comment(
    owner_name: str,
    project_name: str,
    comment_in: ProjectCommentPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> ProjectComment:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
    )
    # For figure comments, verify the path exists in the repo
    if comment_in.artifact_type == "figure" and comment_in.artifact_path:
        ck_info = get_ck_info_from_repo(repo, path=project.path)
        fig_paths = {fig["path"] for fig in ck_info.get("figures", [])}
        if comment_in.artifact_path not in fig_paths:
            try:
                repo.head.commit.tree[comment_in.artifact_path]
            except KeyError:
                raise HTTPException(404)
    # Question comments are keyed by number rather than path, so check the
    # question is real -- nothing else would catch a bad one.
    if comment_in.artifact_type == "question" and comment_in.artifact_path:
        numbers = {str(q.number) for q in project.questions}
        if comment_in.artifact_path not in numbers:
            raise HTTPException(404)
    # Resolve the commit hash for the git context at comment time
    try:
        if comment_in.git_ref:
            git_rev = repo.commit(comment_in.git_ref).hexsha
        else:
            git_rev = repo.head.commit.hexsha
    except Exception:
        logger.info(
            f"Failed to resolve Git ref {comment_in.git_ref} for comment; "
            "storing without Git rev"
        )
        git_rev = None
    comment = ProjectComment(
        project_id=project.id,
        artifact_path=comment_in.artifact_path,
        artifact_type=comment_in.artifact_type,
        comment=comment_in.comment,
        highlight=comment_in.highlight.model_dump()
        if comment_in.highlight
        else None,
        user_id=current_user.id,
        parent_id=comment_in.parent_id,
        git_ref=comment_in.git_ref,
        git_rev=git_rev,
    )
    session.add(comment)
    session.flush()
    if comment_in.create_github_issue and comment_in.artifact_path:
        app_base = settings.frontend_host.rstrip("/")
        artifact_link = app_base + _make_comment_artifact_link(
            owner_name,
            project_name,
            comment_in.artifact_type,
            comment_in.artifact_path,
        )
        label = comment_artifact_label(
            comment_in.artifact_type, comment_in.artifact_path
        )
        body_lines = [
            f"Comment on [{label}]({artifact_link}):",
            "",
            comment_in.comment,
        ]
        page = None
        if comment_in.highlight:
            highlighted_text = comment_in.highlight.content.get("text", "")
            if highlighted_text:
                body_lines += ["", f"> {highlighted_text}"]
            position = comment_in.highlight.position or {}
            page = (
                position.get("pageNumber")
                if isinstance(position, dict)
                else None
            )
        body_lines += [
            "",
            make_comment_issue_footer(
                project,
                comment_in.artifact_path,
                git_rev,
                page=page if isinstance(page, int) else None,
                comment_id=str(comment.id),
                repo=repo,
            ),
        ]
        issue_url = _try_create_github_issue(
            session=session,
            current_user=current_user,
            project=project,
            title=_make_comment_title(comment_in.comment),
            body="\n".join(body_lines),
        )
        if issue_url:
            comment.external_url = issue_url
    commenter_name = current_user.full_name or current_user.account.github_name
    if comment_in.artifact_path:
        _fan_out_notifications(
            session=session,
            project=project,
            commenter_id=current_user.id,
            message=(
                f"{commenter_name} commented on "
                + comment_artifact_label(
                    comment_in.artifact_type, comment_in.artifact_path
                )
            ),
            link=_make_comment_artifact_link(
                owner_name,
                project_name,
                comment_in.artifact_type,
                comment_in.artifact_path,
            ),
        )
    session.commit()
    session.refresh(comment)
    mixpanel.track(
        current_user,
        "Posted project comment",
        {
            "owner_name": owner_name,
            "project_name": project_name,
            "artifact_type": comment_in.artifact_type,
            "has_highlight": bool(comment_in.highlight),
        },
    )
    return comment


@router.patch("/projects/{owner_name}/{project_name}/comments/{comment_id}")
def patch_project_comment(
    owner_name: str,
    project_name: str,
    comment_id: uuid.UUID,
    patch: ProjectCommentPatch,
    current_user: CurrentUser,
    session: SessionDep,
) -> ProjectComment:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    comment = session.get(ProjectComment, comment_id)
    if comment is None or comment.project_id != project.id:
        raise HTTPException(404)
    now = utcnow() if patch.resolved else None
    comment.resolved = now
    session.add(comment)
    # Cascade resolve/unresolve to all descendants
    queue = [comment_id]
    while queue:
        parent_id = queue.pop()
        children = session.exec(
            select(ProjectComment).where(ProjectComment.parent_id == parent_id)
        ).all()
        for child in children:
            child.resolved = now
            session.add(child)
            if child.id:
                queue.append(child.id)
    # The to-do its GitHub issue is listed as is done with it
    issue = re.search(r"/issues/(\d+)/?$", comment.external_url or "")
    todo = (
        session.exec(
            select(Todo).where(
                Todo.project_id == project.id,
                Todo.issue_number == int(issue.group(1)),
                col(Todo.kind).is_(None),
            )
        ).first()
        if issue
        else None
    )
    if todo is not None:
        todo.status = "done" if patch.resolved else "open"
        todo.closed = now
        todo.updated = utcnow()
        session.add(todo)
    session.commit()
    session.refresh(comment)
    if patch.resolved:
        _try_close_github_issue(session, current_user, comment.external_url)
    else:
        _try_reopen_github_issue(session, current_user, comment.external_url)
    mixpanel.user_resolved_comment(
        current_user,
        owner_name,
        project_name,
        comment.artifact_type or "project",
        patch.resolved,
    )
    return comment


@router.delete("/projects/{owner_name}/{project_name}/comments/{comment_id}")
def delete_project_comment(
    owner_name: str,
    project_name: str,
    comment_id: uuid.UUID,
    current_user: CurrentUser,
    session: SessionDep,
) -> None:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    comment = session.get(ProjectComment, comment_id)
    if comment is None or comment.project_id != project.id:
        raise HTTPException(404)
    if comment.user_id != current_user.id:
        raise HTTPException(403)
    session.delete(comment)
    session.commit()


@router.post(
    "/projects/{owner_name}/{project_name}/comments/{comment_id}/replies"
)
def post_project_comment_reply(
    owner_name: str,
    project_name: str,
    comment_id: uuid.UUID,
    reply: CommentReply,
    current_user: CurrentUser,
    session: SessionDep,
) -> ProjectComment:
    # Requires write (like posting a top-level comment): a reply can be
    # mirrored to the project's GitHub issue via the App installation token, so
    # a read-only collaborator must not be able to trigger it.
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    comment = session.get(ProjectComment, comment_id)
    if comment is None or comment.project_id != project.id:
        raise HTTPException(404)
    # Enforce one-level threading: if the target comment is itself a reply,
    # attach the new reply to its parent so the thread stays flat.
    thread_root_id = comment.parent_id if comment.parent_id else comment_id
    thread_root = (
        session.get(ProjectComment, thread_root_id)
        if thread_root_id != comment_id
        else comment
    )
    if thread_root and thread_root.moved_to_source:
        raise HTTPException(
            409, "This thread was moved into the document's source"
        )
    if thread_root and thread_root.external_url:
        _try_post_github_issue_comment(
            session, current_user, thread_root.external_url, reply.body
        )
    elif comment.external_url:
        _try_post_github_issue_comment(
            session, current_user, comment.external_url, reply.body
        )
    reply_comment = ProjectComment(
        project_id=project.id,
        artifact_path=comment.artifact_path,
        artifact_type=comment.artifact_type,
        comment=reply.body,
        user_id=current_user.id,
        parent_id=thread_root_id,
    )
    session.add(reply_comment)
    session.commit()
    session.refresh(reply_comment)
    return reply_comment


def _github_token_for_repo(
    session: Session,
    current_user: User,
    owner_repo: str,
    permissions: dict[str, str] | None = None,
) -> str | None:
    """Return a token for GitHub API calls on ``owner/repo``.

    Prefers the user's personal token; for GitHub-less collaborators (e.g.
    invite-link members) falls back to the Calkit GitHub App installation
    token so they can still open, close, and comment on issues. Returns None
    if neither is available. ``permissions`` are what an App token is
    narrowed to, e.g., ``{"actions": "read"}``, which the App's default
    token leaves out.
    """
    try:
        return users.get_github_token(session, current_user)
    except HTTPException:
        pass
    try:
        owner_name, repo_name = owner_repo.split("/", 1)
        return github.get_app_installation_token(
            owner_name, repo_name, permissions=permissions
        )
    except (github.GitHubAppNotConfigured, HTTPException) as e:
        logger.info(
            f"No GitHub token for {current_user.email} on {owner_repo}: {e}"
        )
        return None


def _make_github_authorship_prefix(user: User) -> str:
    """A one-line attribution to prepend to issues/comments a GitHub-less user
    posts through the Calkit App.

    GitHub users author under their own GitHub account, so the content already
    shows who wrote it; GitHub-less users post via the App (authored as the
    bot), so name them in the body. Returns "" for GitHub users.
    """
    if user.account.github_name is not None:
        return ""
    name = user.full_name or user.account.name
    return f"_Posted by {name} ({user.email}) via Calkit._\n\n"


def _sync_github_issue_resolutions(
    session: Session,
    comments: list[ProjectComment],
    current_user: CurrentUserOptional,
) -> None:
    """Check GitHub issue status for unresolved comments with an external_url.

    If the linked issue is closed, mark the comment resolved. Silently ignores
    any errors (rate limits, missing token, unexpected URL shape, etc.) so this
    never breaks a read request.
    """
    unresolved_with_url = [
        c for c in comments if c.external_url and c.resolved is None
    ]
    if not unresolved_with_url:
        return
    changed = False
    # Resolve a token per repo (personal token, else App install token for
    # GitHub-less users), cached so we don't re-mint per comment. Falls back to
    # unauthenticated (60 req/hr) for public repos when neither is available.
    token_by_repo: dict[str, str | None] = {}
    for comment in unresolved_with_url:
        url = str(comment.external_url)
        # Parse owner/repo/number from
        # https://github.com/{owner}/{repo}/issues/{n}
        try:
            parts = url.rstrip("/").split("/")
            issue_number = int(parts[-1])
            repo = f"{parts[-4]}/{parts[-3]}"
        except Exception:
            continue
        if repo not in token_by_repo:
            token_by_repo[repo] = (
                _github_token_for_repo(session, current_user, repo)
                if current_user is not None
                else None
            )
        headers = {"Accept": "application/vnd.github+json"}
        token = token_by_repo[repo]
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            resp = requests.get(
                f"https://api.github.com/repos/{repo}/issues/{issue_number}",
                headers=headers,
                timeout=5,
            )
            if (
                resp.status_code == 200
                and resp.json().get("state") == "closed"
            ):
                comment.resolved = utcnow()
                session.add(comment)
                changed = True
        except Exception as exc:
            logger.debug(f"GitHub issue sync failed for {url}: {exc}")
    if changed:
        session.commit()


def _make_comment_title(comment: str) -> str:
    """Extract a GitHub issue title from the first sentence of a comment.

    Strips trailing ``.`` and ``!`` but preserves ``?`` so questions read
    naturally as titles.
    """

    m = re.search(r"([.!?])\s", comment)
    if m:
        sentence = comment[: m.start() + 1]
    else:
        sentence = comment.split("\n")[0]
    sentence = sentence.rstrip()
    if sentence.endswith(".") or sentence.endswith("!"):
        sentence = sentence[:-1]
    return sentence[:256]


def _try_create_github_issue(
    session: Session,
    current_user: User,
    project: Project,
    title: str,
    body: str,
) -> str | None:
    """Create a GitHub issue on the project repo and return its URL.

    Returns None if the project has no GitHub repo or the user has no token.
    Never raises--failures are logged and silently swallowed so a missing
    token doesn't prevent the comment from being saved.
    """
    github_repo = project.github_repo
    if not github_repo:
        return None
    token = _github_token_for_repo(session, current_user, github_repo)
    if token is None:
        logger.info(
            f"Skipping GitHub issue creation for {current_user.email}: "
            "no GitHub token"
        )
        return None
    resp = requests.post(
        f"https://api.github.com/repos/{github_repo}/issues",
        json={
            "title": title,
            "body": f"{_make_github_authorship_prefix(current_user)}{body}",
        },
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=10,
    )
    if not resp.ok:
        logger.warning(
            f"GitHub issue creation failed for {github_repo}: "
            f"{resp.status_code} {resp.text}"
        )
        return None
    return resp.json().get("html_url")


def make_comment_issue_footer(
    project: Project,
    path: str,
    rev: str | None,
    source_path: str | None = None,
    line: int | None = None,
    page: int | None = None,
    comment_id: str | None = None,
    repo: git.Repo | None = None,
) -> str:
    """The end of an issue made from a comment, saying where the comment is,
    as a link to the file at the commit it was made on and as fields in an
    HTML comment that tooling can read, so the issue leads back to it.

    The project is named with its hub, e.g., ``calkit.io/someone/paper``,
    as calkit.yaml's ``hub`` names one, and keys are snake case.
    """
    from urllib.parse import urlsplit

    target = source_path or path
    # Paths are the project's, which may be in a folder of its repo, and may
    # have been in another at that commit
    folder = (
        project.path if repo is None else get_path_at_ref(project, repo, rev)
    )
    repo_target = posixpath.join(folder, target) if folder else target
    lines = []
    if project.github_repo and rev:
        url = f"https://github.com/{project.github_repo}/blob/{rev}/{repo_target}"
        where = f"`{target}`"
        if line:
            url += f"#L{line}"
            where += f" line {line}"
        if page:
            where += f", page {page}"
        lines.append(f"At [{where}]({url}) in `{rev[:7]}`.")
    hub = urlsplit(settings.frontend_host).netloc or settings.frontend_host
    fields = {
        "project": f"{hub}/{project.owner_account_name}/{project.name}",
        "path": path,
        "rev": rev,
        "source": source_path,
        "line": line,
        "page": page,
        "comment_id": comment_id,
    }
    lines.append(
        "<!-- calkit-comment\n"
        + "".join(f"{k}: {v}\n" for k, v in fields.items() if v)
        + "-->"
    )
    return "\n\n".join(lines)


def _try_edit_github_issue_body(
    session: Session,
    current_user: User,
    external_url: str,
    body: str,
) -> None:
    """Replace a linked GitHub issue's body, keeping who wrote it."""
    try:
        parts = external_url.rstrip("/").split("/")
        issue_number = int(parts[-1])
        repo = f"{parts[-4]}/{parts[-3]}"
    except Exception:
        return
    token = _github_token_for_repo(session, current_user, repo)
    if token is None:
        return
    try:
        resp = requests.patch(
            f"https://api.github.com/repos/{repo}/issues/{issue_number}",
            json={
                "body": f"{_make_github_authorship_prefix(current_user)}{body}"
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        if not resp.ok:
            logger.warning(
                f"GitHub issue edit failed for {external_url}: "
                f"{resp.status_code} {resp.text}"
            )
    except Exception as exc:
        logger.debug(f"GitHub issue edit failed for {external_url}: {exc}")


def _try_post_github_issue_comment(
    session: Session,
    current_user: User,
    external_url: str,
    body: str,
) -> str | None:
    """Post a comment to the linked GitHub issue. Returns the comment URL or None."""
    try:
        parts = external_url.rstrip("/").split("/")
        issue_number = int(parts[-1])
        repo = f"{parts[-4]}/{parts[-3]}"
    except Exception:
        return None
    token = _github_token_for_repo(session, current_user, repo)
    if token is None:
        logger.debug("Skipping GitHub issue comment: no token")
        return None
    try:
        resp = requests.post(
            f"https://api.github.com/repos/{repo}/issues/{issue_number}/comments",
            json={
                "body": f"{_make_github_authorship_prefix(current_user)}{body}"
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        if not resp.ok:
            logger.warning(
                f"GitHub issue comment failed for {external_url}: "
                f"{resp.status_code} {resp.text}"
            )
            return None
        return resp.json().get("html_url")
    except Exception as exc:
        logger.debug(f"GitHub issue comment failed for {external_url}: {exc}")
        return None


def _try_reopen_github_issue(
    session: Session,
    current_user: User,
    external_url: str | None,
) -> None:
    """Reopen the linked GitHub issue if one exists.

    Silently ignores any errors so a missing token or unexpected URL never
    prevents the comment from being unresolved.
    """
    if not external_url:
        return
    try:
        parts = external_url.rstrip("/").split("/")
        issue_number = int(parts[-1])
        repo = f"{parts[-4]}/{parts[-3]}"
    except Exception:
        return
    token = _github_token_for_repo(session, current_user, repo)
    if token is None:
        logger.debug("Skipping GitHub issue reopen: no token")
        return
    try:
        resp = requests.patch(
            f"https://api.github.com/repos/{repo}/issues/{issue_number}",
            json={"state": "open"},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        if not resp.ok:
            logger.warning(
                f"GitHub issue reopen failed for {external_url}: "
                f"{resp.status_code} {resp.text}"
            )
    except Exception as exc:
        logger.debug(f"GitHub issue reopen failed for {external_url}: {exc}")


def _try_close_github_issue(
    session: Session,
    current_user: User,
    external_url: str | None,
) -> None:
    """Close the linked GitHub issue if one exists.

    Silently ignores any errors so a missing token or unexpected URL never
    prevents the comment from being resolved.
    """
    if not external_url:
        return
    try:
        parts = external_url.rstrip("/").split("/")
        issue_number = int(parts[-1])
        repo = f"{parts[-4]}/{parts[-3]}"
    except Exception:
        return
    token = _github_token_for_repo(session, current_user, repo)
    if token is None:
        logger.debug("Skipping GitHub issue close: no token")
        return
    try:
        resp = requests.patch(
            f"https://api.github.com/repos/{repo}/issues/{issue_number}",
            json={"state": "closed"},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        if not resp.ok:
            logger.warning(
                f"GitHub issue close failed for {external_url}: "
                f"{resp.status_code} {resp.text}"
            )
    except Exception as exc:
        logger.debug(f"GitHub issue close failed for {external_url}: {exc}")


def _fan_out_notifications(
    session: Session,
    project: Project,
    commenter_id: uuid.UUID,
    message: str,
    link: str,
) -> None:
    """Create Notification rows for all project members except the commenter."""
    # Collect user IDs: project owner + anyone with explicit access
    recipient_ids: set[uuid.UUID] = set()
    owner_account = session.get(Account, project.owner_account_id)
    if owner_account and owner_account.user_id:
        recipient_ids.add(owner_account.user_id)
    access_rows = session.exec(
        select(UserProjectAccess).where(
            UserProjectAccess.project_id == project.id,
            or_(
                UserProjectAccess.role_id.is_not(None),
                UserProjectAccess.github_access.is_not(None),
            ),
        )
    ).fetchall()
    for row in access_rows:
        recipient_ids.add(row.user_id)
    recipient_ids.discard(commenter_id)
    for uid in recipient_ids:
        session.add(
            Notification(
                user_id=uid,
                project_id=project.id,
                message=message,
                link=link,
            )
        )


def _sync_datasets_with_db(
    ck_info: dict, project: Project, session: Session
) -> Project:
    datasets_ck = list(ck_info.get("datasets", []))
    datasets = deepcopy(datasets_ck)
    # Convert imported_from from dict to str for saving in the database
    for ds in datasets:
        if "imported_from" in ds:
            if isinstance(ds["imported_from"], dict):
                prj = ds["imported_from"].get("project")
                path = ds["imported_from"].get("path")
                if prj is None:
                    ds["imported_from"] = None
                else:
                    imported_from = prj
                    if path is not None:
                        imported_from += "/" + path
                    ds["imported_from"] = imported_from
    logger.info(f"Found {len(datasets)} datasets in Calkit info")
    # Put these in the database idempotently
    existing_datasets = project.datasets
    logger.info(f"Found {len(existing_datasets)} existing datasets in DB")
    # First update any existing datasets, identified by path
    existing_keyed_by_path = {ds.path: ds for ds in existing_datasets}
    update_keyed_by_path = {ds["path"]: ds for ds in datasets}
    for path, ds in existing_keyed_by_path.items():
        if path in update_keyed_by_path:
            logger.info(f"Updating dataset with path: {path}")
            ds.sqlmodel_update(update_keyed_by_path[path])
        else:
            logger.info(f"Deleting dataset with path: {path}")
            session.delete(ds)
    # Now add any new ones missing
    for path, ds in update_keyed_by_path.items():
        if path not in existing_keyed_by_path:
            logger.info(f"Adding new dataset at path: {path}")
            project.datasets.append(
                Dataset.model_validate(ds, update=dict(project_id=project.id))
            )
    session.commit()
    session.refresh(project)
    return project


@router.get("/projects/{owner_name}/{project_name}/datasets")
def get_project_datasets(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[DatasetPublic]:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    # Read the datasets file from the repo
    ck_info = get_ck_info(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    project = _sync_datasets_with_db(
        ck_info=ck_info, project=project, session=session
    )
    # Provenance as written in calkit.yaml, keyed by path
    by_path: dict[str, dict] = {
        ds["path"]: ds
        for ds in ck_info.get("datasets", []) or []
        if isinstance(ds, dict) and ds.get("path")
    }
    out = []
    for row in project.datasets:
        ck = by_path.get(row.path, {})
        imported = ck.get("imported_from")
        created = ck.get("created_by")
        if isinstance(created, dict):
            created = [created]
        out.append(
            DatasetPublic.model_validate(
                row,
                update=dict(
                    imported_from_info=calkit.provenance.get_import_info(
                        imported
                    ),
                    created_by=created if created else None,
                ),
            )
        )
    return out


@router.get("/projects/{owner_name}/{project_name}/datasets/{path:path}")
def get_project_dataset(
    path: str,
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    filter_paths: list[str] | None = Query(default=None),
    ref: str | None = None,
) -> DatasetForImport:
    logger.info(f"Received request to get dataset with path: {path}")
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    # Read the datasets file from the repo
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
    )
    git_rev = repo.git.rev_parse(["HEAD"])
    repo_dir = repo.working_dir
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    datasets = ck_info.get("datasets", [])
    # First check if this path is even a dataset
    ds = None
    for dsi in datasets:
        if dsi.get("path") == path:
            ds = dsi
            break
    if ds is None:
        raise HTTPException(404, f"Dataset at path {path} does not exist")
    # The import model keeps imported_from as a string; a structured origin
    # (DOI, URL, Git) is carried as JSON rather than dropped
    ds = dict(ds)
    if isinstance(ds.get("imported_from"), dict):
        ds["imported_from"] = json.dumps(dict(ds["imported_from"]))
    # Is this dataset tracked with Git?
    # If so, our response will be different
    git_files = repo.git.ls_files(path)
    if git_files:
        git_files = git_files.split("\n")
    else:
        git_files = []
    if git_files:
        logger.info(f"Dataset at {path} is kept in Git")
        if filter_paths:
            logger.info(f"Filtering paths for patterns: {filter_paths}")
            filtered_git_files = []
            for f in git_files:
                for pattern in filter_paths:
                    if fnmatch(f, pattern) and f not in filtered_git_files:
                        filtered_git_files.append(f)
            git_files = filtered_git_files
        git_import = dict(files=git_files)
        return DatasetForImport.model_validate(
            ds | dict(git_import=git_import, git_rev=git_rev)
        )
    # The dataset is not in Git, so check DVC
    # Load DVC pipeline and lock files if they exist
    dvc_out = dict(
        remote=f"calkit:{owner_name}/{project_name}",
        push=False,
    )
    dvc_lock_fpath = os.path.join(repo_dir, "dvc.lock")
    dvc_lock = {}
    if os.path.isfile(dvc_lock_fpath):
        with open(dvc_lock_fpath) as f:
            dvc_lock = yaml.safe_load(f)
        # Expand all DVC lock outs
        dvc_lock_outs = expand_dvc_lock_outs(
            dvc_lock,
            owner_name=owner_name,
            project_name=project_name,
            storage_locations=app.projects.get_storage_locations_for_project(
                project
            ),
            get_sizes=True,
        )
        logger.info(f"Read {len(dvc_lock_outs)} DVC lock outputs")
    else:
        dvc_lock_outs = {}
    # Create the DVC import object
    # We need to know the MD5 hash
    stage_name = ds.get("stage")
    if stage_name is None:
        logger.info("No stage defined for dataset")
        dvc_fp = os.path.join(repo_dir, path + ".dvc")
        if os.path.isfile(dvc_fp):
            logger.info(f"Repo has a .dvc file for {path}")
            with open(dvc_fp) as f:
                dvo = yaml.safe_load(f)["outs"][0]
            dvc_out |= dvo
            ds["dvc_import"] = dict(outs=[dvc_out])
            ds["git_rev"] = git_rev
            return DatasetForImport.model_validate(ds)
        elif path in dvc_lock_outs:
            logger.info(f"Found {path} in DVC lock outputs")
            dvo = dvc_lock_outs[path]
            dvc_out |= dvo
            ds["dvc_import"] = dict(outs=[dvc_out])
            ds["git_rev"] = git_rev
            return DatasetForImport.model_validate(ds)
        else:
            # No stage and no .dvc file -- error
            logger.info("No stage nor .dvc file found")
            raise HTTPException(404)
    else:
        logger.info(f"Looking up contents based on stage {stage_name}")
        pipeline_fpath = os.path.join(repo_dir, "dvc.yaml")
        if not os.path.isfile(pipeline_fpath):
            logger.info("No dvc.yaml file")
            raise HTTPException(400, "dvc.yaml file missing")
        with open(pipeline_fpath) as f:
            pipeline = yaml.safe_load(f)
        dvc_lock_fpath = os.path.join(repo_dir, "dvc.lock")
        if not os.path.isfile(dvc_lock_fpath):
            logger.info("No dvc.lock file")
            raise HTTPException(400, "dvc.lock file missing")
        out = output_from_pipeline(
            path=path,
            stage_name=stage_name,
            pipeline=pipeline,
            lock=dvc_lock,
        )
        if out is None:
            logger.info("Searching through DVC lock outs")
            if path in dvc_lock_outs:
                logger.info(f"Found {path} in DVC lock outputs")
                if filter_paths is not None:
                    filtered_outs = []
                    filtered_paths = []
                    # The out should now be a list of outs
                    for fpath, out_i in dvc_lock_outs.items():
                        for pattern in filter_paths:
                            if (
                                fnmatch(fpath, pattern)
                                and fpath not in filtered_paths
                                and out_i.get("type") == "file"
                            ):
                                filtered_paths.append(fpath)
                                filtered_outs.append(out_i)
                    out = filtered_outs
                else:
                    out = dvc_lock_outs[path]
        if out is None:
            logger.info("Cannot find DVC object")
            raise HTTPException(400, "Cannot find DVC object")
        if isinstance(out, list):
            if not out:
                logger.info("Filtered data is empty")
                raise HTTPException(400, "Filtered data is empty")
            logger.info(f"Creating outs from filtered: {out}")
            dvc_outs = [dvc_out | out_i for out_i in out]
            ds["dvc_import"] = dict(outs=dvc_outs)
        else:
            dvc_out |= out
            ds["dvc_import"] = dict(outs=[dvc_out])
        ds["git_rev"] = git_rev
        return DatasetForImport.model_validate(ds)


class CreatorPost(BaseModel):
    """Someone credited with creating a dataset.

    Everything is optional here; that a person needs an email or an ORCID
    is enforced by the calkit model this is validated through, so the rule
    lives in one place rather than being restated and left to drift.
    """

    email: str | None = None
    name: str | None = None
    orcid: str | None = None
    # Generative AI tools this person used, disclosed per person; the same
    # shape the calkit model takes
    with_ai: str | list[str] | None = None


class ImportedFromPost(BaseModel):
    """Where a dataset came from, as one of four mutually exclusive kinds.

    Sent flat rather than as a tagged union so the generated client has one
    shape to build; exactly which kind it is falls out of which field is
    set, and that's checked below rather than trusted.
    """

    # Another Calkit project, by "owner/name".
    project: str | None = None
    # For a project import: which path within it, and at which revision.
    path: str | None = None
    git_rev: str | None = None
    url: str | None = None
    doi: str | None = None
    # A Git repo that isn't a Calkit project. Flat, like the project
    # fields above and like calkit.yaml: 'path' is inside imported_from
    # either way, and the source-naming key beside it says what it is a
    # path within.
    git_repo_url: str | None = None
    # None means the default branch's current head, which is fetched and
    # then recorded by its commit, so the entry is pinned either way
    git_ref: str | None = None
    # Aliased type: the field is also called `date`, and under Python 3.14's
    # lazy annotations a bare `date` here resolves to this field's default.
    date: date_type | None = None

    @model_validator(mode="after")
    def _doi_urls_are_dois(self) -> "ImportedFromPost":
        """A doi.org link pasted as a URL is a DOI, and is kept as one.

        The DOI is the durable identifier; the URL is just one way to
        reach it. Recording the DOI also lets the fetch go through the
        archive's API rather than a landing page.
        """
        if self.url and not self.doi:
            doi = app.imports.doi_from_url(self.url)
            if doi:
                self.doi = doi
                self.url = None
        if self.doi:
            self.doi = app.imports.normalize_doi(self.doi)
        return self

    def kind(self) -> str:
        """Which of the four sources this is.

        Raises if it doesn't name exactly one, since a dataset whose
        provenance is ambiguous is worse than one with none recorded.
        """
        kinds = [
            k
            for k in ["project", "url", "doi", "git_repo_url"]
            if getattr(self, k) is not None
        ]
        if len(kinds) != 1:
            raise HTTPException(
                422,
                "An imported dataset must name exactly one source: a "
                "project, a URL, a DOI, or a Git repo",
            )
        return "git" if kinds[0] == "git_repo_url" else kinds[0]

    def to_ck_dict(self) -> dict[str, Any]:
        """Render the calkit.yaml form of this source."""
        kind = self.kind()
        out: dict[str, Any] = {}
        if kind == "project":
            out["project"] = self.project
            if self.path:
                out["path"] = self.path
            if self.git_rev:
                out["git_rev"] = self.git_rev
            # A project import is pinned by git_rev, so a retrieval date
            # would be a second, weaker answer to the same question.
            return out
        if kind == "url":
            out["url"] = self.url
        elif kind == "doi":
            out["doi"] = self.doi
        else:
            out["git_repo_url"] = self.git_repo_url
            if self.path:
                out["path"] = self.path
            if self.git_ref:
                out["git_ref"] = self.git_ref
            if self.git_rev:
                out["git_rev"] = self.git_rev
        if self.date is not None:
            out["date"] = self.date.isoformat()
        return out


class DatasetPost(BaseModel):
    """A dataset to declare, however it came to be part of the project."""

    path: str
    title: str | None = None
    description: str | None = None
    tabular: bool | None = None
    # The pipeline stage that produces it, for data the project generates.
    stage: str | None = None
    # Who created (collected or measured) it for this project, which is what
    # marks it as primary; primary data has no upstream source to point at.
    created_by: list[CreatorPost] | None = None
    imported_from: ImportedFromPost | None = None


@router.post("/projects/{owner_name}/{project_name}/datasets")
def post_project_dataset(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: DatasetPost,
) -> Dataset:
    """Declare a dataset, imported or already in the repo.

    One route for every way a dataset joins a project: pick a path that's
    already there (collected, or produced by a stage), or name where it was
    imported from. Which one it is decides whether the path has to exist
    yet -- an import names data that hasn't been fetched.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    if req.created_by and req.imported_from is not None:
        raise HTTPException(
            422, "A dataset can be created here or imported, not both"
        )
    if req.imported_from is None and not (req.title and req.description):
        raise HTTPException(
            400, "Non-imported datasets must have titles and descriptions"
        )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = app.projects.get_ck_info_from_repo(repo=repo, path=project.path)
    datasets = ck_info.get("datasets", [])
    if req.path in [ds.get("path") for ds in datasets]:
        raise HTTPException(400, "Dataset already exists")
    # An import names data that isn't here yet, and a stage names data the
    # pipeline hasn't produced yet. Anything else has to already be in the
    # project, or the entry points at nothing.
    if req.imported_from is None and not req.stage:
        local_path = os.path.join(repo.working_dir, req.path)
        zip_path_map = get_zip_path_map_from_repo(repo=repo, path=project.path)
        # Tracked by Git (the checkout has it), tracked by DVC (a .dvc
        # pointer stands in for content that isn't pulled), or inside a
        # tracked zip. DVC-tracked data is checked by pointer rather than by
        # the file itself, which is absent in a fresh clone.
        dvc_outs = app.projects.dvc_outputs_from_tree(
            project=project,
            tree=app.projects.get_repo_tree_for_ref(
                repo, ref=None, path=project.path
            ),
        )
        exists = (
            os.path.isfile(local_path)
            or os.path.isdir(local_path)
            or os.path.isfile(local_path + ".dvc")
            or req.path in zip_path_map
            or req.path in dvc_outs
            # A directory tracked by DVC covers the paths under it.
            or any(
                out == req.path or req.path.startswith(f"{out}/")
                for out in dvc_outs
            )
        )
        if not exists:
            raise HTTPException(
                400,
                f"'{req.path}' is not tracked by Git or DVC in this project. "
                "Add and commit it first, or say where it was imported from.",
            )
    ds: dict[str, Any] = {"path": req.path}
    for key in ["title", "description", "tabular", "stage"]:
        value = getattr(req, key)
        if value is not None:
            ds[key] = value
    if req.created_by:
        # One creator stays a mapping rather than a one-item list, which is
        # what the docs show and what reads best in calkit.yaml.
        creators = [c.model_dump(exclude_none=True) for c in req.created_by]
        ds["created_by"] = creators[0] if len(creators) == 1 else creators
    if req.imported_from is not None:
        ds["imported_from"] = req.imported_from.to_ck_dict()
    # An import from a DOI, a URL, or a Git repo is fetched now, so the
    # declaration and the data arrive together. A project import is left to
    # `calkit import dataset`, which pulls it through DVC on the machine
    # that needs it.
    fetch_kind = req.imported_from.kind() if req.imported_from else None
    storage: str | None = None
    if fetch_kind == "project":
        # The same thing `calkit import dataset` does: DVC-tracked data
        # becomes a .dvc pointer at the source project's remote, so the
        # bytes stay in one place and `dvc pull` fetches them; Git-tracked
        # files are copied in. Either way the path is real afterwards.
        assert req.imported_from is not None
        wdir = str(repo.working_dir)
        src_spec = str(req.imported_from.project)
        try:
            src_owner, src_project = src_spec.strip("/").split("/", 1)
        except ValueError:
            raise HTTPException(422, "Project should be given as owner/name")
        src_path = req.imported_from.path or req.path
        if os.path.exists(os.path.join(wdir, req.path)) or os.path.isfile(
            os.path.join(wdir, req.path + ".dvc")
        ):
            raise HTTPException(400, f"'{req.path}' already exists")
        info = get_project_dataset(
            path=src_path,
            owner_name=src_owner,
            project_name=src_project,
            current_user=current_user,
            session=session,
            filter_paths=None,
            ref=None,
        )
        if info.dvc_import is not None:
            remote_name = f"calkit:{src_owner}/{src_project}"
            run_dvc_command(
                [
                    "remote",
                    "add",
                    "-f",
                    remote_name,
                    f"ck://{src_owner}/{src_project}",
                ],
                wdir=wdir,
                check=True,
            )
            repo.git.add(".dvc/config")
            dvc_fpath = req.path + ".dvc"
            dvc_dir = os.path.dirname(dvc_fpath)
            os.makedirs(os.path.join(wdir, dvc_dir) or wdir, exist_ok=True)
            dvc_import = info.dvc_import.model_dump()
            outs = dvc_import.get("outs") or []
            # Paths in a .dvc file are relative to the file itself
            if len(outs) > 1:
                for out in outs:
                    out["path"] = os.path.relpath(out["path"], dvc_dir or ".")
                    out["remote"] = remote_name
            elif outs:
                outs[0]["path"] = os.path.basename(req.path)
                outs[0]["remote"] = remote_name
            dvc_import["outs"] = outs
            ryaml.dump(dvc_import, Path(wdir, dvc_fpath))
            repo.git.add(dvc_fpath)
            gitignore_path = os.path.join(wdir, ".gitignore")
            existing_ignore = (
                open(gitignore_path).read()
                if os.path.isfile(gitignore_path)
                else ""
            )
            if req.path not in existing_ignore.split("\n"):
                with open(gitignore_path, "w") as f:
                    f.write(existing_ignore.rstrip() + "\n" + req.path + "\n")
                repo.git.add(".gitignore")
            storage = "dvc-import"
        elif info.git_import is not None:
            src_repo = get_repo(
                project=app.projects.get_project(
                    session=session,
                    owner_name=src_owner,
                    project_name=src_project,
                    current_user=current_user,
                    min_access_level="read",
                ),
                user=current_user,
                session=session,
                ttl=DEFAULT_REPO_TTL,
            )
            files = info.git_import.files
            for f_rel in files:
                src_file = os.path.join(str(src_repo.working_dir), f_rel)
                if len(files) == 1 and f_rel == src_path:
                    dest_file = os.path.join(wdir, req.path)
                else:
                    dest_file = os.path.join(
                        wdir, req.path, os.path.relpath(f_rel, src_path)
                    )
                os.makedirs(os.path.dirname(dest_file) or wdir, exist_ok=True)
                shutil.copy2(src_file, dest_file)
            size = calkit.get_size(os.path.join(wdir, req.path))
            if size < calkit.core.DVC_SIZE_THRESH_BYTES:
                storage = "git"
                repo.git.add(req.path)
            else:
                storage = "dvc"
                if not os.path.isdir(os.path.join(wdir, ".dvc")):
                    run_dvc_command(["init"], wdir=wdir, check=True)
                run_dvc_command(["add", req.path], wdir=wdir, check=True)
                repo.git.add([req.path + ".dvc"])
                gitignore = os.path.join(
                    os.path.dirname(req.path), ".gitignore"
                )
                if os.path.isfile(os.path.join(wdir, gitignore)):
                    repo.git.add(gitignore)
        else:
            raise HTTPException(
                400, f"{src_spec}/{src_path} has nothing to import"
            )
        ds["imported_from"] = dict(
            project=f"{src_owner}/{src_project}",
            path=src_path,
            git_rev=info.git_rev,
        )
    if fetch_kind in ("url", "doi", "git"):
        wdir = str(repo.working_dir)
        assert req.imported_from is not None
        if os.path.exists(os.path.join(wdir, req.path)):
            raise HTTPException(400, f"'{req.path}' already exists")
        # A multi-file record lands in a folder even when a file name was
        # given, so the path written to calkit.yaml is the one that exists
        landed = req.path
        if fetch_kind == "url":
            url = str(req.imported_from.url)
            name = posixpath.basename(urlparse(url).path) or "download"
            landed, _ = app.imports.fetch_files({name: url}, wdir, req.path)
        elif fetch_kind == "doi":
            files = app.imports.resolve_doi_files(str(req.imported_from.doi))
            landed, _ = app.imports.fetch_files(files, wdir, req.path)
        else:
            src = req.imported_from
            assert src.git_repo_url is not None
            commit = app.imports.fetch_git_path(
                src.git_repo_url,
                src.git_ref or src.git_rev,
                src.path,
                wdir,
                req.path,
            )
            # What's recorded is the commit that was fetched: a request
            # without one (the default branch's head) is pinned from here
            # on, like any other
            entry = ds.get("imported_from")
            if isinstance(entry, dict):
                entry["git_rev"] = commit
        if landed != req.path:
            if landed in [d.get("path") for d in datasets] or os.path.exists(
                os.path.join(wdir, landed + ".dvc")
            ):
                shutil.rmtree(os.path.join(wdir, landed), ignore_errors=True)
                raise HTTPException(
                    400,
                    f"The record has several files, which go in a folder, "
                    f"and '{landed}' is already taken",
                )
            ds["path"] = landed
        # Small goes in Git, large in DVC, the same rule as `calkit add`
        size = calkit.get_size(os.path.join(wdir, landed))
        if size < calkit.core.DVC_SIZE_THRESH_BYTES:
            storage = "git"
            repo.git.add(landed)
        else:
            storage = "dvc"
            if not os.path.isdir(os.path.join(wdir, ".dvc")):
                run_dvc_command(["init"], wdir=wdir, check=True)
            run_dvc_command(["add", landed], wdir=wdir, check=True)
            to_stage = [landed + ".dvc"]
            gitignore = os.path.join(os.path.dirname(landed), ".gitignore")
            if os.path.isfile(os.path.join(wdir, gitignore)):
                to_stage.append(gitignore)
            repo.git.add(to_stage)
    # Validated against the models that own calkit.yaml, so this route can't
    # write a shape the CLI would later reject.
    try:
        if req.imported_from is not None:
            CkImportedDataset.model_validate(ds)
        else:
            CkDataset.model_validate(ds)
    except ValidationError as e:
        raise HTTPException(422, f"Invalid dataset: {e}")
    datasets.append(ds)
    ck_info["datasets"] = datasets
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", f"Add dataset {ds['path']}"])
    push_and_expire(project, repo)
    if storage == "dvc":
        # The pointer is pushed with Git; the bytes go to this project's
        # object storage so a clone can pull them
        _push_dvc_cache_to_storage(
            repo_dir=str(repo.working_dir),
            target=get_project_storage(session, project),
            owner_name=project.owner_account_name,
            project_name=project.address,
        )
    if req.imported_from is not None:
        source = req.imported_from.kind()
    elif req.created_by:
        source = "created"
    else:
        source = "stage" if req.stage else "existing"
    mixpanel.user_added_dataset(
        user=current_user,
        owner_name=project.owner_account_name,
        project_name=project.address,
        source=source,
    )
    # TODO: Put datasets into database
    return Dataset.model_validate(
        ds
        | dict(
            project_id=project.id,
            id=uuid.uuid4(),
            # The DB model still stores this as a string; the structured
            # form is what lives in calkit.yaml, so it's sent as JSON a
            # client can parse rather than a Python repr it can't.
            imported_from=(
                json.dumps(ds["imported_from"])
                if "imported_from" in ds
                else None
            ),
        )
    )


def _valid_dataset_size(content_length: int = Header(lt=50_000_000)):
    """Check content length header.

    From https://github.com/fastapi/fastapi/issues/362#issuecomment-584104025
    """
    return content_length


@router.post(
    "/projects/{owner_name}/{project_name}/datasets/upload",
    dependencies=[Depends(_valid_dataset_size)],
)
def post_project_dataset_upload(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    path: Annotated[str, Form()],
    title: Annotated[str, Form()],
    description: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    # Whoever created (collected or measured) the data, when it's primary
    # data rather than a file from somewhere else; recorded as the
    # dataset's provenance, the same way a figure's creator is. The email
    # is what identifies them; the name is a courtesy for readers.
    created_by: Optional[Annotated[str, Form()]] = Form(None),
    created_by_name: Optional[Annotated[str, Form()]] = Form(None),
    # Where the file is tracked. Unset applies the same rule as `calkit
    # add`: small files go in Git, large ones in DVC.
    storage: Optional[Annotated[Literal["git", "dvc"], Form()]] = Form(None),
) -> Dataset:
    logger.info(
        f"Received dataset file {path} with content type: {file.content_type}"
    )
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # Handle projects that aren't yet Calkit projects
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    datasets = ck_info.get("datasets", [])
    # Make sure a dataset with this path doesn't already exist
    dspaths = [ds["path"] for ds in datasets]
    if path in dspaths:
        raise HTTPException(400, "A dataset already exists at this path")
    # Add the file to the repo(s)
    # Save the file to the desired path
    os.makedirs(
        os.path.join(repo.working_dir, os.path.dirname(path)),
        exist_ok=True,
    )
    file_data = file.file.read()
    full_ds_path = os.path.join(repo.working_dir, path)
    with open(full_ds_path, "wb") as f:
        f.write(file_data)
    if storage is None:
        storage = (
            "git"
            if len(file_data) < calkit.core.DVC_SIZE_THRESH_BYTES
            else "dvc"
        )
    url: str | None = None
    if storage == "git":
        # A small file is simplest as a plain Git-tracked file: no pointer,
        # no object storage round trip, readable straight from the repo.
        logger.info(f"Git-adding {path}")
        repo.git.add(path)
    else:
        # Initialize DVC if it's never been
        if not os.path.isdir(os.path.join(repo.working_dir, ".dvc")):
            logger.info("Calling dvc init since .dvc directory is missing")
            run_dvc_command(["init"], wdir=str(repo.working_dir), check=True)
        logger.info(f"Running dvc add {path}")
        run_dvc_command(["add", path], wdir=str(repo.working_dir), check=True)
        files_to_stage = [path + ".dvc"]
        gitignore = os.path.join(os.path.dirname(path), ".gitignore")
        if os.path.isfile(os.path.join(repo.working_dir, gitignore)):
            files_to_stage.append(gitignore)
        logger.info(f"Git-adding {files_to_stage}")
        repo.git.add(files_to_stage)
    ds: dict[str, Any] = dict(path=path, title=title, description=description)
    if created_by:
        person: dict[str, str] = dict(email=created_by.strip())
        if created_by_name and created_by_name.strip():
            person["name"] = created_by_name.strip()
        ds["created_by"] = [person]
        try:
            CkDataset.model_validate(ds)
        except ValidationError as e:
            raise HTTPException(422, f"Invalid dataset: {e}")
    datasets.append(ds)
    ck_info["datasets"] = datasets
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    # Make a commit
    repo.git.commit(["-m", f"Add dataset {path}"])
    # Push to GitHub, and optionally DVC remote if we used it
    push_and_expire(project, repo)
    if storage == "dvc":
        # If using the DVC remote, we can just put it in the expected
        # location since we'll have the md5 hash in the dvc file
        with open(os.path.join(repo.working_dir, path + ".dvc")) as f:
            dvc_yaml = yaml.safe_load(f)
        md5 = dvc_yaml["outs"][0]["md5"]
        # New objects go to the project's current storage
        target = get_project_storage(session, project)
        fpath = target.make_project_path(
            owner_name, project_name, f"files/md5/{md5[:2]}/{md5[2:]}"
        )
        with target.fs.open(fpath, "wb") as f:
            f.write(file_data)
        if target.backend == "gcs" and settings.ENVIRONMENT != "local":
            remove_gcs_content_type(fpath)
        url = get_project_object_url(
            target, fpath, fname=os.path.basename(path)
        )
        # Finally, remove the dataset from the cached repo
        os.remove(full_ds_path)
    # TODO: Put this dataset into the database
    return Dataset(
        project_id=project.id,
        id=uuid.uuid4(),  # TODO: Should be in DB
        path=path,
        title=title,
        description=description,
        content=None,
        url=url,
    )


@router.get("/projects/{owner_name}/{project_name}/publications")
def get_project_publications(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
    include_content: bool = Query(
        False,
        description=(
            "Inline each publication's content rather than leaving the "
            "caller to fetch it from the returned URL. Off by default: a "
            "listing only needs the metadata, and one PDF can otherwise be "
            "almost the whole response. Content is still inlined for a file "
            "with no URL, since there would be no other way to reach it."
        ),
    ),
) -> list[Publication]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    # Read declared metadata at the requested ref. get_repo only fetches a
    # ref, it does not check it out, so reading the working tree would return
    # the default branch's publications/pipeline.
    ck_info = app.projects.get_ck_info_for_ref(
        project=project, repo=repo, ref=ref
    )
    pipeline = app.projects.get_dvc_pipeline_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    publications = ck_info.get("publications", [])
    overleaf_info = calkit.overleaf.get_sync_info(
        wdir=repo.working_dir, ck_info=ck_info, fix_legacy=False
    )
    resp = []
    # LaTeX stages that keep diffs, validated so their diff paths come out
    # the same as the CLI's
    latex_stages: dict[str, CkLatexStage] = {}
    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage_name, stage_def in ck_stages.items():
        if (
            not isinstance(stage_def, dict)
            or stage_def.get("kind") != "latex"
            or not stage_def.get("diffs")
        ):
            continue
        try:
            latex_stages[stage_name] = CkLatexStage.model_validate(stage_def)
        except ValidationError as e:
            logger.warning(f"Invalid LaTeX stage '{stage_name}': {e}")
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    (
        ck_info_full,
        dvc_lock_outs,
        zip_path_map,
        dvc_lock,
    ) = app.projects.get_ck_info_and_dvc_outs_from_tree(project, tree)
    # Staleness is best-effort: never let it block the publication listing.
    stage_statuses = {}
    try:
        stage_statuses = compute_stage_statuses(
            dvc_yaml=pipeline,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=app.projects.get_storage_locations_for_project(
                project
            ),
            cache_token=resolve_commit_sha(repo, ref),
        )
    except Exception as e:
        logger.warning(
            f"Failed to compute pipeline status for publications: {e}"
        )
    for pub in publications:
        # calkit.yaml is hand-written: an entry that isn't a mapping, or has
        # no path, names no file, so there's nothing to list for it.
        if not isinstance(pub, dict) or not pub.get("path"):
            continue
        if not pub.get("stage"):
            auto_stage = find_stage_for_path(pub["path"], dvc_lock)
            if auto_stage is not None:
                pub["stage"] = auto_stage
        if pub.get("stage"):
            pub["stage_info"] = pipeline.get("stages", {}).get(pub["stage"])
            pub["calkit_stage"] = (
                (ck_info.get("pipeline") or {})
                .get("stages", {})
                .get(pub["stage"])
            )
            if pub["stage"] in stage_statuses:
                pub["stage_status"] = stage_statuses[pub["stage"]].model_dump()
        # See if we can fetch the content for this publication
        if "path" in pub:
            try:
                item = app.projects.get_contents_from_tree(
                    project=project,
                    tree=tree,
                    path=pub["path"],
                    ck_info=ck_info_full,
                    dvc_lock_outs=dvc_lock_outs,
                    zip_path_map=zip_path_map,
                    current_user=current_user,
                )
                # Only worth omitting when there's a URL to fetch it from:
                # a file small enough to live in Git rather than object
                # storage has no URL, and dropping its content would leave
                # nothing to render.
                pub["content"] = (
                    item.content if include_content or not item.url else None
                )
                pub["storage"] = item.storage
                # Prioritize URL if already defined
                if "url" not in pub:
                    pub["url"] = item.url
                # Patch in Overleaf info if we have it
                if "overleaf" not in pub:
                    pubdir = Path(os.path.dirname(pub["path"])).as_posix()
                    if pubdir in overleaf_info:
                        pub["overleaf"] = overleaf_info[pubdir] | {
                            "wdir": pubdir
                        }
            except HTTPException as e:
                logger.warning(
                    f"Failed to get publication at path {pub['path']}: {e}"
                )
        # What it's written in, from the stage that builds it, or itself
        pub["source_path"] = get_document_paths(pub.get("calkit_stage"))[0]
        # Diffs of the LaTeX stage that builds it, matched by name, or by
        # its PDF for a publication that doesn't name its stage
        latex_stage_name = next(
            (
                name
                for name, stage in latex_stages.items()
                if name == pub.get("stage")
                or Path(
                    os.path.normpath(
                        os.path.join(stage.wdir or "", stage.pdf_path)
                    )
                ).as_posix()
                == pub["path"]
            ),
            None,
        )
        pub["latex_diffs"] = []
        if latex_stage_name is not None:
            latex_stage = latex_stages[latex_stage_name]
            for (from_ref, to_ref), diff_path in zip(
                latex_stage.diff_pairs, latex_stage.diff_paths
            ):
                diff_path = Path(
                    os.path.normpath(
                        os.path.join(latex_stage.wdir or "", diff_path)
                    )
                ).as_posix()
                diff: dict[str, Any] = dict(
                    from_ref=from_ref,
                    to_ref=to_ref,
                    path=diff_path,
                    stage=calkit.latex.get_diff_stage_name(
                        latex_stage_name, from_ref, to_ref
                    ),
                )
                # Listed even when not built, so the viewer can say how
                try:
                    item = app.projects.get_contents_from_tree(
                        project=project,
                        tree=tree,
                        path=diff_path,
                        ck_info=ck_info_full,
                        dvc_lock_outs=dvc_lock_outs,
                        zip_path_map=zip_path_map,
                        current_user=current_user,
                    )
                    diff["content"] = (
                        item.content
                        if include_content or not item.url
                        else None
                    )
                    diff["url"] = item.url
                    diff["storage"] = item.storage
                except HTTPException:
                    pass
                pub["latex_diffs"].append(diff)
        resp.append(Publication.model_validate(pub))
    return resp


# Files a publication's author writes by hand rather than the pipeline
# producing: LaTeX and plain-text sources
PUBLICATION_SOURCE_EXTS = {
    ".tex",
    ".bib",
    ".sty",
    ".cls",
    ".bst",
    ".bbx",
    ".cbx",
    ".md",
    ".markdown",
    ".txt",
    ".qmd",
    ".typ",
    ".csl",
    # Code and config a document's build uses, e.g., a Quarto filter or
    # MyST plugin, written by hand like the text
    ".yml",
    ".yaml",
    ".lua",
    ".js",
    ".mjs",
    ".css",
    ".scss",
    ".py",
    ".r",
    ".jl",
}
# What a LaTeX build leaves behind, which says nothing about provenance
LATEX_BUILD_EXTS = {
    ".aux",
    ".log",
    ".bbl",
    ".blg",
    ".fls",
    ".fdb_latexmk",
    ".synctex.gz",
    ".out",
    ".toc",
    ".nav",
    ".snm",
}
# Files that could be a copy of one of the project's figures
PUBLICATION_FIGURE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".pdf",
    ".svg",
    ".eps",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
}
# Bigger than this and a component isn't compared byte-for-byte against
# the project's figures
PUBLICATION_COMPONENT_MATCH_MAX_BYTES = 20_000_000


@router.get("/projects/{owner_name}/{project_name}/publications/components")
def get_project_publication_components(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    path: str,
    ref: str | None = None,
) -> PublicationComponents:
    """List the files a publication is made of, each with its provenance.

    A component is any file in the publication's folder, i.e., the
    directory of ``path``, at ``ref``, whether tracked by Git or DVC, other
    than dotfiles, the publication's own output, and LaTeX build leftovers
    (``via`` is ``folder``), plus anything its build stage reads from
    outside that folder, with ``from_stage_outputs`` inputs expanded and
    directories walked (``via`` is ``input``). Each is one of:

    - ``produced``: an output of a pipeline stage, whether declared in its
      ``outputs`` or as the destination of a map-paths mapping (a file, or
      anything under a directory destination). ``stage`` names it, and
      ``stage_kind`` says whether that's a copy (``map-paths``) or
      something computed.
    - ``attested``: declared in calkit.yaml as a figure, dataset, or misc
      artifact with ``created_by``.
    - ``imported``: declared likewise with ``imported_from``.
    - ``authored``: a LaTeX or text source, edited in Overleaf when the
      folder is synced with one (``source``), otherwise in Git.
    - ``unknown``: anything else. A figure-like file at or under 20 MB is
      compared byte-for-byte against the project's declared figures, and
      ``matching_figure`` names one with identical content, which is what
      a copy made without a map-paths stage looks like.

    ``n_unknown`` counts the ``unknown`` items.
    """

    def walk(tree: RepoTree, dirname: str, found: list[str]) -> None:
        for name in sorted(tree.listdir(dirname or None)):
            if name.startswith("."):
                continue
            p = posixpath.join(dirname, name) if dirname else name
            if tree.is_dir(p):
                walk(tree, p, found)
            elif tree.is_file(p):
                found.append(p)

    def md5_of(p: str) -> str | None:
        # A DVC out's recorded md5 is the md5 of its bytes, so it stands
        # in for reading them
        out = dvc_outs.get(p)
        if out and out.get("md5") and not str(out["md5"]).endswith(".dir"):
            return str(out["md5"])
        try:
            data = app.projects.read_project_file(
                project=project,
                tree=tree,
                path=p,
                max_bytes=PUBLICATION_COMPONENT_MATCH_MAX_BYTES,
                session=session,
                current_user=current_user,
            )
        except HTTPException:
            return None
        return hashlib.md5(data).hexdigest()

    pub_path = _normalize_artifact_file_path(path)
    folder = posixpath.dirname(pub_path)
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
    )
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    dvc_outs = app.projects.dvc_outputs_from_tree(project=project, tree=tree)
    # Every file in the folder, from Git and from DVC
    file_paths: list[str] = []
    if not folder or tree.is_dir(folder):
        walk(tree, folder, file_paths)
    for out_path, out in dvc_outs.items():
        if str(out.get("md5") or "").endswith(".dir"):
            continue
        if out_path not in file_paths and (
            not folder or PurePosixPath(out_path).is_relative_to(folder)
        ):
            file_paths.append(out_path)
    # Calkit writes calkit.sty and _calkit beside a document that uses
    # calkit.sty's commands, so what those include is listed where it comes
    # from instead
    managed_style = posixpath.join(folder, calkit.latex.STYLE_FNAME)
    managed_dir = posixpath.join(folder, calkit.latex.COMPONENTS_DIR) + "/"
    documents = [
        p
        for p in file_paths
        if p.endswith(".tex") and not p.startswith(managed_dir)
    ]
    # What Calkit writes for a document, e.g., its Quarto extension or
    # Typst library, and the files a page's build puts beside it, e.g.,
    # Quarto's names_files/ for names.html, which are part of the output
    output_files = posixpath.splitext(pub_path)[0] + "_files/"

    def calkit_writes(p: str) -> bool:
        return (
            f"/{calkit.quarto.EXTENSION_DIR}/" in f"/{p}"
            or posixpath.basename(p) == calkit.typst.LIBRARY_FNAME
            or f"/{p}".endswith(f"/{calkit.myst.PLUGIN_PATH}")
        )

    file_paths = [
        p
        for p in sorted(file_paths)
        if p != pub_path
        and p != managed_style
        and not p.startswith(managed_dir)
        and not p.startswith(output_files)
        and not calkit_writes(p)
        and not any(part.startswith(".") for part in p.split("/"))
        and not any(p.endswith(ext) for ext in LATEX_BUILD_EXTS)
    ]
    # What the pipeline produces, by output path. calkit.yaml stages come
    # first; dvc.yaml covers a pipeline written without them.
    produced_by: dict[str, str] = {}
    stage_kinds: dict[str, str] = {}
    valid_ck_stages: dict[str, Any] = {}
    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, stage_map in ck_stages.items():
        try:
            ck_stage = _validate_ck_stage(stage_map, name)
        except HTTPException:
            continue
        valid_ck_stages[name] = ck_stage
        stage_kinds[name] = str(ck_stage.kind)
        for out in ck_stage.dvc_out_paths:
            produced_by.setdefault(normalize_artifact_path(out), name)
    dvc_pipeline = app.projects.get_dvc_pipeline_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    for name, dvc_stage in (dvc_pipeline.get("stages") or {}).items():
        for out in (dvc_stage or {}).get("outs") or []:
            out_path = out if isinstance(out, str) else next(iter(out))
            produced_by.setdefault(
                normalize_artifact_path(str(out_path)), name
            )
    # What the build stage reads from outside the folder: the publication's
    # stage's inputs, with other stages' outputs expanded and directories
    # walked, since "other inputs" are components too
    pub_stage_name = next(
        (
            str(pub.get("stage"))
            for pub in ck_info.get("publications") or []
            if isinstance(pub, dict)
            and pub.get("path")
            and pub.get("stage")
            and normalize_artifact_path(str(pub["path"])) == pub_path
        ),
        None,
    )
    input_paths: list[str] = []
    pub_stage = valid_ck_stages.get(pub_stage_name or "")
    for inp in pub_stage.inputs if pub_stage is not None else []:
        if isinstance(inp, InputsFromStageOutputs):
            # One item's outputs can be named, like 'stage@item'
            src_stage = valid_ck_stages.get(
                inp.from_stage_outputs.split("@")[0]
            )
            raw_paths = src_stage.dvc_out_paths if src_stage else []
        else:
            raw_paths = [inp if isinstance(inp, str) else inp.path]
        for raw in raw_paths:
            p = normalize_artifact_path(str(raw))
            if p == pub_path or (
                folder and PurePosixPath(p).is_relative_to(folder)
            ):
                continue
            if tree.is_dir(p):
                walk(tree, p, input_paths)
            elif p not in input_paths:
                input_paths.append(p)
    input_paths = [
        p
        for p in sorted(set(input_paths))
        if p not in file_paths
        and not any(part.startswith(".") for part in p.split("/"))
    ]

    def read_source(source: str) -> str | None:
        try:
            return tree.read_bytes(posixpath.normpath(source)).decode(
                "utf-8", errors="replace"
            )
        except Exception:
            return None

    def is_project_file(rel: str) -> bool:
        out = dvc_outs.get(rel)
        return tree.is_file(rel) or bool(
            out and out.get("md5") and not str(out["md5"]).endswith(".dir")
        )

    included_paths: list[str] = []
    for document in documents:
        _, ck_components = calkit.latex.read_ck_usage(
            document, read=read_source
        )
        for c in ck_components:
            # Values quoted from references come from calkit.yaml, which
            # names each one's reference, rather than being a file of the
            # document's
            if c.ref is not None:
                continue
            rel, _ = calkit.latex.component_path(c, is_project_file)
            if (
                rel is not None
                and rel not in file_paths
                and rel not in input_paths
                and rel not in included_paths
            ):
                included_paths.append(rel)
    # What calkit.yaml attributes, by path
    declared: dict[str, Literal["attested", "imported"]] = {}
    for section in ["figures", "datasets", "misc"]:
        for entry in ck_info.get(section) or []:
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            entry_path = normalize_artifact_path(str(entry["path"]))
            # A person can't be the origin of an exported format, e.g., PNG
            if entry.get("created_by"):
                if calkit.provenance.can_be_created_by_person(entry_path):
                    declared.setdefault(entry_path, "attested")
            elif entry.get("imported_from"):
                declared.setdefault(entry_path, "imported")
    overleaf_info = calkit.overleaf.get_sync_info(
        wdir=repo.working_dir, ck_info=ck_info, fix_legacy=False
    )
    authored_source: Literal["overleaf", "git"] = (
        "overleaf" if folder in overleaf_info else "git"
    )
    figure_paths = [
        normalize_artifact_path(str(fig["path"]))
        for fig in ck_info.get("figures") or []
        if isinstance(fig, dict) and fig.get("path")
    ]
    # Figure hashes are computed once, and only if something needs them
    figure_md5s: dict[str, str | None] = {}
    items: list[PublicationComponent] = []
    for p, via in (
        [(p, "folder") for p in file_paths]
        + [(p, "input") for p in input_paths]
        + [(p, "included") for p in sorted(included_paths)]
    ):
        size: int | None = None
        if tree.is_file(p):
            size = tree.size(p)
        elif p in dvc_outs and dvc_outs[p].get("size") is not None:
            size = int(dvc_outs[p]["size"])
        stage = produced_by.get(p)
        if stage is None:
            for out_path, out_stage in produced_by.items():
                if out_path and PurePosixPath(p).is_relative_to(out_path):
                    stage = out_stage
                    break
        if stage is not None:
            items.append(
                PublicationComponent(
                    path=p,
                    kind="produced",
                    via=via,
                    stage=stage,
                    stage_kind=stage_kinds.get(stage),
                    size=size,
                )
            )
            continue
        if p in declared:
            items.append(
                PublicationComponent(
                    path=p, kind=declared[p], via=via, size=size
                )
            )
            continue
        ext = posixpath.splitext(p)[1].lower()
        if ext in PUBLICATION_SOURCE_EXTS:
            items.append(
                PublicationComponent(
                    path=p,
                    kind="authored",
                    via=via,
                    source=authored_source,
                    size=size,
                )
            )
            continue
        matching_figure = None
        if (
            ext in PUBLICATION_FIGURE_EXTS
            and size is not None
            and size <= PUBLICATION_COMPONENT_MATCH_MAX_BYTES
        ):
            p_md5 = md5_of(p)
            for fig_path in figure_paths:
                if p_md5 is None or fig_path == p:
                    continue
                if fig_path not in figure_md5s:
                    figure_md5s[fig_path] = md5_of(fig_path)
                if figure_md5s[fig_path] == p_md5:
                    matching_figure = fig_path
                    break
        items.append(
            PublicationComponent(
                path=p,
                kind="unknown",
                via=via,
                matching_figure=matching_figure,
                size=size,
            )
        )
    return PublicationComponents(
        folder=folder,
        items=items,
        n_unknown=sum(1 for item in items if item.kind == "unknown"),
    )


# Results files are read whole for their values
LATEX_COMPONENT_VALUES_MAX_BYTES = 10_000_000


@router.post("/projects/{owner_name}/{project_name}/latex-components")
def post_project_latex_components(
    owner_name: str,
    project_name: str,
    req: LatexComponentsRequest,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> LatexComponents:
    """What a LaTeX document needs beside it for calkit.sty's commands, as
    ``calkit latex build`` would write it, for compiling it elsewhere, e.g.,
    in the browser.

    The document and the files it inputs are read from ``sources`` where
    given, e.g., an editor's unsaved text, and otherwise from the project at
    ``ref``. Values are read here, from Git or DVC storage. Copies are named
    by their project paths, each going at the same path under ``_calkit``
    beside the document, for the caller to fetch, since a figure may be
    large or stored with DVC.
    """
    tex_path = _normalize_artifact_file_path(req.path)
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
    )
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    dvc_outs = app.projects.dvc_outputs_from_tree(project=project, tree=tree)
    sources = {posixpath.normpath(p): t for p, t in req.sources.items()}

    def read(path: str) -> str | None:
        key = posixpath.normpath(Path(path).as_posix())
        if key in sources:
            return sources[key]
        try:
            return tree.read_bytes(key).decode("utf-8", errors="replace")
        except Exception:
            return None

    def is_file(rel: str) -> bool:
        out = dvc_outs.get(rel)
        return tree.is_file(rel) or bool(
            out and out.get("md5") and not str(out["md5"]).endswith(".dir")
        )

    def is_outside(rel: str) -> bool:
        return tree.is_symlink(rel) and not tree.is_safe_symlink(rel)

    def read_text(rel: str) -> str:
        data = app.projects.read_project_file(
            project=project,
            tree=tree,
            path=rel,
            max_bytes=LATEX_COMPONENT_VALUES_MAX_BYTES,
            session=session,
            current_user=current_user,
        )
        return data.decode("utf-8")

    loads, components = calkit.latex.read_ck_usage(tex_path, read=read)
    if not loads:
        return LatexComponents(loads_calkit=False)
    plan = calkit.latex.plan_ck_components(
        components,
        is_file=is_file,
        read_text=read_text,
        is_outside=is_outside,
        link_base=(
            f"{settings.frontend_host.rstrip('/')}/"
            f"{project.owner_account_name}/{project.address}"
        ),
    )
    return LatexComponents(
        loads_calkit=True,
        style=calkit.resources.read_text("latex", calkit.latex.STYLE_FNAME),
        values=plan.values,
        copies=[rel for rel, here in plan.files.items() if here],
        problems=plan.problems,
    )


def _get_provenance_records(
    problems: list[str],
    project: Project,
    repo: Any,
    ref: str | None,
    tree: Any,
    is_file: Callable[[str], bool],
    doc_path: str,
    text: str,
    components: list[Any],
    values: list[Any],
    stage_kind: str,
) -> dict[str, Any] | None:
    """Where a document's components and values came from, as the pipeline
    stands at ``ref``, with the document as ``text`` has it, so it doesn't
    read as changed, as ``calkit.quarto.write_provenance`` would write it,
    or ``None``, with why added to ``problems``, if it can't be worked out.
    """

    def read_yaml(rel: str) -> dict[str, Any]:
        try:
            data = ryaml.load(tree.read_bytes(rel).decode("utf-8"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    ck_info = read_yaml("calkit.yaml")
    dvc_yaml = read_yaml("dvc.yaml")
    dvc_lock = read_yaml("dvc.lock")
    statuses: dict[str, Any] | None = None
    try:
        statuses = compute_stage_statuses(
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=app.projects.get_storage_locations_for_project(
                project
            ),
            cache_token=resolve_commit_sha(repo, ref),
        )
    except Exception as e:
        logger.warning(
            f"Failed to compute pipeline status for {doc_path}: {e}"
        )
    try:
        stage_runs = json.loads(tree.read_bytes(".calkit/stage-runs.json"))
    except Exception:
        stage_runs = {}
    head_sha = resolve_commit_sha(repo, ref)

    def get_stage_status(name: str) -> dict[str, Any]:
        if statuses is None:
            status = StageStatus(status="unknown")
        else:
            status = statuses.get(name) or StageStatus(status="not-run")
        dumped: dict[str, Any] = status.model_dump()
        return dumped

    def get_file_url(path: str, commit_sha: str | None) -> str | None:
        sha = commit_sha or head_sha
        if not project.git_repo_url or not sha or not tree.is_file(path):
            return None
        # Relative to the repo, which a project may be a folder of
        url: str | None = calkit.git.get_web_file_url(
            project.git_repo_url,
            sha,
            posixpath.join(
                (get_path_at_ref(project, repo, sha) or "").strip("/"), path
            ),
        )
        return url

    # The stage rendering it: a Quarto stage's document, or the MyST
    # project or document a myst stage builds
    def renders(stage: dict[str, Any]) -> bool:
        wdir = stage.get("wdir") or ""
        target_path = stage.get("target_path") or ""
        if not isinstance(wdir, str) or not isinstance(target_path, str):
            return False
        target = posixpath.normpath(posixpath.join(wdir, target_path))
        if stage_kind == "myst" and target.endswith(("myst.yml", "myst.yaml")):
            target = posixpath.dirname(target) or "."
        return target == doc_path or (
            stage_kind == "myst"
            and not target.endswith((".md", ".ipynb"))
            and (target == "." or doc_path.startswith(target + "/"))
        )

    # calkit.yaml is hand-written, so any of it may be the wrong shape
    pipeline = ck_info.get("pipeline")
    stages = pipeline.get("stages") if isinstance(pipeline, dict) else None
    document_stage = next(
        (
            name
            for name, stage in (
                stages if isinstance(stages, dict) else {}
            ).items()
            if isinstance(stage, dict)
            and stage.get("kind") == stage_kind
            and renders(stage)
        ),
        None,
    )
    # As the CLI does, the document still renders without it
    try:
        provenance: dict[str, Any] = calkit.quarto.get_provenance_records(
            components,
            doc_path,
            values=values,
            get_file_url=get_file_url,
            document_stage=document_stage,
            ck_info=ck_info,
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            stage_runs=stage_runs if isinstance(stage_runs, dict) else {},
            get_stage_status=get_stage_status,
            is_file=is_file,
            is_dir=lambda p: tree.is_dir(p),
            listdir=lambda p: tree.listdir(p) if tree.is_dir(p) else [],
            read_bytes=tree.read_bytes,
        )
    except Exception as e:
        logger.warning(f"Failed to get provenance for {doc_path}: {e}")
        problems.append(f"Can't tell where components came from: {e}")
        return None
    provenance["source_sha1"] = hashlib.sha1(text.encode("utf-8")).hexdigest()
    return provenance


@router.post("/projects/{owner_name}/{project_name}/quarto-components")
def post_project_quarto_components(
    owner_name: str,
    project_name: str,
    req: QuartoComponentsRequest,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> QuartoComponents:
    """What a Quarto document needs for Calkit's shortcodes and components
    when it renders elsewhere, e.g., in the browser, as
    ``calkit quarto render`` would write it.

    The document is read from ``sources`` where given, e.g., an editor's
    unsaved text, and otherwise from the project at ``ref``. Files its values
    and components read are named for the caller to fetch, since one may be
    large or stored with DVC, and where each came from is worked out here,
    from the pipeline's status.
    """
    from calkit.markdown import results_by_name

    doc_path = _normalize_artifact_file_path(req.path)
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    dvc_outs = app.projects.dvc_outputs_from_tree(project=project, tree=tree)
    sources = {posixpath.normpath(p): t for p, t in req.sources.items()}

    def is_file(rel: str) -> bool:
        out = dvc_outs.get(rel)
        return tree.is_file(rel) or bool(
            out and out.get("md5") and not str(out["md5"]).endswith(".dir")
        )

    if doc_path in sources:
        text = sources[doc_path]
    else:
        try:
            text = tree.read_bytes(doc_path).decode("utf-8", errors="replace")
        except Exception:
            raise HTTPException(404, f"{doc_path} not found")
    try:
        ck_info = ryaml.load(tree.read_bytes("calkit.yaml").decode("utf-8"))
    except Exception:
        ck_info = {}
    ck_info = ck_info if isinstance(ck_info, dict) else {}
    problems = []
    try:
        values = calkit.quarto.extract_values(
            text, doc_path, results=results_by_name(ck_info)
        )
    except ValueError as e:
        values = []
        problems.append(str(e))
    components = calkit.quarto.extract_components(text)
    # The nearest Quarto project at or above the document, where Quarto
    # looks for the extension
    quarto_dir = folder = posixpath.dirname(doc_path)
    while not any(
        tree.is_file(posixpath.join(quarto_dir, name))
        for name in ("_quarto.yml", "_quarto.yaml")
    ):
        if quarto_dir in ("", "."):
            quarto_dir = folder
            break
        quarto_dir = posixpath.dirname(quarto_dir)
    ext_dir = posixpath.join(quarto_dir, calkit.quarto.EXTENSION_DIR)
    extension = {
        posixpath.join(ext_dir, "_extension.yml"): calkit.quarto.EXTENSION_YML,
        posixpath.join(ext_dir, "calkit.lua"): calkit.quarto.SHORTCODE_LUA,
        posixpath.join(ext_dir, "provenance.lua"): (
            calkit.quarto.PROVENANCE_LUA
        ),
        posixpath.join(ext_dir, "provenance.js"): calkit.quarto.PROVENANCE_JS,
    }
    # Values quoted from references, which the CLI writes before rendering
    if any(v.ref for v in values):
        for rel, data in calkit.references.values.get_values_data(
            ck_info
        ).items():
            extension[rel] = json.dumps(data, indent=2)
    files = ["calkit.yaml"] if tree.is_file("calkit.yaml") else []
    # Notebooks whose saved outputs it embeds, which the preview shows
    embedded = calkit.quarto.extract_embedded_paths(
        text, doc_path, quarto_dir=quarto_dir
    )
    # With the page each was rendered to, since a notebook's outputs are
    # cleaned out of it before it's committed
    embedded += [
        html
        for nb in embedded
        if is_file(html := posixpath.splitext(nb)[0] + ".html")
    ]
    # And the page the document was last rendered to, for its code cells'
    # outputs, since the preview runs no code
    page = posixpath.splitext(doc_path)[0] + ".html"
    if re.search(r"^```+\s*\{[a-zA-Z]", text, re.M) and is_file(page):
        embedded.append(page)
    # A set, since a request's text can name a path many times
    seen = set(files)
    for path in (
        [v.path for v in values] + [c.path for c in components] + embedded
    ):
        if path in seen or path in extension:
            continue
        seen.add(path)
        if is_file(path):
            files.append(path)
        else:
            problems.append(f"{path} is not in the project yet")
    if not components and not values:
        return QuartoComponents(
            extension=extension, files=files, problems=problems
        )
    provenance = _get_provenance_records(
        problems,
        project=project,
        repo=repo,
        ref=ref,
        tree=tree,
        is_file=is_file,
        doc_path=doc_path,
        text=text,
        components=components,
        values=values,
        stage_kind="quarto",
    )
    return QuartoComponents(
        extension=extension,
        files=files,
        provenance_path=calkit.quarto.get_provenance_path(doc_path),
        provenance=provenance,
        problems=problems,
    )


@router.post("/projects/{owner_name}/{project_name}/typst-components")
def post_project_typst_components(
    owner_name: str,
    project_name: str,
    req: TypstComponentsRequest,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> TypstComponents:
    """What a Typst document needs for Calkit's library when it compiles
    elsewhere, e.g., in the browser, as the pipeline would write it.

    The document is read from ``sources`` where given, e.g., an editor's
    unsaved text, and otherwise from the project at ``ref``. The library
    reads values and files itself, so they're named for the caller to
    fetch, since one may be large or stored with DVC, and where each came
    from is worked out here, from the pipeline's status.
    """
    from calkit.markdown import results_by_name

    doc_path = _normalize_artifact_file_path(req.path)
    if not doc_path.endswith(".typ"):
        raise HTTPException(422, "Only Typst documents are supported")
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    dvc_outs = app.projects.dvc_outputs_from_tree(project=project, tree=tree)
    sources = {posixpath.normpath(p): t for p, t in req.sources.items()}

    def is_file(rel: str) -> bool:
        out = dvc_outs.get(rel)
        return tree.is_file(rel) or bool(
            out and out.get("md5") and not str(out["md5"]).endswith(".dir")
        )

    def read_text(rel: str) -> str | None:
        if rel in sources:
            return sources[rel]
        try:
            return str(tree.read_bytes(rel).decode("utf-8", errors="replace"))
        except Exception:
            return None

    text = read_text(doc_path)
    if text is None:
        raise HTTPException(404, f"{doc_path} not found")
    try:
        ck_info = ryaml.load(tree.read_bytes("calkit.yaml").decode("utf-8"))
    except Exception:
        ck_info = {}
    ck_info = ck_info if isinstance(ck_info, dict) else {}
    problems: list[str] = []
    try:
        results = results_by_name(ck_info)
    except ValueError as e:
        results = {}
        problems.append(str(e))
    # Its own and those of the Typst files it loads, which the caller
    # fetches too
    loaded = [
        p
        for p in calkit.typst.extract_loaded_paths(
            text, doc_path, read=read_text
        )
        if is_file(p) or p in sources
    ]
    found = [(doc_path, c) for c in calkit.typst.extract_components(text)]
    for path in loaded:
        found += [
            (path, c)
            for c in calkit.typst.extract_components(read_text(path) or "")
        ]
    # The library where each file imports it from, as the pipeline writes it
    library = calkit.typst.get_library_text()
    written = {
        posixpath.join(
            posixpath.dirname(doc_path), calkit.typst.LIBRARY_FNAME
        ): library
    }
    for path in [doc_path, *loaded]:
        for rel in calkit.typst.get_library_paths(read_text(path) or "", path):
            written[rel] = library
    # Values quoted from references, which the pipeline writes before
    # compiling
    if any(c.kind == "refval" for _, c in found):
        for rel, data in calkit.references.values.get_values_data(
            ck_info
        ).items():
            written[rel] = json.dumps(data, indent=2)
    files = ["calkit.yaml"] if tree.is_file("calkit.yaml") else []
    files += [p for p in loaded if p not in sources]
    missing: list[str] = []
    # A set, since a request's text can name a path many times
    seen = set(files)
    values = []
    components = []
    for document, c in found:
        path = calkit.typst.get_component_path(c, results)
        if path is None:
            continue
        if c.kind in ("value", "refval"):
            values.append(
                calkit.quarto.QuartoValue(
                    source=c.source,
                    key=c.key or "",
                    format=c.format,
                    path=path,
                    line=c.line if document == doc_path else 0,
                    ref=(c.source, c.key or "")
                    if c.kind == "refval"
                    else None,
                )
            )
        else:
            components.append(
                calkit.quarto.Component(
                    kind=c.kind,
                    src=c.source,
                    path=path,
                    line=c.line if document == doc_path else 0,
                    document="" if document == doc_path else document,
                )
            )
        if path in seen or path in written:
            continue
        seen.add(path)
        if is_file(path):
            files.append(path)
        else:
            missing.append(path)
            problems.append(f"{path} is not in the project yet")
    provenance = None
    if components or values:
        provenance = _get_provenance_records(
            problems,
            project=project,
            repo=repo,
            ref=ref,
            tree=tree,
            is_file=is_file,
            doc_path=doc_path,
            text=text,
            components=components,
            values=values,
            stage_kind="typst",
        )
    return TypstComponents(
        written=written,
        files=files,
        missing=missing,
        provenance=provenance,
        problems=problems,
    )


@router.post("/projects/{owner_name}/{project_name}/myst-components")
def post_project_myst_components(
    owner_name: str,
    project_name: str,
    req: MystComponentsRequest,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> MystComponents:
    """What a MyST document needs for Calkit's roles and directives when it
    renders elsewhere, e.g., in the browser, as ``calkit myst build`` would
    write it.

    The document is read from ``sources`` where given, e.g., an editor's
    unsaved text, and otherwise from the project at ``ref``. Values are
    read and formatted here, from Git or DVC storage, since MyST doesn't
    read results files. Files the plugin reads are named for the caller to
    fetch, since one may be large or stored with DVC.
    """
    from calkit.markdown import MarkdownParseError, results_by_name

    doc_path = _normalize_artifact_file_path(req.path)
    if not doc_path.endswith(".md"):
        raise HTTPException(422, "Only MyST Markdown documents are supported")
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    dvc_outs = app.projects.dvc_outputs_from_tree(project=project, tree=tree)
    sources = {posixpath.normpath(p): t for p, t in req.sources.items()}

    def is_file(rel: str) -> bool:
        out = dvc_outs.get(rel)
        return tree.is_file(rel) or bool(
            out and out.get("md5") and not str(out["md5"]).endswith(".dir")
        )

    def read_text(rel: str) -> str | None:
        key = posixpath.normpath(rel)
        if key in sources:
            return sources[key]
        try:
            return str(tree.read_bytes(key).decode("utf-8", errors="replace"))
        except Exception:
            return None

    # Read once each, since many values may come from one file
    read_cache: dict[str, bytes | None] = {}

    def read_bytes(rel: str) -> bytes | None:
        if rel in read_cache:
            return read_cache[rel]
        if rel in quoted:
            return quoted[rel]
        if not is_file(rel):
            return None
        data: bytes | None = None
        try:
            data = app.projects.read_project_file(
                project=project,
                tree=tree,
                path=rel,
                max_bytes=LATEX_COMPONENT_VALUES_MAX_BYTES,
                session=session,
                current_user=current_user,
                dvc_outs=dvc_outs,
            )
        except Exception:
            pass
        read_cache[rel] = data
        return data

    text = read_text(doc_path)
    if text is None:
        raise HTTPException(404, f"{doc_path} not found")
    try:
        ck_info = ryaml.load(tree.read_bytes("calkit.yaml").decode("utf-8"))
    except Exception:
        ck_info = {}
    ck_info = ck_info if isinstance(ck_info, dict) else {}
    # Values quoted from references, which the CLI writes before building
    quoted = {
        rel: json.dumps(data).encode()
        for rel, data in calkit.references.values.get_values_data(
            ck_info
        ).items()
    }
    problems = []
    try:
        components, roles, included = calkit.myst.extract_document(
            text,
            doc_path,
            read_text=read_text,
            results=results_by_name(ck_info),
        )
    except (MarkdownParseError, ValueError) as e:
        components, roles, included = [], [], []
        problems.append(str(e))
    # The nearest MyST project at or above the document, whose myst.yml
    # lists the plugin
    myst_dir = folder = posixpath.dirname(doc_path)
    while not any(
        tree.is_file(posixpath.join(myst_dir, name))
        for name in ("myst.yml", "myst.yaml")
    ):
        if myst_dir in ("", "."):
            myst_dir = folder
            break
        myst_dir = posixpath.dirname(myst_dir)
    plugin = {
        posixpath.join(myst_dir, calkit.myst.PLUGIN_PATH): (
            calkit.core.stamp_version(calkit.myst.PLUGIN_JS)
        ),
        posixpath.join(myst_dir, calkit.myst.PLUGIN_CSS_PATH): (
            calkit.core.stamp_version(calkit.myst.PLUGIN_CSS)
        ),
    }
    values = [v for _, _, v in roles]
    files = ["calkit.yaml"] if tree.is_file("calkit.yaml") else []
    # A set, since a request's text can name a path many times
    seen = set(files)
    for path in (
        [v.path for v in values if not v.ref]
        + [c.path for c in components]
        + included
    ):
        if path in seen:
            continue
        seen.add(path)
        if is_file(path):
            files.append(path)
        else:
            problems.append(f"{path} is not in the project yet")
    if not components and not roles:
        return MystComponents(plugin=plugin, files=files, problems=problems)
    # Each value's text, as the plugin shows it, leaving out any that can't
    # be shown, which it marks
    shown = []
    texts = []
    for role in roles:
        try:
            texts += calkit.quarto.check_values(
                [role[2]], doc_path, math_style="marked", read_bytes=read_bytes
            )
        except MarkdownParseError as e:
            problems.append(str(e))
            continue
        shown.append(role)
    provenance = _get_provenance_records(
        problems,
        project=project,
        repo=repo,
        ref=ref,
        tree=tree,
        is_file=is_file,
        doc_path=doc_path,
        text=text,
        components=components,
        values=values,
        stage_kind="myst",
    )
    if provenance is not None:
        provenance["roles"] = calkit.myst.get_role_values(shown, texts)
    return MystComponents(
        plugin=plugin,
        files=files,
        provenance_path=calkit.quarto.get_provenance_path(doc_path),
        provenance=provenance,
        problems=problems,
    )


def _fetch_import(
    imported_from: dict[str, Any],
    wdir: str,
    path: str,
    current_user: User,
    session: Session,
) -> dict[str, Any] | None:
    """Bring in the latest of a file imported from a Git repo or another
    project, returning what to record in ``.calkit/imports.json``.

    None for any other source, e.g., a DOI, which is recorded as given,
    since it names a record rather than a file that can move.
    """
    # Written only where it stays in the project, e.g., not through a
    # tracked symlink, and only once what's fetched passes its checks, so a
    # rejected import leaves the file and its lock as they were
    dest = os.path.join(wdir, path)
    if os.path.islink(dest) or not _inside(wdir, dest):
        raise HTTPException(422, f"'{path}' leads outside the project")
    too_big = HTTPException(
        413,
        f"'{path}' is too big to import here; use 'calkit import path' "
        "instead",
    )
    if imported_from.get("project"):
        try:
            src_owner, src_name = (
                str(imported_from["project"]).strip("/").split("/", 1)
            )
        except ValueError:
            raise HTTPException(422, "Project should be given as owner/name")
        src_path = _normalize_artifact_file_path(
            str(imported_from.get("path") or "")
        )
        if not src_path:
            raise HTTPException(422, "Name the file in that project")
        src_project = app.projects.get_project(
            session=session,
            owner_name=src_owner,
            project_name=src_name,
            current_user=current_user,
            min_access_level="read",
        )
        # No TTL, so an update gets what's there now
        src_repo = get_repo(
            project=src_project,
            user=current_user,
            session=session,
            ttl=None,
            read_only=True,
        )
        rev = src_repo.head.commit.hexsha
        source = {
            "kind": "calkit",
            "project": f"{src_owner}/{src_name}",
            "path": src_path,
            "git_repo_url": src_project.git_repo_url,
        }
        tree = get_repo_tree_for_ref(
            src_repo, rev, path=get_path_at_ref(src_project, src_repo, rev)
        )
        # From Git or DVC storage, including a DVC file that project
        # imported in turn, whose bytes are in its source's storage
        try:
            content = app.projects.read_project_file(
                project=src_project,
                tree=tree,
                path=src_path,
                max_bytes=calkit.core.DVC_SIZE_THRESH_BYTES - 1,
                session=session,
                current_user=current_user,
            )
        except HTTPException as e:
            if e.status_code == 413:
                raise too_big
            if e.status_code == 404:
                raise HTTPException(
                    404, f"'{src_path}' isn't a file in {src_owner}/{src_name}"
                )
            raise
    elif imported_from.get("git_repo_url"):
        if not imported_from.get("path"):
            raise HTTPException(422, "Name the file in that repo")
        source = {
            "kind": "git",
            "repo_url": str(imported_from["git_repo_url"]),
            "path": str(imported_from["path"]),
            "ref": imported_from.get("git_ref"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            rev = app.imports.fetch_git_path(
                str(imported_from["git_repo_url"]),
                imported_from.get("git_ref"),
                str(imported_from["path"]),
                tmp,
                "fetched",
            )
            fetched = os.path.join(tmp, "fetched")
            if os.path.isdir(fetched):
                raise HTTPException(
                    422, "Name a file in that repo, not a folder"
                )
            if os.path.getsize(fetched) >= calkit.core.DVC_SIZE_THRESH_BYTES:
                raise too_big
            with open(fetched, "rb") as f:
                content = f.read()
    else:
        return None
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(content)
    return calkit.provenance.get_finished_lock(
        {"source": source, "git_rev": rev}, dest
    )


class MiscArtifactPost(BaseModel):
    """A path to attribute, either to whoever made it here or to where it
    came from, for a file that isn't a figure, dataset, or publication.
    """

    path: str
    title: str | None = None
    description: str | None = None
    created_by: list[CreatorPost] | None = None
    # One of calkit's ``imported_from`` forms, e.g., ``{"url": ...}``,
    # ``{"doi": ...}``, ``{"project": "owner/name", "path": ...}``, or
    # ``{"git": {"repo_url": ..., "rev": ..., "path": ...}}``; validated
    # through the calkit model rather than restated here
    imported_from: dict[str, Any] | None = None
    # Commit message, in place of the default
    message: str | None = None


@router.post("/projects/{owner_name}/{project_name}/misc")
def post_project_misc(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: MiscArtifactPost,
) -> MiscArtifact:
    """Declare a misc artifact: attest to who made a file, or record where
    it was imported from.

    The path has to exist in the project and not already be declared as a
    figure, dataset, publication, or misc artifact, since those carry the
    same attribution and are edited as what they are. One imported from a
    Git repo or another project is fetched from there instead, so it can
    be updated later.
    """
    path = _normalize_artifact_file_path(req.path)
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    try:
        ck_info, entry = calkit.provenance.add_origin(
            ck_info,
            path,
            created_by=(
                [p.model_dump(exclude_none=True) for p in req.created_by]
                if req.created_by is not None
                else None
            ),
            imported_from=req.imported_from,
            title=req.title,
            description=req.description,
        )
    except calkit.provenance.AlreadyDeclaredError as e:
        raise HTTPException(400, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    # Whether tracked by Git or DVC, the path has to be here to attribute,
    # unless it's fetched
    wdir = str(repo.working_dir)
    fetched = req.imported_from is not None and any(
        req.imported_from.get(k) for k in ("project", "git_repo_url")
    )
    if fetched and os.path.isfile(os.path.join(wdir, path + ".dvc")):
        raise HTTPException(
            409, f"'{path}' is tracked by DVC; import it with the CLI"
        )
    if (
        not fetched
        and not os.path.exists(os.path.join(wdir, path))
        and not os.path.isfile(os.path.join(wdir, path + ".dvc"))
    ):
        tree = get_repo_tree_for_ref(repo, None, path=project.path)
        if path not in app.projects.dvc_outputs_from_tree(
            project=project, tree=tree
        ):
            raise HTTPException(404, f"'{path}' does not exist in the project")
    to_add = ["calkit.yaml"]
    if fetched:
        lock = _fetch_import(
            entry["imported_from"], wdir, path, current_user, session
        )
        to_add += [
            path,
            calkit.provenance.write_import_lock(path, lock, wdir=wdir),
        ]
    ryaml.dump(ck_info, Path(wdir, "calkit.yaml"))
    repo.git.add(to_add)
    repo.git.commit(["-m", req.message or f"Add misc artifact {path}"])
    push_and_expire(project, repo)
    record_project_update(project, repo, session)
    return MiscArtifact.model_validate(entry)


def _get_google_slides_components(
    repo: git.Repo, ref: str | None, presentation_url: str
) -> list[dict[str, Any]]:
    """The project figures, values, and tables a Google Slides presentation
    shows, as its last export recorded them, if it's been exported.
    """
    try:
        path = calkit.google.get_components_path(
            calkit.google.get_file_id(presentation_url)
        )
        commit = repo.commit(ref) if ref else repo.head.commit
        blob = commit.tree / path
        components = json.loads(blob.data_stream.read())
    except (KeyError, ValueError):
        return []
    if not isinstance(components, list):
        return []
    # A file in the repo can hold anything, e.g., after a bad merge
    valid = []
    for component in components:
        try:
            ArtifactComponent.model_validate(component)
        except ValidationError:
            continue
        valid.append(component)
    return valid


class ImportUpdatePost(BaseModel):
    path: str


class ImportUpdate(BaseModel):
    path: str
    # Whether the file itself changed, rather than only the commit it's
    # recorded at
    changed: bool
    rev: str | None = None


@router.post("/projects/{owner_name}/{project_name}/imports/update")
def post_project_import_update(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: ImportUpdatePost,
) -> ImportUpdate:
    """Bring in the latest of a file imported from a Git repo or another
    project, like ``calkit sync import``.
    """
    path = _normalize_artifact_file_path(req.path)
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    wdir = str(repo.working_dir)
    found = calkit.provenance.find_artifact(
        get_ck_info_from_repo(repo, path=project.path), path
    )
    imported_from = (
        calkit.provenance.get_import_info(found[1].get("imported_from"))
        if (found)
        else None
    )
    if not imported_from or not any(
        imported_from.get(k) for k in ("project", "git_repo_url")
    ):
        raise HTTPException(
            422,
            f"'{path}' isn't imported from a Git repo or another project, "
            "so there's nothing to update it from",
        )
    if os.path.isfile(os.path.join(wdir, path + ".dvc")):
        raise HTTPException(
            409, f"'{path}' is tracked by DVC; update it with the CLI"
        )
    dest = os.path.join(wdir, path)
    before = calkit.provenance.hash_path(dest)
    previous = calkit.provenance.read_import_locks(wdir=wdir).get(path)
    if calkit.provenance.local_edit(dest, previous):
        raise HTTPException(
            409,
            f"'{path}' has changed since it was imported, and updating it "
            "would discard that",
        )
    lock = _fetch_import(imported_from, wdir, path, current_user, session)
    lock_path = calkit.provenance.write_import_lock(path, lock, wdir=wdir)
    changed = calkit.provenance.hash_path(dest) != before
    repo.git.add([path, lock_path])
    if repo.git.diff("--cached", "--name-only", "--", path, lock_path):
        repo.git.commit(
            [path, lock_path, "-m", f"Update {path} from its source"]
        )
        push_and_expire(project, repo)
        record_project_update(project, repo, session)
    return ImportUpdate(
        path=path, changed=changed, rev=calkit.provenance.get_locked_rev(lock)
    )


# Folders shown on the Documents page without being declared, and what in
# them is a document
MAX_FOLDER_DOCUMENTS = 500
# Documents found wherever they are, as Quarto renders any it's given,
# unless a name on the way starts with "_" or "."
ANYWHERE_DOCUMENT_EXTENSIONS = (".qmd",)
MAX_ANYWHERE_DOCUMENTS = 50
# Kinds of stage whose source is a document, found without being declared
DOCUMENT_STAGE_KINDS = ("latex", "typst", "quarto", "myst", "markdown")


@router.get("/projects/{owner_name}/{project_name}/documents")
def get_project_documents(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[Document]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project, repo=repo, ref=ref
    )
    documents = ck_info.get("documents")
    if not isinstance(documents, list):
        documents = []
    # Documents in a folder, tracked in Git, from the project's folder
    project_path = get_path_at_ref(project, repo, ref)
    prefix = f"{project_path.strip('/')}/" if project_path else ""

    def list_folder_documents(folder: str) -> list[str]:
        folder = folder.strip("/")
        # At the ref, or else in the checkout
        tracked = (
            repo.git.ls_tree("-r", "--name-only", ref, "--", prefix + folder)
            if ref
            else repo.git.ls_files("--", prefix + folder)
        ).splitlines()
        return sorted(
            f.removeprefix(prefix)
            for f in tracked
            if f.lower().endswith(FOLDER_DOCUMENT_EXTENSIONS)
            and not any(p.startswith((".", "_")) for p in f.split("/"))
        )[:MAX_FOLDER_DOCUMENTS]

    # A document without a stage gets the one building it, by its source
    # or what it builds, e.g., one added to export a README to PDF
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    stage_names = {
        p: name
        for name, s in (stages.items() if isinstance(stages, dict) else [])
        for p in get_document_paths(s)
        if p is not None
    }

    def read_text(path: str) -> str:
        try:
            if ref:
                return str(repo.git.show(f"{ref}:{prefix}{path}"))[:20_000]
            with open(
                os.path.join(repo.working_dir, prefix + path),
                encoding="utf-8",
                errors="replace",
            ) as f:
                return f.read(20_000)
        except Exception:
            return ""

    labeled_paths, labeled_stages = set(), set()
    for section in ["publications", "presentations"]:
        for d in ck_info.get(section) or []:
            if isinstance(d, dict):
                labeled_paths.add(str(d.get("path")))
                labeled_stages.add(str(d.get("stage")))
    # One synced with Google Docs is listed without being declared, unless
    # it's listed otherwise, by itself or by what its stage builds
    google_doc_urls = {
        sync.path: sync.url
        for sync in calkit.syncs.get_syncs(ck_info, strict=False)
    }
    listed_paths = labeled_paths | {
        normalize_artifact_path(d["path"])
        for d in documents
        if isinstance(d, dict) and isinstance(d.get("path"), str)
    }
    synced = []
    for path in google_doc_urls:
        stage_name = stage_names.get(path)
        built_path = (
            get_document_paths(stages[stage_name])[1] if stage_name else None
        )
        if {path, built_path} & listed_paths or stage_name in labeled_stages:
            continue
        # Not one that isn't there, e.g., since deleted
        text = read_text(path)
        if text:
            title = get_title_from_text(text, path) or title_from_path(path)
            synced.append({"path": path, "title": title, "detected": True})
    # calkit.yaml is hand-written, so skip entries that can't be documents
    # rather than failing the whole listing
    resp = []
    for doc in [*documents, *synced]:
        if not isinstance(doc, dict) or not doc.get("path"):
            continue
        try:
            document = Document.model_validate(doc)
        except ValidationError as e:
            logger.warning(f"Skipping invalid document {doc.get('path')}: {e}")
            continue
        if not posixpath.splitext(document.path)[1]:
            document.files = list_folder_documents(document.path) or None
        # Or the one building the folder it's in, e.g., a MyST project's
        document.stage = (
            document.stage
            or stage_names.get(document.path)
            or next(
                (
                    name
                    for p, name in stage_names.items()
                    if document.path.startswith(f"{p.rstrip('/')}/")
                ),
                None,
            )
        )
        if document.stage and isinstance(stages, dict):
            stage = stages.get(document.stage)
            source = get_document_paths(stage)[0]
            # Itself, if it's in the folder its stage builds
            document.source_path = (
                document.path
                if source
                and document.path.startswith(f"{source.rstrip('/')}/")
                else source
            )
            if isinstance(stage, dict) and isinstance(stage.get("kind"), str):
                document.stage_kind = stage["kind"]
        document.google_doc_url = google_doc_urls.get(
            normalize_artifact_path(document.path)
        ) or google_doc_urls.get(document.source_path or "")
        resp.append(document)
    # Documents stages build, by their sources, unless they're listed
    # otherwise, e.g., in a folder of them, or labeled a publication or
    # presentation, titled as they title themselves
    declared = [d.path.strip("/") for d in resp]
    declared += [d.source_path for d in resp if d.source_path]
    declared_stages = {d.stage for d in resp if d.stage}
    for name, stage in stages.items() if isinstance(stages, dict) else []:
        if not isinstance(stage, dict) or not isinstance(
            stage.get("target_path"), str
        ):
            continue
        if stage.get("kind") not in DOCUMENT_STAGE_KINDS:
            continue
        path = posixpath.normpath(
            posixpath.join(str(stage.get("wdir") or ""), stage["target_path"])
        )
        if (
            path in declared
            or path.lower() == "readme.md"
            or path.startswith("../")
            or name in labeled_stages | declared_stages
            or {path, posixpath.splitext(path)[0] + ".pdf"} & labeled_paths
            or any(
                path.startswith(f"{p}/")
                for p in declared
                if not posixpath.splitext(p)[1]
            )
            # Listed in the folder it's in
            or is_detected_document(path)
            or not is_detected_document(path, staged=True)
        ):
            continue
        declared.append(path)
        resp.append(
            Document(
                path=path,
                title=get_title_from_text(read_text(path), path)
                or title_from_path(path),
                stage=name,
                stage_kind=stage.get("kind"),
                detected=True,
                source_path=path,
            )
        )
    # Folders of documents by their usual names, shown until they're
    # declared, without the files in them declared on their own, which are
    # listed already
    for folder in DOCUMENT_FOLDER_NAMES:
        if any(p == folder or folder.startswith(f"{p}/") for p in declared):
            continue
        files = [f for f in list_folder_documents(folder) if f not in declared]
        if files:
            resp.append(
                Document(
                    path=folder,
                    title=folder.capitalize(),
                    files=files,
                    detected=True,
                )
            )
    # Quarto documents anywhere else, e.g., in a repo that was just imported
    # with nothing declared, unless something lists them already: an entry
    # for them, their stage, or what they're rendered to
    tracked = (
        repo.git.ls_tree(
            "-r", "--name-only", ref, *(["--", prefix] if prefix else [])
        )
        if ref
        else repo.git.ls_files(*(["--", prefix] if prefix else []))
    ).splitlines()
    listed = set(declared) | labeled_paths
    listed_stages = labeled_stages | declared_stages
    n_found = 0
    # Shallowest first, so a capped list keeps a project's main documents
    for path in sorted(
        (f.removeprefix(prefix) for f in tracked),
        key=lambda f: (f.count("/"), f.lower()),
    ):
        stem, ext = posixpath.splitext(path)
        if (
            ext.lower() not in ANYWHERE_DOCUMENT_EXTENSIONS
            or any(p.startswith((".", "_")) for p in path.split("/"))
            or path.split("/")[0] in DOCUMENT_FOLDER_NAMES
            or path in listed
            or {f"{stem}{e}" for e in (".html", ".pdf", ".docx")} & listed
            or stage_names.get(path) in listed_stages
            or any(
                path.startswith(f"{p}/")
                for p in declared
                if not posixpath.splitext(p)[1]
            )
        ):
            continue
        if n_found == MAX_ANYWHERE_DOCUMENTS:
            break
        n_found += 1
        resp.append(
            Document(
                path=path,
                title=get_title_from_text(read_text(path), path)
                or title_from_path(path),
                stage=stage_names.get(path),
                detected=True,
            )
        )
    # The README, which can be commented on and exported like any document
    labeled = [
        str(d.get("path"))
        for section in ["publications", "presentations"]
        for d in (ck_info.get(section) or [])
        if isinstance(d, dict)
    ]
    readme = next(
        (
            f.removeprefix(prefix)
            for f in (
                # An empty pathspec is refused, so none for the repo root
                repo.git.ls_tree(
                    "--name-only", ref, *(["--", prefix] if prefix else [])
                )
                if ref
                else repo.git.ls_files("--", f":(icase){prefix}readme.md")
            ).splitlines()
            if f.removeprefix(prefix).lower() == "readme.md"
        ),
        None,
    )
    if readme and readme not in declared + labeled:
        resp.append(
            Document(
                path=readme,
                title="README",
                stage=stage_names.get(readme),
                detected=True,
            )
        )
    return resp


class DocumentPost(BaseModel):
    path: str
    title: str
    description: str | None = None
    # Start a .md document as MyST rather than plain Markdown
    myst: bool = False
    # What it is, e.g., journal-article or slides, which declares it a
    # publication or presentation
    kind: PublicationKind | PresentationKind | None = None
    # A template of its format, e.g., latex/jfm
    template: str | None = None


@router.post("/projects/{owner_name}/{project_name}/documents")
def post_project_document(
    owner_name: str,
    project_name: str,
    req: DocumentPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> Document:
    """Create a document from a starter for its format, read from the
    path's extension.
    """
    path = _normalize_artifact_file_path(req.path)
    if not req.title.strip():
        raise HTTPException(422, "Title is required")
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    project_dir = get_project_dir(repo, project.path)
    if not os.path.isdir(project_dir):
        raise HTTPException(404, "Project folder not found in its repo")
    # What the CLI writes, which a symlink in the clone mustn't send
    # elsewhere; a template's other files go beside the document, which the
    # CLI checks too
    written = [path, "calkit.yaml"]
    if path.lower().endswith(".typ"):
        written.append(
            posixpath.join(posixpath.dirname(path), calkit.typst.LIBRARY_FNAME)
        )
    git_dir = os.path.join(str(repo.working_dir), ".git")
    for rel in written + [posixpath.dirname(path) or "."]:
        fpath = os.path.join(project_dir, rel)
        if (
            ".git" in rel.split("/")
            or not _inside(project_dir, fpath)
            or _inside(git_dir, fpath)
        ):
            raise HTTPException(400, f"{rel} is outside the project")
    # The CLI writes the starter and declares it, refusing an unknown
    # format or a path already in use
    # A publication or presentation is created as one, with its kind
    command = "document"
    if req.kind:
        command = (
            "presentation"
            if req.kind in get_args(PresentationKind)
            else "publication"
        )
    cmd = ["calkit", "new", command, "--no-commit", f"--title={req.title}"]
    if req.description:
        cmd.append(f"--description={req.description}")
    if req.myst:
        cmd.append("--myst")
    if req.kind:
        cmd.append(f"--kind={req.kind}")
    if req.template:
        cmd.append(f"--template={req.template}")
    cmd += ["--", path]
    # What the CLI writes is what's new, e.g., a template's files
    untracked = set(repo.untracked_files)
    try:
        result = subprocess.run(
            cmd,
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=120,
            env=get_cli_env(),
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Timed out creating document")
    if result.returncode != 0:
        # Surface the CLI's final "Error: ..." line rather than a 500
        lines = [
            line.strip() for line in result.stderr.splitlines() if line.strip()
        ]
        detail = lines[-1] if lines else "Failed to create document"
        detail = detail.removeprefix("Error: ")
        logger.warning(f"calkit new document failed: {detail}")
        raise HTTPException(400, detail)
    # With those it rewrote, e.g., an older calkit.typ, so they aren't left
    # for an unrelated commit to sweep up
    added = set(repo.untracked_files) - untracked
    added.update(
        posixpath.join(project.path or "", rel)
        for rel in written
        if os.path.isfile(os.path.join(project_dir, rel))
    )
    repo.git.add(["--", *sorted(added)])
    repo.git.commit(["-m", f"Add document {path}"])
    push_and_expire(project, repo, in_folder=True)
    return Document(
        path=path, title=req.title, description=req.description or None
    )


class DocumentPdfExportPost(BaseModel):
    # The Markdown document to build into a PDF
    path: str


class DocumentPdfExport(BaseModel):
    stage: str


@router.post("/projects/{owner_name}/{project_name}/documents/pdf-export")
def post_project_document_pdf_export(
    owner_name: str,
    project_name: str,
    req: DocumentPdfExportPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> DocumentPdfExport:
    """Add a stage that builds a Markdown document into a PDF, in a TeX
    Live environment with pandoc, so neither has to be installed where it
    runs.
    """
    path = _normalize_artifact_file_path(req.path)
    if not path.lower().endswith((".md", ".markdown")):
        raise HTTPException(422, "Only Markdown documents can be exported")
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    project_dir = get_project_dir(repo, project.path)
    if not os.path.isfile(os.path.join(project_dir, path)):
        raise HTTPException(404, f"{path} not found")
    git_dir = os.path.join(str(repo.working_dir), ".git")
    ck_fpath = os.path.join(project_dir, "calkit.yaml")
    if not _inside(project_dir, ck_fpath) or _inside(git_dir, ck_fpath):
        raise HTTPException(400, "calkit.yaml is outside the project")
    # Named after its folder, or the file at the root, e.g., readme
    parts = path.split("/")
    base = parts[-2] if len(parts) > 1 else posixpath.splitext(path)[0]
    base = re.sub(r"[^\w-]+", "-", base.lower()).strip("-") or "pdf"
    # Numbered past a stage building something else, e.g., paper/main.tex
    stages = (
        calkit.load_calkit_info(wdir=project_dir).get("pipeline") or {}
    ).get("stages") or {}
    stage, n = base, 2
    while stage in stages and (stages[stage] or {}).get("target_path") != path:
        stage, n = f"{base}-{n}", n + 1
    cmd = [
        "calkit",
        "new",
        "markdown-stage",
        "--no-commit",
        "--no-check",
        "--pdf",
        f"--name={stage}",
        f"--target={path}",
    ]
    try:
        result = subprocess.run(
            cmd,
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=120,
            env=get_cli_env(),
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Timed out adding PDF export")
    if result.returncode != 0:
        lines = [
            line.strip() for line in result.stderr.splitlines() if line.strip()
        ]
        detail = lines[-1] if lines else "Failed to add PDF export"
        detail = detail.removeprefix("Error: ")
        logger.warning(f"calkit new markdown-stage failed: {detail}")
        raise HTTPException(400, detail)
    repo.git.add(["--", posixpath.join(project.path or "", "calkit.yaml")])
    repo.git.commit(["-m", f"Add PDF export for {path}"])
    push_and_expire(project, repo, in_folder=True)
    return DocumentPdfExport(stage=stage)


class DocumentLabelPost(BaseModel):
    path: str
    category: Literal["publication", "presentation"]
    kind: str


@router.post("/projects/{owner_name}/{project_name}/documents/label")
def post_project_document_label(
    owner_name: str,
    project_name: str,
    req: DocumentLabelPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Label a document a publication or presentation, moving its entry in
    calkit.yaml out of ``documents``, or, for one found without being
    declared, adding one, titled as it titles itself, with its stage.
    """
    path = _normalize_artifact_file_path(req.path)
    kinds = get_args(
        PublicationKind if req.category == "publication" else PresentationKind
    )
    if req.kind not in kinds:
        raise HTTPException(
            422, f"Kind must be one of: {', '.join(str(k) for k in kinds)}"
        )
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    project_dir = get_project_dir(repo, project.path)
    if not _inside(project_dir, os.path.join(project_dir, "calkit.yaml")):
        raise HTTPException(400, "calkit.yaml is outside the project")
    # Round-trip parsed, so the rewrite keeps comments and quoting
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    stage_name = next(
        (
            name
            for name, s in (stages.items() if isinstance(stages, dict) else [])
            if get_document_paths(s)[0] == path
        ),
        None,
    )
    # Declared by the file its stage builds it into, e.g., its PDF, the one
    # it'd be exported as, or by itself without one
    built_path = (
        get_document_paths(stages.get(stage_name))[1] if stage_name else None
    )
    documents = ck_info.get("documents")
    if not isinstance(documents, list):
        documents = []
    index = next(
        (
            i
            for i, doc in enumerate(documents)
            if isinstance(doc, dict)
            and isinstance(doc.get("path"), str)
            and normalize_artifact_path(doc["path"]) in [path, built_path]
        ),
        None,
    )
    fpath = os.path.join(project_dir, path)
    if index is None and (
        not (
            is_detected_document(path, staged=stage_name is not None)
            or path.lower() == "readme.md"
            or path
            in [s.path for s in calkit.syncs.get_syncs(ck_info, strict=False)]
            or (
                path.lower().endswith(ANYWHERE_DOCUMENT_EXTENSIONS)
                and not any(p.startswith((".", "_")) for p in path.split("/"))
            )
        )
        or not _inside(project_dir, fpath)
        or not os.path.isfile(fpath)
    ):
        raise HTTPException(404, "Document not found")
    section = req.category + "s"
    targets = ck_info.get(section)
    if not isinstance(targets, list):
        targets = []
    if any(
        isinstance(t, dict)
        and isinstance(t.get("path"), str)
        and normalize_artifact_path(t["path"]) in [path, built_path]
        for t in targets
    ):
        raise HTTPException(400, f"{path} is already a {req.category}")
    # Keep the document's fields, with the kind after its title
    if index is None:
        with open(fpath, encoding="utf-8", errors="replace") as f:
            doc = {"path": path}
            title = get_title_from_text(f.read(20_000), path)
            if title:
                doc["title"] = title
        if stage_name:
            doc["stage"] = stage_name
    else:
        doc = documents.pop(index)
    labeled: dict[str, Any] = {}
    for key, value in doc.items():
        if key == "kind":
            continue
        labeled[key] = built_path if key == "path" and built_path else value
        if key == "title":
            labeled["kind"] = req.kind
    labeled.setdefault("kind", req.kind)
    targets.append(labeled)
    ck_info[section] = targets
    if documents:
        ck_info["documents"] = documents
    else:
        ck_info.pop("documents", None)
    ryaml.dump(ck_info, Path(project_dir, "calkit.yaml"))
    repo.git.add(posixpath.join(project.path or "", "calkit.yaml"))
    repo.git.commit(["-m", f"Label {path} as {req.category} ({req.kind})"])
    push_and_expire(project, repo, in_folder=True)
    return Message(message=f"Labeled {path} as {req.category}")


@router.get("/projects/{owner_name}/{project_name}/presentations")
def get_project_presentations(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[Presentation]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    # Read declared metadata at the requested ref. get_repo only fetches a
    # ref, it does not check it out, so reading the working tree would return
    # the default branch's presentations/pipeline.
    ck_info = app.projects.get_ck_info_for_ref(
        project=project, repo=repo, ref=ref
    )
    pipeline = app.projects.get_dvc_pipeline_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    presentations = ck_info.get("presentations", [])
    # Paths explicitly declared under ``presentations`` in calkit.yaml. These
    # are always respected (like figures/publications): they're never
    # filtered by the auto-detect heuristics or the PDF/source dedup below.
    declared_paths = {p["path"] for p in presentations if "path" in p}
    explicit_paths = set(declared_paths)

    def _maybe_add_presentation(path: str) -> None:
        """Add ``path`` if it looks like a presentation and isn't declared."""
        parts = path.split("/")
        if any(p.startswith(".") for p in parts):
            return
        ext = "." + parts[-1].rsplit(".", 1)[-1] if "." in parts[-1] else ""
        dir_parts = [p.lower() for p in parts[:-1]]
        if ext.lower() in PRESENTATION_EXTS and any(
            d in PRESENTATION_DIRS for d in dir_parts
        ):
            if path not in declared_paths:
                stem = (
                    parts[-1]
                    .rsplit(".", 1)[0]
                    .replace("_", " ")
                    .replace("-", " ")
                    .capitalize()
                )
                presentations.append({"path": path, "title": stem})
                declared_paths.add(path)

    # Auto-detect presentations from the repo tree
    try:
        for blob_path, blob in iter_blobs(
            repo, ref, get_path_at_ref(project, repo, ref)
        ):
            _maybe_add_presentation(blob_path)
            # Also detect presentations stored via standalone .dvc pointer
            # files (tracked with `dvc add`, not via a DVC pipeline stage).
            if blob_path.endswith(".dvc"):
                try:
                    dvc_data = yaml.safe_load(blob.data_stream.read())
                    outs = (
                        dvc_data.get("outs")
                        if isinstance(dvc_data, dict)
                        else None
                    )
                    out = outs[0] if isinstance(outs, list) and outs else None
                    out_path = (
                        out.get("path") if isinstance(out, dict) else None
                    )
                    if isinstance(out_path, str) and out_path:
                        actual_path = os.path.normpath(
                            os.path.join(os.path.dirname(blob_path), out_path)
                        )
                    else:
                        actual_path = blob_path[:-4]
                    if actual_path:
                        _maybe_add_presentation(actual_path)
                except Exception:
                    actual_path = blob_path[:-4]
                    if actual_path:
                        _maybe_add_presentation(actual_path)
    except Exception:
        pass
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    (
        ck_info_full,
        dvc_lock_outs,
        zip_path_map,
        dvc_lock,
    ) = app.projects.get_ck_info_and_dvc_outs_from_tree(project, tree)
    # Also auto-detect presentations from DVC lock outs
    for dvc_path, dvc_out in dvc_lock_outs.items():
        if dvc_out.get("type") == "dir":
            continue
        _maybe_add_presentation(dvc_path)
    # Deduplicate auto-detected presentations that exist as both a PDF and a
    # source format (e.g. slides.pptx exported to slides.pdf). Keep the PDF,
    # since it renders and annotates natively, and drop the non-PDF sibling
    # sharing the same path stem. Explicitly declared presentations are
    # always kept.
    pdf_stems = {
        os.path.splitext(p["path"])[0].lower()
        for p in presentations
        if p.get("path", "").lower().endswith(".pdf")
    }
    presentations = [
        p
        for p in presentations
        if p.get("path", "") in explicit_paths
        or p.get("path", "").lower().endswith(".pdf")
        or os.path.splitext(p.get("path", ""))[0].lower() not in pdf_stems
    ]

    # Map each pipeline output path to the stage that produces it, so
    # auto-detected presentations (which aren't declared in calkit.yaml with
    # an explicit ``stage``) can still be associated with their pipeline
    # stage. We read both calkit.yaml's ``pipeline.stages`` (authoritative,
    # uses ``outputs``) and the generated dvc.yaml (uses ``outs``), since the
    # latter may be absent or stale. Output entries can be plain strings or
    # dicts ({path: {...}} in dvc.yaml, {path: ..., storage: ...} in
    # calkit.yaml); templated paths (iterate_over) are skipped.
    def _register_outs(stages: dict, key: str, dest: dict[str, str]) -> None:
        for stage_name, stage_def in (stages or {}).items():
            if not isinstance(stage_def, dict):
                continue
            for out in stage_def.get(key, []) or []:
                if isinstance(out, dict):
                    # dvc.yaml: {path: {...}}; calkit.yaml: {path: <str>}
                    out_paths = (
                        [out["path"]]
                        if "path" in out and isinstance(out["path"], str)
                        else list(out.keys())
                    )
                else:
                    out_paths = [out]
                for out_path in out_paths:
                    if not isinstance(out_path, str) or "{" in out_path:
                        continue
                    norm = os.path.normpath(out_path)
                    dest.setdefault(norm, stage_name)

    out_path_to_stage: dict[str, str] = {}
    _register_outs(
        (ck_info.get("pipeline") or {}).get("stages") or {},
        "outputs",
        out_path_to_stage,
    )
    _register_outs(pipeline.get("stages") or {}, "outs", out_path_to_stage)

    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    # Staleness is best-effort, as for publications
    stage_statuses = {}
    if any(
        "stage" in p or p.get("path") in out_path_to_stage
        for p in presentations
    ):
        try:
            stage_statuses = compute_stage_statuses(
                dvc_yaml=pipeline,
                dvc_lock=dvc_lock,
                tree=tree,
                owner_name=project.owner_account_name,
                project_name=project.address,
                storage_locations=app.projects.get_storage_locations_for_project(
                    project
                ),
                cache_token=resolve_commit_sha(repo, ref),
            )
        except Exception as e:
            logger.warning(
                f"Failed to compute pipeline status for presentations: {e}"
            )
    resp = []
    for pres in presentations:
        if "stage" not in pres and "path" in pres:
            # Match the path directly, or any ancestor directory (a stage may
            # declare a directory output containing the presentation file).
            norm_path = os.path.normpath(pres["path"])
            stage_name = out_path_to_stage.get(norm_path)
            while stage_name is None and norm_path not in (".", "/", ""):
                norm_path = os.path.dirname(norm_path)
                if not norm_path:
                    break
                stage_name = out_path_to_stage.get(norm_path)
            if stage_name is not None:
                pres["stage"] = stage_name
        if "stage" in pres:
            pres["stage_info"] = pipeline.get("stages", {}).get(pres["stage"])
            ck_stage = ck_stages.get(pres["stage"])
            if isinstance(ck_stage, dict):
                pres["calkit_stage"] = ck_stage
            if pres["stage"] in stage_statuses:
                pres["stage_status"] = stage_statuses[
                    pres["stage"]
                ].model_dump()
            if (
                isinstance(ck_stage, dict)
                and ck_stage.get("kind") == "google-slides-export"
            ):
                pres["edit_url"] = ck_stage.get("url")
                pres["components"] = _get_google_slides_components(
                    repo, ref, str(ck_stage.get("url"))
                )
        if "path" in pres:
            try:
                item = app.projects.get_contents_from_tree(
                    project=project,
                    tree=tree,
                    path=pres["path"],
                    ck_info=ck_info_full,
                    dvc_lock_outs=dvc_lock_outs,
                    zip_path_map=zip_path_map,
                    current_user=current_user,
                )
                pres["content"] = item.content
                pres["storage"] = item.storage
                if "url" not in pres:
                    pres["url"] = item.url
            except HTTPException as e:
                logger.warning(
                    f"Failed to get presentation at path {pres['path']}: {e}"
                )
        pres["source_path"] = get_document_paths(pres.get("calkit_stage"))[0]
        resp.append(Presentation.model_validate(pres))
    return resp


class GoogleSlidesPresentationPost(BaseModel):
    title: str
    path: str
    kind: PresentationKind | None = None


@router.post(
    "/projects/{owner_name}/{project_name}/presentations/google-slides"
)
def post_project_google_slides_presentation(
    owner_name: str,
    project_name: str,
    req: GoogleSlidesPresentationPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> Presentation:
    """Create a Google Slides presentation in the user's Google Drive and
    add it to the project, with the stage that exports it.
    """
    path = _normalize_artifact_file_path(req.path)
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # A subproject's own calkit.yaml, which its paths are relative to
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    project_dir = project.path or ""
    # Checked before the presentation is created, so one that can't be
    # added isn't left behind in the user's Drive
    stand_in = {
        "id": "x" * 20,
        "title": req.title,
        "kind": "presentation",
        "url": calkit.google.get_file_url("presentation", "x" * 20),
    }
    try:
        calkit.google.add_slides_presentation(
            deepcopy(ck_info), stand_in, path=path, kind=req.kind
        )
    except ValueError as e:
        raise HTTPException(422, str(e))
    client = users.get_google_client(session=session, user=current_user)
    try:
        info = client.create_presentation(req.title)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    calkit.google.add_slides_presentation(
        ck_info, info, path=path, kind=req.kind
    )
    ck_path = posixpath.join(project_dir, "calkit.yaml")
    ryaml.dump(ck_info, Path(repo.working_dir, ck_path))
    edit_time_path = posixpath.join(
        project_dir, calkit.google.get_edit_time_path(info["id"])
    )
    calkit.google.write_edit_time(
        os.path.join(repo.working_dir, edit_time_path), info["modified_time"]
    )
    repo.git.add([ck_path, edit_time_path])
    repo.git.commit(["-m", f"Add presentation {path}"])
    push_and_expire(project, repo)
    mixpanel.user_created_google_slides_presentation(current_user)
    app.projects.link_project_google_file(
        session=session, project=project, file_id=info["id"], user=current_user
    )
    return Presentation(
        path=path,
        title=req.title,
        kind=req.kind,
        stage=calkit.google.get_default_stage_name(path),
        edit_url=info["url"],
    )


def _get_project_google_client(
    session: SessionDep,
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: Any,
    min_access_level: Literal["read", "write"],
    collaborators_only: bool = False,
) -> calkit.google.Client:
    """A client reaching a project's Google Workspace file through whoever
    linked it, for someone with ``min_access_level`` on the project.

    ``collaborators_only`` keeps out people who can only read a public
    project, for what shows the file as it is now, e.g., its speaker notes.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level=min_access_level,
    )
    if collaborators_only and (
        current_user is None
        or all(
            u.id != current_user.id
            for u, _ in app.projects.get_project_user_levels(
                session=session, project=project
            )
        )
    ):
        raise HTTPException(
            403,
            "Only the project's collaborators can see its Google files as "
            "they are now",
        )
    return app.projects.get_project_google_client(
        session=session, project=project, file_id=file_id, user=current_user
    )


@router.get("/projects/{owner_name}/{project_name}/google/files/{file_id}")
def get_project_google_file(
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
) -> GoogleFile:
    """Get a project's Google Workspace file's title and kind, and when it
    was last edited, through the Google account of whoever linked it.
    """
    client = _get_project_google_client(
        session, owner_name, project_name, file_id, current_user, "read"
    )
    try:
        info = client.get_file_info(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleFile.model_validate(info)


@router.post("/projects/{owner_name}/{project_name}/google/files/{file_id}")
def post_project_google_file(
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleFile:
    """Link a Google Workspace file to a project, so everyone with access to
    the project reaches it through the current user's Google account, and
    share it with the project's collaborators in Google.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    client = users.get_google_client(session=session, user=current_user)
    try:
        info = client.get_file_info(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    app.projects.link_project_google_file(
        session=session, project=project, file_id=file_id, user=current_user
    )
    return GoogleFile.model_validate(info)


class GoogleFileExportStage(BaseModel):
    name: str
    kind: str
    outputs: list[str]
    frozen: bool = False


class GoogleFileProject(BaseModel):
    """A project a Google Workspace file is linked to, with the stages
    exporting it, when it was last edited as the project recorded it, and
    the project components its last export found in it.
    """

    owner_name: str
    project_name: str
    title: str
    stages: list[GoogleFileExportStage]
    recorded_modified_time: str | None = None
    components: list[ArtifactComponent] = []


def _get_google_file_export_stages(
    ck_info: dict[str, Any], file_id: str, wdir: str
) -> list[GoogleFileExportStage]:
    """The stages exporting a Google file in a project's ``ck_info``, and
    the ones its documents in ``wdir`` make for what they show from it.
    """
    resp = []
    stages = dict((ck_info.get("pipeline") or {}).get("stages") or {})
    try:
        stages |= calkit.google.get_document_stages(ck_info, wdir=wdir)
    except Exception as e:
        logger.warning(f"Failed to read documents' Google figures: {e}")
    for name, stage in stages.items():
        if (
            not isinstance(stage, dict)
            or stage.get("kind") not in calkit.google.STAGE_KINDS
        ):
            continue
        try:
            if calkit.google.get_file_id(str(stage.get("url"))) != file_id:
                continue
        except ValueError:
            continue
        outputs = [
            out if isinstance(out, str) else out.get("path")
            for out in stage.get("outputs") or []
            if isinstance(out, str | dict)
        ]
        resp.append(
            GoogleFileExportStage(
                name=name,
                kind=stage["kind"],
                outputs=[out for out in outputs if isinstance(out, str)],
                frozen=bool(stage.get("frozen")),
            )
        )
    return resp


@router.get("/user/google/files/{file_id}/projects")
def get_user_google_file_projects(
    file_id: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> list[GoogleFileProject]:
    """Get the projects a Google Workspace file is linked to, with what
    each exports it to.
    """
    resp = []
    for project in app.projects.get_google_file_projects(
        session=session, file_id=file_id, user=current_user
    ):
        item = GoogleFileProject(
            owner_name=project.owner_account_name,
            project_name=project.address,
            title=project.title,
            stages=[],
        )
        resp.append(item)
        # A project whose repo can't be read is still one the file is in
        try:
            repo = get_repo(
                project=project,
                user=current_user,
                session=session,
                ttl=300,
                read_only=True,
            )
            ck_info = get_ck_info_from_repo(
                repo, read_only=True, path=project.path
            )
        except Exception as e:
            logger.warning(
                f"Failed to read {project.owner_account_name}/"
                f"{project.address} for Google file {file_id}: {e}"
            )
            continue
        item.stages = _get_google_file_export_stages(
            ck_info,
            file_id,
            wdir=os.path.join(repo.working_dir, project.path or ""),
        )
        edit_time_path = posixpath.join(
            project.path or "", calkit.google.get_edit_time_path(file_id)
        )
        try:
            blob = repo.head.commit.tree / edit_time_path
            recorded = json.loads(blob.data_stream.read())
            item.recorded_modified_time = str(recorded["modified_time"])
        except (KeyError, ValueError, TypeError):
            pass
        if not project.path:
            item.components = [
                ArtifactComponent.model_validate(c)
                for c in _get_google_slides_components(
                    repo,
                    None,
                    calkit.google.get_file_url("presentation", file_id),
                )
            ]
    return resp


class GoogleFileStagePost(BaseModel):
    outputs: list[str]
    stage_name: str | None = None
    presentation_kind: PresentationKind | None = None


@router.post(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/stages"
)
def post_project_google_file_stage(
    owner_name: str,
    project_name: str,
    file_id: str,
    req: GoogleFileStagePost,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleFileExportStage:
    """Add a Google Workspace file the user can open to a project, with the
    stage that exports it to ``outputs``, and link it, so the project's
    collaborators reach it.
    """
    outputs = [_normalize_artifact_file_path(out) for out in req.outputs]
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    client = users.get_google_client(session=session, user=current_user)
    try:
        info = client.get_file_info(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # A subproject's own calkit.yaml, which its paths are relative to
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    project_dir = project.path or ""
    try:
        stage_name = calkit.google.add_file(
            ck_info,
            info,
            outputs,
            stage_name=req.stage_name,
            presentation_kind=req.presentation_kind,
        )
    except ValueError as e:
        raise HTTPException(422, str(e))
    ck_path = posixpath.join(project_dir, "calkit.yaml")
    ryaml.dump(ck_info, Path(repo.working_dir, ck_path))
    edit_time_path = posixpath.join(
        project_dir, calkit.google.get_edit_time_path(file_id)
    )
    calkit.google.write_edit_time(
        os.path.join(repo.working_dir, edit_time_path), info["modified_time"]
    )
    repo.git.add([ck_path, edit_time_path])
    app_name = calkit.google.FILE_KINDS[info["kind"]].app
    repo.git.commit(["-m", f"Add {outputs[0]} from {app_name}"])
    push_and_expire(project, repo)
    app.projects.link_project_google_file(
        session=session, project=project, file_id=file_id, user=current_user
    )
    stage = ck_info["pipeline"]["stages"][stage_name]
    return GoogleFileExportStage(
        name=stage_name, kind=stage["kind"], outputs=outputs
    )


@router.get(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/export"
)
def get_project_google_file_export(
    owner_name: str,
    project_name: str,
    file_id: str,
    format: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
) -> Response:
    """Export a project's Google Workspace file, e.g., a drawing as a PNG,
    given the extension to export it to.
    """
    # Otherwise anyone who can read a public project could see the file as
    # it is now, e.g., a deck with its speaker notes, through whoever linked
    # it
    client = _get_project_google_client(
        session,
        owner_name,
        project_name,
        file_id,
        current_user,
        "read",
        collaborators_only=True,
    )
    return users.get_google_file_export(client, file_id, format)


@router.post(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/figures"
)
def post_project_google_file_figure(
    owner_name: str,
    project_name: str,
    file_id: str,
    path: str,
    file: Annotated[UploadFile, File()],
    current_user: CurrentUser,
    session: SessionDep,
    project: str | None = None,
) -> GoogleFigurePut:
    """Put the latest version of a project figure in a project's Google
    Slides presentation, replacing the images linked to its path, and
    linking a new one to the ``project`` given, e.g.,
    'calkit://calkit.io/alice/wake'.
    """
    resp = users.put_google_slides_figure(
        lambda: _get_project_google_client(
            session, owner_name, project_name, file_id, current_user, "write"
        ),
        file_id,
        path,
        file.file.read(),
        project,
    )
    return GoogleFigurePut.model_validate(resp)


@router.get(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/slides"
)
def get_project_google_file_slides(
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
) -> GoogleSlides:
    """Get a project's Google Slides presentation's slides, in order, with
    what's drawn on each, for exporting them as figures.
    """
    client = _get_project_google_client(
        session,
        owner_name,
        project_name,
        file_id,
        current_user,
        "read",
        collaborators_only=True,
    )
    try:
        slides = client.get_slides(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleSlides.model_validate(slides)


@router.post(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/slide-tags"
)
def post_project_google_file_slide_tags(
    owner_name: str,
    project_name: str,
    file_id: str,
    req: GoogleSlideTagsPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleSlideTagsResponse:
    """Say in a project's slides' speaker notes which figures they're
    exported to, given slide IDs by figure path.
    """
    client = _get_project_google_client(
        session, owner_name, project_name, file_id, current_user, "write"
    )
    try:
        tagged = client.tag_slides(file_id, req.tags)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleSlideTagsResponse(tagged=tagged)


@router.get(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/components"
)
def get_project_google_file_components(
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    kinds: Annotated[list[GoogleComponentKind] | None, Query()] = None,
) -> list[GoogleComponent]:
    """Get the project components of ``kinds`` a project's Google Slides
    presentation shows, or its figures, values, and tables, which released
    CLIs know.
    """
    client = _get_project_google_client(
        session,
        owner_name,
        project_name,
        file_id,
        current_user,
        "read",
        collaborators_only=True,
    )
    try:
        components = client.get_components(
            file_id, kinds or ("figure", "value", "table")
        )
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return [GoogleComponent.model_validate(c) for c in components]


@router.put(
    "/projects/{owner_name}/{project_name}/google/files/{file_id}/components"
)
def put_project_google_file_components(
    owner_name: str,
    project_name: str,
    file_id: str,
    req: GoogleComponentsPut,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleComponentsPutResponse:
    """Put the latest values and tables in the text boxes and tables of a
    project's Google Slides presentation tagged with them.
    """
    client = _get_project_google_client(
        session, owner_name, project_name, file_id, current_user, "write"
    )
    try:
        resp = client.put_components(
            file_id, values=req.values, tables=req.tables
        )
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleComponentsPutResponse.model_validate(resp)


@router.get("/projects/{owner_name}/{project_name}/google/docs/{file_id}")
def get_project_google_document(
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleDocument:
    """Get what's in a project's Google Docs document and where, for
    editing it.
    """
    client = _get_project_google_client(
        session, owner_name, project_name, file_id, current_user, "write"
    )
    try:
        document = client.get_document(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleDocument.model_validate(document)


@router.get(
    "/projects/{owner_name}/{project_name}/google/docs/{file_id}/comments"
)
def get_project_google_document_comments(
    owner_name: str,
    project_name: str,
    file_id: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> list[GoogleDocumentComment]:
    """Get the comment threads on a project's Google Docs document,
    including those on text that's since been removed, which its exports
    leave out.
    """
    client = _get_project_google_client(
        session, owner_name, project_name, file_id, current_user, "write"
    )
    try:
        comments = client.get_comments(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return [GoogleDocumentComment.model_validate(c) for c in comments]


@router.post(
    "/projects/{owner_name}/{project_name}/google/docs/{file_id}/edits"
)
def post_project_google_document_edits(
    owner_name: str,
    project_name: str,
    file_id: str,
    req: GoogleDocumentEditsPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleFile:
    """Edit a project's Google Docs document, unless someone else has since
    the revision the edits are for.
    """
    info = users.edit_google_document(
        lambda: _get_project_google_client(
            session, owner_name, project_name, file_id, current_user, "write"
        ),
        file_id,
        req,
    )
    return GoogleFile.model_validate(info)


class GoogleDocsSyncPost(BaseModel):
    # The Markdown file to sync
    path: str


class GoogleDocsSyncResponse(BaseModel):
    # Whether the file was changed, and whether the document was
    pulled: bool
    pushed: bool
    warnings: list[str]


@router.post("/projects/{owner_name}/{project_name}/google-docs-syncs")
def post_project_google_docs_sync(
    owner_name: str,
    project_name: str,
    req: GoogleDocsSyncPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> GoogleDocsSyncResponse:
    """Sync a Markdown file with its Google Docs document, as ``calkit sync``
    does, and commit and push what changed.
    """
    path = _normalize_artifact_file_path(req.path)
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    project_dir = get_project_dir(repo, project.path)
    if not _inside(project_dir, os.path.join(project_dir, "calkit.yaml")):
        raise HTTPException(400, "calkit.yaml is outside the project")
    ck_info = get_ck_info_from_repo(repo, read_only=True, path=project.path)
    url = next(
        (
            s.url
            for s in calkit.syncs.get_syncs(ck_info, strict=False)
            if s.path == path
        ),
        None,
    )
    if url is None:
        raise HTTPException(404, f"{path} isn't synced with Google Docs")
    file_id = calkit.google.get_file_id(url)
    client = app.projects.get_project_google_client(
        session=session, project=project, file_id=file_id, user=current_user
    )
    tree = app.projects.get_repo_tree_for_ref(repo, None, path=project.path)

    def answer(message: dict[str, Any]) -> dict[str, Any]:
        if "file" in message:
            try:
                content = app.projects.read_project_file(
                    project=project,
                    tree=tree,
                    path=message["file"],
                    max_bytes=calkit.syncs.MAX_IMAGE_BYTES,
                    session=session,
                    current_user=current_user,
                )
            except HTTPException:
                return {"content": None}
            return {"content": base64.b64encode(content).decode()}
        request = message["request"]
        if request == "get files/export":
            exported = users.get_google_file_export(
                client, file_id, message["params"]["format"]
            )
            return {"content": base64.b64encode(exported.body).decode()}
        if request == "post docs/edits":
            edits = GoogleDocumentEditsPost.model_validate(message["json"])
            info = users.edit_google_document(lambda: client, file_id, edits)
            return {"json": info}
        try:
            if request == "get docs":
                return {"json": client.get_document(file_id)}
            if request == "get docs/comments":
                return {"json": client.get_comments(file_id)}
            assert request == "get files"
            return {"json": client.get_file_info(file_id)}
        except calkit.google.GoogleError as e:
            users.raise_google_error(e)

    # One at a time, since they work in the same checkout
    lock = filelock.FileLock(f"{repo.working_dir}-google-docs-sync.lock")
    try:
        lock.acquire(timeout=5)
    except filelock.Timeout:
        raise HTTPException(409, "Already syncing; try again in a minute")
    try:
        result = app.google_docs.run_sync(
            project_dir, path, _get_stale_stages(project, repo, tree), answer
        )
        if result["n_conflicts"]:
            raise HTTPException(
                409,
                f"{path} and its document changed the same text in "
                f"{result['n_conflicts']} place(s), so nothing was synced. "
                "Make them say the same there, or run 'calkit sync' on your "
                "computer to choose what stays.",
            )
        to_commit = result["to_commit"]
        if any(p.endswith(".dvc") for p in to_commit):
            _push_dvc_cache_to_storage(
                repo_dir=str(repo.working_dir),
                target=get_project_storage(session, project),
                owner_name=project.owner_account_name,
                project_name=project.address,
            )
        in_repo = [posixpath.join(project.path or "", p) for p in to_commit]
        repo.git.add(["-f", "--", *in_repo])
        if repo.git.diff("--staged", "--name-only"):
            repo.git.commit(["-m", f"Sync {path} with Google Docs"])
            push_and_expire(project, repo, in_folder=True)
    except Exception:
        # So nothing is left for an unrelated commit to sweep up, or for the
        # next sync to take for the project's
        repo.git.reset(["--hard", "@{u}"])
        repo.git.clean(["-fdq"])
        raise
    finally:
        lock.release()
    mixpanel.track(
        user=current_user,
        event_name="Google Docs sync",
        add_event_info={
            "pulled": result["pulled"],
            "pushed": result["pushed"],
        },
    )
    return GoogleDocsSyncResponse.model_validate(result)


def _get_stale_stages(
    project: Project, repo: git.Repo, tree: RepoTree
) -> list[str]:
    """The names of a project's out-of-date pipeline stages at its head."""
    dvc_files = {}
    for name in ("dvc.yaml", "dvc.lock"):
        dvc_files[name] = (
            load_yaml_fast(tree.read_bytes(name)) or {}
            if tree.is_file(name)
            else {}
        )
    statuses = compute_stage_statuses(
        dvc_yaml=dvc_files["dvc.yaml"],
        dvc_lock=dvc_files["dvc.lock"],
        tree=tree,
        owner_name=project.owner_account_name,
        project_name=project.address,
        storage_locations=app.projects.get_storage_locations_for_project(
            project
        ),
        cache_token=resolve_commit_sha(repo, None),
    )
    return [
        name
        for name, s in statuses.items()
        if s.status in ("stale", "not-run")
    ]


@router.post("/projects/{owner_name}/{project_name}/publications")
def post_project_publication(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    path: Annotated[str, Form()],
    kind: Annotated[PublicationKind, Form()],
    title: Annotated[str, Form()],
    description: Optional[Annotated[str, Form()]] = Form(None),
    stage: Optional[Annotated[str, Form()]] = Form(None),
    template: Optional[Annotated[str, Form()]] = Form(None),
    environment: Optional[Annotated[str, Form()]] = Form(None),
    file: Optional[Annotated[UploadFile, File()]] = Form(None),
) -> Publication:
    path = _normalize_artifact_file_path(path)
    if file is not None:
        logger.info(
            f"Received publication file {path} with content type: "
            f"{file.content_type}"
        )
    else:
        logger.info(f"Received request to create publication at {path}")
    if file is not None and stage is not None:
        raise HTTPException(
            400, "DVC outputs should be uploaded with `calkit push`"
        )
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # Handle projects that aren't yet Calkit projects
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    publications = ck_info.get("publications", [])
    # Make sure a publication with this path doesn't already exist
    pubpaths = [pub["path"] for pub in publications]
    if path in pubpaths:
        raise HTTPException(400, "A publication already exists at this path")
    if file is not None:
        # Add the file to the repo(s)
        # Save the file to the desired path
        os.makedirs(
            os.path.join(repo.working_dir, os.path.dirname(path)),
            exist_ok=True,
        )
        file_data = file.file.read()
        full_fig_path = os.path.join(repo.working_dir, path)
        with open(full_fig_path, "wb") as f:
            f.write(file_data)
        # Either git add {path} or dvc add {path}
        # If we DVC add, we'll get output like
        # To track the changes with git, run:

        #         git add figures/.gitignore figures/my-figure.png.dvc

        # To enable auto staging, run:

        #         dvc config core.autostage true
        # Initialize DVC if it's never been
        if not os.path.isdir(os.path.join(repo.working_dir, ".dvc")):
            logger.info("Calling dvc init since .dvc directory is missing")
            run_dvc_command(["init"], wdir=str(repo.working_dir), check=True)
        logger.info(f"Running dvc add {path}")
        run_dvc_command(["add", path], wdir=str(repo.working_dir), check=True)
        files_to_stage = [path + ".dvc"]
        gitignore = os.path.join(os.path.dirname(path), ".gitignore")
        if os.path.isfile(os.path.join(repo.working_dir, gitignore)):
            files_to_stage.append(gitignore)
        logger.info(f"Git-adding {files_to_stage}")
        repo.git.add(files_to_stage)
    elif template is not None:
        try:
            calkit.templates.get_template(template)
        except ValueError:
            raise HTTPException(422, "Invalid template name")
        cmd = [
            "calkit",
            "new",
            "publication",
            path,
            "--no-commit",
            "--kind",
            kind,
            "--title",
            title,
            "--template",
            template,
        ]
        if description is not None:
            cmd += ["--description", description]
        if stage is not None:
            # A stage is addressed as `dvc.yaml:name` and by `calkit run
            # name`, so a path-like name with slashes breaks both
            if not STAGE_NAME_RE.fullmatch(stage):
                raise HTTPException(
                    422,
                    "Stage names may contain letters, numbers, dashes, "
                    "underscores, and dots",
                )
            cmd += ["--stage", stage]
        if environment is not None:
            cmd += ["--environment", environment]
        result = subprocess.run(
            cmd,
            cwd=repo.working_dir,
            capture_output=True,
            text=True,
            env=get_cli_env(),
        )
        if result.returncode != 0:
            # The CLI validates things like duplicate publication paths;
            # surface its message rather than a 500. Its errors go to
            # stderr as a final "Error: ..." line.
            lines = [
                line.strip()
                for line in result.stderr.splitlines()
                if line.strip()
            ]
            detail = lines[-1] if lines else "Failed to create publication"
            detail = detail.removeprefix("Error: ")
            logger.warning(f"calkit new publication failed: {detail}")
            raise HTTPException(400, detail)
    elif not os.path.isfile(os.path.join(repo.working_dir, path)):
        raise HTTPException(
            400, "File must exist in repo if not being uploaded"
        )
    # Only update publications if template is None, since when a template is
    # used, this was already done in `calkit new publication`
    if template is None:
        # Update figures
        publications.append(
            dict(
                path=path,
                kind=kind,
                title=title,
                description=description,
                stage=stage,
            )
        )
        ck_info["publications"] = publications
        ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
        repo.git.add("calkit.yaml")
    # Make a commit
    repo.git.commit(["-m", f"Add publication {path} ({kind})"])
    # Push to GitHub, and optionally DVC remote if we used it
    push_and_expire(project, repo)
    url = None
    if file is not None:
        # If using the DVC remote, we can just put it in the expected location
        # since we'll have the md5 hash in the dvc file
        with open(os.path.join(repo.working_dir, path + ".dvc")) as f:
            dvc_yaml = yaml.safe_load(f)
        md5 = dvc_yaml["outs"][0]["md5"]
        # New objects go to the project's current storage
        target = get_project_storage(session, project)
        fpath = target.make_project_path(
            owner_name, project_name, f"files/md5/{md5[:2]}/{md5[2:]}"
        )
        with target.fs.open(fpath, "wb") as f:
            f.write(file_data)  # type: ignore
        if target.backend == "gcs" and settings.ENVIRONMENT != "local":
            remove_gcs_content_type(fpath)
        url = get_project_object_url(
            target, fpath, fname=os.path.basename(path)
        )
        # Finally, remove the figure from the cached repo
        os.remove(full_fig_path)
    return Publication(
        path=path,
        title=title,
        description=description,
        stage=stage,
        content=None,
        url=url,
    )


@router.post("/projects/{owner_name}/{project_name}/publications/overleaf")
async def post_project_overleaf_publication(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    path: Annotated[str, Form()],
    kind: Annotated[PublicationKind, Form()],
    overleaf_project_url: Optional[Annotated[str, Form()]] = Form(None),
    title: Optional[Annotated[str, Form()]] = Form(None),
    description: Optional[Annotated[str, Form()]] = Form(None),
    target_path: Optional[Annotated[str, Form()]] = Form(None),
    stage_name: Optional[Annotated[str, Form()]] = Form(None),
    environment_name: Optional[Annotated[str, Form()]] = Form(None),
    overleaf_token: Optional[Annotated[str, Form()]] = Form(None),
    auto_build: Optional[Annotated[bool, Form()]] = Form(False),
    # Replace a folder that already exists at ``path``, e.g., a template's
    # placeholder paper, rather than refusing to import over it.
    replace_existing: Optional[Annotated[bool, Form()]] = Form(False),
    file: Optional[Annotated[UploadFile, File()]] = File(None),
) -> Publication:
    """Import a publication from Overleaf into a project.

    Supports two modes:
    1. Import and link via cloning the Overleaf Git repo.
       Requires an Overleaf token and performs sync setup.
    2. Import ZIP via user-provided downloaded archive.
       Skips linkage and sync info; just copies files into repo.

    Accepts multipart/form-data with an optional 'file' field
    (for the ZIP archive).

    With ``replace_existing``, a folder already at ``path`` is emptied
    first. The publications declared in it and the stages that built them
    are dropped, but "feeder" stages, i.e., ones whose outputs land in the
    folder like a template's figure and results copies, are kept and wired
    into the new build stage as ``from_stage_outputs`` inputs. Showcase
    entries pointing at a dropped publication are retargeted to the new
    one, and reference files in the folder stay declared only when the
    Overleaf project carries the same file.
    """
    # Validate input: require either an Overleaf URL or a ZIP file
    if (
        overleaf_project_url is None or overleaf_project_url.strip() == ""
    ) and file is None:
        raise HTTPException(
            422, "Either Overleaf project URL or ZIP file must be provided"
        )
    # sync_paths and push_paths are always empty for now since we don't expose
    # them in the UI
    sync_paths: list[str] = []
    push_paths: list[str] = []
    # Basic path validation
    if path == ".":
        raise HTTPException(400, "Path cannot be parent directory")
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # Make sure path is a posix path
    path = Path(path).as_posix()
    path_exists = os.path.exists(os.path.join(repo.working_dir, path))
    if path_exists and not replace_existing:
        raise HTTPException(
            400,
            (
                f"Folder '{path}' already exists in the repo; replace it "
                "or import to a different path"
            ),
        )
    replacing = path_exists and bool(replace_existing)
    # Handle projects that aren't yet Calkit projects
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    publications = ck_info.get("publications", [])
    pipeline = ck_info.get("pipeline", {})
    stages = pipeline.get("stages", {})
    # When replacing, the publications declared in the folder go, along
    # with the stages that built them, while the feeder stages whose
    # outputs land in the folder stay so the imported paper is fed by them
    removed_pubs: list[dict[str, Any]] = []
    removed_stage_names: list[str] = []
    feeder_stage_names: list[str] = []
    feeder_out_paths: list[str] = []
    if replacing:
        for pub in publications:
            pub_path = normalize_artifact_path(pub.get("path") or "")
            if pub_path and PurePosixPath(pub_path).is_relative_to(path):
                removed_pubs.append(pub)
                pub_stage = pub.get("stage")
                if pub_stage and pub_stage not in removed_stage_names:
                    removed_stage_names.append(pub_stage)
        publications = [pub for pub in publications if pub not in removed_pubs]
        for name, stage_map in stages.items():
            if name in removed_stage_names:
                continue
            try:
                ck_stage = _validate_ck_stage(stage_map, name)
            except HTTPException as exc:
                logger.warning(f"Skipping stage '{name}': {exc.detail}")
                continue
            outs = [
                normalize_artifact_path(out)
                for out in ck_stage.dvc_out_paths
                if PurePosixPath(normalize_artifact_path(out)).is_relative_to(
                    path
                )
            ]
            if outs:
                feeder_stage_names.append(name)
                feeder_out_paths += outs
        for name in removed_stage_names:
            stages.pop(name, None)
        logger.info(
            f"Replacing '{path}': dropping publications "
            f"{[pub.get('path') for pub in removed_pubs]} and stages "
            f"{removed_stage_names}; keeping feeders {feeder_stage_names}"
        )
    # Make sure a publication with this path doesn't already exist
    pubpaths = [pub.get("path") for pub in publications]
    if path in pubpaths:
        raise HTTPException(400, "A publication already exists at this path")
    # Make sure we don't already have a stage with the same name
    if not stage_name:
        stage_name = f"build-{path.replace('/', '-')}"
    if stage_name and stage_name in stages:
        raise HTTPException(
            400, f"A stage named '{stage_name}' already exists; please provide"
        )
    # Check environment spec, auto-detecting a TeX Live env to use, which
    # is either a TeX Live image or Calkit's own
    envs = ck_info.get("environments", {})
    env_name = environment_name
    if not env_name:
        for en, e in envs.items():
            if calkit.latex.is_latex_env(e):
                env_name = en
                logger.info(f"Detected TeX Live env '{en}'")
                break
    elif env_name and env_name in envs:
        env = envs[env_name]
        if not calkit.latex.is_latex_env(env):
            raise HTTPException(
                400,
                f"Environment {env_name} exists, but is not a TeX Live one",
            )
    if not env_name:
        env_name = "tex"
        n = 1
        while env_name in envs:
            env_name = f"tex-{n}"
            n += 1
        env = dict(calkit.environments.texlive.DEFAULT_ENVIRONMENT)
        envs[env_name] = env
        ck_info["environments"] = envs
    # Determine mode: link vs zip
    import_zip_mode = file is not None
    overleaf_repo = None
    overleaf_commit: str | None = None
    zf: zipfile.ZipFile | None = None
    # Files the Overleaf project carries, relative to its root, so what's
    # being replaced can be compared against what's coming in
    incoming_files: list[str] = []
    if file is not None:
        overleaf_abs_path = os.path.join(repo.working_dir, path)
        logger.info("Importing Overleaf ZIP archive; skipping linkage")
        # Check the archive before touching the repo; it's extracted into
        # the requested path once that's been emptied, if replacing
        resolved_dest = os.path.realpath(overleaf_abs_path)
        zf = zipfile.ZipFile(io.BytesIO(await file.read()), "r")
        for member in zf.namelist():
            member_dest = os.path.realpath(os.path.join(resolved_dest, member))
            if not member_dest.startswith(resolved_dest + os.sep):
                raise HTTPException(
                    400,
                    f"ZIP entry '{member}' would escape target directory",
                )
            if not member.endswith("/"):
                incoming_files.append(Path(member).as_posix())
    elif overleaf_project_url is not None:
        overleaf_project_id = overleaf_project_url.split("/")[-1]
        # Handle token saving and validation for link mode
        if overleaf_token is not None:
            users.save_overleaf_token(
                session=session,
                user=current_user,
                token=overleaf_token,
                expires=None,
            )
        # 401 like the other Overleaf routes, so clients offer to connect
        overleaf_auth = users.get_overleaf_auth(
            session=session, user=current_user
        )
        try:
            with get_overleaf_repo(
                project=project,
                user=current_user,
                session=session,
                overleaf_project_id=overleaf_project_id,
                overleaf_auth=overleaf_auth,
            ) as (overleaf_repo, _):
                # Snapshot the files and commit while the clone is locked, so
                # a concurrent pull or sync can't change them mid-import; the
                # directory is removed when the snapshot is garbage collected
                overleaf_snapshot = tempfile.TemporaryDirectory(
                    prefix="overleaf-import-"
                )
                overleaf_abs_path = os.path.join(
                    overleaf_snapshot.name, "repo"
                )
                shutil.copytree(
                    overleaf_repo.working_dir,
                    overleaf_abs_path,
                    ignore=shutil.ignore_patterns(".git"),
                )
                overleaf_commit = overleaf_repo.head.commit.hexsha
                for dirpath, dirnames, filenames in os.walk(overleaf_abs_path):
                    dirnames[:] = [d for d in dirnames if d != ".git"]
                    for fname in filenames:
                        incoming_files.append(
                            Path(
                                os.path.relpath(
                                    os.path.join(dirpath, fname),
                                    overleaf_abs_path,
                                )
                            ).as_posix()
                        )
        except (
            GitCommandError,
            RuntimeError,
            subprocess.CalledProcessError,
        ) as e:
            logger.error(f"Failed to clone Overleaf repo: {e}")
            raise HTTPException(
                400,
                (
                    "Failed to fetch Overleaf project; check URL, token, "
                    "and that Git integration is enabled on Overleaf"
                ),
            )
    if replacing:
        # A reference file the Overleaf project also carries stays
        # declared; the rest go with the folder
        references = ck_info.get("references", [])
        kept_references = []
        for reference in references:
            ref_path = normalize_artifact_path(reference.get("path") or "")
            if ref_path and PurePosixPath(ref_path).is_relative_to(path):
                rel_ref_path = (
                    PurePosixPath(ref_path).relative_to(path).as_posix()
                )
                if rel_ref_path not in incoming_files:
                    continue
            kept_references.append(reference)
        if references:
            ck_info["references"] = kept_references
        # Remove everything in the folder, tracked or not; the feeder
        # stages regenerate their outputs on the next run
        try:
            repo.git.rm(["-r", "-f", "--quiet", path])
        except GitCommandError:
            logger.info(f"No tracked files to remove under '{path}'")
        replaced_abs_path = os.path.join(repo.working_dir, path)
        if os.path.isdir(replaced_abs_path):
            shutil.rmtree(replaced_abs_path)
        elif os.path.exists(replaced_abs_path):
            os.remove(replaced_abs_path)
    if zf is not None:
        # Unzip the whole archive into the requested path
        os.makedirs(overleaf_abs_path, exist_ok=True)
        zf.extractall(overleaf_abs_path)
        zf.close()
    # Detect target path
    if not target_path:
        overleaf_files = os.listdir(overleaf_abs_path)
        for candidate in ["main.tex", "paper.tex", "report.tex"]:
            if candidate in overleaf_files:
                target_path = candidate
                break
    if not target_path:
        raise HTTPException(
            400, "Target path cannot be detected; please specify"
        )
    if not target_path.endswith(".tex"):
        raise HTTPException(400, "Target path must end with '.tex'")
    target_full_path = os.path.join(overleaf_abs_path, target_path)
    if not os.path.isfile(target_full_path):
        raise HTTPException(
            400,
            f"Target path '{target_path}' does not exist in Overleaf project",
        )
    # Detect title
    if not title:
        with open(target_full_path) as f:
            overleaf_target_text = f.read()
        texsoup = TexSoup(overleaf_target_text)
        title = str(texsoup.title.string) if texsoup.title else None
    if not title:
        raise HTTPException(400, "Title cannot be detected; please provide")
    # Build stage inputs
    overleaf_rel_paths = os.listdir(overleaf_abs_path)
    input_rel_paths = set(overleaf_rel_paths + sync_paths + push_paths)
    input_paths: list[str] = []
    for p in input_rel_paths:
        if (
            p == target_path
            or p.startswith(".")
            or p == target_path.removesuffix(".tex") + ".pdf"
        ):
            continue
        project_rel_path = os.path.join(path, p)
        # A path a feeder stage produces is an input through that stage
        if any(
            PurePosixPath(project_rel_path).is_relative_to(out)
            for out in feeder_out_paths
        ):
            continue
        if project_rel_path not in input_paths:
            input_paths.append(project_rel_path)
    stage_inputs: list[str | dict[str, str]] = list(input_paths)
    for feeder_stage_name in feeder_stage_names:
        stage_inputs.append({"from_stage_outputs": feeder_stage_name})
    stage = {
        "kind": "latex",
        "target_path": os.path.join(path, target_path),
        "environment": env_name,
        "inputs": stage_inputs,
    }
    stages[stage_name] = stage
    pipeline["stages"] = stages
    ck_info["pipeline"] = pipeline
    pdf_output_path = os.path.join(
        path, target_path.removesuffix(".tex") + ".pdf"
    )
    publication = {
        "path": pdf_output_path,
        "title": title,
        "description": description,
        "kind": kind,
        "stage": stage_name,
    }
    publications.append(publication)
    ck_info["publications"] = publications
    if replacing:
        # A showcase entry for a dropped publication now shows the new one
        removed_pub_paths = [
            normalize_artifact_path(pub.get("path") or "")
            for pub in removed_pubs
        ]
        for showcase_item in ck_info.get("showcase") or []:
            if isinstance(showcase_item, dict) and (
                normalize_artifact_path(
                    str(showcase_item.get("publication") or "")
                )
                in removed_pub_paths
            ):
                showcase_item["publication"] = pdf_output_path
    if not import_zip_mode and overleaf_repo is not None:
        overleaf_sync_in_ck_info = ck_info.get("overleaf_sync", {})
        overleaf_sync_in_ck_info[path] = {"url": overleaf_project_url}
        ck_info["overleaf_sync"] = overleaf_sync_in_ck_info
        calkit.overleaf.write_sync_info(
            synced_path=path,
            info={
                "project_id": overleaf_project_id,
                "last_sync_commit": overleaf_commit,
            },
            wdir=repo.working_dir,
        )
    elif not import_zip_mode and overleaf_repo is None:
        raise HTTPException(500, "Failed to get Overleaf repo")
    # Copy files into repo
    dest_pub_dir = os.path.join(repo.working_dir, path)
    if not import_zip_mode:
        shutil.copytree(
            src=overleaf_abs_path,
            dst=dest_pub_dir,
            ignore=lambda src, names: [
                ".git",
                target_path.removesuffix(".tex") + ".pdf",
            ],
        )
    else:
        # Make sure the output PDF doesn't exist
        pdf_path = os.path.join(repo.working_dir, pdf_output_path)
        if os.path.isfile(pdf_path):
            logger.info("PDF was part of Overleaf ZIP; removing")
            os.remove(pdf_path)
    # Add publication-specific .gitignore
    gitignore_txt = (
        "\n".join(
            [
                "*.log",
                "*.synctex.gz",
                "*.aux",
                "*.toc",
                "*.out",
                "*.bbl",
                "*.fdb_latexmk",
                "*.blg",
                "*.rej",
                "*.tdo",
                "*.fls",
                "*.nav",
            ]
        )
        + "\n"
    )
    with open(os.path.join(dest_pub_dir, ".gitignore"), "w") as f:
        f.write(gitignore_txt)
    if not repo.ignored(".calkit/overleaf/"):
        with open(os.path.join(repo.working_dir, ".gitignore"), "a") as f:
            f.write("\n.calkit/overleaf/\n")
        repo.git.add(".gitignore")
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    if not import_zip_mode:
        repo.git.add(calkit.overleaf.get_sync_info_fpath())
    subprocess.run(
        ["calkit", "check", "pipeline", "--compile"],
        cwd=repo.working_dir,
        env=get_cli_env(),
    )
    # Added after compiling, which manages the folder's .gitignore and the
    # repo's .gitattributes, so the commit holds what's on disk
    repo.git.add(path)
    repo.git.add("dvc.yaml")
    if os.path.isfile(os.path.join(repo.working_dir, ".gitattributes")):
        repo.git.add(".gitattributes")
    if auto_build:
        workflow_dir = os.path.join(repo.working_dir, ".github", "workflows")
        os.makedirs(workflow_dir, exist_ok=True)
        workflow_files = os.listdir(workflow_dir)
        has_calkit_workflow = False
        for fname in workflow_files:
            workflow_fpath = os.path.join(workflow_dir, fname)
            with open(workflow_fpath) as f:
                workflow_txt = f.read()
            if "calkit" in workflow_txt:
                has_calkit_workflow = True
                break
        if not has_calkit_workflow:
            workflow_rel_path = os.path.join(
                ".github", "workflows", "run-calkit.yml"
            )
            workflow_fpath = os.path.join(repo.working_dir, workflow_rel_path)
            with open(workflow_fpath, "w", encoding="utf-8") as f:
                f.write(calkit.resources.render_github_actions_workflow())
            repo.git.add(workflow_rel_path)
    commit_msg = (
        f"Import Overleaf project ID {overleaf_project_id} to '{path}'"
        if not import_zip_mode
        else f"Import Overleaf ZIP to '{path}'"
    )
    repo.git.commit(["-m", commit_msg])
    push_and_expire(project, repo)
    if not import_zip_mode:
        app.projects.record_overleaf_links(
            session=session, project=project, repo=repo
        )
    return Publication.model_validate(publication)


class OverleafSyncPost(BaseModel):
    path: str


class OverleafSyncResponse(BaseModel):
    commits_from_overleaf: int
    overleaf_commit: str
    project_commit: str
    committed_overleaf: bool
    committed_project: bool


@router.post("/projects/{owner_name}/{project_name}/overleaf-syncs")
def post_project_overleaf_sync(
    owner_name: str,
    project_name: str,
    req: OverleafSyncPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> OverleafSyncResponse:
    overleaf_auth = users.get_overleaf_auth(session=session, user=current_user)
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    overleaf_sync_info = calkit.overleaf.get_sync_info(
        wdir=repo.working_dir, ck_info=ck_info
    )
    app.projects.record_overleaf_links(
        session=session, project=project, repo=repo
    )
    if Path(req.path).as_posix() in overleaf_sync_info:
        path_in_project = Path(req.path).as_posix()
    else:
        path_in_project = Path(os.path.dirname(req.path)).as_posix()
    if path_in_project not in overleaf_sync_info:
        raise HTTPException(404, "Overleaf sync info not found for path")
    overleaf_project_id = overleaf_sync_info[path_in_project]["project_id"]
    try:
        with get_overleaf_repo(
            project=project,
            user=current_user,
            session=session,
            overleaf_project_id=overleaf_project_id,
            overleaf_auth=overleaf_auth,
        ) as (overleaf_repo, overleaf_push):
            res = calkit.overleaf.sync(
                main_repo=repo,
                overleaf_repo=overleaf_repo,
                path_in_project=path_in_project,
                # Reloaded under the lock, in case a sync we waited on just
                # moved the checkpoint, which also fixes any legacy schema
                sync_info_for_path=None,
                print_info=logger.info,
                no_commit=False,
                push=overleaf_push,
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.info(f"Failed to sync: {e}")
        if "in the middle of an am session" in repo.git.status():
            repo.git.am("--abort")
        mixpanel.track(
            user=current_user,
            event_name="Overleaf sync failed",
            add_event_info={"path": path_in_project, "exception": str(e)},
        )
        # Only a session's push raises these, since 'git push' doesn't
        if isinstance(e, calkit.overleaf.AuthError):
            raise HTTPException(401, OVERLEAF_SESSION_REJECTED)
        if isinstance(e, calkit.overleaf.ChangedOnOverleafError):
            raise HTTPException(409, str(e))
        raise HTTPException(
            400, "Overleaf sync failed; try locally with Calkit CLI"
        )
    # Push the main repo (Overleaf has already been pushed in sync)
    push_and_expire(project, repo)
    # Get data from the result of the sync
    commits_since = res.get("commits_since_last_sync", [])
    last_overleaf_commit = res.get("overleaf_commit_after", "")
    last_project_commit = res.get("project_commit_after", "")
    committed_overleaf = res.get("committed_overleaf", False)
    committed_project = res.get("committed_project", False)
    mixpanel.track(
        user=current_user,
        event_name="Overleaf sync",
        add_event_info={
            "path": path_in_project,
            "commits_from_overleaf": len(commits_since),
            "committed_overleaf": committed_overleaf,
            "committed_project": committed_project,
        },
    )
    return OverleafSyncResponse(
        commits_from_overleaf=len(commits_since),
        overleaf_commit=last_overleaf_commit,
        project_commit=last_project_commit,
        committed_overleaf=committed_overleaf,
        committed_project=committed_project,
    )


class OverleafSyncStatusFile(BaseModel):
    path: str
    project_path: str
    state: Literal["new", "modified", "deleted"]
    figure: bool
    # Pipeline status of the stage that produces this path, if it has one,
    # so a figure that is stale in the project can be told apart from one
    # that is merely not yet pushed to Overleaf
    stage: str | None = None
    stage_status: StageStatus | None = None


class OverleafSyncStatus(BaseModel):
    path: str
    overleaf_project_id: str | None = None
    overleaf_url: str | None = None
    last_sync_commit: str | None = None
    project_commit: str
    overleaf_commit: str
    commits_from_overleaf: int
    files_to_push: list[OverleafSyncStatusFile]
    files_to_delete: list[OverleafSyncStatusFile]
    in_sync: bool


@router.get("/projects/{owner_name}/{project_name}/overleaf-syncs/status")
def get_project_overleaf_sync_status(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    path: str | None = None,
    overleaf_project_id: str | None = None,
) -> list[OverleafSyncStatus]:
    """Report what an Overleaf sync would do, without doing it.

    Returns one status per synced folder, optionally narrowed to a single
    folder with ``path`` or to the folders synced with a single Overleaf
    project with ``overleaf_project_id``.
    """
    overleaf_auth = users.get_overleaf_auth(session=session, user=current_user)
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    ck_info = get_ck_info_from_repo(repo, read_only=True, path=project.path)
    sync_info = calkit.overleaf.get_sync_info(
        wdir=repo.working_dir, ck_info=deepcopy(ck_info)
    )
    # Reading the repo is the expensive part, so keep the link index fresh
    # while we have it, which is what makes the reverse lookup work
    app.projects.record_overleaf_links(
        session=session, project=project, repo=repo, ck_info=ck_info
    )
    if path is not None:
        path = Path(path).as_posix().rstrip("/")
        if path not in sync_info:
            raise HTTPException(404, "Overleaf sync info not found for path")
    # Stage statuses let us say whether a figure is stale in the project
    # itself, not just out of date on Overleaf. Best-effort: never fail the
    # status check over it.
    stage_statuses: dict = {}
    dvc_lock: dict = {}
    try:
        tree = app.projects.get_repo_tree_for_ref(
            repo, None, path=project.path
        )
        if tree.is_file("dvc.lock"):
            dvc_lock = load_yaml_fast(tree.read_bytes("dvc.lock")) or {}
        dvc_yaml: dict = {}
        if tree.is_file("dvc.yaml"):
            dvc_yaml = load_yaml_fast(tree.read_bytes("dvc.yaml")) or {}
        stage_statuses = compute_stage_statuses(
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=app.projects.get_storage_locations_for_project(
                project
            ),
            cache_token=resolve_commit_sha(repo, None),
        )
    except Exception as e:
        logger.warning(f"Failed to compute pipeline status for sync: {e}")

    def _to_status_file(file_info: dict) -> OverleafSyncStatusFile:
        stage = find_stage_for_path(file_info["project_path"], dvc_lock)
        stage_status = stage_statuses.get(stage) if stage else None
        return OverleafSyncStatusFile(
            path=file_info["path"],
            project_path=file_info["project_path"],
            state=file_info["state"],
            figure=file_info["figure"],
            stage=stage,
            stage_status=(
                StageStatus.model_validate(stage_status.model_dump())
                if stage_status is not None
                else None
            ),
        )

    resp = []
    for path_in_project, sync_info_for_path in sync_info.items():
        if path is not None and path_in_project != path:
            continue
        this_overleaf_project_id = sync_info_for_path.get("project_id")
        if (
            overleaf_project_id is not None
            and this_overleaf_project_id != overleaf_project_id
        ):
            continue
        if not this_overleaf_project_id:
            logger.info(f"No Overleaf project ID for '{path_in_project}'")
            continue
        with get_overleaf_repo(
            project=project,
            user=current_user,
            session=session,
            overleaf_project_id=this_overleaf_project_id,
            overleaf_auth=overleaf_auth,
        ) as (overleaf_repo, _):
            status = calkit.overleaf.get_sync_status(
                main_repo=repo,
                overleaf_repo=overleaf_repo,
                path_in_project=path_in_project,
                # Reloaded under the lock, in case a sync we waited on just
                # moved the checkpoint
                sync_info_for_path=None,
                ck_info=ck_info,
            )
        resp.append(
            OverleafSyncStatus(
                path=status["path_in_project"],
                overleaf_project_id=status["overleaf_project_id"],
                overleaf_url=calkit.overleaf.project_id_to_url(
                    this_overleaf_project_id
                ),
                last_sync_commit=status["last_sync_commit"],
                project_commit=status["project_commit"],
                overleaf_commit=status["overleaf_commit"],
                commits_from_overleaf=status["commits_from_overleaf"],
                files_to_push=[
                    _to_status_file(f) for f in status["files_to_push"]
                ],
                files_to_delete=[
                    _to_status_file(f) for f in status["files_to_delete"]
                ],
                in_sync=status["in_sync"],
            )
        )
    return resp


class OverleafLinkPublic(BaseModel):
    """A folder of a Calkit project an Overleaf project syncs with, and what
    the current user can do with that project.

    ``github_repo_url`` is the project's repo on GitHub, in one canonical
    form, e.g., to open it in a Codespace, or none if it's elsewhere.
    """

    overleaf_project_id: str
    path: str
    project_owner_name: str
    project_name: str
    project_title: str
    current_user_access: Literal["read", "write", "admin", "owner"] | None
    github_repo_url: str | None = None


def _indexed_overleaf_links(
    session: Session, current_user: User, overleaf_project_id: str
) -> list[OverleafLinkPublic]:
    """Read the index, dropping projects the user can't see."""
    links = session.exec(
        select(OverleafLink).where(
            OverleafLink.overleaf_project_id == overleaf_project_id
        )
    ).all()
    resp = []
    for link in links:
        project = link.project
        try:
            project = app.projects.get_project(
                owner_name=project.owner_account_name,
                project_name=project.address,
                session=session,
                current_user=current_user,
                min_access_level="read",
            )
        except HTTPException:
            continue
        resp.append(
            OverleafLinkPublic(
                overleaf_project_id=link.overleaf_project_id,
                path=link.path,
                project_owner_name=project.owner_account_name,
                project_name=project.address,
                project_title=project.title,
                current_user_access=project.current_user_access,
                github_repo_url=(
                    f"https://github.com/{project.github_repo}"
                    if project.github_repo
                    else None
                ),
            )
        )
    return resp


class OverleafLookup(BaseModel):
    links: list[OverleafLinkPublic]
    # How much of the search happened, so a caller can tell "no project
    # syncs with this" apart from "not all of them have been looked at"
    projects_scanned: int
    projects_remaining: int


# A project's Overleaf links change about as often as its calkit.yaml, so
# a scan stays good for a day. ``refresh`` overrides it for the case where
# the link was only just added.
OVERLEAF_SCAN_TTL = timedelta(hours=24)
# Each unscanned project costs one GitHub request, so a single lookup does
# a bounded amount of work and reports what it left for the next one.
MAX_OVERLEAF_SCANS = 25


@router.get("/user/overleaf-syncs/{overleaf_project_id}")
def get_user_overleaf_sync(
    overleaf_project_id: str,
    current_user: CurrentUser,
    session: SessionDep,
    active_project: str | None = None,
    refresh: bool = False,
) -> OverleafLookup:
    """Find which of the user's projects syncs with an Overleaf project.

    The index answers immediately once a project has been looked at. When
    it doesn't, the user's projects are read one at a time until the one
    that syncs with this Overleaf project turns up, and what's found is
    indexed on the way so the next lookup is a single query.

    ``active_project`` is searched first, since the project someone is
    working in is overwhelmingly the one their Overleaf document belongs
    to, and finding it there avoids reading anything else.
    """
    if not refresh:
        links = _indexed_overleaf_links(
            session, current_user, overleaf_project_id
        )
        if links:
            return OverleafLookup(
                links=links, projects_scanned=0, projects_remaining=0
            )
    candidates = session.exec(
        select(Project)
        .distinct()
        .join(Project.user_access_records, isouter=True)  # type: ignore
        .where(app.projects.writable_project_clause(current_user))
        .order_by(sqlalchemy.desc(Project.created))  # type: ignore
    ).all()
    cutoff = utcnow() - OVERLEAF_SCAN_TTL
    to_scan = [
        project
        for project in candidates
        if refresh
        or project.overleaf_scanned is None
        or project.overleaf_scanned < cutoff
    ]
    if active_project and active_project.count("/") == 1:
        hint_owner, hint_name = active_project.split("/")
        to_scan.sort(
            key=lambda project: (
                project.owner_account_name.lower() != hint_owner.lower()
                or project.address.lower() != hint_name.lower()
            )
        )
    scanned = 0
    for project in to_scan[:MAX_OVERLEAF_SCANS]:
        app.projects.scan_overleaf_links(
            session=session, project=project, user=current_user
        )
        scanned += 1
        links = _indexed_overleaf_links(
            session, current_user, overleaf_project_id
        )
        if links:
            return OverleafLookup(
                links=links,
                projects_scanned=scanned,
                projects_remaining=max(len(to_scan) - scanned, 0),
            )
    return OverleafLookup(
        links=_indexed_overleaf_links(
            session, current_user, overleaf_project_id
        ),
        projects_scanned=scanned,
        projects_remaining=max(len(to_scan) - scanned, 0),
    )


@router.post("/projects/{owner_name}/{project_name}/syncs")
def post_project_sync(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Fetch the latest from a project's Git repo, e.g., to see a new branch."""
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=0,
        read_only=True,
    )
    return Message(message="success")


class ProjectPushEventPost(BaseModel):
    """A push that happened somewhere else.

    What was pushed and where, recorded for reference: the hub works out the
    current state from the repo itself, so none of this is trusted as input,
    but it is what makes a log line worth reading.
    """

    git_rev: str | None = None
    remote: str | None = None
    branch: str | None = None
    # What was pushed: "git", "dvc", "docker". A push that sent data
    # somewhere other than Git changes what the project resolves to without
    # moving a commit, which is the one thing the hub can't work out for
    # itself by looking at the repo.
    targets: list[str] | None = None


# One route per kind of event rather than one route with a kind field.
# Events have little in common beyond the project they concern -- a push
# carries a revision, something else won't -- so a shared body would become a
# set of fields that only apply sometimes, and a shared handler a branch on
# which ones. A path per kind keeps each body to what that event actually
# has, gives the generated clients one typed call each, and leaves room for
# kinds that need different access than a push does.
@router.post("/projects/{owner_name}/{project_name}/events/push")
def post_project_push_event(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: ProjectPushEventPost,
) -> Message:
    """Tell the hub this project has been pushed to somewhere else.

    ``calkit push`` reports here, so the person who just pushed doesn't have
    to be the one who waits for the pipeline, figures and references to be
    worked out again. The GitHub App's webhook says the same thing for
    anyone pushing through GitHub; this covers the rest, and arrives sooner.

    Needs write access, since it is a request to spend server time on the
    project, and returns immediately either way: warming is an optimization,
    and a deployment with no queue configured simply doesn't do it.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    logger.info(
        f"{project.owner_account_name}/{project.address} reported a push",
        extra={
            "event_kind": "push",
            "event_git_rev": req.git_rev,
            "event_remote": req.remote,
            "event_branch": req.branch,
        },
    )
    # Warming is normally skipped when the commit is already warm. That is
    # the wrong answer for a push that moved data rather than code: the
    # commit is the same and what it resolves to is not.
    # Warming is a queued job, so reads arriving before it finishes would
    # keep serving the project as it was. Expiring here costs one ls-remote
    # on the next read and makes the push visible immediately.
    expire_shared_read_clone(project, req.branch)
    moved_data = bool(set(req.targets or []) - {"git"})
    queued = app.tasks.enqueue_warm(
        project.owner_account_name, project.address, force=moved_data
    )
    return Message(message="Queued" if queued else "Not queued")


@router.get("/projects/{owner_name}/{project_name}/pipeline")
def get_project_pipeline(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> Pipeline | None:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    # Read files at the requested ref rather than the live checkout, which
    # always reflects the default branch (get_repo only fetches a ref, it
    # does not check it out).
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    # See if we can read a Calkit pipeline
    calkit_content = None
    ck_info = app.projects.get_ck_info_for_ref(
        project=project, repo=repo, ref=ref
    )
    if "pipeline" in ck_info:
        stream = io.StringIO()
        ryaml.dump({"pipeline": ck_info["pipeline"]}, stream)
        calkit_content = stream.getvalue()
    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    dvc_pipeline = None
    dvc_content = None
    if tree.is_file("dvc.yaml"):
        dvc_content = tree.read_text("dvc.yaml")
        # Only inspected, never written back, so it doesn't need the
        # round-trip parser -- see load_yaml_fast.
        dvc_pipeline = load_yaml_fast(dvc_content) or {}
    # calkit.yaml is the source of truth, and the committed dvc.yaml can lag
    # behind it: a stage added from the hub, a publication from a template,
    # a run not made yet. When the Calkit pipeline declares a stage the
    # committed file doesn't have, compile in memory so what's shown is
    # what `calkit run` would run.
    committed = set((dvc_pipeline or {}).get("stages") or {})
    missing = [
        name
        for name in ck_stages
        if not str(name).startswith("_") and name not in committed
    ]
    if ck_stages and (dvc_pipeline is None or missing):
        try:
            stages = calkit.pipeline.to_dvc(
                ck_info=ck_info,
                wdir=str(repo.working_dir),
                write=False,
                manage_gitignore=False,
            )
            dvc_pipeline = {"stages": stages}
            stream = io.StringIO()
            ryaml.dump(dvc_pipeline, stream)
            dvc_content = stream.getvalue()
        except Exception as e:
            logger.warning(
                f"Failed to compile Calkit pipeline for "
                f"{owner_name}/{project_name}: {e}"
            )
            if dvc_pipeline is None:
                return None
    if dvc_pipeline is None or dvc_content is None:
        return None
    # Pop off any private stages
    for stage_name in list(dvc_pipeline.get("stages", {}).keys()):
        if stage_name.startswith("_"):
            dvc_pipeline["stages"].pop(stage_name)
    if tree.is_file("params.yaml"):
        params = ryaml.load(tree.read_text("params.yaml"))
    else:
        params = None
    # Generate Mermaid diagram. A dvc.yaml can be invalid in ways only DVC
    # finds when it builds the graph -- two stages writing overlapping
    # outputs, a dependency cycle -- and that's the user's pipeline to fix,
    # not a server fault. Report it and carry on: the stages and their
    # statuses below are still worth showing.
    mermaid = ""
    pipeline_error: str | None = None
    # Everything below is derived from the tree at this commit, so the
    # commit identifies it. Building the diagram walks the whole graph
    # through DVC, which is over a second on a pipeline of any size.
    commit_sha = resolve_commit_sha(repo, ref)
    # Versioned, so diagrams drawn before arrows were labeled, or with
    # unescaped labels, go. The folder says which project's it is, since one
    # can take another's old name.
    mermaid_key = (
        cache.make_key(
            "mermaid-v3",
            f"{owner_name}/{project_name}".lower(),
            commit_sha,
            *([tree.folder] if tree.folder else []),
        )
        if commit_sha
        else None
    )
    cached_mermaid = cache.get_json(mermaid_key) if mermaid_key else None
    if isinstance(cached_mermaid, dict):
        mermaid = cached_mermaid.get("mermaid") or ""
        pipeline_error = cached_mermaid.get("error")
    else:
        try:
            mermaid = make_mermaid_diagram(dvc_pipeline, params=params)
        except Exception as e:
            pipeline_error = str(e).strip() or type(e).__name__
            logger.info(
                f"Invalid pipeline for {owner_name}/{project_name}: "
                f"{type(e).__name__}: {e}"
            )
        if mermaid_key:
            cache.set_json(
                mermaid_key, {"mermaid": mermaid, "error": pipeline_error}
            )
    # Compute per-stage staleness against the committed dvc.lock
    stage_statuses: dict = {}
    overall_status = "unknown"
    try:
        dvc_lock: dict = {}
        if tree.is_file("dvc.lock"):
            # A megabyte of dvc.lock through the round-trip parser is
            # seconds of the request on its own.
            dvc_lock = load_yaml_fast(tree.read_bytes("dvc.lock")) or {}
        stage_statuses = compute_stage_statuses(
            dvc_yaml=dvc_pipeline,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=app.projects.get_storage_locations_for_project(
                project
            ),
            cache_token=commit_sha,
        )
        overall_status = calc_overall_pipeline_status(stage_statuses)
        mermaid = color_mermaid_by_status(mermaid, stage_statuses)
    except Exception as e:
        logger.warning(f"Failed to compute pipeline status: {e}")
    return Pipeline(
        dvc_stages=dvc_pipeline["stages"],
        mermaid=mermaid,
        error=pipeline_error,
        dvc_yaml=dvc_content,
        calkit_yaml=calkit_content,
        ck_stages=list((ck_info.get("pipeline") or {}).get("stages") or {}),
        stage_statuses=stage_statuses,
        status=overall_status,
    )


def _abs_path_within(root: str, rel_path: str) -> str:
    """Resolve ``rel_path`` under ``root``, refusing anything that escapes it.

    Paths that reach us from a request body are only ever meant to name
    something inside the project's clone, so one that resolves outside it is
    a bad request rather than a file to go read.
    """
    root_real = os.path.realpath(root)
    resolved = os.path.realpath(os.path.join(root_real, rel_path))
    if not _inside(root_real, resolved):
        raise HTTPException(422, f"Path is outside the project: {rel_path}")
    return resolved


def _load_ck_stage_map(stage_yaml: str) -> Any:
    """Parse one stage's YAML, keeping key order and comments.

    ``ryaml`` is round-trip, so what comes back is a CommentedMap that
    dumps in the order it was written. Everything here works on that map
    rather than on a model dump, which would come back in the model's
    field order and drop the author's comments.
    """
    try:
        stage_map = ryaml.load(stage_yaml)
    except Exception as e:
        raise HTTPException(422, f"Invalid YAML: {e}")
    if not isinstance(stage_map, dict):
        raise HTTPException(422, "A stage must be a YAML mapping")
    return stage_map


STAGE_NAME_RE = calkit.pipeline.STAGE_NAME_RE


def _validate_ck_stage(stage_map: Any, stage_name: str) -> CkStage:
    """Check a stage against the models, returning the parsed stage.

    Validation goes through the same discriminated union the CLI uses, so
    an unknown kind or a missing required field is a 422 here rather than
    a broken pipeline later.
    """
    try:
        # Validating as a one-stage pipeline gets the kind-based dispatch
        # (and the name/key consistency check) for free.
        stage = CkPipeline(stages={stage_name: dict(stage_map)}).stages[
            stage_name
        ]
    except Exception as e:
        raise HTTPException(422, f"Invalid stage: {e}")
    # Pipeline validation fills in name from the key, which is redundant
    # with the key itself in calkit.yaml.
    stage.name = None
    return stage


def _dump_ck_stage_map(stage_map: Any) -> str:
    stream = io.StringIO()
    ryaml.dump(stage_map, stream)
    return stream.getvalue()


@router.get(
    "/projects/{owner_name}/{project_name}/pipeline/stages/{stage_name:path}"
)
def get_project_pipeline_stage(
    owner_name: str,
    project_name: str,
    stage_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> PipelineStage:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project, repo=repo, ref=ref
    )
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if stage_name not in stages:
        raise HTTPException(404, "Stage not found")
    # Handed back exactly as written, comments and all. Tidying it up is the
    # "Remove empty/default keys" action, not something a read does silently.
    return PipelineStage(
        name=stage_name, yaml=_dump_ck_stage_map(stages[stage_name])
    )


@router.post(
    "/projects/{owner_name}/{project_name}/pipeline/stages/{stage_name:path}"
    "/remove-defaults"
)
def remove_project_pipeline_stage_defaults(
    owner_name: str,
    project_name: str,
    stage_name: str,
    req: PipelineStageEdit,
    current_user: CurrentUser,
    session: SessionDep,
) -> PipelineStageEdited:
    """Drop keys the stage leaves at their default.

    Older versions of Calkit wrote every optional field out, so a stage
    can carry a dozen nulls that say nothing. Removing them is offered as
    an action rather than done on save, since it's the user's file and
    their call. Remaining keys keep the order and comments they had.
    """
    app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    stage_map = _load_ck_stage_map(req.yaml)
    stage = _validate_ck_stage(stage_map, stage_name)
    # to_ck_dict is exactly the non-default fields, so anything absent from
    # it is a default worth dropping. Deleting in place leaves every
    # surviving key where the author put it.
    keep = stage.to_ck_dict()
    # `slurm:` is renamed to `scheduler:` when the stage is loaded, so a stage
    # still using the legacy spelling has no `slurm` key in the dump and would
    # look like a default worth dropping -- dropping it would delete the
    # scheduler config outright. Keep it under the name the author wrote.
    if "slurm" in stage_map and "scheduler" in keep:
        keep["slurm"] = keep.pop("scheduler")
    removed = [key for key in stage_map if key not in keep]
    for key in removed:
        del stage_map[key]
    return PipelineStageEdited(
        yaml=_dump_ck_stage_map(stage_map), changed=removed
    )


@router.post(
    "/projects/{owner_name}/{project_name}/pipeline/stages/{stage_name:path}"
    "/detect-inputs"
)
def detect_project_pipeline_stage_inputs(
    owner_name: str,
    project_name: str,
    stage_name: str,
    req: PipelineStageEdit,
    current_user: CurrentUser,
    session: SessionDep,
) -> PipelineStageEdited:
    """Add the files a LaTeX stage's document reads to its inputs.

    LaTeX resolves its class, style, bibliography, and figure files itself,
    so they're invisible to the pipeline unless declared -- and undeclared,
    a change to the class file doesn't rebuild the paper and the in-browser
    editor can't compile it. Returns the stage with anything found merged
    in, so the user sees what would be added before saving.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    stage_map = _load_ck_stage_map(req.yaml)
    stage = _validate_ck_stage(stage_map, stage_name)
    if not isinstance(stage, CkLatexStage):
        raise HTTPException(
            422, "Inputs can only be detected for LaTeX stages"
        )
    # `wdir` and `target_path` come straight off the request body, and the
    # stage models type them as plain strings, so they can climb out of the
    # clone with `..`. Everything below reads files, so pin both inside the
    # project before touching the filesystem.
    root = str(repo.working_dir)
    wdir = _abs_path_within(root, stage.wdir or "")
    _abs_path_within(wdir, stage.target_path)
    # An input can be a directory, so anything already covered by one is
    # left off rather than listed again underneath it.
    added = calkit.detect.filter_covered_inputs(
        calkit.latex.detect_inputs(stage.target_path, wdir=wdir),
        [i for i in stage.inputs if isinstance(i, str)],
    )
    if added:
        # Appending to the existing list (rather than replacing the key)
        # keeps `inputs` where the author put it, with its comments.
        stage_map.setdefault("inputs", [])
        for path in added:
            stage_map["inputs"].append(path)
    return PipelineStageEdited(
        yaml=_dump_ck_stage_map(stage_map), changed=added
    )


@router.put(
    "/projects/{owner_name}/{project_name}/pipeline/stages/{stage_name:path}"
)
def put_project_pipeline_stage(
    owner_name: str,
    project_name: str,
    stage_name: str,
    req: PipelineStagePut,
    current_user: CurrentUser,
    session: SessionDep,
) -> PipelineStage:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = get_ck_info_from_repo(repo=repo, path=project.path)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if stage_name not in stages:
        raise HTTPException(404, "Stage not found")
    stage_map = _load_ck_stage_map(req.yaml)
    # Validated but written as the user wrote it: same key order, same
    # comments. Tidying is the "remove defaults" action, not a side effect
    # of saving.
    _validate_ck_stage(stage_map, stage_name)
    stages[stage_name] = stage_map
    ck_info["pipeline"]["stages"] = stages
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    # Recompile dvc.yaml, which is what the pipeline view and `dvc repro`
    # read; otherwise the edit sits in calkit.yaml until the next run.
    try:
        calkit.pipeline.to_dvc(
            ck_info=ck_info, wdir=str(repo.working_dir), write=True
        )
        repo.git.add("-A")
    except Exception as e:
        repo.git.checkout("--", ".")
        repo.git.clean("-fd")
        raise HTTPException(422, f"Could not compile the pipeline: {e}")
    if repo.is_dirty():
        repo.git.commit(
            ["-m", req.message or f"Update pipeline stage {stage_name}"]
        )
        push_and_expire(project, repo)
        record_project_update(project, repo, session)
    return PipelineStage(name=stage_name, yaml=_dump_ck_stage_map(stage_map))


def _load_ck_pipeline(pipeline_yaml: str) -> Any:
    """Parse the pipeline block the editor holds.

    The page shows the ``pipeline:`` key and its body, so that's what comes
    back; a body on its own is accepted too, since that's what someone who
    deleted the wrapper would send.

    Emptying the editor means an empty pipeline, not a malformed one:
    clearing the pane, leaving a bare ``pipeline:``, or leaving ``stages:``
    with nothing under it all save as no stages.
    """
    try:
        loaded = ryaml.load(pipeline_yaml)
    except Exception as e:
        raise HTTPException(422, f"Invalid YAML: {e}")
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise HTTPException(422, "A pipeline must be a YAML mapping")
    if "pipeline" in loaded:
        loaded = loaded["pipeline"]
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise HTTPException(422, "A pipeline must be a YAML mapping")
    if loaded.get("stages", False) is None:
        # `stages:` with nothing under it reads as no stages, not as a
        # stages key that failed to parse.
        del loaded["stages"]
    try:
        CkPipeline(**dict(loaded))
    except Exception as e:
        raise HTTPException(422, f"Invalid pipeline: {e}")
    return loaded


def _dump_ck_pipeline(pipeline: Any) -> str:
    stream = io.StringIO()
    ryaml.dump({"pipeline": pipeline}, stream)
    return stream.getvalue()


@router.put("/projects/{owner_name}/{project_name}/pipeline")
def put_project_pipeline(
    owner_name: str,
    project_name: str,
    req: PipelinePut,
    current_user: CurrentUser,
    session: SessionDep,
) -> PipelineYaml:
    """Replace the project's pipeline with the YAML the editor holds.

    Only the ``pipeline`` key of calkit.yaml is touched, so editing the
    pipeline can't disturb the datasets, figures, or publications sitting
    beside it in the same file.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    ck_info = get_ck_info_from_repo(repo=repo, path=project.path)
    pipeline = _load_ck_pipeline(req.yaml)
    # Written as the user wrote it: same key order, same comments.
    ck_info["pipeline"] = pipeline
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    # Recompile dvc.yaml, which is what the pipeline view and `dvc repro`
    # read; otherwise the edit sits in calkit.yaml until the next run.
    try:
        calkit.pipeline.to_dvc(
            ck_info=ck_info, wdir=str(repo.working_dir), write=True
        )
        repo.git.add("-A")
    except Exception as e:
        repo.git.checkout("--", ".")
        repo.git.clean("-fd")
        raise HTTPException(422, f"Could not compile the pipeline: {e}")
    if repo.is_dirty():
        repo.git.commit(["-m", req.message or "Update pipeline"])
        push_and_expire(project, repo)
        record_project_update(project, repo, session)
    return PipelineYaml(yaml=_dump_ck_pipeline(pipeline))


class Collaborator(BaseModel):
    user_id: uuid.UUID | None = None
    # None for native (GitHub-less) collaborators added by email.
    github_username: str | None = None
    # The Calkit account name, shown when there's no GitHub username.
    account_name: str | None = None
    full_name: str | None = None
    email: str | None = None
    access_level: str
    # What the hub lets them do, or None if it isn't known, e.g., they have
    # no account
    calkit_access: (
        Literal["none", "read", "write", "admin", "owner"] | None
    ) = None
    # Their role in the repo, e.g., "maintain", or None if GitHub couldn't be
    # asked
    github_access: str | None = None
    # Whether GitHub listed the repo's collaborators, without which some may
    # be missing
    github_listed: bool = False


@router.get("/projects/{owner_name}/{project_name}/collaborators")
def get_project_collaborators(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> list[Collaborator]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    if not app.projects.user_is_member(
        session=session, project=project, user=current_user
    ):
        raise HTTPException(403, "Only members can see collaborators")

    def get_calkit_access(user: User, github_level: str | None) -> str | None:
        # A submodule's also depends on access to the project it's in
        if project.superproject_id is not None and project.path is None:
            return None
        found = [levels.get(user.id), "read" if project.is_public else None]
        # GitHub is asked the first time they use the project, then not again
        if user.id not in looked_up_user_ids:
            found.append(github_level)
        return max(
            (level for level in found if level is not None),
            key=lambda level: ROLE_IDS[level],
            default="none",
        )

    can_write = project.current_user_can_write
    user_levels = app.projects.get_project_user_levels(
        session=session, project=project
    )
    levels = {user.id: level for user, level in user_levels}
    access_rows = session.exec(
        select(UserProjectAccess).where(
            UserProjectAccess.project_id == project.root.id
        )
    ).all()
    looked_up_user_ids = {access.user_id for access in access_rows}
    # TODO: GitHub requires higher permissions to get collaborators
    # Maybe for read-only people we should return contributors?
    collabs = []
    github_listed = False
    own_github_access: str | None = None
    listed_user_ids: set[uuid.UUID] = set()
    github_repo = project.github_repo
    # GitHub repo collaborators (best-effort: a GitHub-less viewer uses the App
    # token; if listing fails, e.g., since the App isn't installed on the repo,
    # we still return those the hub knows have access below rather than
    # erroring the whole page).
    token = (
        _github_token_for_repo(session, current_user, github_repo)
        if github_repo
        else None
    )
    if github_repo and token:
        url = f"https://api.github.com/repos/{github_repo}/collaborators"
        gh_users: list[dict[str, Any]] = []
        failure = None
        # Every page, since anyone missing would look like they have no access
        for page in range(1, 101):
            try:
                resp = requests.get(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    params={"per_page": 100, "page": page},
                    timeout=15,
                )
            except requests.RequestException as e:
                failure = str(e)
                break
            if resp.status_code != 200:
                failure = f"{resp.status_code}: {resp.text}"
                break
            gh_users += resp.json()
            if len(resp.json()) < 100:
                break
        if failure is None:
            github_listed = True
            for gh_user in gh_users:
                # TODO: Organization handling
                if gh_user["type"] != "User":
                    continue
                user = users.get_user_by_github_username(
                    session=session, github_username=gh_user["login"]
                )
                obj: dict[str, Any] = dict(
                    github_username=gh_user["login"],
                    access_level=gh_user["role_name"],
                    github_access=gh_user["role_name"],
                    github_listed=True,
                )
                if user is not None:
                    permissions = gh_user.get("permissions") or {}
                    github_level = None
                    for permission, level in (
                        ("admin", "admin"),
                        ("push", "write"),
                        ("pull", "read"),
                    ):
                        if permissions.get(permission):
                            github_level = level
                            break
                    obj["calkit_access"] = get_calkit_access(
                        user, github_level
                    )
                    if can_write:
                        obj["email"] = user.email
                    obj["full_name"] = user.full_name
                    obj["account_name"] = user.account.name
                    obj["user_id"] = user.id
                    listed_user_ids.add(user.id)
                collabs.append(Collaborator.model_validate(obj))
        else:
            logger.warning(
                f"Could not list GitHub collaborators for {github_repo} "
                f"({failure})"
            )
            # GitHub still says what access people have themselves
            if current_user.github_username:
                try:
                    resp = requests.get(
                        f"https://api.github.com/repos/{github_repo}",
                        headers={
                            "Authorization": "Bearer "
                            + users.get_github_token(session, current_user)
                        },
                        timeout=15,
                    )
                except (HTTPException, requests.RequestException):
                    pass
                else:
                    if resp.status_code == 200:
                        permissions = resp.json().get("permissions") or {}
                        for permission, role in (
                            ("admin", "admin"),
                            ("maintain", "maintain"),
                            ("push", "write"),
                            ("triage", "triage"),
                            ("pull", "read"),
                        ):
                            if permissions.get(permission):
                                own_github_access = role
                                break
    # The rest of those with access on the hub, e.g., from an invite, a direct
    # add, or being in the org that owns the project, though who's in an org
    # is only for its members and the project's admins to see
    owner = project.root.owner
    org_member_ids = (
        {m.user_id for m in owner.user_memberships}
        if isinstance(owner, Org)
        else set()
    )
    granted_user_ids = {
        access.user_id
        for access in access_rows
        if access.role_id is not None or access.github_access is not None
    }
    sees_org_members = (
        current_user.id in org_member_ids
        or project.current_user_access in ["admin", "owner"]
    )
    for user, level in user_levels:
        if user.id in listed_user_ids or (
            not sees_org_members
            and user.id in org_member_ids
            and user.id not in granted_user_ids
        ):
            continue
        collabs.append(
            Collaborator.model_validate(
                dict(
                    user_id=user.id,
                    github_username=user.github_username,
                    account_name=user.account.name,
                    full_name=user.full_name,
                    email=user.email if can_write else None,
                    access_level=level,
                    calkit_access=get_calkit_access(user, None),
                    github_access=(
                        "none"
                        if github_listed
                        else own_github_access
                        if user.id == current_user.id
                        else None
                    ),
                    github_listed=github_listed,
                )
            )
        )
    return collabs


class CollaboratorPatch(BaseModel):
    access: Literal["read", "write", "admin"]


def _get_project_to_edit_access(
    session: Session, current_user: User, owner_name: str, project_name: str
) -> Project:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="admin",
    )
    if project.superproject_id is not None:
        raise HTTPException(
            400,
            f"Edit access in {project.root.address}, which subprojects share",
        )
    return project


def _get_access_project_id(project: Project) -> uuid.UUID:
    """The project access to one is kept on: its top-level one, unless it's
    a submodule, which GitHub decides access to on its own.
    """
    return project.id if project.path is None else project.root.id


def _check_access_editable(
    session: Session, current_user: User, project: Project, user: User
) -> None:
    if user.id == current_user.id:
        raise HTTPException(400, "Can't edit your own access")
    levels = app.projects.get_project_user_levels(
        session=session, project=project
    )
    if any(u.id == user.id and level == "owner" for u, level in levels):
        raise HTTPException(
            400, "Owners and org admins always have full access"
        )


@router.patch(
    "/projects/{owner_name}/{project_name}/collaborators/{github_username}"
)
def patch_project_collaborator(
    owner_name: str,
    project_name: str,
    github_username: str,
    req: CollaboratorPatch,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Change a GitHub collaborator's access, on GitHub and the hub."""

    def get_github_level() -> str | None:
        try:
            resp = requests.get(
                f"{url}/permission", headers=headers, timeout=15
            )
        except requests.RequestException as e:
            logger.warning(f"Failed to check collaborator's access: {e}")
            return None
        return resp.json()["permission"] if resp.status_code == 200 else None

    project = _get_project_to_edit_access(
        session, current_user, owner_name, project_name
    )
    # It goes in URLs, and GitHub ignores its case
    if not re.fullmatch(r"[A-Za-z0-9_-]+", github_username):
        raise HTTPException(422, "Not a GitHub username")
    user = session.exec(
        select(User)
        .join(Account, col(Account.user_id) == col(User.id))
        .where(func.lower(Account.github_name) == github_username.lower())
    ).first()
    if user is not None:
        _check_access_editable(session, current_user, project, user)
    token = users.get_github_token(session=session, user=current_user)
    headers = {"Authorization": f"Bearer {token}"}
    url = (
        f"https://api.github.com/repos/{project.github_repo}/"
        f"collaborators/{github_username}"
    )
    try:
        # Setting it for someone who isn't one would invite them
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 404:
            raise HTTPException(404, "Not a collaborator on GitHub")
        # Left alone if it's the same already, since setting it would, e.g.,
        # take a maintainer down to write
        if resp.status_code < 400 and get_github_level() != req.access:
            permission = {"read": "pull", "write": "push", "admin": "admin"}
            resp = requests.put(
                url,
                headers=headers,
                json={"permission": permission[req.access]},
                timeout=15,
            )
    except requests.RequestException as e:
        logger.warning(f"Failed to edit collaborator: {e}")
        raise HTTPException(502, "GitHub unavailable")
    if resp.status_code >= 400:
        logger.error(
            f"Failed to edit collaborator ({resp.status_code}): {resp.text}"
        )
        raise HTTPException(
            resp.status_code, "GitHub refused to change their access"
        )
    # What they end up with can differ, e.g., from being on a team, but if
    # GitHub won't say, it did accept the change
    level = get_github_level() or req.access
    if level not in ROLE_IDS:
        level = None
    exceeds = level is not None and ROLE_IDS[level] > ROLE_IDS[req.access]
    if user is not None:
        access = session.get(UserProjectAccess, (user.id, project.id))
        if access is None:
            access = UserProjectAccess(user_id=user.id, project_id=project.id)
        access.github_access = level
        access.updated = utcnow()
        # A role on the hub outranks access from GitHub, so it's what keeps
        # them to what was asked for if GitHub gives more
        if exceeds or (access.role_id is not None and level == req.access):
            access.role_id = ROLE_IDS[req.access]
        elif access.role_id is not None:
            access.role_id = min(access.role_id, ROLE_IDS[req.access])
        session.add(access)
        session.commit()
        app.projects.share_project_google_files(
            session=session, project=project, user_ids=[user.id]
        )
    if level != req.access:
        raise HTTPException(
            400,
            ("Only changed on Calkit; " if exceeds and user else "")
            + f"GitHub still gives {level or 'no'} access, e.g., from a team, "
            "or because the repo isn't in an organization",
        )
    return Message(message="Success")


@router.patch(
    "/projects/{owner_name}/{project_name}/collaborators/by-user/{user_id}"
)
def patch_project_native_collaborator(
    owner_name: str,
    project_name: str,
    user_id: uuid.UUID,
    req: CollaboratorPatch,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Change the role on the hub of someone who has access there, e.g., from
    an invite, or being in the org that owns the project.
    """
    project = _get_project_to_edit_access(
        session, current_user, owner_name, project_name
    )
    user = next(
        (
            u
            for u, _ in app.projects.get_project_user_levels(
                session=session, project=project
            )
            if u.id == user_id
        ),
        None,
    )
    if user is None:
        raise HTTPException(404, "Collaborator not found")
    _check_access_editable(session, current_user, project, user)
    access = session.get(UserProjectAccess, (user_id, project.id))
    if access is None:
        access = UserProjectAccess(user_id=user_id, project_id=project.id)
    access.role_id = ROLE_IDS[req.access]
    session.add(access)
    session.commit()
    app.projects.share_project_google_files(
        session=session, project=project, user_ids=[user_id]
    )
    return Message(message="Success")


@router.put(
    "/projects/{owner_name}/{project_name}/collaborators/{github_username}"
)
def put_project_collaborator(
    owner_name: str,
    project_name: str,
    github_username: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="admin",
    )
    if project.superproject_id is not None:
        raise HTTPException(
            400,
            f"Add collaborators to {project.root.address}, which subprojects "
            "share",
        )
    user = session.exec(
        select(User)
        .join(Account, Account.user_id == User.id)  # type: ignore[arg-type]
        .where(Account.github_name == github_username)
    ).first()
    if user is None:
        raise HTTPException(404, "User not found")
    logger.info(
        f"Fetched user account {user.email} with GitHub username "
        f"{github_username}"
    )
    token = users.get_github_token(session=session, user=current_user)
    url = (
        f"https://api.github.com/repos/{project.github_repo}/"
        f"collaborators/{github_username}"
    )
    resp = requests.put(url, headers={"Authorization": f"Bearer {token}"})
    if resp.status_code >= 400:
        logger.error(
            f"Failed to put collaborator ({resp.status_code}): {resp.text}"
        )
        raise HTTPException(resp.status_code)
    access = session.exec(
        select(UserProjectAccess)
        .where(UserProjectAccess.user_id == user.id)
        .where(UserProjectAccess.project_id == project.id)
    ).first()
    if access is not None:
        access.github_access = "write"
        access.updated = utcnow()
    else:
        session.add(
            UserProjectAccess(
                user_id=user.id, project_id=project.id, github_access="write"
            )
        )
    session.commit()
    app.projects.share_project_google_files(
        session=session, project=project, user_ids=[user.id]
    )
    return Message(message="Success")


@router.delete(
    "/projects/{owner_name}/{project_name}/collaborators/{github_username}"
)
def delete_project_collaborator(
    owner_name: str,
    project_name: str,
    github_username: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="admin",
    )
    user = session.exec(
        select(User)
        .join(Account, Account.user_id == User.id)  # type: ignore[arg-type]
        .where(Account.github_name == github_username)
    ).first()
    if user is None:
        raise HTTPException(404, "User not found")
    logger.info(
        f"Fetched user account {user.email} with GitHub username "
        f"{github_username}"
    )
    token = users.get_github_token(session=session, user=current_user)
    url = (
        f"https://api.github.com/repos/{project.github_repo}/"
        f"collaborators/{github_username}"
    )
    resp = requests.delete(url, headers={"Authorization": f"Bearer {token}"})
    if resp.status_code >= 400:
        logger.error(
            f"Failed to delete collaborator ({resp.status_code}): {resp.text}"
        )
        raise HTTPException(resp.status_code)
    project_id = _get_access_project_id(project)
    access = session.get(UserProjectAccess, (user.id, project_id))
    if access is None:
        access = UserProjectAccess(user_id=user.id, project_id=project_id)
    # Including any role on the hub, which would outlast it otherwise
    access.github_access = None
    access.updated = utcnow()
    access.role_id = None
    access.invited_by_user_id = None
    session.add(access)
    session.commit()
    _raise_for_google_files_left_shared(
        app.projects.revoke_google_file_grants(session=session, user=user),
        f"{user.email} was removed from the project, but Calkit couldn't "
        "stop sharing",
        "remove whoever shouldn't have access",
    )
    return Message(message="Success")


class NativeCollaboratorPost(BaseModel):
    email: str


@router.post("/projects/{owner_name}/{project_name}/collaborators/by-email")
def post_project_collaborator_by_email(
    owner_name: str,
    project_name: str,
    req: NativeCollaboratorPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Grant native (non-GitHub) write access to an existing Calkit user by
    email -- how a GitHub-less collaborator is added. For people who don't have
    a Calkit account yet, use an invite link instead.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="admin",
    )
    if project.superproject_id is not None:
        raise HTTPException(
            400,
            f"Add collaborators to {project.root.address}, which subprojects "
            "share",
        )
    user = users.get_user_by_email(session=session, email=req.email)
    if user is None:
        raise HTTPException(
            404,
            "No Calkit user has that email. Send them an invite link to join.",
        )
    if user.id == project.owner_account.user_id:
        raise HTTPException(400, "That user already owns this project.")
    write_role = ROLE_IDS["write"]
    existing = session.exec(
        select(UserProjectAccess)
        .where(UserProjectAccess.project_id == project.id)
        .where(UserProjectAccess.user_id == user.id)
    ).first()
    if existing is None:
        session.add(
            UserProjectAccess(
                user_id=user.id,
                project_id=project.id,
                role_id=write_role,
                invited_by_user_id=current_user.id,
            )
        )
    elif existing.role_id is None or existing.role_id < write_role:
        existing.role_id = write_role
        if existing.invited_by_user_id is None:
            existing.invited_by_user_id = current_user.id
        session.add(existing)
    session.commit()
    app.projects.share_project_google_files(
        session=session, project=project, user_ids=[user.id]
    )
    return Message(message="Success")


@router.delete(
    "/projects/{owner_name}/{project_name}/collaborators/by-user/{user_id}"
)
def delete_project_native_collaborator(
    owner_name: str,
    project_name: str,
    user_id: uuid.UUID,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Revoke a collaborator's access on the hub, without changing any they
    have on GitHub, which the github-username endpoint does too.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="admin",
    )
    row = session.get(
        UserProjectAccess, (user_id, _get_access_project_id(project))
    )
    if row is None or (row.role_id is None and row.github_access is None):
        if any(
            user.id == user_id
            for user, _ in app.projects.get_project_user_levels(
                session=session, project=project
            )
        ):
            raise HTTPException(400, "Access comes from their org membership")
        raise HTTPException(404, "Collaborator not found")
    # What GitHub said before can be out of date, and would apply again
    # without the role
    row.role_id = None
    row.github_access = None
    row.updated = utcnow()
    row.invited_by_user_id = None
    session.add(row)
    session.commit()
    failed = app.projects.revoke_google_file_grants(
        session=session, user=row.user
    )
    _raise_for_google_files_left_shared(
        failed,
        f"{row.user.email} was removed from the project, but Calkit couldn't "
        "stop sharing",
        "remove whoever shouldn't have access",
    )
    return Message(message="Success")


class Issue(BaseModel):
    id: int
    number: int
    url: str
    user_github_username: str
    state: Literal["open", "closed"]
    title: str
    body: str | None
    artifact_type: str | None = None
    artifact_path: str | None = None
    # GitHub lists pull requests as issues too
    is_pull_request: bool = False


@router.get("/projects/{owner_name}/{project_name}/issues")
def get_project_issues(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    page: int = 1,
    per_page: int = 30,
    state: Literal["open", "closed", "all"] = "open",
) -> list[Issue]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    github_repo = project.github_repo
    headers = None
    if github_repo is None:
        raise HTTPException(501)
    if current_user is not None:
        token = _github_token_for_repo(session, current_user, github_repo)
        if token is not None:
            headers = {"Authorization": f"Bearer {token}"}
    url = f"https://api.github.com/repos/{github_repo}/issues"
    resp = requests.get(
        url,
        headers=headers,
        params=dict(page=page, per_page=per_page, state=state),
    )
    if not resp.status_code == 200:
        raise HTTPException(resp.status_code, resp.json()["message"])
    resp_json = resp.json()
    # Build a map from GitHub issue URL → (artifact_type, artifact_path)
    # for issues that were created from project comments
    db_comments = session.exec(
        select(ProjectComment).where(
            ProjectComment.project_id == project.id,
            ProjectComment.external_url.is_not(None),  # type: ignore[union-attr]
        )
    ).all()
    comment_by_url: dict[str, ProjectComment] = {
        c.external_url: c for c in db_comments if c.external_url
    }
    resp_fmt = []
    for issue in resp_json:
        linked = comment_by_url.get(issue["html_url"])
        resp_fmt.append(
            Issue(
                id=issue["id"],
                number=issue["number"],
                url=issue["html_url"],
                user_github_username=issue["user"]["login"],
                state=issue["state"],
                title=issue["title"],
                body=issue["body"],
                artifact_type=linked.artifact_type if linked else None,
                artifact_path=linked.artifact_path if linked else None,
                is_pull_request="pull_request" in issue,
            )
        )
    return resp_fmt


class IssuePost(BaseModel):
    title: str
    body: str | None = None


@router.post("/projects/{owner_name}/{project_name}/issues")
def post_project_issue(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: IssuePost,
) -> Issue:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    if project.github_repo is None:
        raise HTTPException(501)
    token = _github_token_for_repo(session, current_user, project.github_repo)
    if token is None:
        raise HTTPException(
            502, "Could not authenticate with GitHub to create the issue"
        )
    body = f"{_make_github_authorship_prefix(current_user)}{req.body or ''}"
    url = f"https://api.github.com/repos/{project.github_repo}/issues"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}"},
        json={"title": req.title, "body": body},
    )
    if resp.status_code != 201:
        logger.error(f"Call to post issue failed ({resp.status_code})")
        raise HTTPException(resp.status_code)
    resp_json = resp.json()
    return Issue.model_validate(
        resp_json
        | dict(
            user_github_username=resp_json["user"]["login"],
            url=resp_json["html_url"],
        )
    )


class IssuePatch(BaseModel):
    state: Literal["open", "closed"]


@router.patch("/projects/{owner_name}/{project_name}/issues/{issue_number}")
def patch_project_issue(
    owner_name: str,
    project_name: str,
    issue_number: int,
    req: IssuePatch,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    if project.github_repo is None:
        raise HTTPException(501)
    # Use the App-token fallback so GitHub-less collaborators can close/reopen
    # issues too (consistent with creating and commenting on them).
    token = _github_token_for_repo(session, current_user, project.github_repo)
    if token is None:
        raise HTTPException(
            502, "Could not authenticate with GitHub to update the issue"
        )
    url = (
        f"https://api.github.com/repos/{project.github_repo}/"
        f"issues/{issue_number}"
    )
    resp = requests.patch(
        url,
        headers={"Authorization": f"Bearer {token}"},
        json=req.model_dump(),
    )
    if resp.status_code != 200:
        raise HTTPException(resp.status_code, resp.json()["message"])
    return Message(message="Success")


class ImportInfo(BaseModel):
    project_owner: str
    project_name: str
    git_rev: str | None = None
    path: str


class ReferenceEntry(BaseModel):
    type: str
    key: str
    file_path: str | None = None
    url: str | None = None
    attrs: dict
    # Set when the entry is an arXiv paper, so the PDF can be fetched even
    # though nothing is stored in the repo.
    arxiv_id: str | None = None
    # Zotero linkage (populated for Zotero-linked collections).
    zotero_item_key: str | None = None
    has_pdf: bool = False
    note_count: int = 0


class ReferenceFile(BaseModel):
    path: str
    key: str


class ReferenceZoteroLink(BaseModel):
    library_type: Literal["user", "group"]
    library_id: str
    collection_key: str
    collection_name: str | None = None
    # Populated from .calkit/zotero/sync.json at read time, not calkit.yaml.
    last_sync_version: int | None = None
    last_synced: str | None = None


class References(BaseModel):
    path: str
    files: list[ReferenceFile] | None = None
    entries: list[ReferenceEntry] | None = None
    imported_from: ImportInfo | None = None
    zotero: ReferenceZoteroLink | None = None
    # Names of pipeline stages that consume this .bib as a dependency/input.
    stages: list[str] | None = None


def parse_bib_entries(raw_text: str) -> list[dict]:
    """Parse a BibTeX file into its entries, cached on the text itself.

    Parsing dominates the references endpoint: a project with a paper-sized
    bibliography spends several seconds here, and does it again on every
    read. The result is a pure function of the bytes, so the cache is keyed
    by their hash -- which also means the copies of one shared ``.bib`` that
    a multi-paper project keeps per publication all answer from a single
    entry, rather than being parsed once each.
    """
    key = cache.make_key(
        "bib", hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    )
    cached = cache.get_json(key)
    if isinstance(cached, list):
        return cached
    entries = bibtexparser.loads(raw_text).entries
    cache.set_json(key, entries)
    return entries


@router.get("/projects/{owner_name}/{project_name}/references")
def get_project_references(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[References]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ck_info = get_ck_info_from_repo(repo, read_only=True, path=project.path)
    # An empty "references:" key in calkit.yaml parses to None.
    ref_collections = ck_info.get("references") or []
    declared_paths = {
        rc.get("path") for rc in ref_collections if isinstance(rc, dict)
    }
    # Auto-detect undeclared .bib files in the repo tree
    try:
        for path, _ in iter_blobs(
            repo, ref, get_path_at_ref(project, repo, ref)
        ):
            parts = path.split("/")
            if any(p.startswith(".") for p in parts):
                continue
            if not path.lower().endswith(".bib"):
                continue
            if path in declared_paths:
                continue
            ref_collections.append({"path": path})
    except Exception as e:
        logger.warning(f"Failed to scan for undeclared references: {e}")
    # Map each pipeline dependency path to the stages that consume it, so we can
    # tell whether a .bib is actually used by the pipeline. Reads both
    # calkit.yaml's ``pipeline.stages`` (uses ``inputs``) and the generated
    # dvc.yaml (uses ``deps``), since either may be absent or stale.
    dep_path_to_stages: dict[str, list[str]] = {}

    def _register_deps(stages: dict, key: str) -> None:
        for stage_name, stage_def in (stages or {}).items():
            if not isinstance(stage_def, dict):
                continue
            for dep in stage_def.get(key, []) or []:
                dep_path = dep.get("path") if isinstance(dep, dict) else dep
                if not isinstance(dep_path, str) or "{" in dep_path:
                    continue
                norm = os.path.normpath(dep_path)
                dep_path_to_stages.setdefault(norm, [])
                if stage_name not in dep_path_to_stages[norm]:
                    dep_path_to_stages[norm].append(stage_name)

    try:
        dvc_pipeline = app.projects.get_dvc_pipeline_for_ref(
            repo, ref, path=get_path_at_ref(project, repo, ref)
        )
        _register_deps(
            (ck_info.get("pipeline") or {}).get("stages") or {}, "inputs"
        )
        _register_deps(dvc_pipeline.get("stages") or {}, "deps")
    except Exception as e:
        logger.warning(f"Failed to read pipeline deps for references: {e}")
    # Local Zotero state (sync version/timestamp, item map), merged into the
    # durable link read from calkit.yaml. Notes live in each entry's comment
    # field, not here.
    zotero_sync_info = zotero.read_sync_info(repo.working_dir)
    zotero_items_info = zotero.read_items_info(repo.working_dir)
    # For older links whose name wasn't cached, resolve it from Zotero once for
    # the signed-in owner so the panel shows a name, not the raw key. Best-effort
    # and not persisted here (a sync caches it for everyone).
    zotero_api_key: str | None = None
    zotero_key_tried = False
    resp = []
    for ref_collection in ref_collections:
        # Skip malformed YAML entries rather than 500ing on them.
        if (
            not isinstance(ref_collection, dict)
            or "path" not in ref_collection
        ):
            continue
        # Read entries
        path = ref_collection["path"]
        # The Zotero link is private (.calkit/zotero/sync.json), not in
        # calkit.yaml, which just lists the collection paths.
        state = zotero_sync_info.get(path)
        if isinstance(state, dict) and state.get("collection_key"):
            collection_name = state.get("collection_name")
            if not collection_name and current_user is not None:
                if not zotero_key_tried:
                    zotero_key_tried = True
                    try:
                        zotero_api_key, _ = (
                            users.get_zotero_api_key_and_user_id(
                                session=session, user=current_user
                            )
                        )
                    except HTTPException:
                        zotero_api_key = None
                if zotero_api_key:
                    try:
                        collection_name = zotero.get_collection_name(
                            api_key=zotero_api_key,
                            library_type=state["library_type"],
                            library_id=state["library_id"],
                            collection_key=state["collection_key"],
                        )
                    except HTTPException:
                        collection_name = None
            ref_collection["zotero"] = {
                "library_type": state.get("library_type"),
                "library_id": state.get("library_id"),
                "collection_key": state.get("collection_key"),
                "collection_name": collection_name,
                "last_sync_version": state.get("last_sync_version"),
                "last_synced": state.get("last_synced"),
            }
        else:
            ref_collection.pop("zotero", None)
        # Which pipeline stages use this .bib, matching the path itself or any
        # ancestor directory a stage may depend on.
        norm_path = os.path.normpath(path)
        stage_names: list[str] = []
        candidate = norm_path
        while candidate not in (".", "/", ""):
            for stage_name in dep_path_to_stages.get(candidate, []):
                if stage_name not in stage_names:
                    stage_names.append(stage_name)
            candidate = os.path.dirname(candidate)
        ref_collection["stages"] = sorted(stage_names)
        items_map = zotero_items_info.get(path, {})
        if os.path.isfile(os.path.join(repo.working_dir, path)):
            with open(os.path.join(repo.working_dir, path)) as f:
                raw_text = f.read()
            try:
                entries = parse_bib_entries(raw_text)
            except Exception as e:
                logger.warning(f"Failed to parse BibTeX file {path}: {e}")
                entries = []
            final_entries = []
            # Keyed by citation key, or a list of key and path, as Calkit
            # wrote before
            file_paths = calkit.references.values.get_reference_files(
                ref_collection
            )
            for entry in entries:
                key = entry.pop("ID")
                reftype = entry.pop("ENTRYTYPE")
                file_path = file_paths.get(key)
                url = None
                item = items_map.get(key, {})
                # Notes live in the comment field; surface as a count, not a
                # raw attribute.
                comment = entry.pop(BIB_NOTE_FIELD, None)
                note_count = len(zotero.parse_notes_markdown(comment or ""))
                # If a file path is defined, read it and get the presigned URL
                if file_path is not None:
                    logger.info(f"Looking for reference file: {file_path}")
                    try:
                        contents_item = app.projects.get_contents_from_repo(
                            project=project,
                            repo=repo,
                            path=file_path,
                            ref=ref,
                            current_user=current_user,
                        )
                        url = contents_item.url
                    except HTTPException as e:
                        logger.warning(
                            f"Could not find contents for {key}: {e}"
                        )
                final_entries.append(
                    ReferenceEntry.model_validate(
                        dict(
                            key=key,
                            type=reftype,
                            attrs=entry,
                            file_path=file_path,
                            url=url,
                            arxiv_id=arxiv.id_from_bib_attrs(entry),
                            zotero_item_key=item.get("item_key"),
                            has_pdf=bool(item.get("pdf_attachment_keys")),
                            note_count=note_count,
                        )
                    )
                )
            ref_collection["entries"] = final_entries
        # The API keeps listing files with their keys, however calkit.yaml
        # writes them
        ref_collection["files"] = [
            {"key": key, "path": path}
            for key, path in calkit.references.values.get_reference_files(
                ref_collection
            ).items()
        ]
        resp.append(References.model_validate(ref_collection))
    return resp


class ReferencesPost(BaseModel):
    path: str
    # When True, register an existing ``.bib`` file rather than creating a new,
    # empty one. The file must already exist in the repo.
    label_existing: bool = False


@router.post("/projects/{owner_name}/{project_name}/references")
def post_project_references(
    owner_name: str,
    project_name: str,
    req: ReferencesPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> References:
    """Register a references collection (a ``.bib`` file) in ``calkit.yaml``.

    Creates a new, empty file by default, or labels an existing one when
    ``label_existing`` is set.
    """
    if not req.path.lower().endswith(".bib"):
        raise HTTPException(422, "Path must end with '.bib'")
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    # An empty "references:" key in calkit.yaml parses to None, so coerce to a
    # list before iterating.
    references = ck_info.get("references") or []
    if any(
        isinstance(rc, dict) and rc.get("path") == req.path
        for rc in references
    ):
        raise HTTPException(
            409, "A references collection with that path exists"
        )
    bib_full_path = os.path.join(repo.working_dir, req.path)
    if req.label_existing:
        if not os.path.isfile(bib_full_path):
            raise HTTPException(404, f"'{req.path}' not found in the repo")
    else:
        if os.path.exists(bib_full_path):
            raise HTTPException(
                409, f"'{req.path}' already exists in the repo"
            )
        os.makedirs(os.path.dirname(bib_full_path) or ".", exist_ok=True)
        with open(bib_full_path, "w") as f:
            f.write("")
    references.append({"path": req.path})
    ck_info["references"] = references
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add(req.path)
    repo.git.add("calkit.yaml")
    verb = "Label" if req.label_existing else "Add"
    repo.git.commit(["-m", f"{verb} references collection '{req.path}'"])
    push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Created references collection",
        add_event_info={
            "path": req.path,
            "label_existing": req.label_existing,
        },
    )
    return References.model_validate({"path": req.path})


@router.delete("/projects/{owner_name}/{project_name}/references")
def delete_project_references(
    owner_name: str,
    project_name: str,
    path: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Delete a references collection.

    Removes its calkit.yaml entry, the ``.bib`` file, and all of its Zotero
    state under .calkit/zotero/ (sync link, item map, note anchors). The
    collection is only unlinked locally; the Zotero collection itself is left
    untouched.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    references = ck_info.get("references") or []
    kept = [
        rc
        for rc in references
        if not (isinstance(rc, dict) and rc.get("path") == path)
    ]
    bib_full_path = os.path.join(repo.working_dir, path)
    if len(kept) == len(references) and not os.path.isfile(bib_full_path):
        raise HTTPException(404, "References collection not found")
    ck_info["references"] = kept
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    if os.path.isfile(bib_full_path):
        os.remove(bib_full_path)
        repo.git.add(path)
    # Scrub the collection's Zotero state.
    all_items = zotero.read_items_info(repo.working_dir)
    item_map = all_items.pop(path, None)
    if item_map is not None:
        zotero.write_items_info(repo.working_dir, all_items)
        repo.git.add(["-f", zotero.ITEMS_REL_PATH])
        note_keys = {
            nk
            for info in item_map.values()
            for nk in (info.get("note_keys") or [])
        }
        if note_keys:
            anchors = zotero.read_note_anchors(repo.working_dir)
            if any(nk in anchors for nk in note_keys):
                for nk in note_keys:
                    anchors.pop(nk, None)
                zotero.write_note_anchors(repo.working_dir, anchors)
                repo.git.add(["-f", zotero.ANCHORS_REL_PATH])
    sync_info = zotero.read_sync_info(repo.working_dir)
    if sync_info.pop(path, None) is not None:
        zotero.write_sync_info(repo.working_dir, sync_info)
        repo.git.add(["-f", zotero.SYNC_INFO_REL_PATH])
    if repo.git.diff("--cached", "--name-only").strip():
        repo.git.commit(["-m", f"Delete references collection '{path}'"])
        push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Deleted references collection",
        add_event_info={"path": path},
    )
    return Message(message="References collection deleted")


class ReferenceItemPost(BaseModel):
    path: str
    type: str = "article"
    key: str
    fields: dict[str, str] = {}


def _load_bib_db(repo, path: str, create: bool = False):
    """Parse a .bib file from the repo.

    With ``create``, a path that doesn't exist yet yields an empty
    database instead of a 404, so a project's first reference can be added
    without the user having to create the file first.
    """
    full_path = os.path.join(repo.working_dir, path)
    if not os.path.isfile(full_path):
        if not create:
            raise HTTPException(404, "References file not found")
        return bibtexparser.loads(""), full_path
    with open(full_path) as f:
        return bibtexparser.loads(f.read()), full_path


@router.post("/projects/{owner_name}/{project_name}/references/items")
def post_project_reference_item(
    owner_name: str,
    project_name: str,
    req: ReferenceItemPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Add a new entry to a references (.bib) collection.

    The entry is written to the ``.bib`` and committed. For a Zotero-linked
    collection it reaches Zotero on the next sync (which pushes local changes
    before pulling).
    """
    if not req.key.strip():
        raise HTTPException(422, "A citation key is required")
    # bibtexparser drops an entry with no fields when the file is read back
    # (and writes it out as a comment), so one would vanish without a trace
    if not any(v.strip() for v in req.fields.values()):
        raise HTTPException(
            422, "A reference needs at least one field, usually a title"
        )
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    # Adding the first reference to a project shouldn't require creating
    # the collection by hand first
    db, full_path = _load_bib_db(repo, req.path, create=True)
    created = not os.path.isfile(full_path)
    if any(e.get("ID") == req.key for e in db.entries):
        raise HTTPException(409, f"An entry '{req.key}' already exists")
    entry = {"ENTRYTYPE": req.type, "ID": req.key}
    for field, value in req.fields.items():
        if value.strip():
            entry[field] = value.strip()
    db.entries.append(entry)
    # For a linked collection, create the item in Zotero first (records its
    # item mapping); a failure aborts before the local write so the two stay
    # consistent.
    link = _find_reference_link(repo, req.path)
    if link:
        api_key, _ = users.get_zotero_api_key_and_user_id(
            session=session, user=current_user
        )
        _push_added_reference(repo, api_key, link, req.path, req)
    os.makedirs(os.path.dirname(full_path) or ".", exist_ok=True)
    with open(full_path, "w") as f:
        f.write(zotero.format_bib(bibtexparser.dumps(db)))
    repo.git.add(req.path)
    # A brand new collection is declared in calkit.yaml too, so it shows up
    # as a real collection rather than only being found by the .bib scan
    if created:
        ck_info = get_ck_info_from_repo(repo, path=project.path)
        collections = ck_info.get("references") or []
        if not any(
            isinstance(c, dict) and c.get("path") == req.path
            for c in collections
        ):
            collections.append({"path": req.path})
            ck_info["references"] = collections
            ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
            repo.git.add("calkit.yaml")
    if repo.git.diff("--cached", "--name-only").strip():
        message = (
            f"Add reference '{req.key}'"
            if not created
            else f"Add reference '{req.key}' in new collection '{req.path}'"
        )
        repo.git.commit(["-m", message])
        push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Added reference item",
        add_event_info={"path": req.path},
    )
    return Message(message="Reference added")


class ReferenceItemPut(BaseModel):
    path: str
    type: str
    key: str
    fields: dict[str, str] = {}


@router.put("/projects/{owner_name}/{project_name}/references/items/{bib_key}")
def put_project_reference_item(
    owner_name: str,
    project_name: str,
    bib_key: str,
    req: ReferenceItemPut,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Edit an entry's type, key, and fields, preserving its notes.

    Provided fields are merged in (an empty value clears that field); fields not
    included are left as they are, so notes and other data survive the edit.
    """
    if not req.key.strip():
        raise HTTPException(422, "A citation key is required")
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    db, full_path = _load_bib_db(repo, req.path)
    entry = next((e for e in db.entries if e.get("ID") == bib_key), None)
    if entry is None:
        raise HTTPException(404, "Reference entry not found")
    if req.key != bib_key and any(e.get("ID") == req.key for e in db.entries):
        raise HTTPException(409, f"An entry '{req.key}' already exists")
    before = dict(entry)
    entry["ENTRYTYPE"] = req.type
    entry["ID"] = req.key
    for field, value in req.fields.items():
        if value.strip():
            entry[field] = value.strip()
        else:
            entry.pop(field, None)
    # Same rule as adding: an entry stripped of every field would be lost on
    # the next read, which is not what clearing fields should mean
    if not any(k not in ("ENTRYTYPE", "ID") for k in entry):
        raise HTTPException(
            422, "A reference needs at least one field, usually a title"
        )
    # Push the edit to Zotero first for a linked collection (this also follows a
    # key rename in the item map); a failure aborts before the local write.
    # Skip the push when nothing actually changed, so a redundant save doesn't
    # bump the Zotero version.
    link = _find_reference_link(repo, req.path)
    if link and entry != before:
        api_key, _ = users.get_zotero_api_key_and_user_id(
            session=session, user=current_user
        )
        _push_edited_reference(repo, api_key, link, req.path, bib_key, req)
    with open(full_path, "w") as f:
        f.write(zotero.format_bib(bibtexparser.dumps(db)))
    repo.git.add(req.path)
    # An edit that changes nothing leaves the working tree clean; skip the
    # commit rather than letting git error on an empty commit.
    if repo.git.diff("--cached", "--name-only").strip():
        repo.git.commit(["-m", f"Edit reference '{req.key}'"])
        push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Edited reference item",
        add_event_info={"path": req.path},
    )
    return Message(message="Reference updated")


@router.delete(
    "/projects/{owner_name}/{project_name}/references/items/{bib_key}"
)
def delete_project_reference_item(
    owner_name: str,
    project_name: str,
    bib_key: str,
    path: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    """Delete an entry from a references (.bib) collection.

    The entry is removed from the ``.bib`` and committed. For a Zotero-linked
    collection the item is deleted from Zotero too.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    db, full_path = _load_bib_db(repo, path)
    if not any(e.get("ID") == bib_key for e in db.entries):
        raise HTTPException(404, "Reference entry not found")
    db.entries = [e for e in db.entries if e.get("ID") != bib_key]
    # Delete from Zotero first for a linked collection; a failure aborts before
    # the local write so the two stay consistent.
    link = _find_reference_link(repo, path)
    if link:
        api_key, _ = users.get_zotero_api_key_and_user_id(
            session=session, user=current_user
        )
        _push_deleted_reference(repo, api_key, link, path, bib_key)
    with open(full_path, "w") as f:
        f.write(zotero.format_bib(bibtexparser.dumps(db)))
    repo.git.add(path)
    if repo.git.diff("--cached", "--name-only").strip():
        repo.git.commit(["-m", f"Delete reference '{bib_key}'"])
        push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Deleted reference item",
        add_event_info={"path": path},
    )
    return Message(message="Reference deleted")


class ZoteroLibrary(BaseModel):
    library_type: Literal["user", "group"]
    library_id: str
    name: str


@router.get("/projects/{owner_name}/{project_name}/zotero/libraries")
def get_project_zotero_libraries(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> list[ZoteroLibrary]:
    """List the Zotero libraries the current user can import from."""
    app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    api_key, user_id = users.get_zotero_api_key_and_user_id(
        session=session, user=current_user
    )
    libraries = [
        ZoteroLibrary(
            library_type="user", library_id=user_id, name="My Library"
        )
    ]
    for group in zotero.get_groups(api_key=api_key, user_id=user_id):
        libraries.append(ZoteroLibrary.model_validate(group))
    return libraries


class ZoteroCollection(BaseModel):
    collection_key: str
    collection_name: str | None = None
    parent_collection: str | None = None


@router.get("/projects/{owner_name}/{project_name}/zotero/collections")
def get_project_zotero_collections(
    owner_name: str,
    project_name: str,
    library_type: Literal["user", "group"],
    library_id: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> list[ZoteroCollection]:
    """List a Zotero library's collections for the import picker."""
    app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    api_key, _ = users.get_zotero_api_key_and_user_id(
        session=session, user=current_user
    )
    collections = zotero.get_collections(
        api_key=api_key, library_type=library_type, library_id=library_id
    )
    return [ZoteroCollection.model_validate(c) for c in collections]


class ZoteroItem(BaseModel):
    item_key: str
    title: str | None = None
    item_type: str | None = None
    year: str | None = None
    first_author: str | None = None


@router.get("/projects/{owner_name}/{project_name}/zotero/items")
def get_project_zotero_items(
    owner_name: str,
    project_name: str,
    library_type: Literal["user", "group"],
    library_id: str,
    current_user: CurrentUser,
    session: SessionDep,
    q: str | None = None,
    collection_key: str | None = None,
) -> list[ZoteroItem]:
    """Search a Zotero library's items for the subset import picker."""
    app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    api_key, _ = users.get_zotero_api_key_and_user_id(
        session=session, user=current_user
    )
    items = zotero.search_items(
        api_key=api_key,
        library_type=library_type,
        library_id=library_id,
        q=q,
        collection_key=collection_key,
    )
    return [ZoteroItem.model_validate(i) for i in items]


class ZoteroImportPost(BaseModel):
    library_type: Literal["user", "group"]
    library_id: str
    # Whole-collection mode: link this existing collection directly.
    collection_key: str | None = None
    # Subset mode: create a dedicated collection seeded with these items.
    item_keys: list[str] | None = None
    bib_path: str = "references.bib"
    # Replace an existing .bib at bib_path instead of failing with 409.
    overwrite: bool = False


@router.post("/projects/{owner_name}/{project_name}/zotero/imports")
def post_project_zotero_import(
    owner_name: str,
    project_name: str,
    req: ZoteroImportPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> References:
    """Import a Zotero collection into a project's references.

    Whole-collection mode links an existing collection; subset mode creates a
    dedicated "Calkit: {owner}/{project}" collection, seeds it with the chosen
    items, and links that. Either way the collection is pulled into a ``.bib``
    file and recorded in ``calkit.yaml`` for later sync.
    """
    if not req.bib_path.lower().endswith(".bib"):
        raise HTTPException(422, "bib_path must end with '.bib'")
    if bool(req.collection_key) == bool(req.item_keys):
        raise HTTPException(
            422, "Provide either collection_key or item_keys, not both"
        )
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    api_key, zotero_user_id = users.get_zotero_api_key_and_user_id(
        session=session, user=current_user
    )
    repo = get_repo(project=project, user=current_user, session=session)
    ck_info = get_ck_info_from_repo(repo, path=project.path)
    # Guard before any writes to Zotero, so a rejected import never leaves an
    # orphan collection behind. A .bib already on disk or declared in
    # calkit.yaml is only replaced when overwrite is set.
    references = ck_info.get("references") or []
    already_declared = any(
        isinstance(rc, dict) and rc.get("path") == req.bib_path
        for rc in references
    )
    bib_full_path = os.path.join(repo.working_dir, req.bib_path)
    if not req.overwrite and (
        already_declared or os.path.exists(bib_full_path)
    ):
        raise HTTPException(
            409,
            f"'{req.bib_path}' already exists; enable overwrite to replace",
        )
    if req.collection_key is not None:
        collection_key = req.collection_key
        collection_name = zotero.get_collection_name(
            api_key=api_key,
            library_type=req.library_type,
            library_id=req.library_id,
            collection_key=collection_key,
        )
    else:
        collection_name = f"Calkit: {owner_name}/{project_name}"
        collection_key = zotero.create_collection(
            api_key=api_key,
            library_type=req.library_type,
            library_id=req.library_id,
            name=collection_name,
        )
        zotero.add_items_to_collection(
            api_key=api_key,
            library_type=req.library_type,
            library_id=req.library_id,
            collection_key=collection_key,
            item_keys=req.item_keys or [],
        )
    library_version = _pull_zotero_collection(
        repo=repo,
        api_key=api_key,
        bib_path=req.bib_path,
        bib_full_path=bib_full_path,
        library_type=req.library_type,
        library_id=req.library_id,
        collection_key=collection_key,
    )
    # calkit.yaml just lists the collection path; the entire Zotero link is
    # private, kept in .calkit/zotero/sync.json.
    zotero_link = {
        "library_type": req.library_type,
        "library_id": req.library_id,
        "collection_key": collection_key,
    }
    for ref_collection in references:
        if (
            isinstance(ref_collection, dict)
            and ref_collection.get("path") == req.bib_path
        ):
            # Drop any link left in calkit.yaml by an older version.
            ref_collection.pop("zotero", None)
            break
    else:
        references.append({"path": req.bib_path})
    ck_info["references"] = references
    ryaml.dump(ck_info, Path(repo.working_dir, "calkit.yaml"))
    last_synced = _record_zotero_sync_info(
        repo=repo,
        bib_path=req.bib_path,
        zotero_link=zotero_link,
        user_id=zotero_user_id,
        library_version=library_version,
        collection_name=collection_name,
    )
    repo.git.add(req.bib_path)
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", f"Import Zotero collection into '{req.bib_path}'"])
    push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Imported Zotero collection",
        add_event_info={
            "path": req.bib_path,
            "mode": "collection" if req.collection_key else "items",
        },
    )
    return References.model_validate(
        {
            "path": req.bib_path,
            "zotero": {
                **zotero_link,
                "collection_name": collection_name,
                "last_sync_version": library_version,
                "last_synced": last_synced,
            },
        }
    )


def _pull_zotero_collection(
    repo,
    api_key: str,
    bib_path: str,
    bib_full_path: str,
    library_type: str,
    library_id: str,
    collection_key: str,
) -> int:
    """Pull a Zotero collection into a formatted .bib and refresh the item map.

    Each item's Zotero notes are written into its BibTeX ``comment`` field as
    Markdown, so notes live in the .bib (the source of truth); the citekey->item
    map under .calkit/zotero/ resolves PDFs and the Zotero item key per entry.
    Returns the library version.
    """
    items, library_version = zotero.get_collection_items(
        api_key=api_key,
        library_type=library_type,
        library_id=library_id,
        collection_key=collection_key,
    )
    items_map, notes_map = zotero.build_item_maps(
        api_key=api_key,
        library_type=library_type,
        library_id=library_id,
        items=items,
    )
    # Inject each item's Zotero notes into its BibTeX comment field.
    db = bibtexparser.loads(
        "\n\n".join(i["bibtex"] for i in items if i["bibtex"]) + "\n"
    )
    for entry in db.entries:
        item_notes = notes_map.get(entry.get("ID"))
        if item_notes:
            markdown = zotero.serialize_notes_markdown(
                [
                    {"text": zotero.note_html_to_text(n["html"])}
                    for n in item_notes
                ]
            )
            if markdown:
                entry[BIB_NOTE_FIELD] = markdown
    bibtex = zotero.format_bib(bibtexparser.dumps(db))
    os.makedirs(os.path.dirname(bib_full_path) or ".", exist_ok=True)
    with open(bib_full_path, "w") as f:
        f.write(bibtex)
    # Keyed by .bib path, so multiple linked collections coexist. items.json is
    # committed (the reference->Zotero-item map is needed for PDFs and travels
    # with the repo); force-add in case an older clone gitignored the whole
    # .calkit/zotero/ directory.
    all_items = zotero.read_items_info(repo.working_dir)
    all_items[bib_path] = items_map
    zotero.write_items_info(repo.working_dir, all_items)
    repo.git.add(["-f", zotero.ITEMS_REL_PATH])
    return library_version


def _record_zotero_sync_info(
    repo,
    bib_path: str,
    zotero_link: dict,
    user_id: str,
    library_version: int,
    collection_name: str | None = None,
) -> str:
    """Persist Zotero sync state for a .bib and stage it for commit.

    Like Overleaf, sync state is stateful and travels with the repo, so it's
    committed (force-added in case an older clone gitignored .calkit/zotero/).
    The collection name is cached here (fetched from Zotero), not in
    calkit.yaml, since it's derived data. Returns the ISO ``last_synced``.
    """
    now_iso = utcnow().isoformat()
    sync_info = zotero.read_sync_info(repo.working_dir)
    sync_info[bib_path] = {
        "library_type": zotero_link["library_type"],
        "library_id": zotero_link["library_id"],
        "collection_key": zotero_link["collection_key"],
        "collection_name": collection_name,
        "user_id": user_id,
        "last_sync_version": library_version,
        "last_synced": now_iso,
    }
    zotero.write_sync_info(repo.working_dir, sync_info)
    repo.git.add(["-f", zotero.SYNC_INFO_REL_PATH])
    return now_iso


def _set_item_mapping(repo, path: str, bib_key: str, item_key: str) -> None:
    """Record a reference->Zotero-item mapping in items.json and stage it."""
    all_items = zotero.read_items_info(repo.working_dir)
    all_items.setdefault(path, {})[bib_key] = {
        "item_key": item_key,
        "pdf_attachment_keys": [],
        "note_keys": [],
    }
    zotero.write_items_info(repo.working_dir, all_items)
    repo.git.add(["-f", zotero.ITEMS_REL_PATH])


def _push_added_reference(
    repo, api_key: str, link: dict, path: str, req: "ReferenceItemPost"
) -> None:
    """Create a newly added reference in Zotero and record its item mapping."""
    item_key = zotero.create_item(
        api_key=api_key,
        library_type=link["library_type"],
        library_id=link["library_id"],
        item_type=req.type,
        fields=req.fields,
        collection_key=link["collection_key"],
    )
    _set_item_mapping(repo, path, req.key, item_key)


def _push_edited_reference(
    repo,
    api_key: str,
    link: dict,
    path: str,
    old_key: str,
    req: "ReferenceItemPut",
) -> None:
    """Update an edited reference in Zotero (or create it if not yet linked)."""
    all_items = zotero.read_items_info(repo.working_dir)
    item_map = all_items.get(path, {})
    info = item_map.get(old_key)
    if info and info.get("item_key"):
        zotero.update_item(
            api_key=api_key,
            library_type=link["library_type"],
            library_id=link["library_id"],
            item_key=info["item_key"],
            item_type=req.type,
            fields=req.fields,
        )
        if req.key != old_key:
            item_map[req.key] = item_map.pop(old_key)
            zotero.write_items_info(repo.working_dir, all_items)
            repo.git.add(["-f", zotero.ITEMS_REL_PATH])
    else:
        item_key = zotero.create_item(
            api_key=api_key,
            library_type=link["library_type"],
            library_id=link["library_id"],
            item_type=req.type,
            fields=req.fields,
            collection_key=link["collection_key"],
        )
        _set_item_mapping(repo, path, req.key, item_key)


def _push_deleted_reference(
    repo, api_key: str, link: dict, path: str, bib_key: str
) -> None:
    """Delete a removed reference from Zotero and drop its item mapping."""
    all_items = zotero.read_items_info(repo.working_dir)
    item_map = all_items.get(path, {})
    info = item_map.pop(bib_key, None)
    if info and info.get("item_key"):
        zotero.delete_item(
            api_key=api_key,
            library_type=link["library_type"],
            library_id=link["library_id"],
            item_key=info["item_key"],
        )
    zotero.write_items_info(repo.working_dir, all_items)
    repo.git.add(["-f", zotero.ITEMS_REL_PATH])


class ZoteroSyncPost(BaseModel):
    path: str


class ZoteroSyncResponse(BaseModel):
    path: str
    last_sync_version: int
    last_synced: str
    committed: bool


def _apply_notes_to_entry(entry: dict, notes: list, anchors: dict) -> None:
    """Set (or clear) a reference entry's ``comment`` from Zotero notes,
    re-attaching any highlight anchors stored by note key.
    """
    local_notes = zotero.zotero_notes_to_local(notes, anchors)
    markdown = (
        zotero.serialize_notes_markdown(local_notes) if local_notes else ""
    )
    if markdown:
        entry[BIB_NOTE_FIELD] = markdown
    else:
        entry.pop(BIB_NOTE_FIELD, None)


def _merge_zotero_changes_into_bib(
    repo, api_key: str, link: dict, path: str, since_version: int
) -> int:
    """Incrementally merge Zotero changes since ``since_version`` into the .bib.

    Items changed on Zotero are updated in place (preserving the local citation
    key) or added; items deleted on Zotero are removed. Note/attachment children
    are included too, so a note-only edit (which doesn't bump its parent item's
    version) still refreshes its parent's notes. Entries untouched on Zotero,
    including local-only ones added on Calkit, are left alone. Returns the new
    library version.
    """
    lt, lid = link["library_type"], link["library_id"]
    changed_items, new_version = zotero.get_collection_items(
        api_key=api_key,
        library_type=lt,
        library_id=lid,
        collection_key=link["collection_key"],
        since=since_version,
        include_children=True,
    )
    deleted_keys = set(
        zotero.get_deleted_item_keys(
            api_key=api_key,
            library_type=lt,
            library_id=lid,
            since=since_version,
        )
    )
    full_path = os.path.join(repo.working_dir, path)
    text = ""
    if os.path.isfile(full_path):
        with open(full_path) as f:
            text = f.read()
    db = bibtexparser.loads(text)
    all_items = zotero.read_items_info(repo.working_dir)
    item_map = all_items.get(path, {})
    itemkey_to_bibkey = {
        info["item_key"]: bk
        for bk, info in item_map.items()
        if info.get("item_key")
    }
    notekey_to_bibkey = {
        nk: bk
        for bk, info in item_map.items()
        for nk in info.get("note_keys", [])
    }
    anchors = zotero.read_note_anchors(repo.working_dir)
    entries_by_id = {e["ID"]: e for e in db.entries}
    # Item keys of changed top-level items (whose notes are refreshed inline),
    # and parent keys whose only change was to a child (note/attachment).
    changed_top_keys = set()
    parents_to_refresh = set()
    for it in changed_items:
        if (it.get("data") or {}).get("parentItem"):
            parents_to_refresh.add(it["data"]["parentItem"])
            continue
        changed_top_keys.add(it["item_key"])
        if not it["bibtex"]:
            continue
        parsed = bibtexparser.loads(it["bibtex"]).entries
        if not parsed:
            continue
        new_entry = parsed[0]
        info, notes = zotero.build_item_info(api_key, lt, lid, it)
        _apply_notes_to_entry(new_entry, notes, anchors)
        local_bibkey = itemkey_to_bibkey.get(it["item_key"])
        if local_bibkey and local_bibkey in entries_by_id:
            # Update in place, keeping the local citation key. Overwrite/add the
            # fields Zotero exports but keep local-only ones (e.g. a manual
            # ``file``) that its export doesn't include.
            target = entries_by_id[local_bibkey]
            for k, v in new_entry.items():
                if k != "ID":
                    target[k] = v
            # Notes are re-derived from Zotero each pull, so clear them when it
            # has none rather than leaving stale local notes.
            if BIB_NOTE_FIELD not in new_entry:
                target.pop(BIB_NOTE_FIELD, None)
            item_map[local_bibkey] = info
        else:
            # A Zotero-side addition: bring it in under its Zotero citekey,
            # disambiguating if that key already exists locally.
            key = new_entry.get("ID") or it["item_key"]
            if key in entries_by_id:
                key = f"{key}_{it['item_key']}"
                new_entry["ID"] = key
            db.entries.append(new_entry)
            entries_by_id[key] = new_entry
            item_map[key] = info
    # Deletions: a deleted top-level item drops its entry; a deleted note child
    # just refreshes its parent's notes.
    drop = set()
    for k in deleted_keys:
        if k in itemkey_to_bibkey:
            drop.add(itemkey_to_bibkey[k])
        elif k in notekey_to_bibkey:
            info = item_map.get(notekey_to_bibkey[k]) or {}
            if info.get("item_key"):
                parents_to_refresh.add(info["item_key"])
    if drop:
        db.entries = [e for e in db.entries if e.get("ID") not in drop]
        for bib_key in drop:
            item_map.pop(bib_key, None)
    # Refresh notes for parents whose only change was a child, unless the parent
    # was already updated as a top-level change or was just deleted.
    for parent_key in parents_to_refresh:
        if parent_key in changed_top_keys:
            continue
        bibkey = itemkey_to_bibkey.get(parent_key)
        if not bibkey or bibkey in drop or bibkey not in entries_by_id:
            continue
        info, notes = zotero.build_item_info(
            api_key, lt, lid, {"item_key": parent_key, "num_children": 1}
        )
        _apply_notes_to_entry(entries_by_id[bibkey], notes, anchors)
        item_map[bibkey] = info
    os.makedirs(os.path.dirname(full_path) or ".", exist_ok=True)
    with open(full_path, "w") as f:
        f.write(zotero.format_bib(bibtexparser.dumps(db)))
    all_items[path] = item_map
    zotero.write_items_info(repo.working_dir, all_items)
    repo.git.add(["-f", zotero.ITEMS_REL_PATH])
    return new_version


@router.post("/projects/{owner_name}/{project_name}/zotero/syncs")
def post_project_zotero_sync(
    owner_name: str,
    project_name: str,
    req: ZoteroSyncPost,
    current_user: CurrentUser,
    session: SessionDep,
) -> ZoteroSyncResponse:
    """Pull Zotero changes into a linked collection's ``.bib``, per item.

    Local edits already reach Zotero when they are made (add/edit/delete push
    immediately), so sync only pulls: it fetches the items changed on Zotero
    since the last sync and merges them into the ``.bib`` one at a time,
    updating changed entries in place, adding new ones, and removing deleted
    ones, while leaving untouched (including local-only) entries alone.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    api_key, zotero_user_id = users.get_zotero_api_key_and_user_id(
        session=session, user=current_user
    )
    repo = get_repo(project=project, user=current_user, session=session)
    link = _find_reference_link(repo, req.path)
    if not link:
        raise HTTPException(404, "No Zotero-linked collection at that path")
    # Merge incrementally. With no recorded version yet, since=0 pulls every
    # item but still merges per item (preserving local-only entries and local
    # citation keys), rather than regenerating the whole .bib.
    since = (
        zotero.read_sync_info(repo.working_dir)
        .get(req.path, {})
        .get("last_sync_version")
        or 0
    )
    library_version = _merge_zotero_changes_into_bib(
        repo=repo,
        api_key=api_key,
        link=link,
        path=req.path,
        since_version=since,
    )
    # Refresh the cached collection name from Zotero (it may have been renamed).
    collection_name = zotero.get_collection_name(
        api_key=api_key,
        library_type=link["library_type"],
        library_id=link["library_id"],
        collection_key=link["collection_key"],
    )
    last_synced = _record_zotero_sync_info(
        repo=repo,
        bib_path=req.path,
        zotero_link=link,
        user_id=zotero_user_id,
        library_version=library_version,
        collection_name=collection_name,
    )
    repo.git.add(req.path)
    committed = bool(repo.git.diff("--cached", "--name-only").strip())
    if committed:
        repo.git.commit(["-m", f"Sync Zotero collection into '{req.path}'"])
        push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Synced Zotero collection",
        add_event_info={"path": req.path, "committed": committed},
    )
    return ZoteroSyncResponse(
        path=req.path,
        last_sync_version=library_version,
        last_synced=last_synced,
        committed=committed,
    )


def _resolve_zotero_item(repo, path: str, bib_key: str) -> tuple[dict, dict]:
    """Return ``(link, item)`` for a reference entry, or raise 404.

    ``link`` is the collection's Zotero link from .calkit/zotero/sync.json;
    ``item`` is the entry's record from .calkit/zotero/items.json.
    """
    link = _find_reference_link(repo, path)
    if not link:
        raise HTTPException(404, "No Zotero-linked collection at that path")
    item = zotero.read_items_info(repo.working_dir).get(path, {}).get(bib_key)
    if not item:
        raise HTTPException(404, "Reference item is not linked to Zotero")
    return link, item


@router.get("/projects/{owner_name}/{project_name}/zotero/items/{bib_key}/pdf")
def get_project_zotero_item_pdf(
    owner_name: str,
    project_name: str,
    bib_key: str,
    path: str,
    current_user: CurrentUser,
    session: SessionDep,
    index: int = Query(0, ge=0),
) -> Response:
    """Stream a reference item's Zotero PDF attachment."""
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    api_key, _ = users.get_zotero_api_key_and_user_id(
        session=session, user=current_user
    )
    repo = get_repo(project=project, user=current_user, session=session)
    link, item = _resolve_zotero_item(repo, path, bib_key)
    attachment_keys = item.get("pdf_attachment_keys") or []
    if index >= len(attachment_keys):
        raise HTTPException(404, "No PDF for this reference item")
    stream, content_type, content_length = zotero.stream_attachment(
        api_key=api_key,
        library_type=link["library_type"],
        library_id=link["library_id"],
        attachment_key=attachment_keys[index],
    )
    headers = {"Content-Length": content_length} if content_length else {}
    return StreamingResponse(stream, media_type=content_type, headers=headers)


class ReferenceNoteHighlight(BaseModel):
    # react-pdf-highlighter ScaledPosition, stored verbatim.
    position: dict
    quote: str = ""


# A reference note. Notes for every reference live in the BibTeX ``comment``
# field, ``---``-separated (see ``zotero.parse_notes_markdown``); a note may be
# anchored to a PDF highlight. Zotero-linked references additionally sync the
# note text to Zotero as note child items.
class ReferenceNote(BaseModel):
    text: str
    highlight: ReferenceNoteHighlight | None = None


class ReferenceNotesResponse(BaseModel):
    notes: list[ReferenceNote]


BIB_NOTE_FIELD = zotero.NOTE_FIELD


def _find_reference_link(repo, path: str) -> dict | None:
    """Return the Zotero link for the collection at ``path``, if any.

    The link is private, kept in .calkit/zotero/sync.json rather than
    calkit.yaml (which just lists collection paths).
    """
    info = zotero.read_sync_info(repo.working_dir).get(path)
    if isinstance(info, dict) and info.get("collection_key"):
        return info
    return None


def _read_bib_comment(repo, path: str, bib_key: str) -> str:
    """Read a reference entry's ``comment`` field from the .bib."""
    full_path = os.path.join(repo.working_dir, path)
    if not os.path.isfile(full_path):
        raise HTTPException(404, "References file not found")
    with open(full_path) as f:
        db = bibtexparser.loads(f.read())
    for entry in db.entries:
        if entry.get("ID") == bib_key:
            return entry.get(BIB_NOTE_FIELD, "")
    raise HTTPException(404, "Reference entry not found")


def _write_bib_comment(repo, path: str, bib_key: str, text: str) -> bool:
    """Set (or clear) a reference entry's ``comment`` field, returning whether
    the file changed.
    """
    full_path = os.path.join(repo.working_dir, path)
    if not os.path.isfile(full_path):
        raise HTTPException(404, "References file not found")
    with open(full_path) as f:
        db = bibtexparser.loads(f.read())
    found = False
    for entry in db.entries:
        if entry.get("ID") == bib_key:
            found = True
            if text.strip():
                entry[BIB_NOTE_FIELD] = text.strip()
            else:
                entry.pop(BIB_NOTE_FIELD, None)
    if not found:
        raise HTTPException(404, "Reference entry not found")
    new_text = zotero.format_bib(bibtexparser.dumps(db))
    with open(full_path) as f:
        if f.read() == new_text:
            return False
    with open(full_path, "w") as f:
        f.write(new_text)
    return True


def _sync_notes_to_zotero(
    repo, api_key: str, path: str, bib_key: str, link: dict, item_key: str
) -> None:
    """Push the notes stored in the .bib comment to Zotero note child items.

    Notes are mapped to Zotero notes by position: the Nth note updates the Nth
    existing child note (creating or deleting to match the count), so the .bib
    stays the source of truth. Note keys are recorded in items.json only for
    reference.
    """
    notes = zotero.parse_notes_markdown(_read_bib_comment(repo, path, bib_key))
    existing = [
        child
        for child in zotero.get_item_children(
            api_key=api_key,
            library_type=link["library_type"],
            library_id=link["library_id"],
            item_key=item_key,
        )
        if child.get("data", {}).get("itemType") == "note"
    ]
    # Zotero can't hold a highlight anchor, so track each note's anchor by its
    # Zotero note key here, to re-attach it when the note is pulled back.
    anchors = zotero.read_note_anchors(repo.working_dir)
    for i, note in enumerate(notes):
        html = zotero.note_zotero_html(note)
        if i < len(existing):
            note_key = existing[i]["key"]
            zotero.update_note(
                api_key=api_key,
                library_type=link["library_type"],
                library_id=link["library_id"],
                note_key=note_key,
                version=existing[i]["version"],
                html=html,
            )
        else:
            note_key = zotero.create_note(
                api_key=api_key,
                library_type=link["library_type"],
                library_id=link["library_id"],
                parent_item_key=item_key,
                html=html,
            )["key"]
        if note.get("highlight"):
            anchors[note_key] = note["highlight"]
        else:
            anchors.pop(note_key, None)
    for child in existing[len(notes) :]:
        zotero.delete_note(
            api_key=api_key,
            library_type=link["library_type"],
            library_id=link["library_id"],
            note_key=child["key"],
            version=child["version"],
        )
        anchors.pop(child["key"], None)
    zotero.write_note_anchors(repo.working_dir, anchors)
    repo.git.add(["-f", zotero.ANCHORS_REL_PATH])


@router.get(
    "/projects/{owner_name}/{project_name}/references/items/{bib_key}/notes"
)
def get_project_reference_notes(
    owner_name: str,
    project_name: str,
    bib_key: str,
    path: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> ReferenceNotesResponse:
    """Get a reference item's notes from its BibTeX ``comment`` field.

    The .bib is the source of truth for note content (Zotero-linked references
    have their Zotero notes written into it on sync), so reading is the same for
    every reference.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    notes = zotero.parse_notes_markdown(_read_bib_comment(repo, path, bib_key))
    return ReferenceNotesResponse(
        notes=[ReferenceNote.model_validate(n) for n in notes]
    )


class ReferenceNotesPut(BaseModel):
    path: str
    notes: list[ReferenceNote]


@router.put(
    "/projects/{owner_name}/{project_name}/references/items/{bib_key}/notes"
)
def put_project_reference_notes(
    owner_name: str,
    project_name: str,
    bib_key: str,
    req: ReferenceNotesPut,
    current_user: CurrentUser,
    session: SessionDep,
) -> ReferenceNotesResponse:
    """Set a reference item's notes in the BibTeX ``comment`` field.

    Notes are serialized to Markdown (untitled sections separated by ``---``,
    each optionally carrying a highlight anchor) and committed. For a
    Zotero-linked reference, the notes are also pushed to Zotero.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(project=project, user=current_user, session=session)
    markdown = zotero.serialize_notes_markdown(
        [n.model_dump() for n in req.notes]
    )
    changed = _write_bib_comment(repo, req.path, bib_key, markdown)
    link = _find_reference_link(repo, req.path)
    item = (
        zotero.read_items_info(repo.working_dir).get(req.path, {}).get(bib_key)
    )
    # Only push to Zotero when the notes actually changed, so a redundant save
    # doesn't churn Zotero note versions.
    if changed and link and item:
        api_key, _ = users.get_zotero_api_key_and_user_id(
            session=session, user=current_user
        )
        _sync_notes_to_zotero(
            repo, api_key, req.path, bib_key, link, item["item_key"]
        )
    if changed:
        repo.git.add(req.path)
        repo.git.commit(["-m", f"Edit notes on '{bib_key}'"])
        push_and_expire(project, repo)
    mixpanel.track(
        user=current_user,
        event_name="Edited reference note",
        add_event_info={"path": req.path, "linked": bool(link and item)},
    )
    return ReferenceNotesResponse(
        notes=[ReferenceNote.model_validate(n) for n in req.notes]
    )


class EnvironmentLock(BaseModel):
    """A lock file pinning what an environment actually resolved to."""

    path: str
    content: str
    # Set when the file was too large to send whole, so the viewer can say so
    # rather than presenting a truncated lock as the lock.
    truncated: bool = False


class Environment(BaseModel):
    name: str
    kind: str
    path: str | None = None
    description: str | None = None
    imported_from: str | None = None
    all_attrs: dict
    file_content: str | None = None
    # The spec says what was asked for; the lock says what that resolved to,
    # which is the half that makes the environment reproducible. Docker,
    # venv, and conda lock per platform, so there can be several.
    locks: list[EnvironmentLock] = []


# Locks can be large (a uv.lock for a real project runs to hundreds of
# kilobytes), and the point of showing one is to see what it pinned, not to
# ship the whole file to a browser that will render it in a code block.
MAX_ENV_LOCK_BYTES = 256_000


def _read_env_locks(
    env: dict[str, Any], env_name: str, wdir: str
) -> list[dict[str, Any]]:
    """Read whatever lock files an environment has.

    Which file that is per kind belongs to calkit, so the path comes from
    there rather than being reconstructed here. Docker, venv, and conda lock
    once per platform, and ``for_dvc`` resolves those to the directory
    holding them, so a directory means "several locks" rather than an error.
    """
    try:
        lock_path = calkit.environments.get_env_lock_fpath(
            env=env, env_name=env_name, wdir=wdir, for_dvc=True
        )
    except Exception as e:
        # A malformed environment (e.g. a Julia env whose path isn't a
        # Project.toml) shouldn't take the whole page down over its lock.
        logger.warning(f"Could not resolve lock path for {env_name}: {e}")
        return []
    if not lock_path:
        return []
    # get_env_lock_fpath resolves against wdir, so what comes back is
    # absolute. Paths are shown to the user and used to look files up in the
    # repo, so they have to read as project paths, not server paths.
    full_path = (
        lock_path
        if os.path.isabs(lock_path)
        else os.path.join(wdir, lock_path)
    )
    # The name and path come from the project's own calkit.yaml, which
    # anyone with write access composes, so a lock that resolves outside
    # the clone is not a lock to go read.
    if not _inside(wdir, full_path):
        logger.warning(f"Lock path for {env_name} is outside the project")
        return []
    if os.path.isdir(full_path):
        # Docker, venv, and conda lock once per platform, so this is a
        # directory of them rather than a single file.
        candidates = [
            os.path.join(full_path, name)
            for name in sorted(os.listdir(full_path))
            if os.path.isfile(os.path.join(full_path, name))
        ]
    elif os.path.isfile(full_path):
        candidates = [full_path]
    else:
        return []
    locks = []
    for abs_path in candidates:
        # A symlink in the locks directory can point anywhere.
        if not _inside(wdir, abs_path):
            continue
        rel_path = Path(os.path.relpath(abs_path, wdir)).as_posix()
        try:
            size = os.path.getsize(abs_path)
            with open(abs_path, errors="replace") as f:
                content = f.read(MAX_ENV_LOCK_BYTES)
        except OSError as e:
            logger.warning(f"Could not read lock {rel_path}: {e}")
            continue
        locks.append(
            {
                "path": rel_path,
                "content": content,
                "truncated": size > MAX_ENV_LOCK_BYTES,
            }
        )
    return locks


@router.get("/projects/{owner_name}/{project_name}/environments")
def get_project_environments(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[Environment]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    envs = ck_info.get("environments", {})
    resp = []
    for env_name, env in envs.items():
        env_resp = env | {"all_attrs": env}
        env_resp["name"] = env_name
        env_path = env.get("path")
        if env_path:
            fpath = os.path.join(repo.working_dir, env_path)
            # The path is the project's to set, not ours, so it's held to
            # the clone the same way every other project path is.
            if _inside(str(repo.working_dir), fpath) and os.path.isfile(fpath):
                with open(fpath) as f:
                    env_resp["file_content"] = f.read()
        env_resp["locks"] = _read_env_locks(
            env=env, env_name=env_name, wdir=str(repo.working_dir)
        )
        try:
            resp.append(Environment.model_validate(env_resp))
        except ValidationError as e:
            logger.warning(f"Invalid environment: {e}")
    return resp


@router.post("/projects/{owner_name}/{project_name}/environments")
def post_project_environment(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: Environment,
    ref: str | None = None,
) -> Environment:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    # Written back below, so it has to come through the round-trip parser
    # and without the path normalization ``get_ck_info_for_ref`` applies:
    # both would be silently saved into the user's calkit.yaml.
    ck_info = app.projects.get_ck_info_from_repo(repo, path=project.path)
    envs = ck_info.get("environments", {})
    if req.name in envs:
        raise HTTPException(400, "Environment with same name already exists")
    new_env = req.all_attrs
    if req.imported_from and "imported_from" not in new_env:
        new_env["imported_from"] = req.imported_from
    envs[req.name] = new_env
    ck_info["environments"] = envs
    fpath = os.path.join(repo.working_dir, "calkit.yaml")
    ryaml.dump(ck_info, Path(fpath))
    repo.git.add("calkit.yaml")
    if req.path and req.file_content:
        fpath = os.path.join(repo.working_dir, req.path)
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w") as f:
            f.write(req.file_content)
        repo.git.add(fpath)
    repo.git.commit(["-m", f"Add environment {req.name}"])
    push_and_expire(project, repo)
    mixpanel.user_created_environment(
        user=current_user,
        owner_name=owner_name,
        project_name=project_name,
        kind=req.kind,
        # How many packages the spec file declares, which is the difference
        # between a preset and someone starting from nothing.
        n_packages=len(
            [
                line
                for line in (req.file_content or "").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
        ),
    )
    return Environment.model_validate(new_env | {"all_attrs": new_env})


class SoftwareItem(BaseModel):
    title: str
    path: str
    description: str | None = None


class Software(BaseModel):
    items: list[SoftwareItem]


@router.get("/projects/{owner_name}/{project_name}/software")
def get_project_software(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> Software:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    raw = ck_info.get("software", [])
    items = []
    for entry in raw:
        try:
            items.append(SoftwareItem.model_validate(entry))
        except ValidationError as e:
            logger.warning(f"Invalid software entry: {e}")
    return Software(items=items)


@router.get("/projects/{owner_name}/{project_name}/file-locks")
def get_project_file_locks(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> list[FileLock]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    return project.file_locks


class FileLockPost(BaseModel):
    path: str


@router.post("/projects/{owner_name}/{project_name}/file-locks")
def post_project_file_lock(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: FileLockPost,
) -> FileLock:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    existing = project.file_locks
    for lock in existing:
        if lock.path == req.path:
            raise HTTPException(400, "File is already locked")
    lock = FileLock(
        project_id=project.id, user_id=current_user.id, path=req.path
    )
    session.add(lock)
    session.commit()
    session.refresh(lock)
    return lock


@router.delete("/projects/{owner_name}/{project_name}/file-locks")
def delete_project_file_lock(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: FileLockPost,
) -> Message:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    existing = project.file_locks
    for lock in existing:
        if lock.path == req.path:
            if lock.user != current_user:
                raise HTTPException(403, "Cannot delete someone else's lock")
            session.delete(lock)
            session.commit()
            return Message(message="success")
    raise HTTPException(404, "Lock not found")


@router.get("/projects/{owner_name}/{project_name}/notebooks")
def get_project_notebooks(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[Notebook]:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    tree = app.projects.get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    notebooks = app.projects.notebooks_from_ck_info(ck_info)
    declared_paths = {nb["path"] for nb in notebooks}
    # Also detect undeclared .ipynb files not under hidden directories
    try:
        for rel in app.projects.find_notebook_paths_in_tree(tree):
            if rel not in declared_paths:
                notebooks.append({"path": rel})
                declared_paths.add(rel)
    except Exception as e:
        logger.warning(f"Failed to scan for undeclared notebooks: {e}")
    if not notebooks:
        return []
    # Attach the stage that runs each notebook, and the app that stage
    # builds, if any
    for nb in notebooks:
        app.projects.link_notebook_to_stage_and_app(nb, ck_info)
    # Get the notebook content and base64 encode it
    (
        ck_info_full,
        dvc_lock_outs,
        zip_path_map,
        _,
    ) = app.projects.get_ck_info_and_dvc_outs_from_tree(project, tree)
    for notebook in notebooks:
        try:
            item = app.projects.get_contents_from_tree(
                project=project,
                tree=tree,
                path=notebook["path"],
                ck_info=ck_info_full,
                dvc_lock_outs=dvc_lock_outs,
                zip_path_map=zip_path_map,
                current_user=current_user,
            )
        except HTTPException:
            continue
        # A marimo notebook is a Python module, and running it produces an
        # app rather than an executed copy of itself, so there's no HTML
        # export to look for and its source is what there is to show
        if app.projects.item_is_marimo_notebook(notebook["path"], item):
            notebook["output_format"] = "source"
        else:
            # If the notebook has a pre-built HTML output, prefer that
            for html_path in app.projects.get_notebook_html_paths(
                notebook, ck_info
            ):
                try:
                    item = app.projects.get_contents_from_tree(
                        project=project,
                        tree=tree,
                        path=html_path,
                        ck_info=ck_info_full,
                        dvc_lock_outs=dvc_lock_outs,
                        current_user=current_user,
                    )
                    notebook["output_format"] = "html"
                    break
                except HTTPException as e:
                    logger.info(
                        f"Notebook HTML does not exist at {html_path}: {e}"
                    )
        notebook["url"] = item.url
        notebook["content"] = item.content
        notebook["storage"] = item.storage
        # Figure out the output format from the URL content disposition
        if item.url is not None:
            params = params_from_url(item.url)
            rcd = params.get("response-content-disposition")
            if rcd is not None:
                if rcd[0].endswith(".ipynb"):
                    notebook["output_format"] = "notebook"
                elif rcd[0].endswith(".html"):
                    notebook["output_format"] = "html"
        # Default: raw .ipynb content (no HTML version available)
        if not notebook.get("output_format") and item.content and not item.url:
            notebook["output_format"] = "notebook"
    return [Notebook.model_validate(nb) for nb in notebooks]


@router.get("/projects/{owner_name}/{project_name}/repro-check")
def get_project_repro_check(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> ReproCheck:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
        read_only=True,
    )
    # A pure function of the tree at this commit, and a second and a half of
    # work on a large project, so it is worked out once per commit rather
    # than once per visitor.
    commit_sha = resolve_commit_sha(repo, ref)
    key = (
        cache.make_key(
            "repro-check",
            f"{project.owner_account_name}/{project.address}".lower(),
            commit_sha,
        )
        if commit_sha
        else None
    )
    if key is not None:
        cached = cache.get_json(key)
        if cached is not None:
            try:
                return ReproCheck.model_validate(cached)
            except ValidationError as e:
                # Written by an older shape of ReproCheck; drop it rather
                # than recompute past it on every request until it expires.
                logger.warning(f"Discarding unreadable repro check: {e}")
                cache.delete(key)
    # Offline, so the result is a function of the tree, and a page load
    # never downloads references' PDFs or asks other services, including
    # anything on the server posing as Zotero desktop
    res = check_reproducibility(
        wdir=str(repo.working_dir), offline=True, zotero_desktop=False
    )
    if key is not None:
        cache.set_json(key, res.model_dump())
    return res


@router.put("/projects/{owner_name}/{project_name}/devcontainer")
def put_project_dev_container(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
) -> Message:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    subprocess.check_call(
        ["calkit", "update", "devcontainer"],
        cwd=repo.working_dir,
        env=get_cli_env(),
    )
    repo.git.add(".devcontainer")
    if repo.git.diff("--staged"):
        repo.git.commit(["-m", "Add dev container spec"])
        push_and_expire(project, repo)
    return Message(message="Success")


class ProjectApp(BaseModel):
    # Key in the project's ``apps`` mapping, which is also the URL segment
    # this app is served under. Always set, since an app is only reachable
    # by its key.
    name: str
    kind: str = "static-html"
    path: str | None = None
    # The path under our own API that serves this app's entrypoint, so the
    # frontend doesn't have to build it. Always ours: we don't embed an app
    # hosted anywhere else.
    url: str | None = None
    title: str | None = None
    description: str | None = None
    stage: str | None = None

    @field_validator("path")
    @classmethod
    def check_path(cls, v: str | None) -> str | None:
        """Enforce the same rule ``StaticHtmlApp`` does in calkit.yaml.

        The directory holding this path becomes the serving root, and file
        reads join onto the checkout root, so a path escaping the project
        would read from the server's filesystem. Repeated here rather than
        trusted from the client because nothing between calkit.yaml and
        here validates it.
        """
        if v is None:
            return None
        if not v.strip():
            raise ValueError("Path must not be empty")
        if posixpath.isabs(v):
            raise ValueError(f"Path must be relative: {v}")
        norm = posixpath.normpath(v)
        if norm == "." or norm == ".." or norm.startswith("../"):
            raise ValueError(f"Path must be within the project: {v}")
        if not norm.endswith((".html", ".htm")):
            raise ValueError(f"Path must name an HTML file: {v}")
        return norm


def _app_serve_url(owner_name: str, project_name: str, name: str) -> str:
    return f"/projects/{owner_name}/{project_name}/apps/{name}/serve/"


def _project_apps_from_ck_info(
    ck_info: dict, owner_name: str, project_name: str
) -> list[ProjectApp]:
    """Read the project's apps.

    Only apps we serve ourselves are returned. The old singular ``app`` key
    named a URL hosted elsewhere for us to embed, which is no longer
    supported, so projects still using it come back with no apps.
    """
    apps_info = ck_info.get("apps")
    if not isinstance(apps_info, dict):
        return []
    apps = []
    for name, info in apps_info.items():
        if not isinstance(info, dict):
            continue
        # Skip kinds we don't serve rather than failing the whole listing,
        # so one unrecognized app doesn't hide the rest
        if info.get("kind", "static-html") != "static-html":
            continue
        # Likewise, an entry we can't make sense of drops out on its own
        # rather than failing the request
        try:
            project_app = ProjectApp.model_validate(info | dict(name=name))
        except ValidationError as e:
            logger.warning(
                f"Skipping invalid app '{name}' in "
                f"{owner_name}/{project_name}: {e}"
            )
            continue
        if not project_app.path:
            continue
        # The URL is derived, never read from calkit.yaml, so it can't go
        # stale when the project moves or is renamed, and a project can't
        # point it at something we don't host
        project_app.url = _app_serve_url(
            owner_name=owner_name,
            project_name=project_name,
            name=name,
        )
        apps.append(project_app)
    return apps


@router.get("/projects/{owner_name}/{project_name}/apps")
def get_project_apps(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> list[ProjectApp]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    # get_ck_info reads the working tree, which is whatever branch the
    # cached clone sits on, so it would ignore ref and hide apps declared on
    # any other branch. Read the tree at the requested ref instead, as the
    # showcase endpoint does.
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    return _project_apps_from_ck_info(
        ck_info, owner_name=owner_name, project_name=project_name
    )


@router.get("/projects/{owner_name}/{project_name}/app")
def get_project_app(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ref: str | None = None,
) -> ProjectApp | None:
    """Return the project's first app.

    Superseded by the ``apps`` endpoint; kept so existing clients keep
    working.
    """
    apps = get_project_apps(
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        session=session,
        ref=ref,
    )
    return apps[0] if apps else None


# Only the entrypoint route is in the schema. The other three are the same
# operation reached with an asset path and/or a pinned commit, and a browser
# resolves those itself from a relative URL; leaving them in generates three
# more near-identical methods in every client we generate.
@router.get("/projects/{owner_name}/{project_name}/apps/{app_name}/serve")
@router.get(
    "/projects/{owner_name}/{project_name}/apps/{app_name}/serve/{path:path}",
    include_in_schema=False,
)
@router.get(
    "/projects/{owner_name}/{project_name}/apps/{app_name}"
    "/{git_sha}/serve/{path:path}",
    include_in_schema=False,
)
@router.get(
    "/projects/{owner_name}/{project_name}/apps/{app_name}/{git_sha}/serve",
    include_in_schema=False,
)
def serve_project_app_file(
    owner_name: str,
    project_name: str,
    app_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    path: str = "",
    ref: str | None = None,
    git_sha: str | None = None,
) -> Response:
    """Serve one file from a static-html app.

    The app's declared path names its entrypoint, and the directory holding
    it is the serving root, so sibling assets resolve against it. Bytes are
    proxied rather than redirected to a presigned URL because the browser
    refuses an ES module whose content type isn't exactly right, and a
    WASM app is almost entirely module imports.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=DEFAULT_REPO_TTL,
        ref=ref or git_sha,
    )
    # A relative URL inside the app drops the query string, so every asset
    # would come back here without the ref and resolve against the default
    # branch. Redirect the entrypoint to a URL carrying the commit in its
    # path, which the app's own relative paths then inherit. A SHA, not the
    # ref name, since branch names can contain slashes.
    if ref is not None and git_sha is None:
        # Resolves the same way tree reads do, including the origin/<ref>
        # fallback and a fetch for a ref pushed since the last clone update
        resolved = resolve_commit_sha(repo, ref)
        if resolved is None:
            raise HTTPException(404, "Ref not found")
        base = (
            f"/projects/{owner_name}/{project_name}"
            f"/apps/{app_name}/{resolved}/serve/"
        )
        return RedirectResponse(base + path.strip("/"), status_code=302)
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=git_sha,
    )
    apps = _project_apps_from_ck_info(
        ck_info, owner_name=owner_name, project_name=project_name
    )
    matches = [a for a in apps if a.name == app_name]
    if not matches:
        raise HTTPException(404, "App not found")
    project_app = matches[0]
    if project_app.kind != "static-html" or not project_app.path:
        raise HTTPException(404, "App is not served from this project")
    serve_dir = posixpath.dirname(project_app.path)
    entrypoint = posixpath.basename(project_app.path)
    rel_path = path.strip("/") or entrypoint
    # Reject traversal outside the app's directory. Checked on the relative
    # path itself rather than on the joined one, since an app whose
    # entrypoint sits at the repo root has an empty serve_dir, and a
    # serve_dir-based guard silently does nothing in that case. read_app_file
    # checks both paths again, since it reads the filesystem directly.
    norm_rel_path = posixpath.normpath(rel_path)
    if norm_rel_path == ".." or norm_rel_path.startswith("../"):
        raise HTTPException(404)
    content = app.projects.read_app_file(
        project=project,
        repo=repo,
        dir_path=serve_dir,
        rel_path=rel_path,
        ref=git_sha,
    )
    if content is None:
        raise HTTPException(404)
    media_type, _ = mimetypes.guess_type(rel_path)
    if rel_path.endswith(".wasm"):
        # Browsers refuse to stream-compile WebAssembly served as anything
        # else, and mimetypes doesn't know it on older Pythons
        media_type = "application/wasm"
    # A SHA-scoped URL can never change what it returns, so it's cacheable
    # forever; that's what makes returning to an app cheap. The unpinned
    # path tracks the default branch, so it has to stay short. Private
    # unless the project is public: this response is gated on the read check
    # above, so a shared cache holding it would serve those bytes to
    # somebody we'd have refused.
    visibility = "public" if project.is_public else "private"
    cache_control = (
        f"{visibility}, max-age=31536000, immutable"
        if git_sha
        else f"{visibility}, max-age=300"
    )
    return Response(
        content=content,
        media_type=media_type or "application/octet-stream",
        headers={
            "Cache-Control": cache_control,
            # These bytes are project-supplied, so don't let a browser
            # second-guess the type we set and render, say, an image as HTML
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/projects/{owner_name}/{project_name}/showcase")
def get_project_showcase(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
    ttl: int | None = DEFAULT_REPO_TTL,
    ref: str | None = None,
) -> Showcase | None:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    incorrectly_defined = Showcase(
        elements=[ShowcaseText(text="Showcase is not correctly defined.")]
    )
    repo = get_repo(
        project=project,
        user=current_user,
        session=session,
        ttl=ttl,
        ref=ref,
        read_only=True,
    )
    ck_info = app.projects.get_ck_info_for_ref(
        project=project,
        repo=repo,
        ref=ref,
    )
    showcase = ck_info.get("showcase")
    if showcase is None:
        return
    try:
        inputs = ShowcaseInput.model_validate(dict(elements=showcase))
    except Exception:
        return incorrectly_defined
    # Iterate over showcase elements, fetching the contents to return
    # Set TTL very high since we already fetched the repo above
    if ttl is None:
        ttl = 3600
    else:
        ttl = 30 * ttl
    # Compute pipeline staleness once so publication elements can surface a
    # "stale" badge. Best-effort: never let it break the showcase.
    showcase_stage_statuses: dict = {}
    showcase_dvc_lock: dict = {}
    try:
        showcase_tree = app.projects.get_repo_tree_for_ref(
            repo, ref, path=get_path_at_ref(project, repo, ref)
        )
        if showcase_tree.is_file("dvc.lock"):
            showcase_dvc_lock = (
                load_yaml_fast(showcase_tree.read_bytes("dvc.lock")) or {}
            )
        showcase_dvc_yaml: dict = {}
        if showcase_tree.is_file("dvc.yaml"):
            showcase_dvc_yaml = (
                load_yaml_fast(showcase_tree.read_bytes("dvc.yaml")) or {}
            )
        showcase_stage_statuses = compute_stage_statuses(
            dvc_yaml=showcase_dvc_yaml,
            dvc_lock=showcase_dvc_lock,
            tree=showcase_tree,
            owner_name=project.owner_account_name,
            project_name=project.address,
            storage_locations=app.projects.get_storage_locations_for_project(
                project
            ),
            cache_token=resolve_commit_sha(repo, ref),
        )
    except Exception as e:
        logger.warning(f"Failed to compute pipeline status for showcase: {e}")
    elements_out = []
    for element_in in inputs.elements:
        if isinstance(element_in, ShowcaseFigureInput):
            try:
                element_out = ShowcaseFigure(
                    figure=app.projects.get_figure_from_repo(
                        project=project,
                        repo=repo,
                        path=element_in.figure,
                        ref=ref,
                        current_user=current_user,
                    )
                )
            except Exception as e:
                logger.warning(
                    f"Failed to get showcase figure from {element_in}: {e}"
                )
                element_out = ShowcaseText(
                    text=f"Figure at path '{element_in.figure}' not found"
                )
        elif isinstance(element_in, ShowcasePublicationInput):
            try:
                element_out = ShowcasePublication(
                    publication=app.projects.get_publication_from_repo(
                        project=project,
                        repo=repo,
                        path=element_in.publication,
                        ref=ref,
                        current_user=current_user,
                    )
                )
                pub = element_out.publication
                if not pub.stage and pub.path:
                    auto_stage = find_stage_for_path(
                        pub.path, showcase_dvc_lock
                    )
                    if auto_stage is not None:
                        pub.stage = auto_stage
                if pub.stage and pub.calkit_stage is None:
                    # Auto-detected stages miss the calkit_stage lookup in
                    # get_publication_from_repo, so patch it in here
                    ck_info = app.projects.get_ck_info_for_ref(
                        project=project, repo=repo, ref=ref
                    )
                    pub.calkit_stage = (
                        (ck_info.get("pipeline") or {})
                        .get("stages", {})
                        .get(pub.stage)
                    )
                if pub.stage and pub.stage in showcase_stage_statuses:
                    pub.stage_status = showcase_stage_statuses[pub.stage]
            except Exception as e:
                logger.warning(
                    "Failed to get showcase publication from "
                    f"{element_in}: {e}"
                )
                element_out = ShowcaseText(
                    text=(
                        f"Publication at path '{element_in.publication}' "
                        "not found"
                    )
                )
        elif isinstance(element_in, ShowcaseMarkdownFileInput):
            fpath = os.path.join(repo.working_dir, element_in.markdown_file)
            if os.path.isfile(fpath):
                with open(fpath) as f:
                    md = f.read()
                element_out = ShowcaseMarkdown(markdown=md)
            else:
                element_out = ShowcaseText(
                    text=(
                        f"Markdown file at path '{element_in.markdown_file}' "
                        "not found"
                    )
                )
        elif isinstance(element_in, ShowcaseYamlFileInput):
            fpath = os.path.join(repo.working_dir, element_in.yaml_file)
            if os.path.isfile(fpath):
                if element_in.object_name is None:
                    with open(fpath) as f:
                        txt = f.read()
                else:
                    with open(fpath) as f:
                        content = ryaml.load(f)
                    if content is None:
                        content = {}
                    obj = content.get(
                        element_in.object_name,
                        f"YAML object {element_in.object_name} not found.",
                    )
                    stream = StringIO()
                    ryaml.dump(obj, stream)
                    txt = stream.getvalue()
                element_out = ShowcaseYaml(yaml=txt)
            else:
                element_out = ShowcaseText(
                    text=(
                        f"YAML file at path '{element_in.yaml_file}' not found"
                    )
                )
        elif isinstance(element_in, ShowcaseNotebookInput):
            try:
                element_out = ShowcaseNotebook(
                    notebook=app.projects.get_notebook_from_repo(
                        project=project,
                        repo=repo,
                        path=element_in.notebook,
                        ref=ref,
                        current_user=current_user,
                    )
                )
            except Exception as e:
                logger.warning(
                    f"Failed to get showcase notebook from {element_in}: {e}"
                )
                element_out = ShowcaseText(
                    text=(
                        f"Notebook for path '{element_in.notebook}' not found"
                    )
                )
        elif isinstance(element_in, ShowcaseAppInput):
            # Accepted so an app entry doesn't fail validation and take the
            # whole showcase down with it, but embedding an app here isn't
            # implemented yet, so it renders as nothing
            logger.info(
                f"Skipping showcase app '{element_in.app}' in "
                f"{owner_name}/{project_name}: not implemented"
            )
            continue
        else:
            element_out = element_in
        elements_out.append(element_out)
    return Showcase.model_validate(dict(elements=elements_out))


class GitHubRelease(BaseModel):
    url: str
    name: str
    tag_name: str
    body: str
    created: datetime
    published: datetime


class GithubPullRequest(BaseModel):
    number: int
    title: str
    head_ref: str
    base_ref: str
    head_sha: str
    base_sha: str


@router.get("/projects/{owner_name}/{project_name}/github-pulls/{pull_number}")
def get_project_github_pull(
    owner_name: str,
    project_name: str,
    pull_number: int,
    current_user: CurrentUser,
    session: SessionDep,
) -> GithubPullRequest:
    """Read a pull request's refs from GitHub.

    Proxied rather than read from the browser so a private repo works:
    the caller has read access to the project here, and the hub holds a
    GitHub token, where an unauthenticated request would only ever see
    public repos.
    """
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    if not project.github_repo:
        raise HTTPException(400, "Project is not backed by a GitHub repo")
    token = users.get_github_token(session=session, user=current_user)
    resp = requests.get(
        f"https://api.github.com/repos/{project.github_repo}"
        f"/pulls/{pull_number}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        timeout=15,
    )
    if resp.status_code != 200:
        raise HTTPException(
            resp.status_code, f"Could not read pull request #{pull_number}"
        )
    body = resp.json()
    return GithubPullRequest(
        number=body["number"],
        title=body.get("title") or "",
        head_ref=body["head"]["ref"],
        base_ref=body["base"]["ref"],
        head_sha=body["head"]["sha"],
        base_sha=body["base"]["sha"],
    )


@router.get("/projects/{owner_name}/{project_name}/github-releases")
def get_project_github_releases(
    owner_name: str,
    project_name: str,
    current_user: CurrentUserOptional,
    session: SessionDep,
) -> list[GitHubRelease]:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="read",
    )
    if current_user is not None:
        token = users.get_github_token(session=session, user=current_user)
        headers = {"Authorization": f"Bearer {token}"}
    else:
        headers = None
    logger.info(f"Fetching GitHub releases for {owner_name}/{project_name}")
    url = f"https://api.github.com/repos/{project.github_repo}/releases"
    resp = requests.get(url, headers=headers)
    if resp.status_code >= 400:
        raise HTTPException(400, "Failed to fetch GitHub releases")
    resp2 = []
    for obj in resp.json():
        resp2.append(
            GitHubRelease(
                url=obj["html_url"],
                name=obj["name"],
                tag_name=obj["tag_name"],
                body=obj["body"],
                created=obj["created_at"],
                published=obj["published_at"],
            )
        )
    return resp2


class GitHubReleasePost(BaseModel):
    tag_name: str
    target_committish: str = "main"
    name: str | None = None
    body: str
    generate_release_notes: bool = True


@router.post("/projects/{owner_name}/{project_name}/github-releases")
def post_project_github_release(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: GitHubReleasePost,
) -> GitHubRelease:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    token = users.get_github_token(session=session, user=current_user)
    headers = {"Authorization": f"Bearer {token}"}
    logger.info(
        f"Posting GitHub release {req.name} for {owner_name}/{project_name}"
    )
    if req.name is None:
        req.name = req.tag_name
    url = f"https://api.github.com/repos/{project.github_repo}/releases"
    resp = requests.post(url, json=req.model_dump(), headers=headers)
    if resp.status_code >= 400:
        raise HTTPException(400, "Failed to post GitHub release")
    obj = resp.json()
    return GitHubRelease(
        url=obj["html_url"],
        name=obj["name"],
        tag_name=obj["tag_name"],
        body=obj["body"],
        created=obj["created_at"],
        published=obj["published_at"],
    )


class ProjectStatusPost(BaseModel):
    status: Literal["in-progress", "on-hold", "completed"]
    message: str | None = None


@router.post("/projects/{owner_name}/{project_name}/status")
def post_project_status(
    owner_name: str,
    project_name: str,
    current_user: CurrentUser,
    session: SessionDep,
    req: ProjectStatusPost,
) -> ProjectStatus:
    project = app.projects.get_project(
        owner_name=owner_name,
        project_name=project_name,
        session=session,
        current_user=current_user,
        min_access_level="write",
    )
    repo = get_repo(
        project=project, user=current_user, session=session, ttl=None
    )
    logger.info(f"{current_user.email} setting project status to {req.status}")
    cmd = ["calkit", "new", "status", req.status]
    if req.message is not None:
        cmd += ["-m", req.message]
    try:
        subprocess.check_call(cmd, cwd=repo.working_dir, env=get_cli_env())
        logger.info("Git pushing")
        push_and_expire(project, repo)
    except Exception as e:
        logger.error(f"Failed to set project status: {e}")
        raise HTTPException(400, f"Failed to set project status: {e}")
    project.status = req.status
    project.status_message = req.message
    project.status_updated = app.utcnow()
    session.commit()
    session.refresh(project)
    return ProjectStatus(
        status=project.status,
        message=project.status_message,
        timestamp=project.status_updated,
    )
