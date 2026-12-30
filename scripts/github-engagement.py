# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Count other people's engagement with Calkit's GitHub repo, by month.

Stars, forks, issues and pull requests opened, pull requests merged, and
comments on either, including review comments, by accounts that are neither
internal nor bots, and how many of those accounts did any of that each month.
Every month is counted again each day from what GitHub has now, so a star,
comment, or account that's removed later leaves the months before it too.
Who did what is only counted, never written, and days are UTC, up to the
start of the day the stage runs for. The GitHub CLI makes the requests.

Writes data/growth/github-engagement.csv.
"""

import argparse
import csv
import datetime
import json
import os
import subprocess
import time

parser = argparse.ArgumentParser()
parser.add_argument("--repo", required=True)
# Accounts whose activity isn't other people's
parser.add_argument("--internal-account", action="append", default=[])
args = parser.parse_args()
internal_logins = {login.lower() for login in args.internal_account}
# The day the stage is scheduled for, when Calkit runs it
period_path = ".calkit/local/current-periods/1-day-utc.txt"
if os.path.exists(period_path):
    with open(period_path) as f:
        today = datetime.date.fromisoformat(f.read().strip())
else:
    today = datetime.datetime.now(datetime.timezone.utc).date()
through = today - datetime.timedelta(days=1)


def get_events(path: str, jq: str, accept: str = "github") -> list[dict]:
    """List what other people did at an endpoint before today, each as the
    account's login and type and when it happened.
    """
    cmd = [
        "gh",
        "api",
        "--paginate",
        "-H",
        f"Accept: application/vnd.{accept}+json",
        f"repos/{args.repo}/{path}",
        "--jq",
        f".[] | {jq}",
    ]
    # One failed page fails the whole listing, so try it again
    for attempt in range(3):
        try:
            lines = subprocess.check_output(cmd, text=True).splitlines()
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(2**attempt * 10)
    return [
        event
        for event in map(json.loads, lines)
        # A deleted account has no login
        if event["login"]
        and event["type"] != "Bot"
        and not event["login"].endswith("[bot]")
        and event["login"].lower() not in internal_logins
        and event["at"][:10] <= through.isoformat()
    ]


# The issues endpoint lists pull requests too
issues = get_events(
    "issues?state=all&per_page=100",
    "{login: .user.login, type: .user.type, at: .created_at,"
    ' is_pull_request: has("pull_request"),'
    " merged_at: .pull_request.merged_at}",
)
events = {
    "stars": get_events(
        "stargazers?per_page=100",
        "{login: .user.login, type: .user.type, at: .starred_at}",
        accept="github.star",
    ),
    "forks": get_events(
        "forks?per_page=100",
        "{login: .owner.login, type: .owner.type, at: .created_at}",
    ),
    "issues_opened": [e for e in issues if not e["is_pull_request"]],
    "pull_requests_opened": [e for e in issues if e["is_pull_request"]],
    "comments": [
        event
        for path in ("issues/comments", "pulls/comments")
        for event in get_events(
            f"{path}?per_page=100",
            "{login: .user.login, type: .user.type, at: .created_at}",
        )
    ],
}
# Counts of each kind and who was active, by month, e.g., 2026-12
counts: dict[str, dict[str, int]] = {}
logins: dict[str, set[str]] = {}
for kind, kind_events in events.items():
    for event in kind_events:
        month_counts = counts.setdefault(event["at"][:7], {})
        month_counts[kind] = month_counts.get(kind, 0) + 1
        logins.setdefault(event["at"][:7], set()).add(event["login"])
# Merging is a maintainer's doing, so it doesn't make a month's author active
for event in issues:
    merged_at = event["merged_at"] or ""
    if merged_at and merged_at[:10] <= through.isoformat():
        month_counts = counts.setdefault(merged_at[:7], {})
        month_counts["pull_requests_merged"] = (
            month_counts.get("pull_requests_merged", 0) + 1
        )
# Every month from the first with anything in it, so a quiet one shows as 0
rows = []
year, month_number = map(int, min(counts).split("-"))
while (year, month_number) <= (through.year, through.month):
    month = f"{year}-{month_number:02d}"
    next_month = datetime.date(
        year + month_number // 12, month_number % 12 + 1, 1
    )
    row: dict[str, str | int] = {
        "month": month,
        # The last day counted, which for the current month isn't its last
        "through": min(
            through, next_month - datetime.timedelta(days=1)
        ).isoformat(),
    }
    for kind in [
        "stars",
        "forks",
        "issues_opened",
        "pull_requests_opened",
        "pull_requests_merged",
        "comments",
    ]:
        row[kind] = counts.get(month, {}).get(kind, 0)
    row["active_accounts"] = len(logins.get(month, set()))
    rows.append(row)
    year, month_number = next_month.year, next_month.month
os.makedirs("data/growth", exist_ok=True)
with open(
    "data/growth/github-engagement.csv", "w", newline="", encoding="utf-8"
) as f:
    writer = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
print(f"Counted {sum(map(len, events.values()))} events in {len(rows)} months")
