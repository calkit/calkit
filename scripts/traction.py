"""Fetch Calkit's usage numbers for the one-pager, and count papers.

The stage only reruns when this script changes, so the numbers stay frozen
as of the date recorded with them. The hub's numbers need a superuser's
Calkit token.

Writes results/traction.json, and keeps a row for each day's numbers in
results/traction-history.csv.
"""

import argparse
import csv
import datetime
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

import calkit.hub

RESULTS_PATH = "results/traction.json"
HISTORY_PATH = "results/traction-history.csv"


def update_history(
    history_path: str,
    snapshot_path: str,
    snapshot: dict | None = None,
    carry_refs: list[str] | None = None,
) -> None:
    """Add the days the history table lacks, and the snapshot given.

    The snapshot file only holds the latest day, so a day missing from the
    table is read back from the file's versions in the Git history of
    ``HEAD``, the last one committed for a day winning, and from the table
    as it is at each of ``carry_refs``, e.g., a branch whose days aren't
    merged yet. Rows the table has are kept as they are, apart from that of
    the snapshot's day, so it never gets shorter, and without Git history it
    only gains the snapshot.
    """

    def get_row(snapshot: dict) -> dict:
        # Numbers only, not, e.g., the list of excluded accounts
        return {
            k: v
            for k, v in snapshot.items()
            if not isinstance(v, (list, dict))
        }

    def run_git(*cmd: str) -> str:
        return subprocess.check_output(
            ["git", *cmd], text=True, stderr=subprocess.DEVNULL
        )

    history: dict[str, dict] = {}
    fieldnames: list[str] = []
    if os.path.exists(history_path):
        with open(history_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            history = {row["date"]: row for row in reader}
            fieldnames = list(reader.fieldnames or [])
    committed: dict[str, dict] = {}
    try:
        if run_git("rev-parse", "--is-shallow-repository").strip() == "true":
            raise RuntimeError("shallow clone")
        for commit_sha in run_git(
            "log", "--reverse", "--format=%H", "HEAD", "--", snapshot_path
        ).split():
            try:
                version = json.loads(
                    run_git("show", f"{commit_sha}:./{snapshot_path}")
                )
                datetime.date.fromisoformat(version["date"])
                committed[version["date"]] = get_row(version)
            # One that isn't a dated snapshot, or that deleted the file, has
            # no day to fill in
            except (
                ValueError,
                KeyError,
                TypeError,
                subprocess.CalledProcessError,
            ):
                continue
        for ref in carry_refs or []:
            # A ref that isn't there, or has no table, carries nothing
            try:
                text = run_git("show", f"{ref}:./{history_path}")
            except subprocess.CalledProcessError:
                continue
            for row in csv.DictReader(text.splitlines()):
                if row.get("date"):
                    committed[row["date"]] = row
    except (OSError, subprocess.CalledProcessError, RuntimeError) as e:
        print(f"Warning: Not filling in history from Git: {e}")
    history = committed | history
    if snapshot is not None:
        history[snapshot["date"]] = get_row(snapshot)
    # Columns as they were, then new ones in the latest day's order
    fieldnames = list(
        dict.fromkeys(
            fieldnames
            + [
                k
                for date in sorted(history, reverse=True)
                for k in history[date]
            ]
        )
    )
    os.makedirs(os.path.dirname(history_path) or ".", exist_ok=True)
    with open(history_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(history[date] for date in sorted(history))


def get_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "calkit"})
    # pypistats.org rate limits, so back off and retry
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 4:
                raise
            time.sleep(int(e.headers.get("retry-after") or 2**attempt * 10))


def main() -> None:
    parser = argparse.ArgumentParser()
    # Accounts whose projects aren't usage, on top of superusers', which the
    # hub leaves out itself, e.g., test accounts and orgs holding examples
    parser.add_argument("--exclude-hub-account", action="append", default=[])
    # Fill in the history from Git and stop, which needs no hub access
    parser.add_argument("--backfill-only", action="store_true")
    # Git refs whose history table has days to keep, e.g., the branch of a
    # daily pull request that wasn't merged before the next day's run
    parser.add_argument("--carry-history-from", action="append", default=[])
    args = parser.parse_args()
    if args.backfill_only:
        update_history(
            HISTORY_PATH, RESULTS_PATH, carry_refs=args.carry_history_from
        )
        return
    repo = get_json("https://api.github.com/repos/calkit/calkit")
    hub = calkit.hub.get(
        "/stats", params={"exclude": args.exclude_hub_account}
    )
    # Absent or null until the hub can read Mixpanel
    analytics = hub.get("analytics") or {}
    pypi = get_json("https://pypistats.org/api/packages/calkit-python/recent")
    # Papers out the door, i.e., published, preprinted, or archived, leaving
    # out examples' and tests'
    with open("data/calkit-projects/papers.csv", encoding="utf-8") as f:
        papers = [
            row
            for row in csv.DictReader(f)
            if row["status"] in ("published", "preprint", "archived")
            and row["is_example_or_test"] == "False"
        ]
    # Releases of every component, i.e., version tags with or without a prefix
    # like hub/ or vscode-ext/, and how often they happen, as in DORA's
    # deployment frequency, over a recent window
    release_dates = []
    for line in subprocess.check_output(
        [
            "git",
            "for-each-ref",
            "--format=%(creatordate:short) %(refname:short)",
            "refs/tags",
        ],
        text=True,
    ).splitlines():
        date, tag = line.split(maxsplit=1)
        if re.fullmatch(r"([a-z-]+/)?v\d+(\.\d+)*", tag):
            release_dates.append(datetime.date.fromisoformat(date))
    recent_releases = sum(
        1
        for d in release_dates
        if d > datetime.date.today() - datetime.timedelta(days=90)
    )
    results = {
        "date": datetime.date.today().isoformat(),
        "hub_users": hub["users"]["total"],
        "hub_projects": hub["projects"]["total"],
        "hub_projects_worked_on": hub["projects"]["worked_on"],
        "hub_project_owners": hub["projects"]["owners"],
        "hub_excluded_accounts": hub["excluded_accounts"],
        # People active in the last 30 days, from Mixpanel via the hub, if it's
        # set up to read it: signed in or not, since someone can use other
        # people's projects without an account, and signed in only
        "hub_monthly_active_users": analytics.get("active_visitors", {}).get(
            "last_30_days"
        ),
        "hub_monthly_active_signed_in_users": analytics.get(
            "active_users", {}
        ).get("last_30_days"),
        # Days on which a signed-out person, not a bot, visited, summed over
        # visitors, since their IDs reset daily, and the projects they viewed
        "hub_human_project_visits_last_30_days": analytics.get(
            "human_project_visits", {}
        ).get("last_30_days"),
        "hub_projects_viewed_last_30_days": analytics.get(
            "projects_viewed", {}
        ).get("last_30_days"),
        # People who ran the CLI in the last 30 days, among those who share
        # usage, which is off unless turned on, so a lower bound; told apart
        # by install, so someone using two machines counts twice
        "cli_monthly_active_users": analytics.get("active_cli_users", {}).get(
            "last_30_days"
        ),
        "github_stars": repo["stargazers_count"],
        "github_forks": repo["forks_count"],
        "pypi_downloads_last_month": pypi["data"]["last_month"],
        "releases": len(release_dates),
        "releases_per_week_last_90_days": round(recent_releases / (90 / 7), 1),
        # By title, since a paper can be in more than one repo, e.g., a copy
        "papers_shipped": len(
            {" ".join(p["title"].lower().split()) for p in papers}
        ),
    }
    with open(RESULTS_PATH, "w") as f:
        json.dump(results, f, indent=2)
        f.write("\n")
    update_history(
        HISTORY_PATH,
        RESULTS_PATH,
        snapshot=results,
        carry_refs=args.carry_history_from,
    )


if __name__ == "__main__":
    main()
