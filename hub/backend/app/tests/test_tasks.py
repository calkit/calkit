"""Tests for the warm queue."""

import app.tasks


class _Queue:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def enqueue(self, func, *args, **kwargs):
        self.calls.append({"func": func, "args": args, **kwargs})


def test_enqueue_warm_is_optional_and_coalesces(monkeypatch):
    # No queue configured is a supported way to run: nothing is queued, and
    # the caller is told so rather than being handed an error
    monkeypatch.setattr(app.tasks, "get_queue", lambda: None)
    assert app.tasks.enqueue_warm("Owner", "Proj") is False

    queue = _Queue()
    monkeypatch.setattr(app.tasks, "get_queue", lambda: queue)
    assert app.tasks.enqueue_warm("Owner", "Proj") is True
    call = queue.calls[0]
    assert call["func"] == "app.warm.warm_project"
    assert call["args"] == ("Owner", "Proj", False)
    # A push that moved data rather than code runs even at a warm commit
    app.tasks.enqueue_warm("Owner", "Proj", force=True)
    assert queue.calls[1]["args"] == ("Owner", "Proj", True)
    # The id is the project, so a burst of pushes leaves one pending warm
    # rather than one per push, and it survives RQ's rules for an id
    assert call["job_id"] == "warm-owner_2f_proj"
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789_-")
    assert set(call["job_id"]) <= allowed
    # A slug with characters RQ won't take still produces a usable id, and
    # names that differ only in those characters don't share one, e.g., a
    # subproject and a project named like it
    ids = []
    for owner, name in [
        ("My.Org", "a/b c"),
        ("o", "paper~figs"),
        ("o", "paper-figs"),
        ("o", "paper_figs"),
    ]:
        app.tasks.enqueue_warm(owner, name)
        ids.append(queue.calls[-1]["job_id"])
        assert set(ids[-1]) <= allowed
    assert len(set(ids)) == len(ids)

    # A queue that refuses the job doesn't take the request down with it:
    # warming is an optimization
    class _Broken:
        def enqueue(self, *a, **k):
            raise ConnectionError("queue is down")

    monkeypatch.setattr(app.tasks, "get_queue", lambda: _Broken())
    assert app.tasks.enqueue_warm("Owner", "Proj") is False


def test_startup_warms_are_bounded(monkeypatch):
    # Zero means don't, and it's checked before any database work
    monkeypatch.setattr(
        app.tasks,
        "enqueue_warm",
        lambda *a: (_ for _ in ()).throw(AssertionError("should not run")),
    )
    assert app.tasks.enqueue_startup_warms(0) == 0
