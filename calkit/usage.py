"""Sharing which commands are used, for those who opt in.

Off unless turned on with ``calkit config set share_usage true`` or by
answering yes when asked while setting Calkit up. Commands are noted in a file
on this machine, and about once a day what's there goes to calkit.io as counts.
``docs/privacy.md`` says exactly what's sent, so keep it in step with this.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Literal

SEND_INTERVAL_SECONDS = 24 * 60 * 60
# The most counted from one batch, i.e., its latest
MAX_EVENTS_KEPT = 5000
# The hub takes this many at once
MAX_ROWS_PER_REQUEST = 50
# How long a batch is left after it's set aside, for a command that was
# already noting itself to finish
SETTLE_SECONDS = 1.0
# How long one that couldn't be sent is kept, which is less than how long
# the hub remembers those it took
MAX_BATCH_AGE_SECONDS = 30 * 24 * 60 * 60
# What started the command, set by whichever of Calkit's extensions did
CLIENT_ENV_VAR = "CALKIT_CLIENT"
# Turns sharing off, never on, since a project's .env could set it
SHARE_ENV_VAR = "CALKIT_SHARE_USAGE"
# Set by coding agents in the commands they run
AGENT_ENV_VARS = (
    "CLAUDECODE",
    "CODEX_SANDBOX",
    "CURSOR_AGENT",
    "GEMINI_CLI",
    "OPENCODE",
)

Source = Literal["terminal", "vscode", "browser", "agent", "ci", "other"]
Outcome = Literal["ok", "error", "interrupted"]

# Kinds of stages in the pipeline the command ran
_stage_kinds: set[str] = set()


def get_events_path() -> str:
    from calkit.core import get_env_suffix, get_user_home

    return os.path.join(
        get_user_home(), ".calkit", f"usage{get_env_suffix()}.jsonl"
    )


def get_state_path() -> str:
    return get_events_path().removesuffix(".jsonl") + ".json"


def get_outbox_dir() -> str:
    return get_events_path().removesuffix(".jsonl") + "-outbox"


def read_state() -> dict[str, Any]:
    try:
        with open(get_state_path()) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def get_choice() -> bool | None:
    """What the user answered, or None if they haven't been asked."""
    import yaml

    from calkit.core import get_env_suffix, get_user_home

    # From their own config alone, since a project's .env mustn't turn it on.
    # Its path as in calkit.config, which is too slow to import for every
    # command just to ask this.
    config_path = os.path.join(
        get_user_home(), ".calkit", f"config{get_env_suffix()}.yaml"
    )
    try:
        with open(config_path) as f:
            value = (yaml.safe_load(f) or {}).get("share_usage")
    except (OSError, AttributeError, yaml.YAMLError):
        return None
    return value if isinstance(value, bool) else None


def sharing_on() -> bool:
    off = ("0", "false", "no", "off")
    # Anything but a yes turns it off, e.g., "disabled"
    share = os.environ.get(SHARE_ENV_VAR, "").strip().lower()
    if share not in ("", "1", "true", "yes", "on"):
        return False
    if os.environ.get("DO_NOT_TRACK", "").strip().lower() not in ("", *off):
        return False
    return get_choice() is True


def get_source() -> Source:
    """What's running the command."""
    from calkit.core import is_mintty, is_terminal

    if os.environ.get("CI", "").lower() not in ("", "0", "false"):
        return "ci"
    if any(os.environ.get(k) for k in AGENT_ENV_VARS):
        return "agent"
    client = os.environ.get(CLIENT_ENV_VAR)
    if client == "vscode":
        return "vscode"
    if client == "browser":
        return "browser"
    if is_terminal(sys.stderr) or is_mintty(sys.stderr):
        return "terminal"
    return "other"


def note_stage_kinds(ck_info: dict) -> None:
    """Keep the kinds of a pipeline's stages for this command's event."""
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in stages.values():
        if isinstance(stage, dict) and isinstance(stage.get("kind"), str):
            _stage_kinds.add(stage["kind"])


def record(
    command: str, outcome: Outcome, seconds: float, source: Source
) -> None:
    """Note a command on this machine, if sharing is on, and send what's
    there in the background once a day.

    Nothing here is worth failing a command over.
    """
    try:
        if not sharing_on():
            return
        path = get_events_path()
        event = {
            "day": time.strftime("%Y-%m-%d", time.gmtime()),
            "command": command,
            "outcome": outcome,
            "seconds": round(seconds, 1),
            "source": source,
            "stage_kinds": sorted(_stage_kinds),
        }
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(event) + "\n")
        state = read_state()
        now = time.time()
        if now - state.get("tried", 0) < SEND_INTERVAL_SECONDS:
            return
        # An upgrade replaces Calkit's files, which a sender still running
        # would hold on Windows
        if command == "upgrade":
            return
        import uuid

        import calkit
        from calkit.upgrade import _popen_detached

        # Marked up front, so commands meanwhile don't send it too, with the
        # ID, which is random, so it tells installs apart without saying
        # whose
        state = {"id": uuid.uuid4().hex} | state | {"tried": now}
        calkit.write_json(get_state_path(), state)
        # Outside the project, which could have its own calkit to import
        _popen_detached(
            [sys.executable, "-m", "calkit.usage"], cwd=os.path.dirname(path)
        )
    except Exception:
        pass


def get_rows(events: list[dict]) -> list[dict]:
    """Add events up into what's sent: a row for each day's uses of a
    command that started and ended the same way, with how many and how long
    they took altogether.

    Stage kinds Calkit doesn't have are left out, since a misspelled one
    could say anything.
    """
    from typing import get_args

    from calkit.models import pipeline

    known_kinds = {
        kind
        for cls in vars(pipeline).values()
        if isinstance(cls, type) and issubclass(cls, pipeline.Stage)
        for kind in get_args(cls.model_fields["kind"].annotation)
        if isinstance(kind, str)
    }
    rows: dict[tuple, dict] = {}
    for event in events:
        # Left out if it isn't what's noted here, e.g., a line cut short
        try:
            valid = (
                all(
                    isinstance(event[k], str)
                    for k in ("day", "command", "outcome", "source")
                )
                and isinstance(event["seconds"], (int, float))
                and not isinstance(event["seconds"], bool)
                and isinstance(event["stage_kinds"], list)
                and all(isinstance(k, str) for k in event["stage_kinds"])
            )
        except (KeyError, TypeError):
            valid = False
        if not valid:
            continue
        key = tuple(event[k] for k in ("day", "command", "outcome", "source"))
        row = rows.setdefault(
            key,
            {
                "day": key[0],
                "command": key[1],
                "outcome": key[2],
                "source": key[3],
                "count": 0,
                "seconds": 0.0,
                "stage_kinds": [],
            },
        )
        row["count"] += 1
        row["seconds"] = round(row["seconds"] + event["seconds"], 1)
        row["stage_kinds"] = sorted(
            {*row["stage_kinds"], *event["stage_kinds"]} & known_kinds
        )
    return list(rows.values())


def send() -> None:
    """Send what's been noted to calkit.io, whichever hub is in use, since
    it's for the people who develop Calkit.

    What's noted is first set aside as a batch, which is deleted once the
    hub has it. If sending fails, or this stops before the batch is
    deleted, the next try sends the same rows under the same ID, and the
    hub takes a batch once, so it isn't counted twice. One the hub refuses
    for good is dropped, so it doesn't hold up those after it.
    """
    import glob
    import platform
    import re
    import uuid

    import requests
    from filelock import FileLock

    import calkit
    from calkit.hub import HUB_URLS, api_url_from_hub_url

    path = get_events_path()
    outbox_dir = get_outbox_dir()
    with FileLock(path + ".lock", timeout=0):
        if not sharing_on():
            return
        # Renamed in one step, so commands run meanwhile start another file
        # and a stop here leaves each event in one place
        os.makedirs(outbox_dir, exist_ok=True)
        if os.path.isfile(path):
            os.replace(
                path, os.path.join(outbox_dir, uuid.uuid4().hex + ".jsonl")
            )
            time.sleep(SETTLE_SECONDS)
        batch_paths = sorted(
            (
                p
                for p in glob.glob(os.path.join(outbox_dir, "*.jsonl"))
                if re.fullmatch(r"[0-9a-f]{32}\.jsonl", os.path.basename(p))
            ),
            key=lambda p: (os.path.getmtime(p), p),
        )
        if not batch_paths:
            return
        state = read_state()
        if "id" not in state:
            state["id"] = uuid.uuid4().hex
            calkit.write_json(get_state_path(), state)
        url = api_url_from_hub_url(HUB_URLS["production"]) + "/usage"
        for batch_path in batch_paths:
            try:
                # One the hub never took, e.g., after weeks offline, is
                # dropped
                age = time.time() - os.path.getmtime(batch_path)
                if age > MAX_BATCH_AGE_SECONDS:
                    os.remove(batch_path)
                    continue
                events = []
                with open(batch_path, errors="replace") as f:
                    lines = f.readlines()
            except FileNotFoundError:
                # Turned off meanwhile, which deletes what's waiting
                continue
            for line in lines[-MAX_EVENTS_KEPT:]:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    continue
            rows = get_rows(events)
            batch_uuid = uuid.UUID(os.path.basename(batch_path)[:32])
            for i in range(0, len(rows), MAX_ROWS_PER_REQUEST):
                if not sharing_on():
                    return
                resp = requests.post(
                    url,
                    json={
                        "install_id": state["id"],
                        "client": "cli",
                        "version": calkit.__version__,
                        "platform": platform.system().lower(),
                        # The same for the same rows, however often sent
                        "batch_id": uuid.uuid5(batch_uuid, str(i)).hex,
                        "rows": rows[i : i + MAX_ROWS_PER_REQUEST],
                    },
                    timeout=30,
                )
                # Refused for good, i.e., not for being too many or too slow,
                # so trying again won't help
                code = resp.status_code
                if 400 <= code < 500 and code not in (408, 429):
                    break
                resp.raise_for_status()
                # Something else answered, e.g., a proxy's page
                if code != 204:
                    raise RuntimeError(f"Unexpected response from hub: {code}")
            try:
                os.remove(batch_path)
            except FileNotFoundError:
                pass


def forget() -> None:
    """Delete what's been noted and the ID it would be sent with."""
    import shutil

    path = get_events_path()
    for p in (path, get_state_path(), path + ".lock"):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
        except OSError:
            # A lock in use on Windows, which holds nothing
            if not p.endswith(".lock"):
                raise
    shutil.rmtree(get_outbox_dir(), ignore_errors=True)


def ask() -> None:
    """Ask whether to share usage, once, when someone's at a terminal."""
    import typer

    from calkit import config
    from calkit.core import is_tty

    if get_choice() is not None or not is_tty() or get_source() != "terminal":
        return
    typer.echo(
        "Share anonymous usage counts to help improve Calkit? "
        "Optional, and off unless you say yes.\n"
        "Only which commands you run and how often, under a random ID not "
        "linked to your account. Never arguments, files, or project names.\n"
        "Used only to decide which features to improve or remove. "
        "Never sold.\n"
        "Details: https://docs.calkit.org/privacy/"
    )
    choice = typer.confirm("Share usage?", default=False)
    cfg = config.read()
    cfg.share_usage = choice
    cfg.write()


if __name__ == "__main__":
    send()
