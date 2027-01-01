"""Functionality for working with projects"""

import base64
import hashlib
import json
import logging
import os
import posixpath
import re
import threading
import time
import uuid
from collections import OrderedDict
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any, Literal, NamedTuple, cast

import git
import requests
import sqlalchemy
import yaml
from fastapi import HTTPException
from sqlalchemy.exc import DataError, IntegrityError
from sqlmodel import Session, and_, col, or_, select

import app.github
import app.users
import calkit.google
from app.config import settings
from calkit.notebooks import (
    MARIMO_DETECT_N_BYTES,
    get_executed_notebook_path,
    is_marimo_notebook,
)


# libyaml's C loader is ~10x faster than the pure-Python SafeLoader on
# large dvc.lock files. The Dockerfile asserts `yaml.__with_libyaml__`, so
# we can rely on CSafeLoader being present in all deployed environments.
def _yaml_load(data: bytes | str):
    return yaml.load(data, Loader=yaml.CSafeLoader)


import app.dvc
from app import cache
from app.core import (
    CATEGORIES_PLURAL_TO_SINGULAR,
    load_yaml_fast,
    normalize_artifact_path,
    params_from_url,
    utcnow,
)
from app.db import engine
from app.dvc import (
    expand_dvc_lock_outs,
    find_md5_object,
    read_dvc_dir_cached,
)
from app.git import (
    RepoTree,
    get_ck_info_from_repo,
    get_dvc_pipeline_from_repo,
    get_path_at_ref,
    get_project_dir,
    get_repo_tree_for_ref,
    have_same_files,
    list_blobs,
)
from app.models import (
    Account,
    ContentsItem,
    Figure,
    ItemLock,
    Notebook,
    Org,
    OverleafLink,
    Project,
    ProjectAccessLink,
    ProjectDvcPush,
    ProjectFormerLocation,
    ProjectGoogleFile,
    ProjectGoogleFileGrant,
    Publication,
    User,
    UserOrgMembership,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS, SUBPROJECT_SEP
from app.pipeline import find_stage_for_path
from app.storage import (
    ProjectStorage,
    get_internal_storage,
    get_nested_folder_paths,
    get_nested_submodules,
    get_object_fs,
    get_object_url,
    get_own_folder_name,
    get_project_object_url,
    get_project_storage_locations,
    make_data_fpath,
    remove_gcs_content_type,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

RETURN_CONTENT_SIZE_LIMIT = 1_000_000

# The access link's token a request came with, from its header, so whoever
# has a personal link, e.g., a PI asked to review a draft, can read a private
# project without an account
link_token: ContextVar[str | None] = ContextVar("link_token", default=None)


def has_link_read_access(session: Session, project: Project) -> bool:
    """Whether the request's access link lets whoever has it read a project:
    a usable one for anyone, which only admins make on a private project,
    on it or a project it's in, giving access to some part of it.
    """
    from app.security import hash_refresh_token

    token = link_token.get()
    if not token:
        return False
    link = session.exec(
        select(ProjectAccessLink).where(
            ProjectAccessLink.token_hash == hash_refresh_token(token)
        )
    ).first()
    return (
        link is not None
        and not link.revoked
        and (link.expires is None or link.expires > utcnow())
        and link.identity == "anyone"
        and bool(link.part_access)
        and link.project.root.id == project.root.id
        # Not a submodule's link, or a submodule, which is its own repo's
        and link.project.git_repo_url.lower().removesuffix(".git")
        == project.git_repo_url.lower().removesuffix(".git")
    )


class CkInfoAndOuts(NamedTuple):
    """Parsed project metadata for a tree, returned by
    get_ck_info_and_dvc_outs_from_tree. A NamedTuple so callers can read named
    fields (and still unpack), without paying validation cost on this hot,
    cached path.
    """

    ck_info: dict
    dvc_lock_outs: dict
    zip_path_map: dict
    dvc_lock: dict


# Cache for the CkInfoAndOuts returned by
# get_ck_info_and_dvc_outs_from_tree, keyed by a hash of the raw bytes of
# calkit.yaml, dvc.lock, and .calkit/zip/paths.json plus the owner/project
# (owner/project influence DVC object-storage paths resolved during
# expansion). Invalidates automatically whenever any of those source files
# change. Hot-path cost of expanding an 8k-line dvc.lock dominates
# get_contents_from_tree; caching it removes that work from repeat reads.
_CK_DVC_CACHE_MAX = 64
# 10 minute TTL caps staleness in the rare case where dvc.lock is unchanged
# but new DVC objects (e.g., a .dir blob) have since been uploaded to object
# storage; cache_key is derived from dvc.lock bytes so normal edits already
# invalidate immediately.
_CK_DVC_CACHE_TTL_S = 600
_ck_dvc_cache: OrderedDict[str, tuple[float, CkInfoAndOuts]] = OrderedDict()
# Sync endpoints run in a threadpool, so guard the (cheap) cache read/write
# sections; the expensive expansion between them runs unlocked.
_ck_dvc_cache_lock = threading.Lock()


# How long what GitHub says about someone's access is relied on, which is less
# if it's none, since they may be about to accept an invitation
GITHUB_ACCESS_MAX_AGE = timedelta(days=1)
GITHUB_NO_ACCESS_MAX_AGE = timedelta(hours=1)
GITHUB_ACCESS_RETRY_AFTER = timedelta(minutes=10)


def _resolve_github_collaborator_access(
    session: Session, project: Project, current_user: User
) -> None:
    """Resolve a user's access from the cached GitHub permission, querying
    GitHub and caching the result if there's none or it's old, in which case
    it's kept if GitHub doesn't answer. Sets
    ``project.current_user_access`` (left None if it can't be determined).
    """
    # Plain read, deliberately not SELECT ... FOR UPDATE. The row lock would
    # be held until the request's session closes, so every concurrent request
    # for this (user, project) would serialize behind whichever one is doing
    # the slowest Git/object-storage work. Nothing here needs the lock:
    # concurrent updates write the same answer, and the insert race below is
    # settled by catching the unique violation.
    access_query = (
        select(UserProjectAccess)
        .where(UserProjectAccess.project_id == project.id)
        .where(UserProjectAccess.user_id == current_user.id)
    )
    access = session.exec(access_query).first()
    if access is not None:
        project.current_user_access = access.github_access
        max_age = (
            GITHUB_NO_ACCESS_MAX_AGE
            if access.github_access is None
            else GITHUB_ACCESS_MAX_AGE
        )
        if utcnow() - access.updated < max_age:
            return
    if current_user.github_username is None:
        return
    is_cached = access is not None
    # Kept from before anything's committed, which expires them
    user_id = current_user.id
    project_id = project.id
    cached_access = project.current_user_access
    cached_at = access.updated if access is not None else None
    github_username = current_user.github_username
    github_id = current_user.account.github_id
    repo = project.github_repo
    repo_id = project.github_repo_id
    owner_github_id = get_repo_owner_github_id(project)
    project_created = project.created
    is_unrelated = False

    def save_cached(github_access: str | None, updated: datetime) -> None:
        # Unless it's been changed since, e.g., by an admin removing them
        session.exec(
            sqlalchemy.update(UserProjectAccess)
            .where(
                col(UserProjectAccess.project_id) == project_id,
                col(UserProjectAccess.user_id) == user_id,
                col(UserProjectAccess.updated) == cached_at,
            )
            .values(github_access=github_access, updated=updated)
        )
        session.commit()
        project.current_user_access = cast(Any, github_access)

    def ask_github(token: str) -> requests.Response:
        nonlocal repo_id, is_unrelated
        headers = {"Authorization": f"Bearer {token}"}
        timeout = 5 if is_cached else 15

        def get_permission() -> requests.Response:
            # By ID, since another repo can take its name
            return requests.get(
                f"https://api.github.com/repositories/{repo_id}"
                f"/collaborators/{github_username}/permission",
                headers=headers,
                timeout=timeout,
            )

        resp = get_permission() if repo_id else None
        if resp is not None and (
            resp.status_code != 404 or not owner_github_id
        ):
            return resp
        # Its ID isn't known, or its owner may have made it again
        repo_resp = requests.get(
            f"https://api.github.com/repos/{repo}",
            headers=headers,
            timeout=timeout,
        )
        if repo_resp.status_code != 200:
            return repo_resp if resp is None else resp
        repo_info = repo_resp.json()
        if repo_info["id"] == repo_id or not is_owners_repo(
            repo_info, owner_github_id, project_created
        ):
            is_unrelated = resp is None
            return repo_resp if resp is None else resp
        repo_id = repo_info["id"]
        session.exec(
            sqlalchemy.update(Project)
            .where(col(Project.id) == project_id)
            .values(github_repo_id=repo_id)
        )
        session.commit()
        return get_permission()

    # Query GitHub for permissions
    logger.info("Fetching permissions from GitHub")
    resp = None
    is_down = False
    try:
        resp = ask_github(app.users.get_github_token(session, current_user))
    except (HTTPException, requests.RequestException) as e:
        logger.warning(f"Failed to fetch permissions from GitHub: {e}")
        is_down = not isinstance(e, HTTPException) or e.status_code >= 500
    # The user's own token can't always say if they still have access, e.g.,
    # if they've signed out of the app on GitHub, but the app's can if it's
    # installed on the repo and it's certain who they are there
    if (
        cached_access is not None
        and github_id
        and repo
        and not is_down
        and not is_unrelated
        and (
            resp is None
            or (
                resp.status_code != 200
                and not (
                    resp.status_code == 403 and "push access" in resp.text
                )
            )
        )
    ):
        repo_owner, repo_name = repo.split("/", 1)
        try:
            app_resp = ask_github(
                app.github.get_app_installation_token(
                    repo_owner, repo_name, read_only=True
                )
            )
            if app_resp.status_code == 200:
                resp = app_resp
                # Anyone can read a public repo, which says nothing about a
                # project that isn't
                app_says_read = app_resp.json().get("permission") == "read"
                if (
                    app_says_read
                    and not project.is_public
                    and app.github.repo_is_public(repo) is not False
                ):
                    is_unrelated = True
        except Exception as e:
            logger.info(f"No answer from GitHub for the app: {e}")
    # Not an answer about the user, so not one to keep, nor a reason to take
    # away access they had, unless it's that they can't push
    if (
        resp is None
        or resp.status_code == 429
        or resp.status_code >= 500
        or (
            resp.status_code == 403
            and resp.headers.get("x-ratelimit-remaining") == "0"
        )
        or (
            is_cached
            and resp.status_code in (401, 403)
            and "push access" not in resp.text
        )
    ):
        logger.warning("No answer from GitHub")
        if is_cached:
            save_cached(
                cached_access, utcnow() - max_age + GITHUB_ACCESS_RETRY_AFTER
            )
        return
    if is_unrelated:
        permissions = None
        logger.info("GitHub's answer isn't about this project")
    elif resp.status_code == 200:
        logger.info("Fetched permissions from GitHub")
        permission_info = resp.json()
        permissions = permission_info["permission"]
        answer_id = (permission_info.get("user") or {}).get("id")
        # Or it's about whoever has their old username
        if permissions == "none" or (
            github_id and answer_id and answer_id != github_id
        ):
            permissions = None
    else:
        permissions = None
        logger.info(
            f"Failed to fetch permissions from GitHub ({resp.status_code})"
        )
    project.current_user_access = permissions
    if is_cached:
        save_cached(permissions, utcnow())
        return
    # The IDs were read off the instances before the commit that may fail. A
    # failed flush expires every attribute and refuses to load one back until
    # the session is rolled back, so reading `current_user.id` in the handler
    # below is a second, uncatchable error on top of the first -- which is
    # what turned this race into a 500 rather than the no-op it is meant to
    # be.
    # Concurrent requests for the same user and project can both get here and
    # try to insert. Losing that race is harmless (the winner cached the same
    # permission), but the unique violation would otherwise 500 the request.
    session.add(
        UserProjectAccess(
            project_id=project_id,
            user_id=user_id,
            github_access=permissions,
        )
    )
    try:
        session.commit()
    except IntegrityError:
        # Rolled back first: nothing else can touch this session until it is.
        session.rollback()
        logger.info(
            f"Access record for user {user_id} and project "
            f"{project_id} was written concurrently; ignoring"
        )
    # The rollback (and the commit) expire the project's mapped attributes;
    # `current_user_access` isn't one, but say it again rather than leave the
    # answer depending on that.
    project.current_user_access = permissions


def find_project(
    session: Session, owner_name: str, address: str, former: bool = True
) -> Project | None:
    """Return the project at *address* of the account *owner_name*, without
    checking anyone's access.

    Unless *former* is false, that can be an address it had before it was
    renamed in its repo, if nothing else has it now, and it's still in the
    same superproject, whose access and storage that address is taken to be.

    A subproject's address joins the names down its chain, e.g.,
    'paper~figs', so the top-level project is found by its name and each
    subproject by its name within the one before.
    """
    top_name, *sub_names = address.lower().split(SUBPROJECT_SEP)
    project = session.exec(
        select(Project)
        .where(Project.owner_account.has(name=owner_name.lower()))
        .where(sqlalchemy.func.lower(Project.name) == top_name)
    ).first()
    for sub_name in sub_names:
        if project is None:
            return None
        parent_id = project.id
        project = session.exec(
            select(Project)
            .where(Project.superproject_id == parent_id)
            .where(sqlalchemy.func.lower(Project.subproject_name) == sub_name)
        ).first()
        if project is None and former:
            project = session.exec(
                select(Project)
                .join(
                    ProjectFormerLocation,
                    col(ProjectFormerLocation.project_id) == Project.id,
                )
                .where(Project.superproject_id == parent_id)
                .where(ProjectFormerLocation.superproject_id == parent_id)
                .where(
                    sqlalchemy.func.lower(
                        ProjectFormerLocation.subproject_name
                    )
                    == sub_name
                )
                .order_by(col(ProjectFormerLocation.created).desc())
            ).first()
    return project


def get_project(
    session: Session,
    owner_name: str,
    project_name: str,
    if_not_exists: Literal["ignore", "error"] = "error",
    current_user: User | None = None,
    min_access_level: Literal["read", "write", "admin", "owner"] | None = None,
) -> Project:
    """Fetch a project by owner and name."""
    levels: list[Literal["read", "write", "admin", "owner"]] = [
        "read",
        "write",
        "admin",
        "owner",
    ]
    if current_user is None:
        user_name = "anonymous"
    else:
        user_name = current_user.email
    logger.info(
        f"Fetching project {owner_name}/{project_name} for {user_name}"
    )
    project = find_project(session, owner_name, project_name)
    if project is None and if_not_exists == "error":
        logger.info(f"Project {owner_name}/{project_name} does not exist")
        raise HTTPException(404)
    # Whoever has access to a subproject's top-level project has the same
    # access to it
    if project is not None and project.superproject_id is not None:
        access = get_project(
            session=session,
            owner_name=owner_name,
            project_name=project.root.address,
            current_user=current_user,
            min_access_level=min_access_level,
        ).current_user_access
        # But a submodule nested in it is a repo of its own, which can be
        # named without being readable, so beyond reading a public one, it's
        # only as far as GitHub lets each user
        if project.path is None and access is not None:
            repo_access: Literal["read", "write", "admin", "owner"] | None = (
                None
            )
            if current_user is not None:
                project.current_user_access = None
                _resolve_github_collaborator_access(
                    session, project, current_user
                )
                repo_access = project.current_user_access
            if repo_access not in levels:
                repo_access = (
                    "read"
                    if project.github_repo
                    and app.github.repo_is_public(project.github_repo)
                    else None
                )
            access = (
                None
                if repo_access is None
                else levels[
                    min(levels.index(access), levels.index(repo_access))
                ]
            )
        project.current_user_access = access
        if access is None:
            if current_user is not None or min_access_level is not None:
                raise HTTPException(403)
        elif min_access_level is not None and levels.index(
            access
        ) < levels.index(min_access_level):
            raise HTTPException(403)
        return project
    is_public = project.is_public
    # Reading by a personal link, without an account
    link_read = not is_public and has_link_read_access(session, project)
    if (
        min_access_level is not None
        and current_user is None
        and not (min_access_level == "read" and (is_public or link_read))
    ):
        raise HTTPException(403, "User is not authenticated")
    if current_user is None:
        project.current_user_access = (
            "read" if is_public or link_read else None
        )
    elif current_user is not None:
        # Compute access, not keeping one worked out for whoever this
        # instance was last fetched for in the same session
        project.current_user_access = None
        is_org_member = False
        if project.owner == current_user:
            project.current_user_access = "owner"
        elif isinstance(project.owner, Org):
            # Org admins/owners get full access; plain members get at least
            # read. This matches the org condition in the project
            # search/listing queries, so a member never sees a project they
            # then can't open.
            for org_membership in current_user.org_memberships:
                if org_membership.org_id == project.owner.account.org_id:
                    is_org_member = True
                    if org_membership.role_name in ["admin", "owner"]:
                        project.current_user_access = "owner"
                    break
        if project.current_user_access is None:
            # Non-owner: a native Calkit grant (role_id, e.g., from an invite)
            # takes precedence over GitHub-derived access, and is the only
            # access path for GitHub-less collaborators. This includes
            # collaborators on an org's repo, whether or not they're in the
            # org.
            access_row = session.exec(
                select(UserProjectAccess)
                .where(UserProjectAccess.project_id == project.id)
                .where(UserProjectAccess.user_id == current_user.id)
            ).first()
            if access_row is not None and access_row.role_id is not None:
                project.current_user_access = access_row.role_name
            else:
                _resolve_github_collaborator_access(
                    session, project, current_user
                )
        if (
            is_public or link_read or is_org_member
        ) and project.current_user_access is None:
            project.current_user_access = "read"
        if project.current_user_access is None:
            raise HTTPException(403)
        if min_access_level is not None:
            access_levels = {
                level: n
                for (n, level) in enumerate(
                    ["read", "write", "admin", "owner"]
                )
            }
            user_has_level = access_levels[project.current_user_access]
            min_level = access_levels[min_access_level]
            if user_has_level < min_level:
                raise HTTPException(403)
    return project


def get_storage_locations_for_project(
    project: Project,
) -> list[ProjectStorage]:
    """Get every storage a project's DVC objects may be in, in lookup order.

    Uses the session the project was loaded in, so this must run on that
    session's thread.
    """
    state = sqlalchemy.inspect(project, raiseerr=False)
    session = state.session if state is not None else None
    if session is None:
        # Not from the database, so it can only use the hub's own storage
        return [get_internal_storage()]
    return get_project_storage_locations(cast(Session, session), project)


def get_import_source(dvc_out: dict[str, Any]) -> tuple[str, str] | None:
    """The owner and name of the Calkit project a DVC output was imported
    from, which its ``remote`` names, or None if it wasn't.
    """
    remote = str(dvc_out.get("remote") or "")
    if not remote.startswith("calkit:") or "/" not in remote:
        return None
    owner_name, project_name = remote[len("calkit:") :].split("/", 1)
    return owner_name, project_name


def get_file_import_sources(
    tree: RepoTree, path: str, dvc_lock_outs: dict[str, Any]
) -> list[tuple[str, str]]:
    """The projects a file's bytes may be from, if they aren't this one's, so
    who can read it depends on them too.
    """
    path = normalize_artifact_path(path)
    outs = [dvc_lock_outs.get(path)]
    if tree.is_file(path + ".dvc"):
        # One that can't be read, e.g., with merge conflicts, names none
        try:
            pointer = _yaml_load(tree.read_text(path + ".dvc"))
        except (yaml.YAMLError, UnicodeDecodeError, HTTPException) as e:
            logger.warning(f"Failed to read {path}.dvc: {e}")
            pointer = None
        pointer_outs = pointer.get("outs") if isinstance(pointer, dict) else []
        if isinstance(pointer_outs, list):
            outs += pointer_outs
    sources = [get_import_source(o) for o in outs if isinstance(o, dict)]
    return [source for source in sources if source is not None]


def get_import_storage_locations(
    session: Session,
    owner_name: str,
    project_name: str,
    current_user: User | None,
) -> list[ProjectStorage] | None:
    """Every storage an import's source project may have it in, or None if
    ``current_user``, or anyone when it's None, can't read that project.

    Worked out once per session, since a page can have many imports from one
    project, and working out access can mean asking GitHub.
    """
    found: dict[Any, list[ProjectStorage] | None] = session.info.setdefault(
        "import_storage_locations", {}
    )
    key = (
        current_user.id if current_user is not None else None,
        owner_name.lower(),
        project_name.lower(),
    )
    if key not in found:
        try:
            source = find_project(session, owner_name, project_name)
            # Anyone can read a public one, so there's no need to ask GitHub
            # about them, but one nested in it may not be as public
            if (
                source is None
                or not source.is_public
                or source.superproject_id is not None
            ):
                source = get_project(
                    session=session,
                    owner_name=owner_name,
                    project_name=project_name,
                    current_user=current_user,
                    min_access_level="read",
                )
        except HTTPException as e:
            logger.info(
                f"Can't read import from {owner_name}/{project_name}: "
                f"{e.detail}"
            )
            found[key] = None
        else:
            found[key] = get_storage_locations_for_project(source)
    return found[key]


def load_import_sources(
    session: Session,
    tree: RepoTree,
    paths: list[str],
    dvc_lock_outs: dict[str, Any],
    current_user: User | None,
) -> None:
    """Work out where files' imports are before reading them on worker
    threads, which can't use the session.
    """
    for path in paths:
        for owner_name, project_name in get_file_import_sources(
            tree, path, dvc_lock_outs
        ):
            get_import_storage_locations(
                session, owner_name, project_name, current_user
            )


def find_out_object(
    project: Project,
    dvc_out: dict[str, Any],
    storage_locations: list[ProjectStorage] | None = None,
    *,
    current_user: User | None,
) -> tuple[ProjectStorage, str] | None:
    """Where a DVC output's bytes sit in storage, or None if not pushed.

    An output imported from another Calkit project is a pointer whose
    ``remote`` names that project (``calkit:owner/project``) and is
    ``push: false``, so its bytes only ever live in the source project's
    storage locations. That is where such a lookup goes, if ``current_user``
    can read that project, or anyone can when it's None; anything else is
    looked up in ``storage_locations``, which default to this project's.

    On a worker thread, ``load_import_sources`` must come first.
    """
    md5 = dvc_out.get("md5")
    if not md5:
        return None
    source_names = get_import_source(dvc_out)
    if source_names is not None and [n.lower() for n in source_names] != [
        project.owner_account_name.lower(),
        project.address.lower(),
    ]:
        owner_name, project_name = source_names
        state = sqlalchemy.inspect(project, raiseerr=False)
        session = state.session if state is not None else None
        if session is not None:
            source_storage_locations = get_import_storage_locations(
                session, owner_name, project_name, current_user
            )
        else:
            # Not from the database, so there's no session to use
            with Session(engine) as session:
                source_storage_locations = get_import_storage_locations(
                    session,
                    owner_name,
                    project_name,
                    session.get(User, current_user.id)
                    if current_user is not None
                    else None,
                )
        if source_storage_locations is None:
            return None
        return find_md5_object(
            owner_name=owner_name,
            project_name=project_name,
            md5=md5,
            storage_locations=source_storage_locations,
        )
    if storage_locations is None:
        storage_locations = get_storage_locations_for_project(project)
    return find_md5_object(
        owner_name=project.owner_account_name,
        project_name=project.address,
        md5=md5,
        storage_locations=storage_locations,
    )


def dvc_outputs_from_tree(project: Project, tree: RepoTree) -> dict[str, dict]:
    """Every DVC-tracked output in a tree, keyed by path.

    Two sources: dvc.lock, which covers anything a pipeline stage
    produces, and the standalone ``.dvc`` pointer files that ``dvc add``
    leaves next to a tracked file, which the lock knows nothing about.
    The lock also lists stage outputs stored in Git, e.g., with Calkit's
    ``storage: git``, which are left out since they're in the tree itself
    and were never pushed to object storage.
    """
    outs: dict[str, dict] = dict(
        get_ck_info_and_dvc_outs_from_tree(
            project=project, tree=tree
        ).dvc_lock_outs
    )

    def walk(dirname: str) -> list[str]:
        found = []
        try:
            names = tree.listdir(dirname or None)
        except HTTPException:
            # A symlink out of the project, which the tree won't list, or a
            # project whose folder isn't on the default branch yet
            return found
        for name in names:
            path = os.path.join(dirname, name) if dirname else name
            if path in [".git", ".dvc"]:
                continue
            if tree.is_dir(path):
                found += walk(path)
            elif path.endswith(".dvc"):
                found.append(path)
        return found

    for pointer_path in walk(""):
        try:
            data = yaml.safe_load(tree.read_text(pointer_path))
            out = (data.get("outs") or [{}])[0]
        except Exception as e:
            logger.warning(f"Failed to read DVC pointer {pointer_path}: {e}")
            continue
        if not isinstance(out, dict) or not out.get("md5"):
            continue
        declared = out.get("path")
        path = (
            os.path.normpath(
                os.path.join(os.path.dirname(pointer_path), declared)
            )
            if declared
            else pointer_path[: -len(".dvc")]
        )
        outs.setdefault(path, out)
    return {path: out for path, out in outs.items() if not tree.exists(path)}


def read_project_file(
    project: Project,
    tree: RepoTree,
    path: str,
    max_bytes: int,
    session: Session | None = None,
    *,
    current_user: User | None,
    dvc_only: bool = False,
    dvc_outs: dict[str, dict[str, Any]] | None = None,
) -> bytes:
    """A file's bytes at a ref, from Git or from DVC storage.

    Git-tracked files come out of the tree; anything else is looked up
    among the DVC outputs and read from object storage. A DVC output
    imported from another Calkit project is a pointer whose ``remote``
    names that project; its bytes live in that project's storage (the
    pointer is ``push: false``, so they never get copied here). Such a
    read goes to the source project, after checking the reader can see
    it, when a session is given.

    Raises 404 when the path isn't a file (a directory, or not in the
    project) or its object was never pushed, and 413 when it's larger
    than ``max_bytes``, checked before reading and again after, since a
    DVC output's recorded size is what the pusher said it was.

    Raises 400 for a path outside the project: callers reach here with one
    straight out of a request URL, and ``WorkingTree`` reads the live
    checkout. The tree refuses it too; this just answers more clearly.

    ``dvc_outs``, as ``dvc_outputs_from_tree`` returns them for ``tree``,
    saves reading them again for a caller reading many files.
    """
    if os.path.isabs(path) or ".." in path.split("/"):
        raise HTTPException(400, "Path traversal is not allowed")
    if not dvc_only and tree.is_file(path):
        data = bytes(tree.read_bytes(path))
        if len(data) > max_bytes:
            raise HTTPException(413, f"'{path}' is too large to read")
        return data
    outs = (
        dvc_outs
        if dvc_outs is not None
        else dvc_outputs_from_tree(project=project, tree=tree)
    )
    out = outs.get(path)
    if out is None or not out.get("md5"):
        what = "DVC-tracked" if dvc_only else "a file in this project"
        raise HTTPException(404, f"'{path}' is not {what}")
    if str(out.get("md5")).endswith(".dir"):
        raise HTTPException(404, f"'{path}' is a directory, not a file")
    if (out.get("size") or 0) > max_bytes:
        raise HTTPException(413, f"'{path}' is too large to read")
    remote = str(out.get("remote") or "")
    if session is not None and remote.startswith("calkit:") and "/" in remote:
        src_owner, src_project = remote[len("calkit:") :].split("/", 1)
        # Raises if the source project is missing or not readable
        get_project(
            session=session,
            owner_name=src_owner,
            project_name=src_project,
            current_user=current_user,
            min_access_level="read",
        )
    found = find_out_object(
        project=project, dvc_out=out, current_user=current_user
    )
    if found is None:
        where = (
            f"{remote[len('calkit:') :]}'s storage"
            if remote.startswith("calkit:")
            else "storage"
        )
        raise HTTPException(404, f"'{path}' has not been pushed to {where}")
    obj_storage, fpath = found
    with obj_storage.fs.open(fpath, "rb") as f:
        data = bytes(f.read(max_bytes + 1))
    if len(data) > max_bytes:
        raise HTTPException(413, f"'{path}' is too large to read")
    return data


def read_app_file(
    project: Project,
    repo: git.Repo,
    dir_path: str,
    rel_path: str,
    ref: str | None = None,
) -> bytes | None:
    """Read one file from inside a DVC-tracked directory, by its path
    relative to that directory.

    A WASM app is a directory of several hundred small files, all fetched
    while the page loads, so this resolves a single file rather than
    listing the whole tree. Returns None if the directory isn't tracked,
    the file isn't in it, or its object was never pushed.

    Falls back to the working tree for a directory tracked with Git, since
    a small static app needn't be in DVC at all.
    """

    def contained(path: str) -> str | None:
        """Normalize a path, or None if it isn't inside the repo."""
        if not path:
            return ""
        if posixpath.isabs(path):
            return None
        norm = posixpath.normpath(path)
        if norm == ".." or norm.startswith("../"):
            return None
        return "" if norm == "." else norm

    # Both paths reach the filesystem directly when ref is None, since a
    # WorkingTree joins onto the checkout root without bounding the result.
    # dir_path comes from the project's own calkit.yaml and rel_path from
    # the request, so neither may escape the repo. Normalizing here also
    # means a request for 'a/../b.js' resolves rather than missing.
    checked_dir = contained(dir_path)
    checked_rel = contained(rel_path)
    if checked_dir is None or checked_rel is None or not checked_rel:
        return None
    dir_path, rel_path = checked_dir, checked_rel
    tree = get_repo_tree_for_ref(
        repo, ref, path=get_path_at_ref(project, repo, ref)
    )
    full_path = posixpath.join(dir_path, rel_path) if dir_path else rel_path
    if tree.is_file(full_path):
        # A symlink pointing out of the tree reads whatever it targets on
        # the server, so reject it the way get_contents_from_tree does
        if tree.is_symlink(full_path) and not tree.is_safe_symlink(full_path):
            logger.warning(
                f"Unsafe symlink detected in {project.owner_account_name}/"
                f"{project.address} at {full_path}"
            )
            return None
        return tree.read_bytes(full_path)
    owner_name = project.owner_account_name
    project_name = project.address
    storage_locations = get_storage_locations_for_project(project)
    # dvc.lock outs are expanded per file and cached on the bytes of
    # dvc.lock, so the whole app resolves out of one cached mapping. Only a
    # directory tracked with `dvc add` needs the pointer-file scan below,
    # which walks the entire tree and so mustn't run per asset request.
    dvc_lock_outs = get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=tree
    ).dvc_lock_outs
    out = dvc_lock_outs.get(full_path)
    if out is None and dir_path not in dvc_lock_outs:
        out = dvc_outputs_from_tree(project=project, tree=tree).get(dir_path)
        if out is None:
            return None
        md5 = out.get("md5", "")
        if not md5.endswith(".dir"):
            return None
        dir_obj = find_md5_object(
            owner_name=owner_name,
            project_name=project_name,
            md5=md5,
            storage_locations=storage_locations,
        )
        # The .dir object is a JSON list of {"md5": ..., "relpath": ...},
        # which is how we map a request path onto the object holding its
        # bytes. Reads of it are cached by object path.
        entries = (
            read_dvc_dir_cached(dir_obj[0].fs, dir_obj[1])
            if dir_obj is not None
            else None
        )
        md5_by_relpath = {
            e.get("relpath"): e.get("md5")
            for e in (entries or [])
            if isinstance(e, dict)
        }
        out = {"md5": md5_by_relpath.get(rel_path)}
    file_md5 = out.get("md5") if out is not None else None
    # A request that lands on the directory itself resolves to its .dir
    # object, which is a listing rather than anything servable
    if not file_md5 or file_md5.endswith(".dir"):
        return None
    file_obj = find_md5_object(
        owner_name=owner_name,
        project_name=project_name,
        md5=file_md5,
        storage_locations=storage_locations,
    )
    if file_obj is None:
        return None
    with file_obj[0].fs.open(file_obj[1], "rb") as f:
        return f.read()


def get_contents_from_repo(
    project: Project,
    repo: git.Repo,
    path: str | None = None,
    ref: str | None = None,
    *,
    current_user: User | None,
) -> ContentsItem:
    return get_contents_from_tree(
        project=project,
        tree=get_repo_tree_for_ref(
            repo, ref, path=get_path_at_ref(project, repo, ref)
        ),
        path=path,
        current_user=current_user,
    )


def normalize_project_path(path: str | None) -> str | None:
    """Return a project's folder in its repo as a POSIX path, or None for
    the repo root.

    Raises ``ValueError`` for a path that isn't a folder inside the repo.
    """
    if path is None:
        return None
    path = path.strip().replace("\\", "/")
    if path.startswith("/"):
        raise ValueError("Project path must be relative to the repo root")
    path = posixpath.normpath(path) if path else "."
    if path == ".":
        return None
    if {"..", ".git"} & set(path.split("/")):
        raise ValueError(f"Project path '{path}' isn't a folder in the repo")
    return path


def get_repo_owner_github_id(project: Project) -> int | None:
    """The GitHub ID of who a project's repo should belong to, or None if
    it's not known, e.g., for a submodule, which is listed under the owner of
    the project it's in, but can be anyone's.
    """
    if project.superproject_id is not None and project.path is None:
        return None
    return project.owner_account.github_id


def is_owners_repo(
    repo_info: dict[str, Any],
    owner_github_id: int | None,
    project_created: datetime | None,
) -> bool:
    """Whether the GitHub repo with a project's repo's name is its owner's,
    rather than one of someone who has the name now, or if it's not known who
    its owner is on GitHub, whether it's at least as old as the project.
    """
    if owner_github_id is not None:
        return bool(repo_info["owner"]["id"] == owner_github_id)
    return app.github.made_before(repo_info, project_created)


def save_github_repo_id(
    *,
    session: Session,
    project: Project,
    token: str | None = None,
    allow_moved: bool = False,
) -> bool:
    """Save the ID of a project's GitHub repo, unless it's not its owner's.

    ``allow_moved`` also takes one GitHub redirects to, e.g., since it was
    transferred, if it's at least as old as the project.
    """
    resp = requests.get(
        f"https://api.github.com/repos/{project.github_repo}",
        headers={"Authorization": f"Bearer {token}"} if token else {},
        timeout=10,
    )
    if resp.status_code != 200:
        return False
    info = resp.json()
    was_moved = (
        info["full_name"].lower() != (project.github_repo or "").lower()
    )
    if not is_owners_repo(
        info, get_repo_owner_github_id(project), project.created
    ) and not (
        allow_moved
        and was_moved
        and app.github.made_before(info, project.created)
    ):
        return False
    project.github_repo_id = info["id"]
    session.add(project)
    session.commit()
    return True


def get_repo_projects(session: Session, git_repo_url: str) -> list[Project]:
    """Return every project backed by the repo at *git_repo_url*, e.g., a
    project at its root and others in its subfolders.

    Not a submodule nested under a project, which is that project's, maybe
    another owner's, rather than the repo's.
    """
    url = git_repo_url.lower().removesuffix(".git")
    repo = app.github.parse_github_repo(git_repo_url)
    stored = sqlalchemy.func.lower(Project.git_repo_url)
    projects = session.exec(
        select(Project)
        .where(
            stored.contains(repo, autoescape=True)
            if repo
            else stored.in_([url, f"{url}.git"])
        )
        .where(
            or_(
                col(Project.superproject_id).is_(None),
                col(Project.path).is_not(None),
            )
        )
    ).all()
    # A GitHub URL is saved in many forms, and SQL can't parse them
    return [
        p
        for p in projects
        if not repo or app.github.parse_github_repo(p.git_repo_url) == repo
    ]


def top_level_clause() -> Any:
    """Return a SQL predicate for projects that aren't nested in another,
    i.e., the ones listed as an owner's projects.
    """
    return col(Project.superproject_id).is_(None)


def get_subproject_entries(
    project_path: str | None, ck_info: dict
) -> list[tuple[str, dict]]:
    """Return each subproject *ck_info* lists, as its folder from the top
    of the repo and its entry, for the project at *project_path*.

    A subproject is inside its superproject's folder, so one listed outside
    it, e.g., with ``..``, is left out.
    """
    entries: list[tuple[str, dict]] = []
    for sub in ck_info.get("subprojects") or []:
        entry = sub if isinstance(sub, dict) else {"path": sub}
        sub_path = entry.get("path")
        if not isinstance(sub_path, str):
            continue
        try:
            full = normalize_project_path(
                posixpath.join(project_path or "", sub_path)
            )
        except ValueError:
            continue
        if full is None or (
            project_path is not None
            and not full.startswith(project_path + "/")
        ):
            continue
        entries.append((full, entry))
    return entries


def get_submodule_urls(repo: git.Repo, sha: str) -> dict[str, str]:
    """Return the URL of each Git submodule of *repo* at *sha*, by its
    folder from the top of the repo.
    """
    try:
        config = repo.git.config(
            "--blob",
            f"{sha}:.gitmodules",
            "--get-regexp",
            r"^submodule\..*\.(path|url)$",
        )
    except git.GitCommandError:
        return {}
    submodules: dict[str, dict[str, str]] = {}
    for line in config.splitlines():
        key, _, value = line.partition(" ")
        section, _, field = key.rpartition(".")
        submodules.setdefault(section, {})[field] = value.strip()
    return {
        posixpath.normpath(sub["path"]): sub["url"]
        for sub in submodules.values()
        if sub.get("path") and sub.get("url")
    }


def get_submodule_subprojects(
    session: Session,
    project: Project,
    ck_info: dict[str, Any],
    submodule_urls: dict[str, str],
) -> list[tuple[str, Project]]:
    """Return each subproject *ck_info* lists that's a Git submodule whose
    repo is a project of its own on the hub, with its folder.

    That project keeps its own access, so it's looked up when it's shown
    rather than nested, which lets more than one project list it. A
    submodule whose repo isn't on the hub is nested instead.
    """
    from app.github import parse_github_repo

    found: list[tuple[str, Project]] = []
    for full, _ in get_subproject_entries(project.path, ck_info):
        url = submodule_urls.get(full)
        if url is None:
            continue
        key = parse_github_repo(url)
        other = next(
            (
                p
                for p in get_repo_projects(
                    session, f"https://github.com/{key}" if key else url
                )
                if p.path is None and p.superproject_id is None
            ),
            None,
        )
        if other is None or other.id == project.id:
            continue
        found.append((full, other))
    return found


def has_stored_objects(session: Session, project: Project) -> bool:
    """Whether *project* has DVC objects that nesting it, or making it
    top-level, would leave behind, since they're stored under its top-level
    project's name, unless its storage is its own. The folders of
    submodules nested in it, now or before, are named for that project too.
    """
    storage_locations = []
    if project.superproject_id is None:
        storage_locations = get_project_storage_locations(session, project)
    # Mixed in with its top-level project's, so known only by its pushes
    elif session.exec(
        select(ProjectDvcPush.id).where(
            ProjectDvcPush.project_id == project.id
        )
    ).first():
        return True
    for nested in get_nested_submodules(session, project):
        storage_locations += [
            storage
            for storage in get_project_storage_locations(session, nested)
            if storage.folder is not None
        ]
    for storage in storage_locations:
        if storage.is_dedicated:
            continue
        base = storage.fs._strip_protocol(
            storage.make_project_path(
                project.owner_account_name, project.address
            )
        )
        try:
            if project.superproject_id is None and get_nested_folder_paths(
                storage, project.owner_account_name, project.address
            ):
                return True
            if storage.fs.ls(base):
                return True
        except FileNotFoundError:
            continue
        except Exception as e:
            # Can't tell, so it's left where it is
            logger.info(f"Can't list {base}: {e}")
            return True
    return False


def link_subprojects(
    session: Session,
    project: Project,
    ck_info: dict[str, Any],
    submodule_urls: dict[str, str] | None = None,
) -> list[str]:
    """Nest under *project* each project on a folder of its repo that
    *ck_info* lists under ``subprojects`` and isn't nested in it yet, e.g.,
    one added as a project of its own before it was listed.

    The row stays, so its id and data do, and its name becomes its name
    within *project*, which no other subproject of *project* may use. One
    nested in a project deeper in the repo, which lists it too, stays there.
    Submodules, in *submodule_urls* by folder, aren't nested, since they're
    their own repos. Returns why each listed project wasn't nested.
    """
    urls = submodule_urls or {}
    listed = {
        full
        for full, _ in get_subproject_entries(project.path, ck_info)
        if full not in urls
    }
    depth = len(project.path or "")
    not_nested: list[str] = []
    changed = False
    for other in get_repo_projects(session, project.git_repo_url):
        if (
            other.id == project.id
            or other.path not in listed
            or other.superproject_id == project.id
        ):
            continue
        current = other.superproject
        if current is not None and len(current.path or "") > depth:
            continue
        own_name = other.subproject_name or other.name
        assert own_name is not None
        taken = session.exec(
            select(Project)
            .where(Project.superproject_id == project.id)
            .where(
                sqlalchemy.func.lower(Project.subproject_name)
                == own_name.lower()
            )
        ).first()
        if taken is not None:
            not_nested.append(
                f"{other.path}: '{own_name}' is already a subproject of "
                f"'{project.address}'"
            )
            continue
        if current is None and has_stored_objects(session, other):
            not_nested.append(
                f"{other.path}: has DVC objects stored as '{own_name}', so "
                f"it isn't nested in '{project.address}'"
            )
            continue
        other.superproject_id = project.id
        other.subproject_name = own_name
        other.name = None
        session.add(other)
        changed = True
    if changed:
        # Another warm of the same push may have nested one first
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            not_nested.append(f"Nesting in '{project.address}' clashed")
    return not_nested


def _commit_new_project(
    session: Session, project: Project, skipped: list[str], folder: str
) -> bool:
    """Commit a project a push adds, recording why it wasn't added if
    another request added one with its name or folder first, or its path
    is too long.
    """
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        skipped.append(f"{folder}: added by another request meanwhile")
        return False
    except DataError:
        session.rollback()
        skipped.append(f"{folder}: path is too long")
        return False
    session.refresh(project)
    return True


def find_folder_removals(repo: git.Repo, sha: str, folder: str) -> list[str]:
    """Return the commits up to *sha* that last took the project in *folder*
    away, the likeliest first.

    That's one on the default branch, i.e., the first parents, where a merge
    is one step however many its branch took, unless a merge has them the
    other way around, so its own commits are elsewhere.
    """
    found = []
    for options in (
        ["--first-parent", "-m"],
        ["--full-history", "--no-merges"],
    ):
        found.append(
            str(
                repo.git.log(
                    "-1",
                    *options,
                    "--no-renames",
                    "--diff-filter=D",
                    "--format=%H",
                    sha,
                    "--",
                    f":(literal){folder}/calkit.yaml",
                )
            )
        )
    on_default, elsewhere = found
    if (
        on_default
        and elsewhere
        and not repo.is_ancestor(
            repo.commit(elsewhere), repo.commit(on_default)
        )
    ):
        return [elsewhere, on_default]
    return [x for x in (on_default or elsewhere,) if x]


def find_folder_addition(repo: git.Repo, sha: str, folder: str) -> str | None:
    """Return the commit on the default branch that last added the project in
    *folder*, which *sha* has.
    """
    return (
        str(
            repo.git.log(
                "-1",
                "--first-parent",
                "-m",
                "--no-renames",
                "--diff-filter=A",
                "--format=%H",
                sha,
                "--",
                f":(literal){folder}/calkit.yaml",
            )
        )
        or None
    )


def trace_moved_folder(
    repo: git.Repo,
    sha: str,
    old: str,
    listings: dict[str, dict[str, str]],
) -> tuple[str | None, str | None]:
    """Find where the project that was in the folder *old* is at the commit
    *sha*, which doesn't have it, and the commit that took it away.

    Each commit that takes its folder away is searched for the one folder it
    added with most of its files, until that's one *sha* has. The folder is
    None if there's no such one, or more than one, and the commit is None if
    *sha*'s history never had *old*, e.g., after a force push. *listings* are
    each commit's files, kept between calls.
    """

    def list_files(rev: str) -> dict[str, str]:
        if rev not in listings:
            listings[rev] = list_blobs(repo, rev)
        return listings[rev]

    def find_next(folder: str, removed_in: str) -> str | None:
        before = list_files(f"{removed_in}^")
        after = list_files(removed_in)
        same = [
            posixpath.dirname(path)
            for path in after
            if path.endswith("/calkit.yaml")
            and path not in before
            and have_same_files(
                repo, before, folder, after, posixpath.dirname(path)
            )
        ]
        return same[0] if len(same) == 1 else None

    folder = old
    seen = {old}
    first: str | None = None
    try:
        while f"{folder}/calkit.yaml" not in list_files(sha):
            removals = find_folder_removals(repo, sha, folder)
            if not removals:
                return None, first
            steps = [(find_next(folder, x), x) for x in removals]
            next_folder, removed_in = next(
                (step for step in steps if step[0] is not None), steps[0]
            )
            first = first or removed_in
            if next_folder is None or next_folder in seen:
                return None, first
            folder = next_folder
            seen.add(folder)
    except git.GitCommandError as e:
        logger.warning(f"Can't tell where {old} was moved: {e}")
        return None, first
    return folder, first


def update_move_commits(
    session: Session, repo_projects: list[Project], repo: git.Repo, sha: str
) -> None:
    """Find the commits that moved projects again if *sha*'s history doesn't
    have them, i.e., it was rewritten by a force push.
    """
    for project in repo_projects:
        path = project.path
        for x in sorted(
            project.former_locations, key=lambda x: x.created, reverse=True
        ):
            if x.commit_sha is None:
                continue
            try:
                known = repo.is_ancestor(
                    repo.commit(x.commit_sha), repo.commit(sha)
                )
            except (git.exc.ODBError, ValueError):
                known = False
            if not known:
                # None if it's back where it was
                x.commit_sha = (
                    find_folder_addition(repo, sha, path)
                    if path is not None and path != x.path
                    else None
                )
                session.add(x)
            path = x.path
    session.commit()


def follow_moved_projects(
    session: Session,
    lead: Project,
    repo_projects: list[Project],
    repo: git.Repo,
    sha: str,
    folders: set[str],
    ck_infos: dict[str | None, dict[str, Any]],
    hub_names: dict[str, str],
    submodule_urls: dict[str, str],
) -> tuple[list[Project], list[str]]:
    """Move the hub's projects to the folders they were moved to in the repo,
    so each keeps its row, with its comments and links to it.

    Only one whose folder is gone is moved, i.e., has no calkit.yaml anymore,
    so isn't in *folders*, whether or not it can be read, i.e., is in
    *ck_infos*.

    A project of its own is known by its name, in *hub_names* by folder,
    which is in its URL, so it keeps it. A subproject is known by being
    listed: one whose folder is gone is the newly listed one its files were
    moved to, or else the one with its name. It's then called what the CLI
    calls it, as is one whose folder stays, if its calkit.yaml names it.

    Returns the projects moved or renamed, and why others weren't.
    """
    # By ID, since rows compare equal once a commit expires them
    moved: dict[uuid.UUID, Project] = {}
    skipped: list[str] = []
    # Before any moves, since a subproject can be moved with its superproject
    # and then within it
    old_paths = {p.id: p.path for p in repo_projects}
    listings: dict[str, dict[str, str]] = {}

    def is_gone(project: Project) -> bool:
        return project.path is not None and project.path not in folders

    def is_free(folder: str) -> bool:
        return all(p.path != folder for p in repo_projects)

    def trace(project: Project) -> tuple[str | None, str | None]:
        return trace_moved_folder(
            repo, sha, str(old_paths[project.id]), listings
        )

    def change(
        project: Project, path: str, name: str | None, commit_sha: str | None
    ) -> bool:
        changes = [(project, path, name)]
        old_path = str(project.path)
        # Those in its folder go with it. A subproject does even if it isn't
        # there, so it's not in the way of another project moved to the old
        # folder, but other projects known by name are where that's declared.
        ids = {project.id}
        for other in sorted(
            repo_projects, key=lambda p: (p.path or "").count("/")
        ):
            if (
                path == old_path
                or other.id == project.id
                or not str(other.path).startswith(old_path + "/")
                or not is_gone(other)
            ):
                continue
            new_path = path + str(other.path)[len(old_path) :]
            if other.superproject_id not in ids and (
                new_path not in ck_infos
                or str(other.name).lower() in hub_names.values()
            ):
                continue
            if is_free(new_path):
                changes.append((other, new_path, other.subproject_name))
                ids.add(other.id)
        address = project.address
        for other, new_path, new_name in changes:
            # Where it was before this push, not on the way
            if other.id not in moved:
                session.add(
                    ProjectFormerLocation(
                        project_id=other.id,
                        superproject_id=other.superproject_id,
                        subproject_name=other.subproject_name,
                        path=str(other.path),
                        commit_sha=(
                            commit_sha if new_path != other.path else None
                        ),
                    )
                )
            other.path = new_path
            other.subproject_name = new_name
            session.add(other)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            skipped.append(f"{path}: added by another request meanwhile")
            return False
        except DataError:
            session.rollback()
            skipped.append(f"{path}: path is too long")
            return False
        moved.update({p.id: p for p, _, _ in changes})
        logger.info(f"{address} is now {project.address}, in {path}")
        return True

    def get_cli_name(folder: str) -> str:
        declared = ck_infos[folder].get("name")
        if isinstance(declared, str) and declared.strip():
            return declared.strip().lower()
        return posixpath.basename(folder).lower()

    # Projects of their own
    for project in repo_projects:
        if (
            project.superproject_id is not None
            or project.owner_account_id != lead.owner_account_id
            or not is_gone(project)
        ):
            continue
        named = [
            folder
            for folder, name in hub_names.items()
            if name == str(project.name).lower() and is_free(folder)
        ]
        if len(named) == 1:
            removals = find_folder_removals(repo, sha, str(project.path))
            change(
                project,
                named[0],
                None,
                removals[0]
                if removals
                else find_folder_addition(repo, sha, named[0]),
            )
    # Subprojects, after what they're nested in, since they move with it
    repo_ids = {p.id for p in repo_projects}
    queue = [p for p in repo_projects if p.superproject_id not in repo_ids]
    while queue:
        parent = queue.pop(0)
        nested = [
            p
            for p in repo_projects
            if p.superproject_id == parent.id and p.path is not None
        ]
        queue += nested
        if parent.path not in ck_infos:
            continue
        listed = list(
            dict.fromkeys(
                full
                for full, _ in get_subproject_entries(
                    parent.path, ck_infos[parent.path]
                )
                if full in ck_infos and full not in submodule_urls
            )
        )
        gone = [p for p in nested if is_gone(p)]
        arrived = [folder for folder in listed if is_free(folder)]
        # Where each one gone was moved, and the commit that did it
        new_paths: dict[uuid.UUID, str] = {}
        commit_shas: dict[uuid.UUID, str | None] = {}
        if gone and arrived:
            traced: dict[uuid.UUID, str] = {}
            elsewhere: set[uuid.UUID] = set()
            for project in gone:
                folder, commit_shas[project.id] = trace(project)
                if commit_shas[project.id] is None:
                    # Its move was undone by a force push
                    back = {x.path for x in project.former_locations}
                    back &= set(arrived)
                    folder = back.pop() if len(back) == 1 else None
                if folder in arrived:
                    traced[project.id] = str(folder)
                elif folder is not None:
                    elsewhere.add(project.id)
            new_paths = {
                project_id: folder
                for project_id, folder in traced.items()
                if list(traced.values()).count(folder) == 1
            }
            # The rest can only be the one with the same name, which couldn't
            # be added while this has it, unless it's known to be somewhere
            # that isn't listed
            for project in gone:
                if project.id in new_paths or project.id in elsewhere:
                    continue
                named = [
                    folder
                    for folder in arrived
                    if folder not in new_paths.values()
                    and get_cli_name(folder)
                    == str(project.subproject_name).lower()
                ]
                if len(named) == 1:
                    new_paths[project.id] = named[0]
                    if commit_shas[project.id] is None:
                        commit_shas[project.id] = find_folder_addition(
                            repo, sha, named[0]
                        )
            lost = [p.address for p in gone if p.id not in new_paths]
            for folder in arrived:
                if lost and folder not in new_paths.values():
                    skipped.append(
                        f"{folder}: can't tell if it's one whose folder is "
                        f"gone, i.e., {', '.join(lost)}"
                    )
        # Until none can change, since one may be taking another's old name
        problems: list[str] = []
        changed = True
        while changed:
            changed = False
            problems = []
            for project in nested:
                path = new_paths.get(project.id, str(project.path))
                if path not in listed:
                    continue
                own_name = str(project.subproject_name)
                name = get_cli_name(path)
                if (
                    path == project.path
                    and project.id not in moved
                    and not ck_infos[path].get("name")
                ):
                    name = own_name.lower()
                if name == own_name.lower():
                    name = own_name
                else:
                    taken = session.exec(
                        select(Project)
                        .where(Project.superproject_id == parent.id)
                        .where(
                            sqlalchemy.func.lower(Project.subproject_name)
                            == name
                        )
                    ).first()
                    problem = None
                    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,254}", name):
                        problem = f"'{name}' isn't a valid name"
                    elif taken is not None:
                        problem = f"'{name}' is already in '{parent.address}'"
                    if problem is not None:
                        problems.append(
                            f"{path}: {problem}, so it stays '{own_name}'"
                        )
                        name = own_name
                if (path, name) != (project.path, own_name):
                    changed |= change(
                        project, path, name, commit_shas.get(project.id)
                    )
        skipped += problems
    return list(moved.values()), skipped


class RepoSync(NamedTuple):
    """What ``sync_repo_projects`` did for one push."""

    # Names of the projects added
    added: list[str]
    # Why each change calkit.yaml asks for wasn't made, i.e., a folder not
    # added as a project or a project's name not changed
    skipped: list[str]
    # The project that adds projects for this repo, and its owner, when it
    # isn't the one synced, so its warm can be queued
    lead_name: str | None
    lead_owner: str | None = None
    # Owners and addresses of the projects moved or renamed, which need to be
    # read again where they are now
    moved: list[tuple[str, str]] = []


def sync_repo_projects(
    session: Session, project: Project, repo: git.Repo
) -> RepoSync:
    """Bring the hub's projects for *project*'s repo in line with the
    calkit.yaml files committed at the checkout's head.

    The repo is the source of truth, so a push is what adds a project in a
    subfolder or changes a title, and the hub's rows follow it. Every
    project on the repo gets its title and description from its calkit.yaml
    (#1540) and its subprojects linked. Its name is not changed, since a
    name is in its URL, and links to it, e.g., from a paper's PDF, have to
    keep working; a different name in calkit.yaml is reported instead. A
    subproject's is, since its old address still leads to it.

    Only the repo's lead project, the one at the root or else the
    shallowest folder, adds projects, or moves those whose folder was moved,
    so two warms of the same push can't both add one. It adds one for each
    folder whose calkit.yaml has a ``name`` and sets ``hub`` to this hub,
    owned and shown like the lead, unless another project lists the folder as
    a subproject. Each folder a project on the hub lists is added nested
    under it instead, with a name of its own within it, or nested there if
    it's a project of its own already. So is each listed Git submodule whose
    repo isn't a project of its own, read from that repo. One no longer
    listed becomes a project of its own if its folder would be added as one.
    A name already used is skipped. What
    isn't done is logged and returned.
    """
    import calkit.config
    import calkit.hub
    from app.github import parse_github_repo

    def get_hub_name(ck_info: dict) -> str | None:
        # The name a folder's calkit.yaml gives it, if it says it's on this
        # hub, so a copied example or a test fixture isn't put on the hub
        name = ck_info.get("name")
        hub = ck_info.get("hub")
        if not isinstance(name, str) or not name.strip():
            return None
        if not isinstance(hub, str) or not hub.strip():
            return None
        hub_api = calkit.hub.get_api_url(
            calkit.config.normalize_hub_url(hub.strip())
        )
        return name.strip().lower() if hub_api == this_hub else None

    # A hub is known by its API URL, so, e.g., 'localhost' is this hub
    # whatever port its web app is on, as the CLI takes it
    this_hub = calkit.hub.get_api_url(
        calkit.config.normalize_hub_url(settings.frontend_host)
    )
    sha = repo.head.commit.hexsha
    tree = get_repo_tree_for_ref(repo, sha)
    ck_infos: dict[str | None, dict] = {}
    folders: set[str] = set()
    # NUL-separated, so a path Git would otherwise quote, e.g., one with
    # non-ASCII characters, is read as it is
    for fpath in repo.git.ls_tree("-r", "-z", "--name-only", sha).split("\0"):
        if posixpath.basename(fpath) != "calkit.yaml":
            continue
        folders.add(posixpath.dirname(fpath))
        try:
            ck_info = _yaml_load(tree.read_text(fpath))
        except Exception as e:
            logger.info(f"Could not read {fpath} at {sha[:7]}: {e}")
            continue
        if isinstance(ck_info, dict):
            ck_infos[posixpath.dirname(fpath) or None] = ck_info
    # Submodules' folders, which are their own repos, so not nested
    submodule_urls = get_submodule_urls(repo, sha)
    # A folder another project lists as a subproject is part of it, so it
    # isn't added as a project of its own
    subproject_folders = {
        full
        for folder, ck_info in ck_infos.items()
        for full, _ in get_subproject_entries(folder, ck_info)
    }
    # A submodule nested under a project is that project's, maybe another
    # owner's, so it takes only its title and description from its repo
    is_nested_submodule = (
        project.superproject_id is not None and project.path is None
    )
    repo_projects = (
        [project]
        if is_nested_submodule
        else get_repo_projects(session, project.git_repo_url)
    )
    skipped: list[str] = []
    lead = min(
        repo_projects,
        key=lambda p: (
            p.path is not None,
            (p.path or "").count("/"),
            p.path or "",
            str(p.id),
        ),
    )
    moved: list[Project] = []
    if lead.id == project.id and not is_nested_submodule:
        hub_names = {
            folder: name
            for folder, ck_info in ck_infos.items()
            if folder is not None
            and (name := get_hub_name(ck_info)) is not None
        }
        moved, skipped = follow_moved_projects(
            session,
            lead,
            repo_projects,
            repo,
            sha,
            folders,
            ck_infos,
            hub_names,
            submodule_urls,
        )
        update_move_commits(session, repo_projects, repo, sha)
    # Titles and descriptions
    for other in repo_projects:
        ck_info = ck_infos.get(other.path) or {}
        name = ck_info.get("name")
        own_name = other.subproject_name or other.name
        assert own_name is not None
        if isinstance(name, str) and name.strip().lower() != own_name:
            skipped.append(
                f"{other.path or 'the repo root'}: calkit.yaml names "
                f"'{name.strip()}', but the hub keeps '{own_name}' "
                "until it's renamed there"
            )
        title = ck_info.get("title")
        description = ck_info.get("description")
        changed = False
        if isinstance(title, str) and 3 <= len(title.strip()) <= 255:
            if title.strip() != other.title:
                other.title = title.strip()
                changed = True
        if isinstance(description, str):
            description = description.strip()[:2048] or None
            if description != other.description:
                other.description = description
                changed = True
        if changed:
            session.add(other)
    if is_nested_submodule:
        session.commit()
        return RepoSync(added=[], skipped=skipped, lead_name=None)
    # A repo is public or private as a whole, so every project on it
    # follows the one at its root
    root = next((p for p in repo_projects if p.path is None), None)
    if root is not None:
        for other in repo_projects:
            if other.is_public != root.is_public:
                other.is_public = root.is_public
                session.add(other)
    session.commit()
    # New projects in folders
    added: list[str] = []
    if lead.id == project.id:
        occupied = {p.path for p in repo_projects}
        for folder, ck_info in sorted(
            ck_infos.items(), key=lambda item: item[0] or ""
        ):
            if folder is None or folder in occupied:
                continue
            if folder in subproject_folders:
                continue
            name = get_hub_name(ck_info)
            if name is None:
                continue
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,254}", name):
                skipped.append(f"{folder}: '{name}' isn't a valid name")
                continue
            existing = session.exec(
                select(Project).where(
                    Project.owner_account_id == project.owner_account_id,
                    sqlalchemy.func.lower(Project.name) == name,
                )
            ).first()
            if existing is not None:
                where = (
                    f"'{existing.path}' of {existing.git_repo_url}"
                    if existing.path
                    else existing.git_repo_url
                )
                skipped.append(
                    f"{folder}: '{name}' is already used by {where}"
                )
                continue
            title = ck_info.get("title")
            if (
                not isinstance(title, str)
                or not 3 <= len(title.strip()) <= 255
            ):
                title = name
            description = ck_info.get("description")
            new_project = Project(
                name=name,
                title=title.strip(),
                description=(
                    description.strip()[:2048] or None
                    if isinstance(description, str)
                    else None
                ),
                is_public=project.is_public,
                git_repo_url=project.git_repo_url,
                path=folder,
                owner_account_id=project.owner_account_id,
            )
            session.add(new_project)
            if not _commit_new_project(session, new_project, skipped, folder):
                continue
            repo_projects.append(new_project)
            added.append(name)
    for reason in skipped:
        logger.warning(f"Not applied for {project.github_repo}: {reason}")
    n_skipped = len(skipped)
    # Subprojects, added by the lead for the same reason it adds projects,
    # and superprojects before theirs, so a nested one's parent exists
    if lead.id == project.id:
        queue = sorted(repo_projects, key=lambda p: (p.path or "").count("/"))
        while queue:
            other = queue.pop(0)
            for full, _ in get_subproject_entries(
                other.path, ck_infos.get(other.path) or {}
            ):
                if full in submodule_urls:
                    # Nested only if its repo isn't a project of its own,
                    # and read from that repo, which has its calkit.yaml
                    key = parse_github_repo(submodule_urls[full])
                    if key is None:
                        skipped.append(f"{full}: submodule isn't on GitHub")
                        continue
                    git_repo_url = f"https://github.com/{key}"
                    if any(
                        p.path is None
                        for p in get_repo_projects(session, git_repo_url)
                    ):
                        continue
                    # Public only if its repo is too, checked on each push,
                    # and kept as it was when GitHub can't say
                    repo_public = app.github.repo_is_public(key)
                    nested = next(
                        (
                            p
                            for p in session.exec(
                                select(Project)
                                .where(Project.superproject_id == other.id)
                                .where(col(Project.path).is_(None))
                            ).all()
                            if parse_github_repo(p.git_repo_url) == key
                        ),
                        None,
                    )
                    if nested is not None:
                        if repo_public is not None and nested.is_public != (
                            other.is_public and repo_public
                        ):
                            nested.is_public = other.is_public and repo_public
                            session.add(nested)
                            session.commit()
                        continue
                    ck_info = {}
                    path = None
                    default_title = posixpath.basename(full)
                    is_public = bool(other.is_public and repo_public)
                elif full in ck_infos and not any(
                    p.path == full for p in repo_projects
                ):
                    ck_info = ck_infos[full]
                    git_repo_url = other.git_repo_url
                    path = full
                    default_title = None
                    is_public = other.is_public
                else:
                    continue
                declared = ck_info.get("name")
                own_name = (
                    declared.strip().lower()
                    if isinstance(declared, str) and declared.strip()
                    else posixpath.basename(full).lower()
                )
                if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,254}", own_name):
                    skipped.append(f"{full}: '{own_name}' isn't a valid name")
                    continue
                if session.exec(
                    select(Project).where(
                        Project.superproject_id == other.id,
                        sqlalchemy.func.lower(Project.subproject_name)
                        == own_name,
                    )
                ).first():
                    skipped.append(
                        f"{full}: '{own_name}' is already a subproject of "
                        f"'{other.address}'"
                    )
                    continue
                title = ck_info.get("title")
                if (
                    not isinstance(title, str)
                    or not 3 <= len(title.strip()) <= 255
                ):
                    title = default_title or own_name
                description = ck_info.get("description")
                subproject = Project(
                    subproject_name=own_name,
                    title=title.strip(),
                    description=(
                        description.strip()[:2048] or None
                        if isinstance(description, str)
                        else None
                    ),
                    is_public=is_public,
                    git_repo_url=git_repo_url,
                    path=path,
                    owner_account_id=other.owner_account_id,
                    superproject_id=other.id,
                )
                session.add(subproject)
                if not _commit_new_project(session, subproject, skipped, full):
                    continue
                if path is not None:
                    repo_projects.append(subproject)
                    queue.append(subproject)
                added.append(subproject.address)
    for other in repo_projects:
        if other.path in ck_infos:
            skipped += link_subprojects(
                session, other, ck_infos[other.path], submodule_urls
            )
    # A subproject its superproject no longer lists becomes a project of its
    # own if its folder would be added as one, and otherwise stays nested,
    # rather than losing its data
    if lead.id == project.id:
        repo_ids = {p.id for p in repo_projects}
        for other in repo_projects:
            parent = other.superproject
            if (
                parent is None
                or parent.id not in repo_ids
                or parent.path not in ck_infos
            ):
                continue
            listed = {
                full
                for full, _ in get_subproject_entries(
                    parent.path, ck_infos[parent.path]
                )
            }
            if other.path in listed:
                continue
            address = other.address
            if has_stored_objects(session, other):
                skipped.append(
                    f"{other.path}: no longer listed by '{parent.address}', "
                    "but has DVC objects pushed as its subproject, so it "
                    "stays one"
                )
                continue
            name = get_hub_name(ck_infos.get(other.path) or {})
            if name is None or not re.fullmatch(
                r"[a-z0-9][a-z0-9._-]{2,254}", name
            ):
                skipped.append(
                    f"{other.path}: no longer listed by '{parent.address}', "
                    "but its calkit.yaml doesn't put it on this hub, so it "
                    "stays a subproject"
                )
                continue
            if session.exec(
                select(Project).where(
                    Project.owner_account_id == other.owner_account_id,
                    sqlalchemy.func.lower(Project.name) == name,
                )
            ).first():
                skipped.append(
                    f"{other.path}: no longer listed by '{parent.address}', "
                    f"but '{name}' is already used, so it stays a subproject"
                )
                continue
            other.superproject_id = None
            other.subproject_name = None
            other.name = name
            session.add(other)
            # Another warm of the same push may have taken the name first
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                skipped.append(f"{other.path}: '{name}' was just taken")
                continue
            added.append(name)
            logger.info(f"{address} is now its own project, {name}")
        # A submodule has no folder of this repo to become a project in, so
        # one no longer listed stays nested too
        for sub in session.exec(
            select(Project)
            .where(col(Project.superproject_id).in_(repo_ids))
            .where(col(Project.path).is_(None))
        ).all():
            parent = sub.superproject
            assert parent is not None
            listed_keys = {
                parse_github_repo(submodule_urls[full])
                for full, _ in get_subproject_entries(
                    parent.path, ck_infos.get(parent.path) or {}
                )
                if full in submodule_urls
            }
            if parse_github_repo(sub.git_repo_url) not in listed_keys:
                skipped.append(
                    f"{sub.git_repo_url}: no longer listed by "
                    f"'{parent.address}', but stays a subproject"
                )
    for reason in skipped[n_skipped:]:
        logger.warning(f"Not applied for {project.github_repo}: {reason}")
    return RepoSync(
        added=added,
        skipped=skipped,
        moved=[(p.owner_account_name, p.address) for p in moved],
        lead_name=None if lead.id == project.id else lead.address,
        lead_owner=(
            None if lead.id == project.id else lead.owner_account_name
        ),
    )


def scan_superprojects(
    session: Session, project: Project, headers: dict[str, str]
) -> None:
    """Link a newly added project in a repo subfolder to a superproject,
    if a project in an enclosing folder of the same repo lists it.

    Reads each candidate's calkit.yaml through the GitHub API, a request
    each, rather than cloning the repo.
    """
    if not project.path or not project.github_repo:
        return
    for other in get_repo_projects(session, project.git_repo_url):
        encloses = other.path is None or project.path.startswith(
            other.path + "/"
        )
        if other.id == project.id or not encloses:
            continue
        ck_fpath = posixpath.join(other.path or "", "calkit.yaml")
        try:
            resp = requests.get(
                f"https://api.github.com/repos/{project.github_repo}"
                f"/contents/{ck_fpath}",
                headers=headers
                | {"Accept": "application/vnd.github.raw+json"},
                timeout=15,
            )
        except requests.RequestException as e:
            logger.info(f"Could not read {ck_fpath} for {other.id}: {e}")
            continue
        if resp.status_code != 200:
            continue
        ck_info = _yaml_load(resp.text)
        if isinstance(ck_info, dict):
            link_subprojects(session, other, ck_info)


def readable_project_clause(current_user: User) -> Any:
    """Projects the user can read, as a SQL predicate, for a query that
    outer joins ``Project.user_access_records``.

    GitHub-derived access only counts once it's been resolved and cached for
    the user, i.e., they've opened the project before.
    """
    return or_(
        Project.is_public,
        Project.owner_account_id == current_user.account.id,
        # A row in the unified access table with either a native Calkit
        # grant (role_id, e.g., an invite redemption) or GitHub-derived
        # access. A row with both null is a cached "no access" result.
        and_(
            UserProjectAccess.user_id == current_user.id,
            or_(
                UserProjectAccess.role_id.is_not(None),  # type: ignore
                UserProjectAccess.github_access.is_not(None),  # type: ignore
            ),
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


def writable_project_clause(current_user: User):
    """Projects the user can write to, as a SQL predicate.

    Shared rather than inlined at each call site because it restates the
    access rules get_project applies per project, and two copies of an
    access rule drift into two different answers about who can write.
    """
    return or_(
        Project.owner_account_id == current_user.account.id,
        and_(
            UserProjectAccess.user_id == current_user.id,
            or_(
                UserProjectAccess.role_id >= ROLE_IDS["write"],  # type: ignore
                # A role outranks access from GitHub
                and_(
                    UserProjectAccess.role_id.is_(None),  # type: ignore
                    UserProjectAccess.github_access.in_(["write", "admin"]),  # type: ignore
                ),
            ),
        ),
        Project.owner_account.has(  # type: ignore
            and_(
                Account.org_id.is_not(None),  # type: ignore
                select(UserOrgMembership)
                .where(
                    UserOrgMembership.user_id == current_user.id,
                    UserOrgMembership.org_id == Account.org_id,
                    # A plain org member only gets read on the org's
                    # projects; admins and owners get full access
                    UserOrgMembership.role_id >= ROLE_IDS["admin"],
                )
                .exists(),
            )
        ),
    )


def overleaf_links_from_ck_info(ck_info: dict) -> dict[str, str]:
    """Map synced folder to Overleaf project ID, as calkit.yaml declares it.

    Only the committed ``overleaf_sync`` block is read, not the private
    sync state, so this works on a calkit.yaml fetched on its own without
    the rest of the repo.
    """
    import calkit.overleaf

    declared: dict[str, str] = {}
    for path, info in (ck_info.get("overleaf_sync") or {}).items():
        if not isinstance(info, dict):
            continue
        project_id = info.get("project_id")
        if not project_id and info.get("url"):
            project_id = calkit.overleaf.project_id_from_url(info["url"])
        if project_id:
            declared[str(path)] = str(project_id)
    return declared


def store_overleaf_links(
    session: Session, project: Project, declared: dict[str, str]
) -> list[OverleafLink]:
    """Make the index for a project match ``declared`` exactly."""
    existing = {
        link.path: link
        for link in session.exec(
            select(OverleafLink).where(OverleafLink.project_id == project.id)
        ).all()
    }
    changed = False
    for path, overleaf_project_id in declared.items():
        link = existing.get(path)
        if link is None:
            session.add(
                OverleafLink(
                    project_id=project.id,
                    path=path,
                    overleaf_project_id=overleaf_project_id,
                )
            )
            changed = True
        elif link.overleaf_project_id != overleaf_project_id:
            link.overleaf_project_id = overleaf_project_id
            link.updated = utcnow()
            session.add(link)
            changed = True
    for path, link in existing.items():
        if path not in declared:
            session.delete(link)
            changed = True
    if changed:
        session.commit()
    return list(
        session.exec(
            select(OverleafLink).where(OverleafLink.project_id == project.id)
        ).all()
    )


def scan_overleaf_links(
    session: Session, project: Project, user: User
) -> list[OverleafLink]:
    """Read a project's Overleaf links from its calkit.yaml on GitHub.

    Fetching the one file through the GitHub API costs a single request,
    where cloning the repo to read the same file costs a clone. That is
    what makes it reasonable to walk a user's projects looking for the one
    that syncs with a given Overleaf project.

    The scan timestamp is recorded either way, so a project with no links,
    no calkit.yaml, or no readable repo isn't re-fetched on every lookup.
    """
    declared: dict[str, str] = {}
    if project.github_repo:
        try:
            token = app.users.get_github_token(session, user)
        except HTTPException:
            token = None
        if token is not None:
            try:
                ck_fpath = posixpath.join(project.path or "", "calkit.yaml")
                resp = requests.get(
                    f"https://api.github.com/repos/{project.github_repo}"
                    f"/contents/{ck_fpath}",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github.raw+json",
                    },
                    timeout=15,
                )
                if resp.status_code == 200:
                    declared = overleaf_links_from_ck_info(
                        _yaml_load(resp.text) or {}
                    )
            except Exception as e:
                logger.info(
                    f"Could not read calkit.yaml for {project.id}: {e}"
                )
    links = store_overleaf_links(session, project, declared)
    project.overleaf_scanned = utcnow()
    session.add(project)
    session.commit()
    return links


def record_overleaf_links(
    session: Session,
    project: Project,
    repo: git.Repo,
    ck_info: dict | None = None,
) -> list[OverleafLink]:
    """Index the project's Overleaf links so an Overleaf project ID can be
    resolved back to this project.

    The repo stays the source of truth, so this refreshes the index to match
    what calkit.yaml declares, dropping links that are no longer there.
    """
    import calkit.overleaf

    try:
        sync_info = calkit.overleaf.get_sync_info(
            wdir=get_project_dir(repo, project.path),
            ck_info=deepcopy(ck_info),
        )
    except Exception as e:
        logger.warning(f"Could not read Overleaf sync info: {e}")
        return []
    declared = {}
    for path, info in sync_info.items():
        overleaf_project_id = info.get("project_id")
        if overleaf_project_id:
            declared[path] = str(overleaf_project_id)
    links = store_overleaf_links(session, project, declared)
    # Reading the repo is the most authoritative look there is, so it also
    # satisfies the scan the lazy lookup would otherwise do
    project.overleaf_scanned = utcnow()
    session.add(project)
    session.commit()
    return links


# The artifact collections whose entries declare a path. Several aren't in
# CATEGORIES_PLURAL_TO_SINGULAR, which only covers the kinds that can be
# imported between projects, so they're listed explicitly.
_PATH_CATEGORIES = list(CATEGORIES_PLURAL_TO_SINGULAR) + [
    "documents",
    "presentations",
    "results",
    "tables",
]


def normalize_ck_info_paths(ck_info: dict[str, Any]) -> dict[str, Any]:
    """Normalize every artifact path declared in ``ck_info``, in place.

    See ``normalize_artifact_path``: a path written as ``./paper/main.pdf``
    means the same file as ``paper/main.pdf``, but only the latter matches a
    dvc.lock out or a Git tree entry, so declared paths have to be cleaned up
    before anything keys artifacts by path.

    Only safe for metadata that is read and never written back to
    calkit.yaml, since it rewrites the paths the user declared.
    """
    for category in _PATH_CATEGORIES:
        itemlist = ck_info.get(category)
        if not isinstance(itemlist, list):
            continue
        for item in itemlist:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("path"), str):
                item["path"] = normalize_artifact_path(item["path"])
            # References items carry their own files, by citation key, or
            # as a list of key and path, as Calkit wrote before
            files = item.get("files")
            if isinstance(files, dict):
                for key, path in files.items():
                    if isinstance(path, str):
                        files[key] = normalize_artifact_path(path)
            elif isinstance(files, list):
                for f in files:
                    if isinstance(f, dict) and isinstance(f.get("path"), str):
                        f["path"] = normalize_artifact_path(f["path"])
    # Showcase elements reference artifacts by path rather than declaring one
    showcase = ck_info.get("showcase")
    if isinstance(showcase, list):
        for element in showcase:
            if not isinstance(element, dict):
                continue
            for key in ("figure", "publication", "notebook"):
                if isinstance(element.get(key), str):
                    element[key] = normalize_artifact_path(element[key])
    return ck_info


def get_ck_info_and_dvc_outs_from_tree(
    project: Project,
    tree: RepoTree,
) -> CkInfoAndOuts:
    """Load calkit.yaml and expand dvc.lock outs once for a tree.

    Returns a CkInfoAndOuts (ck_info, dvc_lock_outs, zip_path_map, dvc_lock).
    zip_path_map maps workspace paths to their zip file path (e.g.
    {"data/mydir": ".calkit/zip/files/data/mydir.zip"}). dvc_lock is the raw
    parsed dvc.lock (with its top-level ``stages`` key), useful for resolving
    the stage that produces a path. Callers that read multiple paths from the
    same tree should call this once and pass the results to
    get_contents_from_tree to avoid redundant I/O.
    """
    owner_name = project.owner_account_name
    project_name = project.address
    # Read raw bytes first so we can key a cross-request cache on their
    # content hash. For the common case of repeated reads against the same
    # tree, this short-circuits the 8k-line dvc.lock YAML parse (~200ms) and
    # the DVC lock-outs expansion (~400ms for large lockfiles).
    t0 = time.perf_counter()
    ck_bytes = (
        tree.read_bytes("calkit.yaml") if tree.is_file("calkit.yaml") else b""
    )
    dvc_lock_bytes = (
        tree.read_bytes("dvc.lock") if tree.is_file("dvc.lock") else b""
    )
    dvc_yaml_bytes = (
        tree.read_bytes("dvc.yaml") if tree.is_file("dvc.yaml") else b""
    )
    zip_paths_json = ".calkit/zip/paths.json"
    zip_bytes = (
        tree.read_bytes(zip_paths_json)
        if tree.is_file(zip_paths_json)
        else b""
    )
    t_read = time.perf_counter() - t0
    h = hashlib.sha1()
    h.update(owner_name.encode())
    h.update(b"\0")
    h.update(project_name.encode())
    h.update(b"\0")
    h.update(hashlib.sha1(ck_bytes).digest())
    h.update(hashlib.sha1(dvc_lock_bytes).digest())
    h.update(hashlib.sha1(zip_bytes).digest())
    cache_key = h.hexdigest()
    now = time.monotonic()
    with _ck_dvc_cache_lock:
        cached = _ck_dvc_cache.get(cache_key)
        hit_value = None
        if cached is not None:
            cached_at, value = cached
            if now - cached_at <= _CK_DVC_CACHE_TTL_S:
                _ck_dvc_cache.move_to_end(cache_key)
                hit_value = value
            else:
                del _ck_dvc_cache[cache_key]
    if hit_value is not None:
        logger.info(
            f"ck/dvc cache hit for {owner_name}/{project_name} "
            f"(read {t_read * 1000:.0f}ms)"
        )
        return hit_value
    # Not in this process, which says nothing about whether it has been
    # worked out: there are several workers, and they all restart on a
    # deploy. Keyed by the bytes it was derived from, so any edit to them
    # invalidates it; object storage is the one input the key can't see.
    shared_key = cache.make_key("ck-dvc", cache_key)
    shared = cache.get_json(shared_key)
    if isinstance(shared, list) and len(shared) == 4:
        result = CkInfoAndOuts(*shared)
        with _ck_dvc_cache_lock:
            _ck_dvc_cache[cache_key] = (now, result)
            if len(_ck_dvc_cache) > _CK_DVC_CACHE_MAX:
                _ck_dvc_cache.popitem(last=False)
        logger.info(
            f"ck/dvc shared cache hit for {owner_name}/{project_name} "
            f"(read {t_read * 1000:.0f}ms)"
        )
        return result
    logger.info(
        f"ck/dvc cache miss for {owner_name}/{project_name} "
        f"(read {t_read * 1000:.0f}ms)"
    )
    t1 = time.perf_counter()
    try:
        ck_info = (_yaml_load(ck_bytes) or {}) if ck_bytes else {}
    except yaml.YAMLError as e:
        # Bad data in the user's repo, so show its files without metadata
        # rather than failing the whole page
        logger.warning(
            f"Failed to parse calkit.yaml for {owner_name}/{project_name}: {e}"
        )
        ck_info = {}
    # calkit.yaml can hold any YAML value, and only a mapping is usable
    if not isinstance(ck_info, dict):
        ck_info = {}
    normalize_ck_info_paths(ck_info)
    dvc_lock = (_yaml_load(dvc_lock_bytes) or {}) if dvc_lock_bytes else {}
    if dvc_yaml_bytes:
        try:
            dvc_lock = app.dvc.drop_stale_lock_stages(
                dvc_lock, _yaml_load(dvc_yaml_bytes) or {}
            )
        except Exception as e:
            logger.warning(f"Could not read dvc.yaml to prune the lock: {e}")
    t_parse = time.perf_counter() - t1
    logger.info(f"Parsed calkit.yaml and dvc.lock in {t_parse * 1000:.0f}ms")
    t2 = time.perf_counter()
    dvc_lock_outs = expand_dvc_lock_outs(
        dvc_lock,
        owner_name=owner_name,
        project_name=project_name,
        storage_locations=get_storage_locations_for_project(project),
    )
    t_expand = time.perf_counter() - t2
    logger.info(f"Expanded DVC lock outs in {t_expand * 1000:.0f}ms")
    zip_path_map: dict = {}
    if zip_bytes:
        try:
            zip_path_map = json.loads(zip_bytes) or {}
        except Exception:
            logger.warning("Failed to parse .calkit/zip/paths.json")
    result = CkInfoAndOuts(ck_info, dvc_lock_outs, zip_path_map, dvc_lock)
    with _ck_dvc_cache_lock:
        _ck_dvc_cache[cache_key] = (now, result)
        if len(_ck_dvc_cache) > _CK_DVC_CACHE_MAX:
            _ck_dvc_cache.popitem(last=False)
    # A directory whose .dir object isn't in storage yet expands to nothing,
    # and a push makes that wrong without changing the key, so it goes no
    # further than the in-process entry above, which ages out in minutes.
    missing_dir_outs = [
        out["path"]
        for stage in dvc_lock.get("stages", {}).values()
        for out in stage.get("outs", [])
        if str(out.get("md5", "")).endswith(".dir")
        and out["path"] not in dvc_lock_outs
    ]
    if missing_dir_outs:
        logger.warning(
            f"Not caching incomplete DVC outs for {owner_name}/"
            f"{project_name}; .dir objects missing from storage for: "
            f"{', '.join(sorted(missing_dir_outs))}"
        )
    else:
        cache.set_json(shared_key, list(result))
    return result


def get_contents_from_tree(
    project: Project,
    tree: RepoTree,
    path: str | None = None,
    ck_info: dict | None = None,
    dvc_lock_outs: dict | None = None,
    zip_path_map: dict | None = None,
    dvc_lock: dict | None = None,
    storage_locations: list[ProjectStorage] | None = None,
    *,
    current_user: User | None,
) -> ContentsItem:
    """Get a file or directory listing from a tree.

    DVC objects are looked up in ``storage_locations``, which default to the
    project's, looked up through the session it was loaded in. Callers on a
    worker thread must pass them.

    A file imported from another project has no content or URL unless
    ``current_user``, or anyone if it's None, can read that project.
    """
    owner_name = project.owner_account_name
    project_name = project.address
    # Prevent path traversal attacks
    if path is not None:
        if os.path.isabs(path):
            raise HTTPException(400, "Absolute paths are not allowed")
        if ".." in path.split(os.sep):
            raise HTTPException(400, "Path traversal is not allowed")
        # Callers can pass a path straight through from a link or an API
        # client, e.g. "./paper/main.pdf", but every key matched below is
        # clean. Normalizing to the repo root means the same as no path.
        path = normalize_artifact_path(path) or None
    # Reject unsafe symlinks
    if path is not None and tree.is_symlink(path):
        if not tree.is_safe_symlink(path):
            logger.warning(
                f"Unsafe symlink detected in {owner_name}/{project_name} "
                f"at {path}"
            )
            raise HTTPException(404)
    # Load calkit.yaml and dvc.lock outs if not pre-computed by the caller
    if ck_info is None or dvc_lock_outs is None or zip_path_map is None:
        ck_info, dvc_lock_outs, zip_path_map, dvc_lock = (
            get_ck_info_and_dvc_outs_from_tree(project, tree)
        )
    dvc_lock_out_dirs = [
        p for p, obj in dvc_lock_outs.items() if obj["type"] == "dir"
    ]
    ignore_paths = [".git", ".dvc/cache", ".dvc/tmp", ".dvc/config.local"]
    # Prefixes, not exact names: ".git" alone left ".git/config" readable.
    if path is not None and any(
        path == p or path.startswith(p + "/") for p in ignore_paths
    ):
        raise HTTPException(404)
    # Let's restructure as a dictionary keyed by path
    categories_with_path = [
        "figures",
        "publications",
        "datasets",
        "references",
        "notebooks",
        "results",
    ]
    kinds = CATEGORIES_PLURAL_TO_SINGULAR | {"results": "result"}
    ck_objects = {}
    for category, itemlist in ck_info.items():
        if category not in categories_with_path:
            continue
        if not isinstance(itemlist, list):
            logger.warning(
                f"{owner_name}/{project_name} {category} is not a list"
            )
            continue
        for item in itemlist:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            item = item | {"kind": kinds[category]}
            ck_objects[item["path"]] = item
            # Handle files inside references objects
            if category == "references":
                import calkit.references.values

                # Not named path, which is the path being listed
                files = calkit.references.values.get_reference_files(item)
                for key, file_path in files.items():
                    ck_objects[file_path] = dict(
                        kind="references item file",
                        references_path=item["path"],
                        path=file_path,
                        key=key,
                    )
    # Find any DVC outs for Calkit objects
    ck_outs = {}
    for p, obj in ck_objects.items():
        if p in dvc_lock_outs:
            ck_outs[p] = dvc_lock_outs[p]
        else:
            dvc_fp = p + ".dvc"
            if tree.is_file(dvc_fp):
                dvo = yaml.safe_load(tree.read_text(dvc_fp))["outs"][0]
                ck_outs[p] = dvo
            else:
                ck_outs[p] = None
    file_locks_by_path = {
        lock.path: ItemLock.model_validate(lock.model_dump())
        for lock in project.file_locks
    }
    # Build reverse map: zip_path -> workspace_path (for size lookup)
    zip_workspace_paths = set(zip_path_map.keys())
    # See if we're listing off a directory
    if path is None or tree.is_dir(path) or path in dvc_lock_out_dirs:
        logger.info(f"Getting contents of directory: {path}")
        dirname = "" if path is None else path
        contents = []
        if path not in dvc_lock_out_dirs:
            child_names = sorted(tree.listdir(path or None))
            paths = [os.path.join(dirname, n) for n in child_names]
        else:
            paths = []
        # Derive tracked paths from standalone .dvc pointer files (files
        # tracked with `dvc add`, not via a DVC pipeline stage in dvc.lock).
        dvc_pointer_outs: dict[str, dict] = {}
        for p in paths:
            if not p.endswith(".dvc"):
                continue
            # The DVC config directory is literally named ".dvc", which also
            # matches the suffix above. Skip directories so we only try to
            # read actual ".dvc" pointer files.
            if tree.is_dir(p):
                continue
            try:
                dvc_file_data = yaml.safe_load(tree.read_text(p))
                if not isinstance(dvc_file_data, dict):
                    continue
                outs = dvc_file_data.get("outs")
                out = outs[0] if isinstance(outs, list) and outs else {}
                out_path = out.get("path") if isinstance(out, dict) else None
                if isinstance(out_path, str) and out_path:
                    actual_path = os.path.normpath(
                        os.path.join(os.path.dirname(p), out_path)
                    )
                else:
                    actual_path = p[:-4]
                if not actual_path or actual_path in dvc_lock_outs:
                    continue
                dvc_pointer_outs[actual_path] = (
                    out if isinstance(out, dict) else {}
                )
            except Exception as e:
                logger.warning(f"Failed to read DVC pointer file {p}: {e}")
        dvc_paths = [
            p for p, obj in dvc_lock_outs.items() if obj["dirname"] == dirname
        ]
        all_paths = sorted(
            set(paths + dvc_paths + list(dvc_pointer_outs.keys()))
        )
        for p in all_paths:
            if p in ignore_paths:
                continue
            in_repo = tree.exists(p)
            # size and obj_type are set in each branch; pre-initialize for the
            # fallthrough `else` case where the path has no metadata source.
            size: int | None = None
            obj_type: str = "file"
            # Only DVC-tracked paths have one, and it must not carry over
            # from the previous path in the loop
            md5: str | None = None
            if in_repo:
                size = tree.size(p)
                obj_type = "file" if tree.is_file(p) else "dir"
                storage: str | None = "git"
            elif p in dvc_lock_outs:
                size = dvc_lock_outs[p].get("size")
                obj_type = dvc_lock_outs[p]["type"]
                md5 = dvc_lock_outs[p].get("md5")
                storage = "dvc"
            elif p in dvc_pointer_outs:
                dvc_out = dvc_pointer_outs[p]
                md5 = dvc_out.get("md5", "")
                size = dvc_out.get("size")
                obj_type = "dir" if md5.endswith(".dir") else "file"
                storage = "dvc"
            else:
                storage = None
            obj = dict(
                name=os.path.basename(p),
                path=p,
                size=size,
                in_repo=in_repo,
                lock=file_locks_by_path.get(p),
                type=obj_type,
                calkit_object=ck_objects.get(p),
                storage=storage,
                md5=md5,
            )
            contents.append(ContentsItem.model_validate(obj))
        for ck_path, ck_obj in ck_objects.items():
            if (
                os.path.dirname(ck_path) == dirname
                and ck_path not in all_paths
            ):
                dvc_out = ck_outs.get(ck_path) or {}
                contents.append(
                    ContentsItem.model_validate(
                        dict(
                            name=os.path.basename(ck_path),
                            path=ck_path,
                            in_repo=False,
                            size=dvc_out.get("size"),
                            type=(
                                "dir"
                                if dvc_out.get("md5", "").endswith(".dir")
                                else "file"
                            ),
                            calkit_object=ck_obj,
                            lock=file_locks_by_path.get(ck_path),
                            storage="dvc",
                        )
                    )
                )
        # Add virtual entries for dvc-zip mapped workspace paths
        existing_paths = {c.path for c in contents}
        for ws_path, zip_path in zip_path_map.items():
            if os.path.dirname(ws_path) != dirname:
                continue
            if ws_path in existing_paths:
                # Already present (e.g. unzipped in working tree); update storage
                for c in contents:
                    if c.path == ws_path:
                        c.storage = "dvc-zip"
                continue
            # Get size from the zip's .dvc pointer file
            size = None
            dvc_pointer = zip_path + ".dvc"
            if tree.is_file(dvc_pointer):
                try:
                    dvc_out = yaml.safe_load(tree.read_text(dvc_pointer))
                    size = dvc_out.get("outs", [{}])[0].get("size")
                except Exception:
                    pass
            contents.append(
                ContentsItem.model_validate(
                    dict(
                        name=os.path.basename(ws_path),
                        path=ws_path,
                        in_repo=False,
                        size=size,
                        type="dir",
                        calkit_object=ck_objects.get(ws_path),
                        lock=file_locks_by_path.get(ws_path),
                        storage="dvc-zip",
                    )
                )
            )
        contents.sort(key=lambda c: c.path)
        return ContentsItem(
            name=os.path.basename(dirname),
            path=dirname,
            type="dir",
            size=sum(c.size or 0 for c in contents),
            dir_items=contents,
            calkit_object=ck_objects.get(path),
            in_repo=tree.is_dir(dirname or None),
        )
    # We're looking for a file. Find the pipeline stage that produces it (if
    # any) so callers can link to it. dvc_lock is the raw dvc.lock (with its
    # per-stage outs), which resolves both exact outs and files inside a
    # directory output.
    producing_stage = find_stage_for_path(path, dvc_lock) if dvc_lock else None
    if tree.is_file(path):
        size = tree.size(path)
        url = None
        content = tree.read_bytes(path)
        if size > RETURN_CONTENT_SIZE_LIMIT:
            logger.info(f"{path} is greater than return size limit")
            md5 = hashlib.md5(content).hexdigest()
            # A cache of the Git file, so it's in the hub's own storage
            fs = get_object_fs()
            fp = make_data_fpath(
                owner_name=owner_name,
                project_name=project_name,
                idx=md5[:2],
                md5=md5[2:],
                folder=get_own_folder_name(project),
            )
            if not fs.isfile(fp):
                logger.info(f"Writing {path} to object storage")
                with fs.open(fp, "wb") as f:
                    f.write(content)
                if settings.ENVIRONMENT != "local":
                    remove_gcs_content_type(fp)
            url = get_object_url(fp, fname=os.path.basename(path), fs=fs)
            content = None
        return ContentsItem.model_validate(
            dict(
                path=path,
                name=os.path.basename(path),
                size=size,
                type="file",
                in_repo=True,
                content=(
                    base64.b64encode(content).decode()
                    if content is not None
                    else None
                ),
                calkit_object=ck_objects.get(path),
                lock=file_locks_by_path.get(path),
                url=url,
                storage="git",
                stage=producing_stage,
            )
        )
    elif path in zip_workspace_paths:
        # dvc-zip mapped directory. Must take precedence over the
        # ck_objects branch below, since a dvc-zip workspace path may
        # also be registered as a dataset/publication artifact and
        # should still be labeled with its dvc-zip storage.
        zip_path = zip_path_map[path]
        dvc_pointer = zip_path + ".dvc"
        size = None
        if tree.is_file(dvc_pointer):
            try:
                dvc_out_data = yaml.safe_load(tree.read_text(dvc_pointer))
                size = dvc_out_data.get("outs", [{}])[0].get("size")
            except Exception:
                pass
        return ContentsItem.model_validate(
            dict(
                path=path,
                name=os.path.basename(path),
                size=size,
                type="dir",
                in_repo=False,
                calkit_object=ck_objects.get(path),
                lock=file_locks_by_path.get(path),
                storage="dvc-zip",
                stage=producing_stage,
            )
        )
    elif path in ck_objects:
        logger.info(f"Looking in CK objects for {path}")
        dvc_out = ck_outs.get(path) or {}
        size = dvc_out.get("size")
        md5 = dvc_out.get("md5", "")
        dvc_fpath = dvc_out.get("path")
        dvc_type = "dir" if md5.endswith(".dir") else "file"
        content = None
        url = None
        if md5:
            found = find_out_object(
                project=project,
                dvc_out=dvc_out,
                storage_locations=storage_locations,
                current_user=current_user,
            )
            if found is not None:
                url = get_project_object_url(
                    found[0],
                    found[1],
                    fname=os.path.basename(dvc_fpath or path),
                )
            # No fs.exists(), since find_out_object only returns paths that exist
            if (
                size is not None
                and size <= RETURN_CONTENT_SIZE_LIMIT
                and found is not None
                and not path.endswith(".h5")
                and not path.endswith(".parquet")
            ):
                with found[0].fs.open(found[1], "rb") as f:
                    content = base64.b64encode(f.read()).decode()
        return ContentsItem.model_validate(
            dict(
                path=path,
                name=os.path.basename(path),
                size=size,
                type=dvc_type,
                in_repo=False,
                content=content,
                url=url,
                calkit_object=ck_objects[path],
                lock=file_locks_by_path.get(path),
                storage="dvc",
                stage=producing_stage,
            )
        )
    else:
        # Do we have a DVC file for this path?
        dvc_pointer = path + ".dvc"
        if path in dvc_lock_outs or tree.is_file(dvc_pointer):
            if tree.is_file(dvc_pointer):
                dvc_out = _yaml_load(tree.read_text(dvc_pointer))["outs"][0]
            else:
                dvc_out = dvc_lock_outs[path]
            md5 = dvc_out["md5"]
            found = find_out_object(
                project=project,
                dvc_out=dvc_out,
                storage_locations=storage_locations,
                current_user=current_user,
            )
            url = (
                get_project_object_url(
                    found[0], found[1], fname=os.path.basename(path)
                )
                if found is not None
                else None
            )
            size = dvc_out.get("size")
            dvc_type = "dir" if md5.endswith(".dir") else "file"
            # Read small files inline from object storage, mirroring the
            # Calkit-object branch above, so callers can use their content
            # without a second round trip through the presigned URL.
            # As above, the object is already known to exist, so no
            # fs.exists() guard.
            content = None
            if (
                size is not None
                and size <= RETURN_CONTENT_SIZE_LIMIT
                and found is not None
                and not path.endswith(".h5")
                and not path.endswith(".parquet")
            ):
                with found[0].fs.open(found[1], "rb") as f:
                    content = base64.b64encode(f.read()).decode()
            # TODO: If this is a directory, list dir_items
            return ContentsItem.model_validate(
                dict(
                    path=path,
                    name=os.path.basename(path),
                    size=size,
                    type=dvc_type,
                    in_repo=False,
                    content=content,
                    url=url,
                    lock=file_locks_by_path.get(path),
                    storage="dvc",
                    stage=producing_stage,
                )
            )
        raise HTTPException(404)


def get_ck_info_for_ref(
    project: Project,
    repo: git.Repo,
    ref: str | None = None,
) -> dict:
    """Return Calkit metadata for the requested ref, if provided.

    Always returns a dict; an empty one when calkit.yaml doesn't exist at
    the ref or doesn't hold a mapping. Declared artifact paths come back
    normalized in place (see ``normalize_ck_info_paths``), so what comes
    back must never be written to calkit.yaml.

    Hence it always parses read-only: round-tripping a large calkit.yaml
    costs a quarter of a second, and only a faithful rewrite needs that.
    Callers that do write it back use ``get_ck_info_from_repo``.
    """
    if ref is None:
        return normalize_ck_info_paths(
            get_ck_info_from_repo(repo=repo, read_only=True, path=project.path)
        )
    try:
        ck_item = get_contents_from_repo(
            project=project,
            repo=repo,
            path="calkit.yaml",
            ref=ref,
            # Always in Git, so never imported from a project to check
            current_user=None,
        )
    except HTTPException as e:
        if e.status_code == 404:
            return {}
        raise
    if ck_item.content is None:
        return {}
    ck_info = yaml.safe_load(base64.b64decode(ck_item.content))
    # calkit.yaml can hold any YAML value (empty, a list, a string); only a
    # mapping is usable project metadata
    if not isinstance(ck_info, dict):
        return {}
    return normalize_ck_info_paths(ck_info)


def get_dvc_pipeline_for_ref(
    repo: git.Repo,
    ref: str | None = None,
    path: str | None = None,
) -> dict:
    """Return the parsed dvc.yaml for the requested ref, if provided.

    ``get_dvc_pipeline_from_repo`` reads the live working tree, which always
    reflects the default branch (``get_repo`` only fetches a ref, it does
    not check it out), so it must not be used for ref-scoped reads.
    """
    if ref is None:
        return get_dvc_pipeline_from_repo(repo, read_only=True, path=path)
    tree = get_repo_tree_for_ref(repo, ref, path=path)
    if not tree.is_file("dvc.yaml"):
        return {}
    # Read-only, so the fast loader rather than the round-trip parser
    return load_yaml_fast(tree.read_text("dvc.yaml")) or {}


def get_figure_from_repo(
    project: Project,
    repo: git.Repo,
    path: str,
    ref: str | None = None,
    *,
    current_user: User | None,
) -> Figure:
    ck_info = get_ck_info_for_ref(project=project, repo=repo, ref=ref)
    figures = ck_info.get("figures", [])
    # Get the figure content (will be base64-encoded)
    for fig in figures:
        if fig.get("path") == path:
            item = get_contents_from_repo(
                project=project,
                repo=repo,
                path=fig["path"],
                ref=ref,
                current_user=current_user,
            )
            fig["content"] = item.content
            fig["url"] = item.url
            fig["storage"] = item.storage
            return Figure.model_validate(fig)
    raise HTTPException(404, "Figure not found")


def get_publication_from_repo(
    project: Project,
    repo: git.Repo,
    path: str,
    ref: str | None = None,
    *,
    current_user: User | None,
) -> Publication:
    ck_info = get_ck_info_for_ref(project=project, repo=repo, ref=ref)
    publications = ck_info.get("publications", [])
    # Get the figure content (will be base64-encoded)
    for pub in publications:
        if isinstance(pub, dict) and pub.get("path") == path:
            item = get_contents_from_repo(
                project=project,
                repo=repo,
                path=pub["path"],
                ref=ref,
                current_user=current_user,
            )
            pub["content"] = item.content
            pub["storage"] = item.storage
            # Prioritize URL defined in the publication itself
            if "url" not in pub:
                pub["url"] = item.url
            if pub.get("stage"):
                pub["calkit_stage"] = (
                    (ck_info.get("pipeline") or {})
                    .get("stages", {})
                    .get(pub["stage"])
                )
            return Publication.model_validate(pub)
    raise HTTPException(404, "Publication not found")


def item_is_marimo_notebook(path: str, item: ContentsItem) -> bool:
    """Whether a fetched notebook's contents are a marimo notebook.

    Decided from bytes we already have rather than by reading anything
    extra, so this costs nothing for the ``.ipynb`` case and never turns a
    listing into a scan of the repo.
    """
    if not path.endswith(".py") or not item.content:
        return False
    try:
        head = base64.b64decode(item.content)[:MARIMO_DETECT_N_BYTES]
    except Exception:
        return False
    return bool(is_marimo_notebook(head.decode("utf-8", errors="replace")))


def notebooks_from_ck_info(ck_info: dict[str, Any]) -> list[dict[str, Any]]:
    """Every notebook calkit.yaml knows about.

    That's the ``notebooks`` list plus any notebook a pipeline stage runs,
    which belongs to the project whether or not it was declared separately.
    The stage half is also the only way a marimo notebook is ever found: it
    is a ``.py`` file, so scanning for the ``.ipynb`` extension can't turn
    one up, and making people declare it twice would be a trap.
    """
    notebooks = ck_info.get("notebooks") or []
    if not isinstance(notebooks, list):
        return []
    notebooks = [
        nb for nb in notebooks if isinstance(nb, dict) and nb.get("path")
    ]
    known_paths = {nb["path"] for nb in notebooks}
    stages = (ck_info.get("pipeline") or {}).get("stages", {}) or {}
    for stage in stages.values():
        if not isinstance(stage, dict):
            continue
        nb_path = stage.get("notebook_path")
        if isinstance(nb_path, str) and nb_path and nb_path not in known_paths:
            notebooks.append({"path": nb_path})
            known_paths.add(nb_path)
    return notebooks


def find_notebook_paths_in_tree(tree: RepoTree) -> list[str]:
    """Every ``.ipynb`` file in a tree, outside hidden directories.

    Walks the tree rather than the checkout, so an undeclared notebook is
    listed for the ref that was asked for. The working directory is
    whatever branch the cached clone happens to sit on, which is only
    coincidentally the one being browsed.
    """
    found: list[str] = []

    def walk(dirname: str) -> None:
        for name in sorted(tree.listdir(dirname or None)):
            # Skips .git, .dvc, .venv and .ipynb_checkpoints in one rule
            if name.startswith("."):
                continue
            path = posixpath.join(dirname, name) if dirname else name
            # A symlinked directory can point back up the tree, and a walk
            # that follows one never finishes
            if tree.is_symlink(path):
                continue
            if tree.is_dir(path):
                walk(path)
            elif name.endswith(".ipynb"):
                found.append(path)

    walk("")
    return found


def get_quarto_notebook_path(stage: dict[str, Any]) -> str | None:
    """The project-relative path of the notebook a Quarto stage renders, if
    its target is one.
    """
    target_path = stage.get("target_path")
    if (
        stage.get("kind") != "quarto"
        or not isinstance(target_path, str)
        or not target_path.endswith(".ipynb")
    ):
        return None
    return posixpath.normpath(
        posixpath.join(stage.get("wdir") or "", target_path)
    )


def get_notebook_html_paths(
    notebook: dict[str, Any], ck_info: dict[str, Any]
) -> list[str]:
    """Where a notebook's HTML rendering may be, best first.

    A notebook Quarto renders is shown as its stage renders it, e.g., with
    its title and cross-references, in the HTML its stage outputs, or else
    the page Quarto writes beside it; otherwise, where a notebook stage writes
    its executed copy.
    """
    paths = []
    stages = (ck_info.get("pipeline") or {}).get("stages", {}) or {}
    stage = stages.get(notebook.get("stage") or "")
    if isinstance(stage, dict) and get_quarto_notebook_path(stage):
        wdir = stage.get("wdir") or ""
        for out in stage.get("outputs") or []:
            out_path = out.get("path") if isinstance(out, dict) else out
            if isinstance(out_path, str) and out_path.endswith(".html"):
                paths.append(
                    posixpath.normpath(posixpath.join(wdir, out_path))
                )
        paths.append(notebook["path"].removesuffix(".ipynb") + ".html")
    paths.append(
        get_executed_notebook_path(notebook_path=notebook["path"], to="html")
    )
    return list(dict.fromkeys(paths))


def link_notebook_to_stage_and_app(
    notebook: dict[str, Any], ck_info: dict[str, Any]
) -> None:
    """Attach to a notebook the stage that runs it, and the app that stage
    builds, if there is one.

    Any stage kind counts: naming the notebook in ``notebook_path`` is what
    ties a stage to it, so a marimo stage runs one just as a
    jupyter-notebook stage does, and a Quarto stage renders one it targets.
    Shared with the notebooks listing so the two can't disagree about which
    stage a notebook belongs to.
    """
    if not notebook.get("stage"):
        stages = (ck_info.get("pipeline") or {}).get("stages", {}) or {}
        for stage_name, stage in stages.items():
            if not isinstance(stage, dict):
                continue
            if stage.get("notebook_path") == notebook.get(
                "path"
            ) or get_quarto_notebook_path(stage) == notebook.get("path"):
                notebook["stage"] = stage_name
                break
    # An app records the stage that builds it, so a notebook whose stage
    # builds an app can point at it
    apps_info = ck_info.get("apps")
    if notebook.get("stage") and isinstance(apps_info, dict):
        for app_name, app_info in apps_info.items():
            if (
                isinstance(app_info, dict)
                and app_info.get("stage") == notebook["stage"]
            ):
                notebook["app"] = app_name
                break


def get_notebook_from_repo(
    project: Project,
    repo: git.Repo,
    path: str,
    ref: str | None = None,
    *,
    current_user: User | None,
) -> Notebook:
    """Get a notebook from a project's repo, fetching its HTML export if it
    exists.
    """
    ck_info = get_ck_info_for_ref(project=project, repo=repo, ref=ref)
    notebooks = ck_info.get("notebooks", [])
    notebook = None
    for nb in notebooks:
        if nb.get("path") == path:
            notebook = nb
            break
    # Notebooks don't need to be declared in the ``notebooks`` list, e.g., one
    # defined as a jupyter-notebook pipeline stage, so fall back to the path
    # itself and let fetching its contents below decide whether it exists
    if notebook is None:
        notebook = {"path": path}
    link_notebook_to_stage_and_app(notebook, ck_info)
    item = get_contents_from_repo(
        project=project,
        repo=repo,
        path=path,
        ref=ref,
        current_user=current_user,
    )
    # A marimo notebook is a Python module, and running it produces an app
    # rather than an executed copy of itself, so there's no HTML export to
    # look for and its source is what there is to show
    if item_is_marimo_notebook(path, item):
        notebook["output_format"] = "source"
    else:
        # If the notebook has HTML output, return that
        for html_path in get_notebook_html_paths(notebook, ck_info):
            try:
                item = get_contents_from_repo(
                    project=project,
                    repo=repo,
                    path=html_path,
                    ref=ref,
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
    # Default to the raw notebook if no HTML version was found
    if not notebook.get("output_format") and item.content and not item.url:
        notebook["output_format"] = "notebook"
    return Notebook.model_validate(notebook)


def get_project_google_client(
    session: Session, project: Project, file_id: str, user: User | None
) -> calkit.google.Client:
    """A Google client that reaches a file linked to a project, through the
    Google account of whoever linked it, or, if nobody has, the user's own.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise HTTPException(422, "Not a Google file ID")
    link = session.get(ProjectGoogleFile, (project.id, file_id))
    if link is None:
        if user is None:
            raise HTTPException(404, "That file isn't linked to the project")
        return app.users.get_google_client(session=session, user=user)
    # Someone who left the project isn't a way into their Google account
    if all(
        u.id != link.user_id
        for u, _ in get_project_user_levels(session=session, project=project)
    ):
        raise HTTPException(
            403,
            "The project reached this file through the Google account of "
            "whoever linked it, who isn't in the project anymore. Someone "
            "else can link the file with theirs.",
        )
    try:
        return app.users.get_google_client(session=session, user=link.user)
    except HTTPException:
        raise HTTPException(
            403,
            "The project reaches this file through the Google account of "
            "whoever linked it, which isn't connected to Calkit anymore. "
            "They can connect it again, or someone else can link the file "
            "with theirs.",
        )


def get_project_user_levels(
    session: Session, project: Project
) -> list[tuple[User, str]]:
    """Everyone with access to a project, with their level, e.g., 'read' or
    'write': its owner, its org's members, and those granted access in
    Calkit or on GitHub.

    On a public project, GitHub gives anyone 'read', so that isn't counted.
    """
    # A subproject in its superproject's repo has the same users, but a
    # submodule is a repo of its own, which GitHub decides access to
    if project.superproject_id is not None and project.path is not None:
        return get_project_user_levels(session=session, project=project.root)
    levels: dict[uuid.UUID, tuple[User, str]] = {}
    owner = project.owner
    if isinstance(owner, User):
        levels[owner.id] = (owner, "owner")
    elif isinstance(owner, Org):
        # As get_project gives them access
        for membership in owner.user_memberships:
            levels[membership.user_id] = (
                membership.user,
                "owner"
                if membership.role_name in ["admin", "owner"]
                else "read",
            )
    accesses = session.exec(
        select(UserProjectAccess).where(
            UserProjectAccess.project_id == project.id
        )
    ).all()
    for access in accesses:
        if access.role_id is not None:
            level = access.role_name
        elif access.github_access in ROLE_IDS and not (
            project.is_public and access.github_access == "read"
        ):
            level = access.github_access
        else:
            continue
        user = session.get(User, access.user_id)
        if user is not None and (
            user.id not in levels
            or ROLE_IDS[str(level)] > ROLE_IDS[levels[user.id][1]]
        ):
            levels[user.id] = (user, str(level))
    return list(levels.values())


def user_is_member(
    session: Session, project: Project, user: User | None
) -> bool:
    """Whether a user who's been checked by ``get_project`` has access to a
    project for more than it being public or having been sent a link to it.
    """
    if user is None:
        return False
    if project.current_user_can_write:
        return True
    # As in get_project_user_levels, but without fetching everyone, since this
    # is checked each time a project is opened
    org_ids = {m.org_id for m in user.org_memberships}
    for p in {p.id: p for p in (project, project.root)}.values():
        if p.owner_account.user_id == user.id or (
            p.owner_account.org_id is not None
            and p.owner_account.org_id in org_ids
        ):
            return True
        access = session.get(UserProjectAccess, (user.id, p.id))
        if access is not None and (
            access.role_id is not None
            or (
                access.github_access in ROLE_IDS
                and not (p.is_public and access.github_access == "read")
            )
        ):
            return True
    return False


def get_google_email(session: Session, user: User) -> str | None:
    """The email of the Google account a user is shared files with: the
    one they signed in with, or otherwise their verified Calkit email.
    """
    credential = app.users.get_external_credential(
        session=session, user=user, provider="google"
    )
    if credential is not None and credential.provider_account_id:
        return credential.provider_account_id
    return user.email if user.email_verified else None


def share_project_google_files(
    session: Session,
    project: Project,
    user_ids: list[uuid.UUID] | None = None,
    file_ids: list[str] | None = None,
) -> None:
    """Let a project's users, or only those in ``user_ids``, reach the
    Google files linked to it, or only those in ``file_ids``, through the
    account of whoever linked each: readers can view them, and the rest
    edit them.

    Files linked to its subprojects in the same repo are shared too, since
    they have the same users. Access given is recorded, so it can be taken
    back when they leave, and access they already had is left alone.
    Failures are logged rather than raised, since a file someone can't
    share, e.g., one shared with them, shouldn't stop anything else.
    """
    if project.superproject_id is not None and project.path is None:
        projects = [project]
    else:
        projects = get_repo_projects(session, project.git_repo_url)
    links = session.exec(
        select(ProjectGoogleFile).where(
            col(ProjectGoogleFile.project_id).in_([p.id for p in projects])
        )
    ).all()
    users = [
        (u, level)
        for u, level in get_project_user_levels(
            session=session, project=project
        )
        if user_ids is None or u.id in user_ids
    ]
    for link in links:
        if file_ids is not None and link.file_id not in file_ids:
            continue
        others = [(u, level) for u, level in users if u.id != link.user_id]
        if not others:
            continue
        try:
            client = app.users.get_google_client(
                session=session, user=link.user
            )
        except HTTPException as e:
            logger.warning(f"Can't share Google file {link.file_id}: {e}")
            continue
        for user, level in others:
            email = get_google_email(session=session, user=user)
            if email is None:
                logger.warning(
                    f"Not sharing Google file {link.file_id} with "
                    f"{user.email}, which isn't verified"
                )
                continue
            role = "reader" if level == "read" else "writer"
            try:
                permission = client.get_permission(link.file_id, email)
                if permission is None:
                    permission_id = client.share_file(
                        link.file_id, email, role=role
                    )
                else:
                    permission_id = permission["id"]
                    # Access they had already isn't Calkit's to change
                    if (
                        session.exec(
                            select(ProjectGoogleFileGrant)
                            .where(
                                ProjectGoogleFileGrant.file_id == link.file_id
                            )
                            .where(
                                ProjectGoogleFileGrant.permission_id
                                == permission_id
                            )
                        ).first()
                        is None
                    ):
                        continue
                    # The most any project it's linked to gives them
                    if role == "reader" and any(
                        level != "read"
                        for other in session.exec(
                            select(ProjectGoogleFile)
                            .where(ProjectGoogleFile.file_id == link.file_id)
                            .where(
                                ProjectGoogleFile.project_id != link.project_id
                            )
                        ).all()
                        for u, level in get_project_user_levels(
                            session=session, project=other.project
                        )
                        if u.id == user.id
                    ):
                        role = "writer"
                    if permission["role"] in ("reader", "writer") and (
                        permission["role"] != role
                    ):
                        client.set_permission_role(
                            link.file_id, permission_id, role
                        )
            except calkit.google.GoogleError as e:
                logger.warning(
                    f"Failed to share Google file {link.file_id} with "
                    f"{user.email}: {e}"
                )
                continue
            if (
                session.get(
                    ProjectGoogleFileGrant,
                    (link.project_id, link.file_id, user.id),
                )
                is None
            ):
                session.add(
                    ProjectGoogleFileGrant(
                        project_id=link.project_id,
                        file_id=link.file_id,
                        user_id=user.id,
                        permission_id=permission_id,
                    )
                )
            # Recorded as it goes, so a failure later can't lose it
            session.commit()


def unlink_google_files(
    session: Session, links: list[ProjectGoogleFile]
) -> list[str]:
    """Take back the access Calkit gave to Google files for the projects
    they're linked to, e.g., before deleting a project, and delete the
    links, returning the IDs of files it failed for.

    Access another link to the same file still gives is kept.
    """
    failed = []
    removing = {(link.project_id, link.file_id) for link in links}
    for link in links:
        others = [
            other
            for other in session.exec(
                select(ProjectGoogleFile).where(
                    ProjectGoogleFile.file_id == link.file_id
                )
            ).all()
            if (other.project_id, other.file_id) not in removing
        ]
        kept_permission_ids = {
            g.permission_id for other in others for g in other.grants
        }
        try:
            client = app.users.get_google_client(
                session=session, user=link.user
            )
            for grant in link.grants:
                if grant.permission_id not in kept_permission_ids:
                    client.unshare_file(link.file_id, grant.permission_id)
            if link.made_public and not any(
                o.made_public and o.project.is_public for o in others
            ):
                client.unshare_file(link.file_id)
        except (HTTPException, calkit.google.GoogleError) as e:
            logger.warning(
                f"Failed to stop sharing Google file {link.file_id}: {e}"
            )
            failed.append(link.file_id)
        session.delete(link)
    session.commit()
    return failed


def revoke_google_file_grants(
    session: Session, user: User, everywhere: bool = False
) -> list[str]:
    """Take back the access to Google files that Calkit gave a user for
    projects they can't reach anymore, or, with ``everywhere``, e.g., when
    their account is deleted, for every project, unless another project
    still gives it, and unlink the files the projects reached through their
    Google account, returning the IDs of files it failed for.

    A grant it fails to take back is kept, so it can be tried again.
    """

    def left(project: Project) -> bool:
        return everywhere or all(
            u.id != user.id
            for u, _ in get_project_user_levels(
                session=session, project=project
            )
        )

    failed = []
    grants = session.exec(
        select(ProjectGoogleFileGrant).where(
            ProjectGoogleFileGrant.user_id == user.id
        )
    ).all()
    gone = [g for g in grants if left(g.file.project)]
    for grant in gone:
        file = grant.file
        # The same access, given for another project they're still in
        if any(
            g not in gone
            and g.file_id == grant.file_id
            and g.permission_id == grant.permission_id
            for g in grants
        ):
            session.delete(grant)
            continue
        try:
            client = app.users.get_google_client(
                session=session, user=file.user
            )
            client.unshare_file(grant.file_id, grant.permission_id)
        except (HTTPException, calkit.google.GoogleError) as e:
            logger.warning(
                f"Failed to stop sharing Google file {grant.file_id} with "
                f"{user.email}: {e}"
            )
            failed.append(grant.file_id)
            continue
        session.delete(grant)
    session.commit()
    linked = session.exec(
        select(ProjectGoogleFile).where(ProjectGoogleFile.user_id == user.id)
    ).all()
    failed += unlink_google_files(
        session=session, links=[link for link in linked if left(link.project)]
    )
    return failed


def set_project_google_files_public(
    session: Session, projects: list[Project], is_public: bool
) -> list[str]:
    """Let anyone with its link view each Google file linked to projects,
    or stop that, returning the IDs of files it failed for.

    Only sharing Calkit set is stopped, so a file that was public already
    stays public.
    """
    links = session.exec(
        select(ProjectGoogleFile).where(
            col(ProjectGoogleFile.project_id).in_([p.id for p in projects])
        )
    ).all()
    failed = []
    for link in links:
        if not is_public and not link.made_public:
            continue
        try:
            client = app.users.get_google_client(
                session=session, user=link.user
            )
            if is_public:
                if client.get_permission(link.file_id) is None:
                    client.share_file(link.file_id)
                    link.made_public = True
            # Another public project may still show it
            elif not session.exec(
                select(ProjectGoogleFile)
                .join(Project)
                .where(ProjectGoogleFile.file_id == link.file_id)
                .where(ProjectGoogleFile.made_public)
                .where(
                    col(ProjectGoogleFile.project_id).not_in(
                        [p.id for p in projects]
                    )
                )
                .where(Project.is_public)
            ).first():
                client.unshare_file(link.file_id)
                link.made_public = False
            else:
                link.made_public = False
        except (HTTPException, calkit.google.GoogleError) as e:
            logger.warning(
                f"Failed to change who can view Google file {link.file_id}: "
                f"{e}"
            )
            failed.append(link.file_id)
        session.add(link)
    session.commit()
    return failed


def get_google_file_projects(
    session: Session, file_id: str, user: User
) -> list[Project]:
    """The projects a Google file is linked to that the user can read,
    newest link first.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise HTTPException(422, "Not a Google file ID")
    return list(
        session.exec(
            select(Project)
            .distinct()
            .join(ProjectGoogleFile)
            .join(Project.user_access_records, isouter=True)  # type: ignore
            .where(ProjectGoogleFile.file_id == file_id)
            .where(readable_project_clause(user))
            .order_by(sqlalchemy.desc(Project.created))  # type: ignore
        ).all()
    )


def link_project_google_file(
    session: Session, project: Project, file_id: str, user: User
) -> None:
    """Record that a project reaches a Google file through ``user``'s
    Google account, unless it already reaches it through someone else's
    that's still connected, and share it with the project's users.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise HTTPException(422, "Not a Google file ID")
    link = session.get(ProjectGoogleFile, (project.id, file_id))
    if link is None:
        session.add(
            ProjectGoogleFile(
                project_id=project.id, file_id=file_id, user_id=user.id
            )
        )
    elif link.user_id != user.id:
        try:
            app.users.get_google_client(session=session, user=link.user)
        except HTTPException:
            link.user_id = user.id
            session.add(link)
    session.commit()
    share_project_google_files(
        session=session, project=project, file_ids=[file_id]
    )
