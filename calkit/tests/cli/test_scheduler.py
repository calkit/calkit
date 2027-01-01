"""Tests for ``calkit.cli.scheduler``."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import typer

import calkit
import calkit.cli.scheduler as sched
from calkit.cli.scheduler import (
    _active_job_ids,
    _build_job_command,
    _build_pbs_submit,
    _build_slurm_submit,
    _count_queued_jobs,
    _finalize_job,
    _is_active,
    _load_jobs,
    _mock_enabled,
    _mock_submit,
    _parse_slurm_exit_code,
    _poll_job,
    _record_job,
    _record_job_result,
    _sanitize_pbs_job_name,
    _slurm_exit_code,
    _wait_for_output_file,
    _wait_until_done,
    record_interactive_job,
)


def test_record_job(tmp_dir):
    # Reading before anything is recorded returns an empty mapping.
    assert _load_jobs() == {}
    # Writes accumulate by key rather than overwriting prior records.
    _record_job("a", {"job_id": "1"})
    _record_job("b", {"job_id": "2"})
    assert set(_load_jobs()) == {"a", "b"}
    # Concurrent writers each persist their own uniquely named record; SQLite
    # gives atomic per-key writes so none clobber the others.
    names = [f"job{i}" for i in range(50)]
    with ThreadPoolExecutor(max_workers=10) as executor:
        list(
            executor.map(
                lambda n: _record_job(n, {"job_id": n}),
                names,
            )
        )
    jobs = _load_jobs()
    assert set(jobs) == {"a", "b", *names}
    for n in names:
        assert jobs[n] == {"job_id": n}
    # Job records live under the always-ignored .calkit/local tree.
    assert os.path.isfile(".calkit/local/scheduler-jobs.db")


def test_sanitize_pbs_job_name():
    # Plain names are returned unchanged.
    assert _sanitize_pbs_job_name("stage") == "stage"
    # Matrix-iterated names contain ``@`` and ``,`` which qsub rejects
    # with "illegal -N value" — both get replaced with underscores.
    assert (
        _sanitize_pbs_job_name(
            "integrate-slice-halves@flat,Re10000,AoA20,14800,15000"
        )
        == "integrate-slice-halves_flat_Re10000_AoA20_14800_15000"
    )
    # Other PBS-disallowed characters (spaces, slashes, colons) are also
    # replaced so callers don't have to think about which scheduler is
    # downstream when picking stage names.
    assert _sanitize_pbs_job_name("name with spaces") == "name_with_spaces"
    assert _sanitize_pbs_job_name("a/b:c") == "a_b_c"
    # Allowed punctuation passes through.
    assert _sanitize_pbs_job_name("ok-name_1.2+3") == "ok-name_1.2+3"
    # PBS Pro caps job names at 236 characters; sanitize truncates.
    assert len(_sanitize_pbs_job_name("a" * 500)) == 236


def test_mock_enabled(monkeypatch):
    # Absent or falsey values keep the real scheduler backend.
    monkeypatch.delenv("CALKIT_MOCK_SCHEDULER", raising=False)
    assert _mock_enabled() is False
    for falsey in ("", "0", "false", "no"):
        monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", falsey)
        assert _mock_enabled() is False
    for truthy in ("1", "true", "yes"):
        monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", truthy)
        assert _mock_enabled() is True


def test_build_job_command():
    # A command is run as-is (with its args), no interpreter prefix.
    assert (
        _build_job_command("echo", ["hi"], setup_cmds=[], is_command=True)
        == "echo hi"
    )
    # Setup commands are chained before the target.
    assert (
        _build_job_command(
            "echo", ["hi"], setup_cmds=["module load foo"], is_command=True
        )
        == "module load foo && echo hi"
    )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: mock scheduler invokes a .sh script directly; not portable to Windows",
)
def test_mock_submit_runs_job_locally(tmp_dir, monkeypatch):
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    with open("job.sh", "w") as f:
        f.write('echo "hello $1" > result.txt\n')
    command = _build_job_command(
        "job.sh", ["world"], setup_cmds=[], is_command=False
    )
    job_id = "testjob"
    pid = _mock_submit(job_id=job_id, job_command=command, log_path="job.log")
    # run_batch records the job so liveness checks can find its PID.
    _record_job("sweep@x", {"job_id": job_id, "pid": pid, "kind": "slurm"})
    # The job is briefly active, then the sentinel flips it to inactive.
    deadline = time.time() + 10
    while _is_active("slurm", job_id) and time.time() < deadline:
        time.sleep(0.05)
    assert not _is_active("slurm", job_id)
    with open("result.txt") as f:
        assert f.read().strip() == "hello world"
    # Mock state stays under the always-ignored .calkit/local tree.
    assert os.path.isfile(".calkit/local/mock-scheduler/testjob.status")


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: mock scheduler invokes a .sh script directly; not portable to Windows",
)
def test_wait_until_done_cancels_on_interrupt(tmp_dir, monkeypatch):
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    # A long-running job stays active while we wait on it
    with open("job.sh", "w") as f:
        f.write("sleep 30\n")
    command = _build_job_command("job.sh", [], setup_cmds=[], is_command=False)
    job_id = "waitjob"
    pid = _mock_submit(job_id=job_id, job_command=command, log_path="job.log")
    _record_job("sweep@x", {"job_id": job_id, "pid": pid, "kind": "slurm"})
    assert _is_active("slurm", job_id)

    # Simulate Ctrl+C while waiting by raising from the poll sleep
    def _interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(sched.time, "sleep", _interrupt)
    with pytest.raises(typer.Exit) as exc:
        _wait_until_done("slurm", job_id, "sweep@x")
    assert exc.value.exit_code == 130
    # The interrupt should have canceled the job rather than leaving it running
    assert not _is_active("slurm", job_id)
    # The record must also be removed so the next run resubmits the job rather
    # than finding it gone from the queue with no exit status and wrongly
    # treating the canceled job as a success.
    assert "sweep@x" not in _load_jobs()


def test_build_pbs_submit():
    # qsub's ``-N`` receives a sanitized version of the name so a matrix
    # iterated stage name (with ``@`` and ``,``) submits successfully,
    # and the job script ``cd``s into ``$PBS_O_WORKDIR`` because PBS
    # jobs otherwise start in the user's ``$HOME``.
    cmd, script = _build_pbs_submit(
        name="run@a,b",
        target="echo",
        args=["hi"],
        options=[],
        setup_cmds=[],
        log_path="/tmp/run.out",
        is_command=True,
    )
    n_idx = cmd.index("-N")
    assert cmd[n_idx + 1] == "run_a_b"
    assert script == 'cd "$PBS_O_WORKDIR" && echo hi'
    # With setup commands, the cd still runs first so relative paths in
    # the setup chain (e.g. ``source .venv/bin/activate``) resolve.
    _, script_with_setup = _build_pbs_submit(
        name="run",
        target="echo",
        args=["hi"],
        options=[],
        setup_cmds=["module load foo"],
        log_path="/tmp/run.out",
        is_command=True,
    )
    assert script_with_setup == (
        'cd "$PBS_O_WORKDIR" && module load foo && echo hi'
    )


def test_build_slurm_submit_keeps_name():
    # SLURM accepts ``@`` and ``,`` in ``--job-name``, and ``sbatch``
    # defaults the working directory to the submission directory, so
    # neither name sanitization nor an explicit ``cd`` is needed.
    cmd, _ = _build_slurm_submit(
        name="run@a,b",
        target="echo",
        args=["hi"],
        options=[],
        setup_cmds=[],
        log_path="/tmp/run.out",
        is_command=True,
    )
    j_idx = cmd.index("--job-name")
    assert cmd[j_idx + 1] == "run@a,b"


def test_poll_job_pbs(monkeypatch):
    # PBS is polled in two steps: plain `qstat -f` for the active queue, then
    # `qstat -x -f` for the finished-job history view. The fake dispatches on
    # whether `-x` is present so each step can be simulated independently, the
    # way a real PBS Pro server answers them.
    active: dict = {}
    history: dict = {}

    def _fake_run(cmd, *args, **kwargs):
        outcomes = history if "-x" in cmd else active
        return subprocess.CompletedProcess(
            cmd,
            returncode=outcomes["returncode"],
            stdout=outcomes.get("stdout", ""),
            stderr=outcomes.get("stderr", ""),
        )

    monkeypatch.setattr(sched.subprocess, "run", _fake_run)
    # A running job (state R) is active with no exit code yet, and resolves
    # from the active queue alone---the history view is never consulted.
    active.update(returncode=0, stdout="    job_state = R\n", stderr="")
    history.clear()
    assert _poll_job("pbs", "1.pbs") == (True, None)
    # The reported bug: on PBS Pro a finished job leaves the active queue and
    # is shown only under `qstat -x`, where it appears as state F with its
    # Exit_status. Plain `qstat -f` errors with a message that is NOT "unknown
    # job", which used to be read as "still active" and hang the wait forever.
    active.update(
        returncode=1,
        stdout="",
        stderr="qstat: 1.pbs Job has finished, use -x to obtain historical "
        "job information\n",
    )
    history.update(
        returncode=0, stdout="    job_state = F\n    Exit_status = 0\n"
    )
    assert _poll_job("pbs", "1.pbs") == (False, 0)
    # A non-zero exit code from the finished job is reported back so the caller
    # can fail the stage.
    history.update(
        returncode=0, stdout="    job_state = F\n    Exit_status = 137\n"
    )
    assert _poll_job("pbs", "1.pbs") == (False, 137)
    # On Torque a completed job lingers in the active queue as state C with its
    # exit status, so it is done without ever needing the history view.
    active.update(
        returncode=0, stdout="    job_state = C\n    exit_status = 137\n"
    )
    history.update(returncode=1, stdout="", stderr="should not be reached\n")
    assert _poll_job("pbs", "1.pbs") == (False, 137)
    # A finished job whose record lacks an exit status yields an unknown code.
    active.update(returncode=1, stdout="", stderr="qstat: Unknown Job Id\n")
    history.update(returncode=0, stdout="    job_state = F\n")
    assert _poll_job("pbs", "1.pbs") == (False, None)
    # Once purged from history too, both views error with "unknown job": done,
    # but with no way to recover the exit status.
    active.update(
        returncode=1, stdout="", stderr="qstat: Unknown Job Id 1.pbs\n"
    )
    history.update(
        returncode=1, stdout="", stderr="qstat: Unknown Job Id 1.pbs\n"
    )
    assert _poll_job("pbs", "1.pbs") == (False, None)
    # A transient qstat failure (busy/unreachable server) on both views is NOT
    # completion: treating it as done would stop the wait while the job still
    # runs, so the job is reported active and the caller keeps polling.
    active.update(
        returncode=1, stdout="", stderr="qstat: cannot connect to server\n"
    )
    history.update(
        returncode=1, stdout="", stderr="qstat: cannot connect to server\n"
    )
    assert _poll_job("pbs", "1.pbs") == (True, None)
    # `_is_active` is a thin wrapper that drops the exit code.
    assert _is_active("pbs", "1.pbs")


def test_poll_job_slurm(monkeypatch):
    queue: dict = {}

    def _fake_run(cmd, *args, **kwargs):
        if cmd[0] == "squeue":
            return subprocess.CompletedProcess(
                cmd,
                queue["returncode"],
                stdout=queue.get("stdout", ""),
                stderr=queue.get("stderr", ""),
            )
        # Any exit-code lookup (scontrol/sacct) reports a clean completion.
        return subprocess.CompletedProcess(
            cmd, 0, stdout="JobState=COMPLETED ExitCode=0:0", stderr=""
        )

    monkeypatch.setattr(sched.subprocess, "run", _fake_run)
    # A header row plus a job row means the job is still active.
    queue.update(returncode=0, stdout="JOBID ST\n1 R\n", stderr="")
    assert _poll_job("slurm", "1") == (True, None)
    # Just the header means the job has left the queue; its exit code is read.
    queue.update(returncode=0, stdout="JOBID ST\n")
    assert _poll_job("slurm", "1") == (False, 0)
    # A non-zero squeue reporting an invalid job id means it is gone.
    queue.update(
        returncode=1,
        stdout="",
        stderr="slurm_load_jobs error: Invalid job id specified\n",
    )
    assert _poll_job("slurm", "1") == (False, 0)
    # Any other squeue failure is transient: keep waiting rather than ending
    # the wait early while the job may still be running.
    queue.update(
        returncode=1, stdout="", stderr="slurm_load_jobs error: timeout\n"
    )
    assert _poll_job("slurm", "1") == (True, None)


def test_wait_for_output_file(tmp_dir, monkeypatch):
    # Drive the clock and the file's appearance from a scripted sequence of
    # poll ticks so the test is deterministic and does not actually sleep.
    log_path = "job.out"
    ticks = {"n": 0}

    def _fake_sleep(_seconds):
        ticks["n"] += 1
        # The file appears mid-wait, then grows once, then holds steady.
        if ticks["n"] == 2:
            with open(log_path, "w") as f:
                f.write("partial")
        elif ticks["n"] == 3:
            with open(log_path, "w") as f:
                f.write("partial and then some more")

    monkeypatch.setattr(sched.time, "sleep", _fake_sleep)
    monkeypatch.setattr(sched.time, "monotonic", lambda: float(ticks["n"]))
    # Returns only after the size repeats across polls, i.e. once the file has
    # stopped growing---never while it is missing or mid-write.
    _wait_for_output_file(log_path, timeout=100)
    with open(log_path) as f:
        assert f.read() == "partial and then some more"
    # A file that never appears returns once the timeout elapses rather than
    # hanging, leaving DVC to surface the real (missing-output) state.
    os.remove(log_path)
    ticks["n"] = 0
    monkeypatch.setattr(
        sched.time, "sleep", lambda _s: ticks.__setitem__("n", ticks["n"] + 1)
    )
    _wait_for_output_file("never.out", timeout=3)
    assert not os.path.exists("never.out")


def test_parse_slurm_exit_code():
    # SLURM reports "<code>:<signal>"; a clean exit has signal 0.
    assert _parse_slurm_exit_code("0:0") == 0
    assert _parse_slurm_exit_code("1:0") == 1
    # A job killed by a signal (e.g. OOM, walltime) is a failure even when the
    # exit code is 0; the signal is folded into a conventional 128+N code.
    assert _parse_slurm_exit_code("0:9") == 137
    # Malformed values yield an unknown (None) rather than a bogus code.
    assert _parse_slurm_exit_code("oops") is None


def test_slurm_exit_code(monkeypatch):
    responses: dict = {}

    def _fake_run(cmd, *args, **kwargs):
        key = cmd[0]
        rc, out = responses.get(key, (1, ""))
        return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")

    monkeypatch.setattr(sched.subprocess, "run", _fake_run)
    # scontrol is preferred: a completed job reports exit 0.
    responses["scontrol"] = (0, "JobId=5 JobState=COMPLETED ExitCode=0:0")
    assert _slurm_exit_code("5") == 0
    # A failed job reports its non-zero code.
    responses["scontrol"] = (0, "JobId=5 JobState=FAILED ExitCode=2:0")
    assert _slurm_exit_code("5") == 2
    # When scontrol has dropped the job, sacct is consulted instead.
    responses["scontrol"] = (1, "")
    responses["sacct"] = (0, "FAILED|1:0\nFAILED|1:0\n")
    assert _slurm_exit_code("5") == 1
    # Neither source knows the job: the outcome is unknown.
    responses["sacct"] = (0, "")
    assert _slurm_exit_code("5") is None


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: mock scheduler invokes a .sh script directly; not portable to Windows",
)
def test_poll_job_mock_exit_code(tmp_dir, monkeypatch):
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    # A failing job records its non-zero exit code, which the poll reports.
    with open("job.sh", "w") as f:
        f.write("exit 3\n")
    command = _build_job_command("job.sh", [], setup_cmds=[], is_command=False)
    job_id = "failjob"
    pid = _mock_submit(job_id=job_id, job_command=command, log_path="job.log")
    _record_job("sweep@x", {"job_id": job_id, "pid": pid, "kind": "slurm"})
    deadline = time.time() + 10
    while _poll_job("slurm", job_id)[0] and time.time() < deadline:
        time.sleep(0.05)
    assert _poll_job("slurm", job_id) == (False, 3)


def test_finalize_job(tmp_dir, monkeypatch):
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    # A zero exit code finishes cleanly with no error raised.
    _finalize_job("sweep@x", "id", 0, "job.log")
    # A non-zero exit code fails the command so DVC marks the stage failed.
    with pytest.raises(typer.Exit) as exc:
        _finalize_job("sweep@x", "id", 7, "job.log")
    assert exc.value.exit_code == 1
    # An unknown exit code only warns---the stage's declared outputs decide.
    _finalize_job("sweep@x", "id", None, "job.log")


def test_record_job_result(tmp_dir):
    # Updating before anything is recorded is a no-op (nothing to attach to).
    _record_job_result("sweep@x", 0)
    assert _load_jobs() == {}
    # A definite exit code is attached to the existing record, along with a
    # completion timestamp, without disturbing the other fields.
    _record_job("sweep@x", {"job_id": "1", "deps": ["a.txt"]})
    _record_job_result("sweep@x", 7)
    info = _load_jobs()["sweep@x"]
    assert info["exit_code"] == 7
    assert info["deps"] == ["a.txt"]
    assert info["finished_at"]
    # A canceled-and-deleted job is not resurrected by a later result.
    _record_job_result("gone", 0)
    assert "gone" not in _load_jobs()


def test_active_job_ids_slurm(monkeypatch):
    calls: list[list[str]] = []
    result: dict = {}

    def _fake_run(cmd, *args, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            result["returncode"],
            stdout=result.get("stdout", ""),
            stderr=result.get("stderr", ""),
        )

    monkeypatch.setattr(sched.subprocess, "run", _fake_run)
    # An empty set of jobs never queries the scheduler at all.
    assert _active_job_ids("slurm", []) == set()
    assert calls == []
    # Occupancy for many jobs is answered by a single `squeue --me` call, and
    # only the ids we asked about are returned.
    result.update(returncode=0, stdout="1\n3\n99\n")
    assert _active_job_ids("slurm", ["1", "2", "3"]) == {"1", "3"}
    assert len(calls) == 1
    assert calls[0][:2] == ["squeue", "--me"]
    # Array and step ids belong to the job we recorded.
    result.update(returncode=0, stdout="7_2\n8.batch\n")
    assert _active_job_ids("slurm", ["7", "8"]) == {"7", "8"}
    # If squeue fails we fall back to polling each job rather than reporting
    # an empty queue we never confirmed---which would let submissions through.
    calls.clear()
    result.update(returncode=1, stdout="", stderr="squeue: error: timeout\n")
    assert _active_job_ids("slurm", ["1", "2"]) == {"1", "2"}
    assert len(calls) > 1


def test_count_queued_jobs(tmp_dir, monkeypatch):
    active = {"1", "2", "3", "4", "5"}
    monkeypatch.setattr(
        sched,
        "_active_job_ids",
        lambda kind, job_ids: {j for j in job_ids if j in active},
    )
    _record_job("a", {"kind": "slurm", "environment": "hpc", "job_id": "1"})
    _record_job("b", {"kind": "slurm", "environment": "hpc", "job_id": "2"})
    # A job in another environment does not count against this one's limit.
    _record_job("c", {"kind": "slurm", "environment": "other", "job_id": "3"})
    assert _count_queued_jobs("hpc", exclude="none") == 2
    # Our own prior record is excluded, so a resubmission does not count
    # itself against the limit.
    assert _count_queued_jobs("hpc", exclude="a") == 1
    # A job already observed to have finished is not in the queue, even if
    # the scheduler still lists it.
    _record_job(
        "d",
        {
            "kind": "slurm",
            "environment": "hpc",
            "job_id": "4",
            "exit_code": 0,
        },
    )
    assert _count_queued_jobs("hpc", exclude="none") == 2
    # Records predating environment tracking are counted rather than ignored:
    # over-counting delays a submission, under-counting floods the queue.
    _record_job("e", {"kind": "slurm", "job_id": "5"})
    assert _count_queued_jobs("hpc", exclude="none") == 3
    # Interactive sessions don't take a slot from pipeline jobs
    active.add("6")
    _record_job("f", {"kind": "slurm", "job_id": "6", "interactive": True})
    assert _count_queued_jobs("hpc", exclude="none") == 3


def test_record_interactive_job(tmp_dir, monkeypatch):
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    monkeypatch.delenv("PBS_JOBID", raising=False)
    # Outside a scheduler job, nothing is recorded
    with open("calkit.yaml", "w") as f:
        f.write("name: test\n")
    record_interactive_job("jupyter")
    assert _load_jobs() == {}
    # Inside a SLURM job, the allocation is recorded, once however many
    # sessions it runs
    monkeypatch.setenv("SLURM_JOB_ID", "123")
    record_interactive_job("jupyter")
    record_interactive_job("jupyter")
    jobs = _load_jobs()
    assert list(jobs) == ["jupyter:123"]
    assert jobs["jupyter:123"]["kind"] == "slurm"
    assert jobs["jupyter:123"]["job_id"] == "123"
    assert jobs["jupyter:123"]["interactive"]
    # PBS jobs too
    monkeypatch.delenv("SLURM_JOB_ID")
    monkeypatch.setenv("PBS_JOBID", "456.server")
    record_interactive_job("jupyter")
    assert _load_jobs()["jupyter:456.server"]["kind"] == "pbs"
    # Outside a project, there's nowhere to record it
    os.remove("calkit.yaml")
    monkeypatch.setenv("PBS_JOBID", "789.server")
    record_interactive_job("jupyter")
    assert "jupyter:789.server" not in _load_jobs()


def test_get_queue(tmp_dir, monkeypatch, capsys):
    monkeypatch.delenv(sched.MOCK_ENV_VAR, raising=False)
    calls = []
    monkeypatch.setattr(
        sched.subprocess, "run", lambda cmd, **kwargs: calls.append(cmd)
    )
    active = {"1", "3"}
    monkeypatch.setattr(
        sched,
        "_active_job_ids",
        lambda kind, job_ids: {j for j in job_ids if j in active},
    )
    with pytest.raises(typer.Exit):
        sched.get_queue()
    assert "No jobs found" in capsys.readouterr().out
    _record_job("stage", {"kind": "slurm", "job_id": "1"})
    _record_job("old-stage", {"kind": "slurm", "job_id": "2"})
    _record_job(
        "jupyter:3", {"kind": "slurm", "job_id": "3", "interactive": True}
    )
    _record_job(
        "jupyter:4", {"kind": "slurm", "job_id": "4", "interactive": True}
    )
    sched.get_queue()
    # Only live jobs are queried, since squeue errors on purged IDs
    assert calls == [["squeue", "-j", "1,3"]]
    # Interactive sessions that ended are dropped; pipeline records stay
    assert set(_load_jobs()) == {"stage", "old-stage", "jupyter:3"}
    # Nothing live
    active.clear()
    calls.clear()
    with pytest.raises(typer.Exit):
        sched.get_queue()
    assert "No queued or running jobs" in capsys.readouterr().out
    assert calls == []
    assert set(_load_jobs()) == {"stage", "old-stage"}


def test_queue_slot_waits_for_room(tmp_dir, monkeypatch):
    # No limit means no waiting and no queue queries.
    monkeypatch.setattr(
        sched,
        "_count_queued_jobs",
        lambda *a, **kw: pytest.fail("should not check occupancy"),
    )
    with sched._queue_slot("hpc", "job", None):
        pass

    # 0 is how the limit is cleared, so it means no limit rather than
    # "never submit anything".
    with sched._queue_slot("hpc", "job", 0):
        pass

    # With a limit, the slot is granted immediately when there is room. Room
    # is confirmed twice: once cheaply without the lock, then again under it.
    counts = iter([0, 0])
    monkeypatch.setattr(
        sched, "_count_queued_jobs", lambda *a, **kw: next(counts)
    )
    entered = False
    with sched._queue_slot("hpc", "job", 2):
        entered = True
    assert entered

    # A full queue blocks until a slot frees up, rather than submitting.
    counts = iter([2, 2, 1, 1])
    sleeps: list[float] = []
    monkeypatch.setattr(
        sched, "_count_queued_jobs", lambda *a, **kw: next(counts)
    )
    monkeypatch.setattr(sched.time, "sleep", sleeps.append)
    with sched._queue_slot("hpc", "job", 2):
        pass
    assert len(sleeps) == 2
    # Waiters jitter their polling so a capped sweep's worth of them does not
    # wake and query the scheduler in lockstep.
    interval = (
        sched.MOCK_QUEUE_SLOT_POLL_INTERVAL
        if sched._mock_enabled()
        else sched.QUEUE_SLOT_POLL_INTERVAL
    )
    jitter = sched.QUEUE_SLOT_POLL_JITTER
    assert all(
        interval * (1 - jitter) <= s <= interval * (1 + jitter) for s in sleeps
    )
    assert len(set(sleeps)) == len(sleeps)

    # A slot claimed by another process between the unlocked check and the
    # locked one is not double-booked; we keep waiting instead.
    counts = iter([1, 2, 1, 1])
    sleeps.clear()
    monkeypatch.setattr(
        sched, "_count_queued_jobs", lambda *a, **kw: next(counts)
    )
    with sched._queue_slot("hpc", "job", 2):
        pass
    assert len(sleeps) == 1


def test_queue_slot_rejects_bad_limits(tmp_dir, monkeypatch):
    # max_concurrent_jobs comes straight out of calkit.yaml without going
    # through the model, so a hand-edited value can be anything. A limit we
    # cannot honor must fail loudly---waiting forever on a condition that can
    # never come true would look like a hung pipeline.
    monkeypatch.setattr(
        sched,
        "_count_queued_jobs",
        lambda *a, **kw: pytest.fail("should not check occupancy"),
    )
    for bad in [-1, "2", 1.5, True]:
        with pytest.raises(typer.Exit):
            with sched._queue_slot("hpc", "job", bad):  # type: ignore
                pytest.fail("should not have been granted a slot")


def test_queue_lock_is_exclusive(tmp_dir):
    # A second holder cannot enter while the first is inside the block, which
    # is what stops concurrent submitters from claiming the same free slot.
    order: list[str] = []

    def _hold(label: str, hold_s: float) -> None:
        with sched._queue_lock():
            order.append(f"enter {label}")
            time.sleep(hold_s)
            order.append(f"exit {label}")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(_hold, "a", 0.3)
        time.sleep(0.05)
        second = executor.submit(_hold, "b", 0.0)
        first.result()
        second.result()
    # Whoever went first finished before the other started.
    assert order[0].startswith("enter")
    assert order[1] == order[0].replace("enter", "exit")


@pytest.mark.skipif(
    sys.platform == "win32", reason="The setup is a POSIX shell command"
)
def test_batch_on_a_switch_pick_reads_a_setup_file(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "environments": {
                    "here": {"kind": "system"},
                    "mach": {"kind": "switch", "switch": [{"use": "here"}]},
                }
            },
            f,
        )
    with open("setup.json", "w") as f:
        json.dump(["export CK_TEST_SETUP=from-file"], f)
    cmd = [
        "calkit",
        "scheduler",
        "batch",
        "--name",
        "job",
        "--environment",
        "mach",
        "--setup-file",
        "setup.json",
        "--log-path",
        "job.log",
        "--command",
        "--",
        "printenv",
        "CK_TEST_SETUP",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    with open("job.log") as f:
        assert "from-file" in f.read()
    # One or the other, so a stage's setup can't be given twice
    res = subprocess.run(
        cmd[:9] + ["--setup", "true"] + cmd[9:],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "not both" in res.stderr + res.stdout


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: mock scheduler is not yet Windows-compatible",
)
def test_batch_sent_to_a_remote_cluster(tmp_dir, monkeypatch):
    import calkit.cli.check
    import calkit.workspace

    subprocess.check_call(["calkit", "init"])
    envs = {
        "cluster": {
            "kind": "switch",
            "switch": [
                {"use": {"kind": "slurm", "host": "calkit-test.invalid"}}
            ],
        },
        "py": {"kind": "uv-venv", "path": "requirements.txt"},
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"environments": envs}, f)
    with open("requirements.txt", "w") as f:
        f.write("idna\n")
    # As if built, since its check is faked
    py_lock = calkit.environments.get_env_lock_fpath(envs["py"], "py")
    os.makedirs(os.path.dirname(py_lock))
    with open(py_lock, "w") as f:
        f.write("idna==3.10\n")
    job = ["calkit", "xenv", "-n", "py", "--no-check", "--", "true"]
    argv = [
        "calkit",
        "scheduler",
        "batch",
        "--name",
        "job",
        "--environment",
        "cluster",
        "--log-path",
        "job.log",
        "--command",
        "--",
        *job,
    ]
    sent: list[str] = []
    monkeypatch.setattr(
        calkit.workspace.Workspace, "from_env", lambda **kw: object()
    )
    monkeypatch.setattr(calkit.workspace, "resolve_wdir", lambda ws: ws)
    monkeypatch.setattr(
        calkit.workspace,
        "run_in_workspace",
        lambda workspace, command, **kw: sent.append(command),
    )

    def batch(argv: list[str]) -> None:
        monkeypatch.setattr(sys, "argv", argv)
        environment = argv[argv.index("--environment") + 1]
        try:
            # The job itself is left out, since its env isn't built
            sched.run_batch(
                name="job",
                target="true",
                environment=environment,
                args=[],
                log_path="job.log",
                is_command=True,
                check_inner_env="--check-inner-env" in argv,
            )
        except typer.Exit as e:
            # A job already finished is reused
            assert e.exit_code == 0

    # The cluster is sent the pick, and checks the inner env once before
    # submitting rather than in every job
    batch(argv)
    forwarded = sent[-1].split()
    assert forwarded[forwarded.index("--environment") + 1] == "cluster.1"
    assert "--check-inner-env" in forwarded
    assert "--no-check" in forwarded
    # There, the option defined in place is found, and the inner env is
    # checked once for all jobs
    checked: list[str] = []
    monkeypatch.setattr(
        calkit.cli.check,
        "check_environment",
        lambda env_name, **kw: checked.append(env_name),
    )
    monkeypatch.setattr(
        calkit.environments, "host_is_local", lambda host: True
    )
    monkeypatch.setenv(sched.MOCK_ENV_VAR, "1")
    for _ in range(2):
        batch(["calkit", *forwarded])
    assert checked == ["py"]
    assert os.path.isfile("job.log")


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: mock scheduler invokes a .sh script directly; not portable to Windows",
)
def test_concurrent_scheduler_prepass_skips_gated_stages(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    cases = {"iterate_over": [{"arg_name": "case", "values": ["a", "b"]}]}
    ck_info = {
        "environments": {
            "lab": {"kind": "system", "requirements": ["no-such-app-ck"]},
            "cluster": {"kind": "slurm", "host": "localhost"},
        },
        "pipeline": {
            "stages": {
                "sims": {
                    "kind": "shell-command",
                    "command": "echo rerun > raw-{case}.txt",
                    "environment": "lab",
                    "outputs": [{"path": "raw-{case}.txt", "storage": "git"}],
                }
                | cases,
                "each": {
                    "kind": "shell-command",
                    "command": "cat raw-{case}.txt > out-{case}.txt",
                    "environment": "cluster",
                    "inputs": ["raw-{case}.txt"],
                    "outputs": [{"path": "out-{case}.txt", "storage": "git"}],
                }
                | cases,
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    for path in ["raw-a.txt", "out-a.txt", "out-b.txt"]:
        with open(path, "w") as f:
            f.write("committed\n")
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Add results"])
    # The item with its input here runs, and neither what makes it, which
    # can't run here, nor the other item do
    res = subprocess.run(
        ["calkit", "run"],
        env=os.environ | {"CALKIT_MOCK_SCHEDULER": "1"},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Submitting 1 'each' jobs" in res.stdout
    contents = {}
    for path in ["raw-a.txt", "out-a.txt", "out-b.txt"]:
        with open(path) as f:
            contents[path] = f.read()
    assert contents == dict.fromkeys(contents, "committed\n")
    assert not os.path.exists("raw-b.txt")


def test_poll_htcondor_job(tmp_dir, monkeypatch):
    os.makedirs(sched.HTCONDOR_DIR)
    submitted = "000 (012.000.000) 2026-01-01 00:00:00 Job submitted\n...\n"
    running = submitted + "001 (012.000.000) 2026-01-01 Job executing\n...\n"
    done = running + "005 (012.000.000) 2026-01-01 Job terminated.\n"
    held = running + "012 (012.000.000) 2026-01-01 Job was held.\n\tNo file\n"
    answers = {"PeriodicRelease": "undefined", "JobStatus": ""}
    removed = []

    def run(cmd, **kwargs):
        if cmd[0] == "condor_rm":
            removed.append(cmd[1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, answers[cmd[-1]], "")

    monkeypatch.setattr(subprocess, "run", run)
    # One with no log isn't known to have worked
    assert sched._poll_job("htcondor", "12") == (False, None)
    for text, expected in [
        (submitted, (True, None)),
        (running, (True, None)),
        # Still being written
        (done, (True, None)),
        (done + "\t(1) Normal termination (return value 0)\n", (False, 0)),
        (done + "\t(1) Normal termination (return value 3)\n", (False, 3)),
        (done + "\t(0) Abnormal termination (signal 9)\n", (False, 137)),
        (running + "009 (012.000.000) Job was aborted.\n", (False, 1)),
        (held, (False, 1)),
        (held + "013 (012.000.000) Job was released.\n", (True, None)),
    ]:
        with open(os.path.join(sched.HTCONDOR_DIR, "12.log"), "w") as f:
            f.write(text)
        assert sched._poll_job("htcondor", "12") == expected, text
    # A held job is waited for if it'll be released, and otherwise removed
    with open(os.path.join(sched.HTCONDOR_DIR, "12.log"), "w") as f:
        f.write(held)
    answers["PeriodicRelease"] = "NumJobStarts < 3"
    assert sched._poll_job("htcondor", "12") == (True, None)
    assert sched._remove_held_job("htcondor", "12") == "No file"
    assert removed == ["12"]


def test_build_htcondor_submit(tmp_dir, monkeypatch, capsys):
    subprocess.check_call(["calkit", "init"])
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"env_vars": {"A": "it's"}}, f)
    os.makedirs("images")
    with open("images/x.sif", "w") as f:
        f.write("image")
    monkeypatch.setattr(
        "calkit.environments.apptainer.ensure_image",
        lambda name, env: "images/x.sif",
    )
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    envs = {"py": {"kind": "uv", "path": "pyproject.toml"}}
    kwargs: dict = dict(
        name="s@1",
        target="calkit",
        args="xenv -n py --no-check -- python run.py".split() + ["a b"],
        options=["request_memory=1GB", "transfer_input_files=osdf:///big"],
        setup_cmds=["export X=1"],
        log_path="s.out",
        is_command=True,
        inputs=["run.py", ".calkit/env-locks/osp", "data/./in.csv", "run.py"],
        outs=["out/deep/1.txt"],
        envs=envs,
    )

    def build(**changes) -> tuple[dict[str, str], str]:
        cmd, text = sched._build_htcondor_submit(**(kwargs | changes))
        assert cmd[0] == "condor_submit"
        lines = text.splitlines()
        assert lines[-1] == "queue"
        description = dict(line.split(" = ", 1) for line in lines[:-1])
        with open(description["executable"]) as f:
            return description, f.read()

    description, script = build()
    assert description["container_image"] == os.path.abspath("images/x.sif")
    assert (
        description["transfer_input_files"]
        == "run.py, data/in.csv, osdf:///big"
    )
    assert description["transfer_output_files"] == "out/deep/1.txt"
    assert description["request_memory"] == "1GB"
    assert description["log"].endswith("$(Cluster).log")
    # What the environment runs is run directly, since there's no Calkit
    assert script.splitlines()[-1] == "export X=1 && python run.py 'a b'"
    assert "calkit" not in script
    assert "mkdir -p out/deep" in script
    assert "export SOURCE_DATE_EPOCH=" in script
    check = script.replace("python run.py 'a b'", 'echo "$A"')
    out = subprocess.run(
        ["sh", "-c", check], capture_output=True, text=True
    ).stdout
    assert out == "it's\n"
    # Items' scripts don't overwrite each other's
    assert build(name="s@2")[0]["executable"] != description["executable"]
    # An image served from a folder is copied there once, named by content
    os.makedirs("served")
    monkeypatch.setenv("SERVED", str(Path("served").resolve()))
    image = build(osdf_dir="$SERVED")[0]["container_image"]
    served = Path("served").resolve().as_posix()
    assert image.startswith(f"osdf://{served}/calkit/py-x-")
    assert build(osdf_dir="$SERVED")[0]["container_image"] == image
    assert len(os.listdir("served/calkit")) == 1
    # Without an environment, a script is run from the project's folder
    description, script = build(
        target="run.sh", args=["1"], is_command=False, outs=[], setup_cmds=[]
    )
    assert "container_image" not in description
    assert description["transfer_output_files"] == '""'
    assert script.splitlines()[-1].endswith("./run.sh 1")
    # What can't be sent or set
    refused: list[tuple[dict, str]] = [
        ({"inputs": ["../up.txt"]}, "only use files in the project"),
        ({"inputs": ["a,b.txt"]}, "has a comma"),
        ({"options": ["executable=x"]}, "can't be set"),
        ({"options": ["request_gpus"]}, "Invalid HTCondor option"),
        ({"osdf_dir": "missing"}, "does not exist"),
    ]
    for changes, message in refused:
        with pytest.raises(typer.Exit):
            build(**changes)
        output = capsys.readouterr()
        assert message in " ".join((output.err + output.out).split())


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: mock scheduler is not yet Windows-compatible",
)
def test_mocked_jobs_run_here_whatever_host_they_name(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    host = "calkit-test.invalid"
    stages = {
        kind: {
            "kind": "shell-command",
            "command": f"echo hi > {kind}.txt",
            "environment": kind,
            "outputs": [{"path": f"{kind}.txt", "storage": "git"}],
        }
        for kind in sched.SCHEDULER_KINDS
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "environments": {
                    kind: {"kind": kind, "host": host} for kind in stages
                },
                "pipeline": {"stages": stages},
            },
            f,
        )
    res = subprocess.run(
        ["calkit", "run", "--mock-scheduler"], capture_output=True, text=True
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert all(os.path.isfile(f"{kind}.txt") for kind in stages)
