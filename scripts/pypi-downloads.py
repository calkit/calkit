# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Keep a table of the Calkit package's downloads from PyPI, by day.

pypistats.org only goes back about 180 days, so the days it has are added
to the table, replacing those already there, and the rest of the table is
kept, so its history grows past that. Downloads by mirrors aren't counted.

Updates data/growth/pypi-downloads.csv.
"""

import argparse
import csv
import json
import os
import time
import urllib.error
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--package", required=True)
args = parser.parse_args()
path = "data/growth/pypi-downloads.csv"
url = (
    f"https://pypistats.org/api/packages/{args.package}/overall?mirrors=false"
)
req = urllib.request.Request(url, headers={"User-Agent": "calkit"})
# pypistats.org rate limits, and any service has bad moments, so back off and
# retry, unless it says the request itself is wrong
for attempt in range(5):
    delay = 2**attempt * 10
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            fetched = json.load(resp)["data"]
        break
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        if isinstance(e, urllib.error.HTTPError):
            if e.code != 429 and e.code < 500:
                raise
            retry_after = e.headers.get("retry-after") or ""
            if retry_after.isdigit():
                delay = int(retry_after)
        if attempt == 4:
            raise
        time.sleep(delay)
downloads: dict[str, int] = {}
if os.path.exists(path):
    with open(path, newline="", encoding="utf-8") as f:
        downloads = {
            row["date"]: int(row["downloads"])
            for row in csv.DictReader(f)
            if row["downloads"]
        }
n_days_before = len(downloads)
downloads |= {
    row["date"]: row["downloads"]
    for row in fetched
    if row["category"] == "without_mirrors" and row["downloads"] is not None
}
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(["date", "downloads"])
    writer.writerows(sorted(downloads.items()))
print(f"Added {len(downloads) - n_days_before} days, for {len(downloads)}")
