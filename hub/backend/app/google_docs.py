"""Syncing projects' files with Google Docs documents."""

import json
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException

from app.core import get_cli_env, logger

SYNC_TIMEOUT_SECONDS = 180


def run_sync(
    project_dir: str,
    path: str,
    stale_stages: list[str],
    answer: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Sync a file in a project's checkout with its Google Docs document,
    returning what ``calkit.syncs.sync_google_doc`` does, with the paths
    ``to_commit`` unless there are conflicts.

    ``answer`` makes the requests ``app.google_docs_worker`` asks for. If it
    fails, or there are conflicts, the checkout is left with what it wrote.
    """
    env = get_cli_env()
    # Nor are modules imported from the project's folder, which anyone who
    # can push to it writes
    env.pop("PYTHONPATH", None)
    worker = os.path.join(os.path.dirname(__file__), "google_docs_worker.py")
    with tempfile.TemporaryFile("w+", encoding="utf-8") as errors:
        proc = subprocess.Popen(
            [sys.executable, "-P", worker],
            cwd=project_dir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            encoding="utf-8",
        )
        assert proc.stdin is not None and proc.stdout is not None
        timer = threading.Timer(SYNC_TIMEOUT_SECONDS, proc.kill)
        timer.start()
        last: dict[str, Any] = {}

        def send(message: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        try:
            send({"path": path, "stale_stages": stale_stages})
            for line in proc.stdout:
                last = json.loads(line)
                if "done" in last or "error" in last:
                    break
                try:
                    reply = answer(last)
                except HTTPException as e:
                    reply = {
                        "error": str(e.detail),
                        "status_code": e.status_code,
                    }
                send(reply)
        except BrokenPipeError:
            pass
        finally:
            timed_out = not timer.is_alive()
            timer.cancel()
            proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
        if "done" in last:
            result: dict[str, Any] = last["done"]
            return result
        if last.get("expected"):
            raise HTTPException(400, last["error"])
        errors.seek(0)
        logger.error(
            f"Syncing {path} failed: {last.get('error')} {errors.read()[-2000:]}"
        )
        if timed_out:
            raise HTTPException(504, "Timed out syncing with Google Docs")
        raise HTTPException(500, "Couldn't sync with Google Docs")
