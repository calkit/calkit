"""Syncs a file in the current directory's project with its Google Docs
document, as ``calkit sync`` does, for ``app.google_docs`` to run.

It's a process of its own since syncing works in the current directory, and
it has no way to reach Google itself: it asks for each request to be made,
and for each file in DVC, with a line of JSON, and reads the answer as one.
It only depends on Calkit, so it starts quickly.
"""

import base64
import json
import os
import sys
from types import SimpleNamespace
from typing import Any


def main() -> None:
    # What's asked goes where only the hub reads, and anything printed,
    # e.g., by DVC, with the errors
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    def send(message: dict) -> None:
        out.write(json.dumps(message) + "\n")
        out.flush()

    def ask(message: dict) -> dict:
        send(message)
        answer: dict = json.loads(sys.stdin.readline())
        return answer

    given = json.loads(sys.stdin.readline())
    try:
        send({"done": sync(given["path"], given["stale_stages"], ask)})
    except Exception as e:
        import requests

        import calkit.syncs

        send(
            {
                "error": str(e),
                # Something to tell the user, rather than a bug
                "expected": isinstance(
                    e, (calkit.syncs.SyncError, requests.HTTPError, ValueError)
                ),
            }
        )


def sync(path: str, stale_stages: list[str], ask: Any) -> dict:
    import requests

    import calkit
    import calkit.git
    import calkit.google
    import calkit.syncs

    def get_file_response(
        kind: str,
        file_id: str,
        suffix: str = "",
        service: str = "files",
        as_json: bool = True,
        params: dict | None = None,
        json: dict | None = None,
        **kwargs: Any,
    ) -> Any:
        answer = ask(
            {
                "request": f"{kind} {service}{suffix}",
                "params": params,
                "json": json,
            }
        )
        if "error" in answer:
            resp: Any = SimpleNamespace(status_code=answer["status_code"])
            raise requests.HTTPError(answer["error"], response=resp)
        if as_json:
            return answer["json"]
        return SimpleNamespace(content=base64.b64decode(answer["content"]))

    # Everything in the project is written by its members, so nothing it
    # links to outside of it can be read or written
    root = os.path.realpath(".")

    def check_inside(path: str) -> None:
        real = os.path.realpath(path)
        if not real.startswith(root + os.sep) or real.startswith(
            os.path.join(root, ".git") + os.sep
        ):
            raise calkit.syncs.SyncError(f"{path} is outside the project")

    calkit.google.get_file_response = get_file_response
    ck_info = calkit.load_calkit_info()
    found = [s for s in calkit.syncs.get_syncs(ck_info) if s.path == path]
    if not found:
        raise calkit.syncs.SyncError(f"{path} isn't synced with anything")
    file_id = calkit.google.get_file_id(found[0].url)
    record_path = calkit.syncs.get_record_path(file_id)
    copy_path = calkit.syncs._get_copy_path(file_id)
    folder = os.path.join(
        os.path.dirname(path), "img", os.path.basename(path), "x"
    )
    for p in [path, record_path, copy_path, folder]:
        check_inside(p)
    # Images in DVC aren't here, or are an older version
    git = calkit.git.get_repo().git
    fetched, missing = [], []
    has_conflicts = False
    try:
        for p in calkit.syncs.get_shown_images(path):
            check_inside(p)
            if git.ls_files("--", os.path.abspath(p)):
                continue
            if os.path.lexists(p):
                os.remove(p)
            content = ask({"file": p})["content"]
            if content is None:
                missing.append(p)
            else:
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                fetched.append(p)
                with open(p, "wb") as f:
                    f.write(base64.b64decode(content))
        result = calkit.syncs.sync_google_doc(
            found[0], ck_info, stale_stages=stale_stages
        )
        has_conflicts = bool(result["n_conflicts"])
        if missing:
            result["warnings"].append(
                f"{', '.join(missing)} couldn't be read, e.g., since it "
                "hasn't been pushed, so any new version of it wasn't sent"
            )
        if not result["n_conflicts"]:
            result["to_commit"] = [
                *calkit.syncs.get_sync_paths(found[0]),
                *calkit.syncs.track_images(result["images"]),
            ]
        return result
    finally:
        # The file with conflicts isn't kept here, so neither is what says
        # they're to be resolved
        for p in [*fetched, *([copy_path] if has_conflicts else [])]:
            if os.path.lexists(p):
                os.remove(p)


if __name__ == "__main__":
    main()
