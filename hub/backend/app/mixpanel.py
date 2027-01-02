"""Functionality for working with Mixpanel."""

import json
import time
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import requests
from mixpanel import BufferedConsumer, Mixpanel

from app import cache
from app.config import settings
from app.core import logger
from app.models import Project, User

mp = Mixpanel(settings.MIXPANEL_TOKEN)


# Frontend events that fire without input, for events from before the
# frontend sent ``interacted`` with every event
AUTOMATIC_EVENTS = {"404 (front end)", "Session auto-logout"}


class Usage(NamedTuple):
    # By distinct ID: when last seen and last engaged, as Unix times (0 if
    # never), and whether the ID is an account's rather than a device's
    people: dict[str, tuple[float, float, bool]]
    # Anonymous visitors' human page views, as (UTC day, visitor ID, owner
    # name, project name, latest time), one per page owner and project
    visits: list[tuple[str, str, str, str, float]]
    # CLI users who share usage, by their install's ID, since it isn't
    # linked to an account: when the CLI was last used there, as a Unix
    # time, going by the day used rather than when sent
    cli_users: dict[str, float] = {}


def get_usage(days: int = 30) -> Usage | None:
    """Who used the hub in the last ``days`` days, from Mixpanel.

    People are everyone who accepted analytics, keyed by distinct ID. A
    device looks like a person on a day it sent two or more events, at least
    one after input: bots that rotate their user agent or address get a
    fresh device for each request, and a page left open sends no input. A device's events from before signing in are folded
    into the account when a later event links the two. Read from the raw
    event export, since the Query API can't count unique people across all
    events without a saved report. Anonymous page views are kept apart as
    visits, since their IDs change daily, and only those the hub judged
    human count. Events from automated browsers are left out. What
    Calkit's clients share, e.g., the CLI, isn't use of the hub, so the
    CLI's is kept apart by install. None when reading isn't configured or
    fails.
    """
    username = settings.MIXPANEL_SERVICE_ACCOUNT_USERNAME
    secret = settings.MIXPANEL_SERVICE_ACCOUNT_SECRET
    if not (username and secret and settings.MIXPANEL_PROJECT_ID):
        return None
    # Cached since the export allows 60 requests an hour
    key = cache.make_key("mixpanel", "usage", str(days))
    cached = cache.get_json(key)
    if cached is not None:
        return Usage(
            people={
                k: (v[0], v[1], v[2]) for k, v in cached["people"].items()
            },
            visits=[(v[0], v[1], v[2], v[3], v[4]) for v in cached["visits"]],
            # Not in one cached before these were counted
            cli_users=cached.get("cli_users") or {},
        )
    since = time.time() - days * 86400
    # Export dates are UTC for projects created since 2023
    today = datetime.now(UTC).date()
    last_seen: dict[str, float] = {}
    accounts: set[str] = set()
    # Event count, whether any followed input, and the latest, by ID and day
    days_seen: dict[tuple[str, str], tuple[int, bool, float]] = {}
    device_accounts: dict[str, str] = {}
    visits: dict[tuple[str, str, str, str], float] = {}
    cli_users: dict[str, float] = {}
    try:
        resp = requests.get(
            f"https://{settings.MIXPANEL_EXPORT_HOST}/api/2.0/export",
            params={
                "project_id": settings.MIXPANEL_PROJECT_ID,
                "from_date": (today - timedelta(days=days)).isoformat(),
                "to_date": today.isoformat(),
            },
            auth=(username, secret),
            timeout=10,
            stream=True,
        )
        if not resp.ok:
            # The body says why, e.g., a permission the account lacks
            raise RuntimeError(
                f"export returned {resp.status_code}: {resp.text[:500]}"
            )
        for line in resp.iter_lines():
            if not line:
                continue
            event = json.loads(line)
            props = event.get("properties", {})
            t = props.get("time", 0)
            if t < since:
                continue
            day = datetime.fromtimestamp(t, UTC).date().isoformat()
            if props.get("anonymous"):
                if props.get("human") is True:
                    visit = (
                        day,
                        str(props.get("distinct_id") or ""),
                        str(props.get("owner_name") or ""),
                        str(props.get("project_name") or ""),
                    )
                    visits[visit] = max(t, visits.get(visit, 0.0))
                continue
            # Installs of Calkit's clients aren't people using the hub,
            # and the CLI's are counted apart, by the day it was used,
            # since what it shares can be sent days later
            client = props.get("client")
            if client == "cli":
                used = t
                try:
                    used_day = datetime.fromisoformat(str(props.get("day")))
                    used = min(
                        t, used_day.replace(tzinfo=UTC).timestamp() + 86399
                    )
                except ValueError:
                    pass
                install_id = str(props.get("distinct_id") or "")
                cli_users[install_id] = max(
                    used, cli_users.get(install_id, 0.0)
                )
            if props.get("bot") or props.get("webdriver") or client:
                continue
            user_id = props.get("$user_id")
            distinct_id = str(props.get("distinct_id") or "")
            device_id = props.get("$device_id")
            if user_id and device_id:
                device_accounts[f"$device:{device_id}"] = str(user_id)
            person = str(user_id or distinct_id)
            if not person:
                continue
            # The browser SDK prefixes IDs that aren't signed in
            if user_id or not distinct_id.startswith("$device:"):
                accounts.add(person)
            last_seen[person] = max(t, last_seen.get(person, 0.0))
            # The frontend sends whether there was input yet with every
            # event; older custom events mostly came from clicks
            name = str(event.get("event", ""))
            if "interacted" in props:
                had_input = props["interacted"] is True
            else:
                had_input = not name.startswith("$") and (
                    name not in AUTOMATIC_EVENTS
                )
            n, any_input, latest = days_seen.get(
                (person, day), (0, False, 0.0)
            )
            days_seen[(person, day)] = (
                n + 1,
                any_input or had_input,
                max(latest, t),
            )
    except Exception as e:
        # Usage numbers aren't worth failing a response over
        logger.warning(f"Could not read events from Mixpanel: {e}")
        return None
    # Fold devices into the accounts they signed in as
    for device, account in device_accounts.items():
        if device in last_seen and device not in accounts:
            t = last_seen.pop(device)
            last_seen[account] = max(t, last_seen.get(account, 0.0))
    last_engaged: dict[str, float] = {}
    for (person, _), (n, any_input, latest) in days_seen.items():
        if n >= 2 and any_input and person in last_seen:
            last_engaged[person] = max(latest, last_engaged.get(person, 0.0))
    usage = Usage(
        people={
            person: (t, last_engaged.get(person, 0.0), person in accounts)
            for person, t in last_seen.items()
        },
        visits=[(*visit, t) for visit, t in visits.items()],
        cli_users=cli_users,
    )
    cache.set_json(key, usage._asdict(), ttl=3600)
    return usage


def track(
    user: User | None,
    event_name: str,
    add_event_info: dict | None = None,
    meta: dict | None = None,
):
    # Users who haven't answered the consent question are treated as having
    # said no, the same as in the browser, as is someone with no account,
    # e.g., who was sent a link
    if user is None or user.analytics_consent is not True:
        return
    return mp.track(
        str(user.id),
        event_name=event_name,
        properties=add_event_info,
        meta=meta,
    )


def track_anonymous_pageview(
    visitor_id: str,
    path: str,
    bot: bool,
    interacted: bool,
    dwell_ms: int = 0,
    owner_name: str | None = None,
    project_name: str | None = None,
) -> None:
    """A page view from a visitor who hasn't opted in.

    ``visitor_id`` is a per-day hash computed by the caller, so views from one
    visitor group for the day without being linkable across days, and nothing
    is ever stored on the visitor's device. ``interacted`` says whether any
    real input happened, which is what tells a person apart from a
    browser-driving bot that reports no such signal. ``owner_name`` and
    ``project_name`` name the page for project views, which is what lets
    interest in a project be seen.
    """
    properties: dict[str, object] = {
        "path": path,
        "bot": bot,
        "interacted": interacted,
        "human": not bot and interacted,
        "dwell_ms": dwell_ms,
        "anonymous": True,
        # Tells Mixpanel not to geolocate or store the request's IP
        "$ip": "0",
    }
    if owner_name is not None:
        properties["owner_name"] = owner_name
    if project_name is not None:
        properties["project_name"] = project_name
    mp.track(
        visitor_id,
        event_name="$mp_web_page_view",
        properties=properties,
    )


def track_download(
    distinct_id: str,
    anonymous: bool,
    owner_name: str,
    project_name: str,
    path: str | None,
    commit_sha: str | None,
    storage: str | None,
    bot: bool,
) -> None:
    """A file downloaded through a project's download link.

    ``distinct_id`` is the account of someone who allows usage information,
    or, with ``anonymous``, the same per-day hash a page view gets.
    ``path`` is only given for a public project's file.
    """
    properties: dict[str, object] = {
        "owner_name": owner_name,
        "project_name": project_name,
        "commit_sha": commit_sha,
        "storage": storage,
        "bot": bot,
    }
    if path is not None:
        properties["path"] = path
    if anonymous:
        # Tells Mixpanel not to geolocate or store the request's IP
        properties |= {"anonymous": True, "$ip": "0"}
    mp.track(distinct_id, event_name="Downloaded file", properties=properties)


def track_usage(
    install_id: str, client: str, version: str, platform: str, rows: list[dict]
) -> None:
    """How often an install of one of Calkit's clients, e.g., the CLI, used
    each command in a day, from someone who turned on sharing usage there,
    whose ID is random and isn't linked to an account.

    Sent together, and raises if that fails, so the caller can have them
    sent again.
    """
    # Its own, since one that holds events isn't safe to share, and with a
    # timeout, since the caller waits on this
    consumer = BufferedConsumer(request_timeout=10, retry_limit=1)
    usage_mp = Mixpanel(settings.MIXPANEL_TOKEN, consumer=consumer)
    for row in rows:
        usage_mp.track(
            f"{client}:{install_id}",
            event_name="Used CLI" if client == "cli" else f"Used {client}",
            properties=row
            | {
                "version": version,
                "platform": platform,
                "client": client,
                # Tells Mixpanel not to geolocate or store the request's IP
                "$ip": "0",
            },
        )
    consumer.flush()


def user_created_new_token(user: User, scope: str | None, expires_days: int):
    track(
        user,
        "Created new token",
        add_event_info=dict(scope=scope, expires_days=expires_days),
    )


def user_logged_in(user: User, provider: str, first: bool):
    track(
        user, "Logged in", add_event_info=dict(provider=provider, first=first)
    )


def user_signed_up(user: User, provider: str):
    track(user, "Signed up", add_event_info=dict(provider=provider))


def user_dvc_pushed(user: User, owner_name: str, project_name: str):
    track(
        user,
        "DVC push",
        add_event_info=dict(owner_name=owner_name, project_name=project_name),
    )


def user_dvc_pulled(user: User, owner_name: str, project_name: str):
    track(
        user,
        "DVC pull",
        add_event_info=dict(owner_name=owner_name, project_name=project_name),
    )


def user_out_of_storage(user: User):
    track(user, "Out of storage")


def user_posted_figure_comment(
    user: User, owner_name: str, project_name: str, figure_path: str
):
    track(
        user,
        "Posted figure comment",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            figure_path=figure_path,
        ),
    )


def user_posted_publication_comment(
    user: User,
    owner_name: str,
    project_name: str,
    publication_path: str,
    has_highlight: bool,
):
    track(
        user,
        "Posted publication comment",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            publication_path=publication_path,
            has_highlight=has_highlight,
        ),
    )


def user_resolved_comment(
    user: User,
    owner_name: str,
    project_name: str,
    kind: str,
    resolved: bool,
):
    track(
        user,
        "Resolved comment" if resolved else "Unresolved comment",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            kind=kind,
        ),
    )


def user_performed_fs_op(
    user: User,
    owner_name: str,
    project_name: str,
    operation: str,
    backend: str | None = None,
):
    track(
        user,
        "Performed fs op",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            operation=operation,
            backend=backend,
        ),
    )


def user_connected_huggingface(user: User, first: bool) -> None:
    track(user, "Connected Hugging Face", add_event_info=dict(first=first))


def user_connected_box(user: User, first: bool) -> None:
    track(user, "Connected Box", add_event_info=dict(first=first))


def user_connected_caltechdata(user: User, first: bool) -> None:
    track(user, "Connected CaltechDATA", add_event_info=dict(first=first))


def user_created_project_storage(
    user: User,
    owner_name: str,
    project_name: str,
    kind: str,
    is_public: bool,
    in_org: bool,
) -> None:
    """``in_org`` says whether it's under one of the user's organizations
    on the service, rather than their own account there.
    """
    track(
        user,
        "Created project storage",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            kind=kind,
            is_public=is_public,
            in_org=in_org,
        ),
    )


def user_connected_s3(user: User, endpoint_host: str, replaced: bool) -> None:
    """``endpoint_host`` is where the storage is, e.g., an OSN pod, or
    ``aws`` for AWS itself.
    """
    track(
        user,
        "Connected S3",
        add_event_info=dict(endpoint_host=endpoint_host, replaced=replaced),
    )


def user_changed_project_storage(
    user: User,
    owner_name: str,
    project_name: str,
    from_kind: str,
    to_kind: str,
) -> None:
    """Kinds are a storage resource's, e.g., ``hf-bucket``, or ``hub`` for
    the hub's own storage.
    """
    track(
        user,
        "Changed project storage",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            from_kind=from_kind,
            to_kind=to_kind,
        ),
    )


def user_pushed_to_external_storage(
    user: User, owner_name: str, project_name: str, kind: str, n_files: int
) -> None:
    """One per batch of files added, so summing ``n_files`` counts them."""
    track(
        user,
        "Pushed to external storage",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            kind=kind,
            n_files=n_files,
        ),
    )


def user_disconnected_with_storage(
    user: User,
    provider: str,
    storage_action: str,
    n_storage: int,
    n_projects: int,
) -> None:
    track(
        user,
        "Disconnected account with storage",
        add_event_info=dict(
            provider=provider,
            storage_action=storage_action,
            n_storage=n_storage,
            n_projects=n_projects,
        ),
    )


def user_transferred_storage(
    user: User,
    n_storage: int,
    n_objects: int,
    succeeded: bool,
    provider: str = "huggingface",
) -> None:
    """A transfer of external storage to the hub's own finished."""
    track(
        user,
        "Transferred storage to hub",
        add_event_info=dict(
            n_storage=n_storage,
            n_objects=n_objects,
            succeeded=succeeded,
            provider=provider,
        ),
    )


def user_connection_lapsed(user: User, provider: str) -> None:
    """A connected account stopped working, e.g., a Box connection unused
    for 60 days, so its user has to connect it again.
    """
    track(user, "Connection lapsed", add_event_info=dict(provider=provider))


def user_deleted_project(
    user: User,
    owner_name: str,
    project_name: str,
    delete_hub_storage: bool,
    n_external_storage: int,
) -> None:
    track(
        user,
        "Deleted project",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            delete_hub_storage=delete_hub_storage,
            n_external_storage=n_external_storage,
        ),
    )


def user_changed_project_visibility(
    user: User,
    owner_name: str,
    project_name: str,
    is_public: bool,
    n_buckets: int,
) -> None:
    track(
        user,
        "Changed project visibility",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            is_public=is_public,
            n_buckets=n_buckets,
        ),
    )


def user_created_environment(
    user: User,
    owner_name: str,
    project_name: str,
    kind: str,
    n_packages: int,
) -> None:
    """An environment declared, and what it was made of.

    ``kind`` is the activation question here: whether the defaults steer
    people toward uv, or whether they keep reaching for conda.
    """
    track(
        user,
        "Created environment",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            kind=kind,
            n_packages=n_packages,
        ),
    )


def user_added_dataset(
    user: User,
    owner_name: str,
    project_name: str,
    source: str,
) -> None:
    """A dataset declared, by where it came from.

    ``source`` is one of created/url/doi/git/project, which is what says
    whether recording provenance is something people actually do.
    """
    track(
        user,
        "Added dataset",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            source=source,
        ),
    )


def user_sent_feedback(user: User, kind: str, page: str | None) -> None:
    track(
        user,
        "Sent feedback",
        add_event_info=dict(kind=kind, page=page),
    )


def user_set_onboarding_flag(
    user: User, step: str, project_id: str | None, done: bool
) -> None:
    """A checklist step marked done or a checklist dismissed.

    Tracked server-side because this is funnel data, and the browser events
    that mirror it are the ones ad blockers drop.
    """
    track(
        user,
        "Set onboarding flag",
        add_event_info=dict(
            step=step,
            scope="project" if project_id else "account",
            done=done,
        ),
    )


def user_reset_onboarding(user: User, n_flags: int) -> None:
    track(
        user,
        "Reset onboarding checklists",
        add_event_info=dict(n_flags=n_flags),
    )


def user_added_question(
    user: User, owner_name: str, project_name: str, has_hypothesis: bool
) -> None:
    track(
        user,
        "Added question",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            has_hypothesis=has_hypothesis,
        ),
    )


def user_uploaded_project(
    user: User,
    owner_name: str,
    project_name: str,
    n_bytes: int,
    n_dvc_objects: int,
) -> None:
    """A project brought in as a zip rather than from a GitHub repo.

    ``n_dvc_objects`` says how much of it was big enough to land in DVC,
    which is the thing the upload path is really for.
    """
    track(
        user,
        "Uploaded project",
        add_event_info=dict(
            owner_name=owner_name,
            project_name=project_name,
            n_bytes=n_bytes,
            n_dvc_objects=n_dvc_objects,
        ),
    )


def user_saved_figure_script(
    user: User,
    project: Project,
    env_created: bool,
    n_inputs: int,
    n_packages: int,
) -> None:
    """A figure drafted in the browser was committed as a pipeline stage.

    The save is the activation moment the figure editor exists for: a run in the
    browser proves nothing, a stage in the repo does. ``env_created`` says
    whether the figure editor also had to stand up the project's first Python
    environment, which is the setup work it's meant to absorb.
    """
    track(
        user,
        "Saved figure script",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.address,
            env_created=env_created,
            n_inputs=n_inputs,
            n_packages=n_packages,
        ),
    )


def user_linked_machine(user: User, platform: str | None, n_machines: int):
    """A machine linked, with how many the user has linked, so the first
    stands out.
    """
    track(
        user,
        "Linked machine",
        add_event_info=dict(platform=platform, n_machines=n_machines),
    )


def user_unlinked_machine(user: User, platform: str | None, days_linked: int):
    track(
        user,
        "Unlinked machine",
        add_event_info=dict(platform=platform, days_linked=days_linked),
    )


def machine_came_online(user: User, platform: str | None, mode: str | None):
    """A linked machine's first check-in, which a link that failed to
    install or start never sends.
    """
    track(
        user,
        "Machine came online",
        add_event_info=dict(platform=platform, mode=mode),
    )


def user_used_machine(
    user: User, platform: str | None, mode: str | None, usage: dict[str, int]
):
    """What browsers asked a machine to do since its last check-in, as
    counts of each kind of request, e.g., ``sessions.open`` or
    ``workspace.run``, and agents started in its sessions, e.g.,
    ``agent.claude``, never what they ran or where.
    """
    track(
        user,
        "Used machine",
        add_event_info=dict(platform=platform, mode=mode) | usage,
    )


def user_created_google_slides_presentation(user: User) -> None:
    track(user, "Created Google Slides presentation")


def user_created_access_link(
    user: User,
    project: Project,
    role: str | None,
    actions: list[str],
    identity: str,
    in_fork: bool,
    to_email: bool,
    for_todo: bool,
) -> None:
    """A link made, to invite to a role or give access to parts, by what it
    gives, never what it's to or who it's for.

    ``identity`` says who can use it: ``anyone``, ``account``, or
    ``verified``.
    """
    track(
        user,
        "Created access link",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            role=role,
            actions=actions,
            identity=identity,
            in_fork=in_fork,
            to_email=to_email,
            for_todo=for_todo,
        ),
    )


def user_used_access_link(
    user: User, project: Project, role: bool, identity: str
) -> None:
    """Someone signed in kept what a link gives, which is how an invitation
    is accepted."""
    track(
        user,
        "Used access link",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            role=role,
            identity=identity,
        ),
    )


def user_created_todo(
    user: User | None,
    project: Project,
    assignee: str,
    grant: str | None,
    target_kind: str | None,
    emailed: bool,
) -> None:
    """A to-do made. ``assignee`` is ``self``, ``user``, ``email``,
    ``link`` (anyone with it), or ``writers``, and ``grant`` the access it
    gave, if it was a request to someone.
    """
    track(
        user,
        "Created to-do",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            assignee=assignee,
            grant=grant,
            target_kind=target_kind,
            emailed=emailed,
        ),
    )


def user_updated_todo(
    user: User | None,
    project: Project,
    kind: str | None,
    fields: list[str],
    status: str,
    stage: str | None,
) -> None:
    """A to-do changed, e.g., moved on the board (``stage``), closed
    (``status``), or reassigned, with the names of the fields sent."""
    track(
        user,
        "Updated to-do",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            kind=kind,
            fields=fields,
            status=status,
            stage=stage,
        ),
    )


def user_replied_to_todo(
    user: User | None, project: Project, kind: str | None
) -> None:
    track(
        user,
        "Replied to to-do",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            kind=kind,
        ),
    )


def user_posted_document_comment(
    user: User | None, project: Project, via: str | None, trusted: bool
) -> None:
    """A comment made from a document's viewer. ``via`` is how they could:
    ``writer``, ``grant``, ``link``, or ``public``; one not ``trusted``
    waits for a writer.
    """
    track(
        user,
        "Posted document comment",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            via=via,
            trusted=trusted,
        ),
    )


def user_accepted_document_comments(
    user: User, project: Project, n_comments: int
) -> None:
    track(
        user,
        "Accepted document comments",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            n_comments=n_comments,
        ),
    )


def user_submitted_suggestion(
    user: User | None, project: Project, in_fork: bool, for_request: bool
) -> None:
    """A suggestion submitted as a pull request, from the suggester's fork
    or a branch in the project's repo, and whether someone asked for it."""
    track(
        user,
        "Submitted suggestion",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            in_fork=in_fork,
            for_request=for_request,
        ),
    )


def user_merged_suggestion(user: User, project: Project) -> None:
    """A writer merged a suggestion's pull request from the hub."""
    track(
        user,
        "Merged suggestion",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
        ),
    )


def user_changed_public_collab(
    user: User, project: Project, public_collab: str
) -> None:
    """What the public can do on a project changed: ``off``, ``comment``,
    or ``suggest``."""
    track(
        user,
        "Changed public collaboration",
        add_event_info=dict(
            owner_name=project.owner_account_name,
            project_name=project.name,
            public_collab=public_collab,
        ),
    )
