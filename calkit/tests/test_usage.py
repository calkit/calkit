"""Tests for ``calkit.usage``."""

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

import calkit
from calkit import cli, config, upgrade, usage


def test_record_and_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CALKIT_USER_HOME", str(tmp_path))
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    monkeypatch.chdir(project_dir)
    for name in (
        "CI",
        "DO_NOT_TRACK",
        usage.SHARE_ENV_VAR,
        usage.CLIENT_ENV_VAR,
        *usage.AGENT_ENV_VARS,
    ):
        monkeypatch.delenv(name, raising=False)
    spawned = []
    monkeypatch.setattr(
        upgrade, "_popen_detached", lambda cmd, **kws: spawned.append(cmd)
    )
    post = Mock()
    post.return_value.status_code = 204
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(usage, "SETTLE_SECONDS", 0)
    # Whatever runs the tests, e.g., a terminal with output shown
    monkeypatch.setattr(calkit.core, "is_terminal", lambda f: False)
    monkeypatch.setattr(calkit.core, "is_mintty", lambda f: False)
    events_path = tmp_path / ".calkit" / "usage-test.jsonl"

    def respond(*codes: int) -> None:
        post.reset_mock(side_effect=True)
        post.side_effect = [
            Mock(
                status_code=code,
                raise_for_status=Mock(
                    side_effect=requests.HTTPError if code >= 400 else None
                ),
            )
            for code in codes
        ]

    def get_posted() -> list[dict]:
        return [call.kwargs["json"] for call in post.call_args_list]

    def run(*args: str) -> None:
        monkeypatch.setattr(sys, "argv", ["calkit", *args])
        with pytest.raises(SystemExit):
            cli.run()

    def get_events() -> list[dict]:
        if not events_path.exists():
            return []
        return [json.loads(x) for x in events_path.read_text().splitlines()]

    # Nothing is noted until it's turned on, which a project can't do, even
    # by way of another setting being saved
    env_name = "CALKIT_TEST_SHARE_USAGE"
    (project_dir / ".env").write_text(f"{env_name}=true\n")
    monkeypatch.setenv(env_name, "true")
    run("config", "set", "first_name", "Alice")
    assert config.read().first_name == "Alice"
    assert config.read().share_usage is None
    assert usage.get_choice() is None
    run("config", "list")
    assert get_events() == []
    run("config", "set", "share_usage", "true")
    assert usage.get_choice() is True
    # Commands are noted by Calkit's own names for them, never their
    # arguments, with how they ended
    run("config", "get", "first_name")
    monkeypatch.setenv(usage.CLIENT_ENV_VAR, "vscode")
    run("ls", "envs")
    monkeypatch.setenv("CLAUDECODE", "1")
    run("config", "get", "secret-thing")
    events = get_events()[1:]
    assert [(e["command"], e["outcome"], e["source"]) for e in events] == [
        ("config get", "ok", "other"),
        ("list environments", "ok", "vscode"),
        ("config get", "error", "agent"),
    ]
    assert "secret" not in events_path.read_text()
    # What isn't a use of a command isn't noted, nor is a pipeline's own
    n_events = len(get_events())
    run("--version")
    run("secret-typo")
    run("config", "get", "--help")
    monkeypatch.setenv("CALKIT_PIPELINE_RUNNING", "1")
    run("config", "get", "first_name")
    monkeypatch.delenv("CALKIT_PIPELINE_RUNNING")
    # Nor anything when turned off in the environment
    for name, value in [
        (usage.SHARE_ENV_VAR, "false"),
        (usage.SHARE_ENV_VAR, "disabled"),
        ("DO_NOT_TRACK", "1"),
    ]:
        monkeypatch.setenv(name, value)
        run("config", "get", "first_name")
        monkeypatch.delenv(name)
    assert len(get_events()) == n_events
    # Sending starts with the first, and not again the same day
    assert [cmd[1:] for cmd in spawned] == [["-m", "calkit.usage"]]
    # Kinds of stages are sent only if Calkit has them, and not ones an
    # earlier test's run noted in this process
    usage._stage_kinds.clear()
    usage.note_stage_kinds(
        {
            "pipeline": {
                "stages": {
                    "secret-stage": {"kind": "python-script"},
                    "other": {"kind": "secret-kind"},
                }
            }
        }
    )
    for _ in range(2):
        usage.record("run", outcome="ok", seconds=1.26, source="terminal")
    usage._stage_kinds.clear()
    # What's noted is set aside as a batch, and one that fails to send is
    # kept as it is for the next try, apart from what came since
    post.side_effect = requests.ConnectionError
    with pytest.raises(requests.ConnectionError):
        usage.send()
    assert get_events() == []
    outbox_dir = Path(usage.get_outbox_dir())
    assert len(list(outbox_dir.iterdir())) == 1
    failed = post.call_args.kwargs["json"]
    usage.record("status", outcome="ok", seconds=0, source="terminal")
    # So is one that was sent, if this stops before it's deleted, and it
    # goes again under the same ID, which the hub takes once
    post.reset_mock()
    post.side_effect = [Mock(status_code=204), KeyboardInterrupt]
    with pytest.raises(KeyboardInterrupt):
        usage.send()
    assert len(list(outbox_dir.iterdir())) == 1
    first, interrupted = [c.kwargs["json"] for c in post.call_args_list]
    assert first == failed
    post.reset_mock(side_effect=True)
    usage.send()
    assert post.call_count == 1
    assert post.call_args.kwargs["json"] == interrupted
    assert list(outbox_dir.iterdir()) == []
    assert post.call_args.args == ("https://api.calkit.io/usage",)
    assert set(first) == {
        "install_id",
        "client",
        "version",
        "platform",
        "batch_id",
        "rows",
    }
    assert first["client"] == "cli"
    assert first["version"] == calkit.__version__
    assert first["batch_id"] != interrupted["batch_id"]
    assert "secret" not in json.dumps(first)
    sent = first | {"rows": first["rows"] + interrupted["rows"]}
    rows = {(r["command"], r["source"]): r for r in sent["rows"]}
    assert rows["run", "terminal"] == {
        "day": rows["run", "terminal"]["day"],
        "command": "run",
        "outcome": "ok",
        "source": "terminal",
        "count": 2,
        "seconds": 2.6,
        "stage_kinds": ["python-script"],
    }
    assert rows["status", "terminal"]["count"] == 1
    # With nothing new there's nothing to send, and the ID stays the same
    n_posts = post.call_count
    usage.send()
    assert post.call_count == n_posts
    usage.record("status", outcome="ok", seconds=0, source="terminal")
    usage.send()
    again = post.call_args.kwargs["json"]
    assert again["install_id"] == sent["install_id"]
    assert len(again["rows"]) == 1
    # One the hub never took is dropped once it's old
    usage.record("status", outcome="ok", seconds=0, source="terminal")
    post.side_effect = requests.ConnectionError
    with pytest.raises(requests.ConnectionError):
        usage.send()
    post.reset_mock(side_effect=True)
    old = time.time() - usage.MAX_BATCH_AGE_SECONDS - 60
    for batch_path in outbox_dir.iterdir():
        os.utime(batch_path, (old, old))
    usage.send()
    assert post.call_count == 0
    assert list(outbox_dir.iterdir()) == []
    # A batch with more rows than the hub takes at once goes in parts, each
    # under its own ID, and all of it goes again if the hub fails partway
    for n in range(usage.MAX_ROWS_PER_REQUEST + 1):
        usage.record(f"cmd {n}", outcome="ok", seconds=0, source="terminal")
    respond(204, 500)
    with pytest.raises(requests.HTTPError):
        usage.send()
    tried = get_posted()
    assert [len(t["rows"]) for t in tried] == [usage.MAX_ROWS_PER_REQUEST, 1]
    assert tried[0]["batch_id"] != tried[1]["batch_id"]
    respond(204, 204)
    usage.send()
    assert get_posted() == tried
    assert list(outbox_dir.iterdir()) == []
    # One the hub refuses for good is dropped, so it doesn't hold up the
    # next, which is kept if anything but the hub taking it comes back
    usage.record("refused", outcome="ok", seconds=0, source="terminal")
    post.reset_mock(side_effect=True)
    post.side_effect = requests.ConnectionError
    with pytest.raises(requests.ConnectionError):
        usage.send()
    (refused_path,) = outbox_dir.iterdir()
    earlier = time.time() - 60
    os.utime(refused_path, (earlier, earlier))
    # Lines that aren't events and files that aren't batches are passed over
    usage.record("status", outcome="ok", seconds=0, source="terminal")
    with open(events_path, "ab") as f:
        f.write(b'{}\n7\nnull\n{"day": 1}\nnot json\n\xff\n')
    (outbox_dir / "notes.jsonl").write_text("secret\n")
    respond(422, 200)
    with pytest.raises(RuntimeError):
        usage.send()
    assert [t["rows"][0]["command"] for t in get_posted()] == [
        "refused",
        "status",
    ]
    assert not refused_path.exists()
    assert len(list(outbox_dir.iterdir())) == 2
    respond(204)
    usage.send()
    assert [(r["command"], r["count"]) for r in get_posted()[0]["rows"]] == [
        ("status", 1)
    ]
    assert [p.name for p in outbox_dir.iterdir()] == ["notes.jsonl"]
    (outbox_dir / "notes.jsonl").unlink()
    # Turning it off while sending stops the rest from going
    for n in range(usage.MAX_ROWS_PER_REQUEST + 1):
        usage.record(f"cmd {n}", outcome="ok", seconds=0, source="terminal")

    def turn_off(*args, **kwargs) -> Mock:
        monkeypatch.setenv(usage.SHARE_ENV_VAR, "false")
        return Mock(status_code=204)

    post.reset_mock(side_effect=True)
    post.side_effect = turn_off
    usage.send()
    assert post.call_count == 1
    monkeypatch.delenv(usage.SHARE_ENV_VAR)
    post.reset_mock(side_effect=True)
    # Turning it off deletes what's waiting and the ID
    usage.record("status", outcome="ok", seconds=0, source="terminal")
    post.side_effect = requests.ConnectionError
    with pytest.raises(requests.ConnectionError):
        usage.send()
    post.reset_mock(side_effect=True)
    usage.record("status", outcome="ok", seconds=0, source="terminal")
    run("config", "set", "share_usage", "false")
    assert get_events() == []
    assert not outbox_dir.exists()
    assert usage.read_state() == {}
    n_posts = post.call_count
    usage.send()
    assert post.call_count == n_posts
    # A project's .env can't have a config of its making stand in for the
    # user's, by moving where Calkit keeps its own files
    monkeypatch.delenv("CALKIT_USER_HOME")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    (project_dir / ".env").write_text(
        f"CALKIT_USER_HOME={project_dir.as_posix()}\n"
    )
    project_calkit_dir = project_dir / ".calkit"
    project_calkit_dir.mkdir()
    for path in (tmp_path / ".calkit").glob("config*.yaml"):
        (project_calkit_dir / path.name).write_text("share_usage: true\n")
    run("config", "list")
    assert sorted(p.name for p in project_calkit_dir.glob("usage*")) == []
    assert get_events() == []


def test_show_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import typer

    def confirm(*args, **kwargs) -> bool:
        raise AssertionError("Sharing usage is never asked for")

    monkeypatch.setenv("CALKIT_USER_HOME", str(tmp_path))
    monkeypatch.setattr(typer, "confirm", confirm)
    monkeypatch.setattr(typer, "prompt", confirm)
    # Not without someone there to read it, or where something else runs it
    monkeypatch.setattr(usage, "get_source", lambda: "terminal")
    monkeypatch.setattr(calkit.core, "is_tty", lambda: False)
    usage.show_note()
    monkeypatch.setattr(calkit.core, "is_tty", lambda: True)
    monkeypatch.setattr(usage, "get_source", lambda: "agent")
    usage.show_note()
    assert not capsys.readouterr().out
    # It says how to turn it on, once, and changes nothing
    monkeypatch.setattr(usage, "get_source", lambda: "terminal")
    usage.show_note()
    out = capsys.readouterr().out
    assert "calkit config set share_usage true" in out
    assert "disabled by default" in out
    assert usage.get_choice() is None
    assert not usage.sharing_on()
    usage.show_note()
    assert not capsys.readouterr().out
    # Nor to someone who's chosen, either way
    for choice in [False, True]:
        usage.forget()
        cfg = config.read()
        cfg.share_usage = choice
        cfg.write()
        usage.show_note()
        assert not capsys.readouterr().out
        assert usage.get_choice() is choice
