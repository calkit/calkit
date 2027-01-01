"""Tests for ``calkit.merge``."""

import json
import os
import posixpath
import shutil
import subprocess

import git
import yaml

import calkit
import calkit.dvc
import calkit.merge
import calkit.pipeline
from calkit.merge import BOTH, OURS, RERUN, THEIRS


def _entry(md5: str, size: bool = True) -> dict:
    out: dict = {"path": "out.txt", "hash": "md5", "md5": md5}
    if size:
        out["size"] = 3
    return {"cmd": "make", "deps": [], "outs": [out]}


def _run(entry: dict, end_time: str) -> dict:
    return {
        "end_time": end_time,
        "dvc_lock_hash": calkit.dvc.stage_lock_hash(entry),
    }


def test_merge_stages():
    base = {n: _entry("0") for n in "abcd"}
    ours = base | {"a": _entry("1"), "b": _entry("1"), "f": _entry("1")}
    theirs = base | {"a": _entry("2"), "c": _entry("2"), "e": _entry("2")}
    del theirs["d"]
    # DVC writing an entry differently doesn't count as a change
    theirs["b"] = _entry("0", size=False)
    merged, sides, conflicts = calkit.merge.merge_stages(
        base, ours, theirs, choices={}
    )
    assert conflicts == ["a"]
    assert "a" not in merged
    assert sides == {
        "b": OURS,
        "c": THEIRS,
        "d": THEIRS,
        "e": THEIRS,
        "f": OURS,
    }
    assert merged["b"] == ours["b"]
    assert merged["c"] == theirs["c"]
    assert "d" not in merged
    # Ours first, then what only they added
    assert list(merged) == ["b", "c", "f", "e"]
    # A choice takes that side whole, or drops the stage to rerun it
    for choice, expected in [(OURS, "1"), (THEIRS, "2"), (RERUN, None)]:
        merged, sides, conflicts = calkit.merge.merge_stages(
            base, ours, theirs, choices={"a": choice}
        )
        assert not conflicts
        assert sides["a"] == choice
        if expected is None:
            assert "a" not in merged
        else:
            assert merged["a"]["outs"][0]["md5"] == expected
    # One detecting a stage's inputs changed on both sides isn't a choice:
    # it reruns, since what it found comes from what the merge combined,
    # while an item's own stage is a choice like any other
    gen = ["s/detect-inputs", "s[x y]", "s[z]"]
    base = {n: _entry("0") for n in ["t"] + gen}
    ours = base | {n: _entry("1") for n in gen}
    theirs = base | {n: _entry("2") for n in gen}
    merged, sides, conflicts = calkit.merge.merge_stages(
        base, ours, theirs, choices={}
    )
    assert conflicts == ["s[x y]", "s[z]"]
    assert sides["s/detect-inputs"] == RERUN
    assert list(merged) == ["t"]


def test_merge_runs():
    e0, e1, e2 = _entry("0"), _entry("1"), _entry("2")
    base = {"a": _run(e0, "1"), "b": _run(e0, "1")}
    ours = {"a": _run(e1, "2"), "b": _run(e1, "2"), "c": _run(e1, "2")}
    theirs = {"a": _run(e2, "3"), "b": _run(e1, "3"), "d": _run(e2, "3")}
    # Without dvc.lock, runs making different entries conflict, and two
    # making the same one keep the later
    merged, conflicts = calkit.merge.merge_runs(base, ours, theirs)
    assert conflicts == ["a"]
    assert merged["b"] == theirs["b"]
    assert merged["c"] == ours["c"]
    assert merged["d"] == theirs["d"]
    # With it, each stage keeps the run that made its entry, whichever side
    # was later, and a stage to rerun keeps none
    lock = {"a": e1, "b": e1, "c": e1, "d": e2}
    sides = {"a": OURS, "b": BOTH, "c": OURS, "d": THEIRS}
    merged, conflicts = calkit.merge.merge_runs(
        base, ours, theirs, lock, sides
    )
    assert not conflicts
    assert merged["a"] == ours["a"]
    assert merged["b"] == theirs["b"]
    merged, _ = calkit.merge.merge_runs(
        base, ours, theirs, {"b": e1}, {"a": RERUN, "b": BOTH}
    )
    assert "a" not in merged
    # A stage kept from a side with no record of its run gets none, rather
    # than the other side's run of something else
    merged, _ = calkit.merge.merge_runs(
        base, ours, {}, {"a": e2}, {"a": THEIRS}
    )
    assert "a" not in merged
    # A run that made an entry is kept over someone's word for it, however
    # much later that was, and of two of those, the later
    attested = [
        {
            "attestation": {"date": f"2026-12-{day}"},
            "dvc_lock_hash": _run(e1, "2")["dvc_lock_hash"],
        }
        for day in [16, 17]
    ]
    for ours_run, theirs_run, kept in [
        (attested[1], _run(e1, "2"), _run(e1, "2")),
        (_run(e1, "2"), attested[1], _run(e1, "2")),
        (attested[0], attested[1], attested[1]),
        (attested[1], attested[0], attested[1]),
    ]:
        merged, conflicts = calkit.merge.merge_runs(
            base, {"a": ours_run}, {"a": theirs_run}
        )
        assert merged["a"] == kept and not conflicts
    # Someone's word for the same entry on one side, e.g., that a newer app
    # makes no difference, isn't lost to the run it was given for
    for sides in [
        (attested[0], _run(e1, "2")),
        (_run(e1, "2"), attested[0]),
    ]:
        merged, conflicts = calkit.merge.merge_runs(
            {"a": _run(e1, "2")},
            {"a": sides[0]},
            {"a": sides[1]},
            lock={"a": e1},
            lock_sides={"a": calkit.merge.BOTH},
        )
        assert merged["a"] == attested[0] and not conflicts
    # as it is when both have that run, and one side's says so
    marked = attested[0] | {"last_run": _run(e1, "2")}
    for sides in [(marked, _run(e1, "2")), (_run(e1, "2"), marked)]:
        merged, conflicts = calkit.merge.merge_runs(
            {}, {"a": sides[0]}, {"a": sides[1]}
        )
        assert merged["a"] == marked and not conflicts
    # Without dvc.lock, one detecting inputs that ran on both sides reruns,
    # as its dvc.lock entry does, so its record agrees
    gen = ["s/detect-inputs", "s[x]"]
    base = {n: _run(e0, "1") for n in gen}
    ours = {n: _run(e1, "2") for n in gen}
    theirs = {n: _run(e2, "3") for n in gen}
    merged, conflicts = calkit.merge.merge_runs(base, ours, theirs)
    assert conflicts == ["s[x]"]
    assert merged == {}


def test_run_driver(tmp_path, capsys):
    def write(name: str, text: str) -> str:
        path = tmp_path / name
        path.write_text(text)
        return str(path)

    def lock(stages: dict) -> str:
        return str(yaml.safe_dump({"schema": "2.0", "stages": stages}))

    base = {"a": _entry("0"), "b": _entry("0")}
    ours = base | {"a": _entry("1")}
    theirs = base | {"b": _entry("2")}
    paths = [
        write("base", lock(base)),
        write("ours", lock(ours)),
        write("theirs", lock(theirs)),
    ]
    assert (
        calkit.merge.run_driver(paths[0], paths[1], paths[2], "dvc.lock") == 0
    )
    with open(paths[1]) as f:
        merged = yaml.safe_load(f)
    assert merged["schema"] == "2.0"
    assert merged["stages"] == {"a": ours["a"], "b": theirs["b"]}
    # Strings YAML 1.2 would read as numbers stay strings
    entry = _entry("1234e5678") | {"params": {"p.yaml": {"x": "1e-5"}}}
    text = calkit.merge.dump_lock({"schema": "2.0"}, {"a": entry})
    assert calkit.merge._load_lock(text)["stages"]["a"] == entry
    # A stage changed on both sides is marked whole, with the rest merged
    theirs["a"] = _entry("2")
    paths[1] = write("ours", lock(ours))
    paths[2] = write("theirs", lock(theirs))
    assert (
        calkit.merge.run_driver(paths[0], paths[1], paths[2], "sub/dvc.lock")
        == 1
    )
    with open(paths[1]) as f:
        text = f.read()
    assert text.count("<<<<<<< ours") == 1
    ours_side = text.split("<<<<<<< ours")[1].split("=======")[0]
    assert "md5: '1'" in ours_side and "md5: '2'" not in ours_side
    assert "md5: '2'" in text.split("=======")[1]
    # Stages are named as they're shown, without those detecting inputs
    gen = {"s[x]": _entry("0"), "s/detect-inputs": _entry("0")}
    paths = [
        write("base", lock(gen)),
        write("ours", lock({n: _entry("1") for n in gen})),
        write("theirs", lock({n: _entry("2") for n in gen})),
    ]
    assert (
        calkit.merge.run_driver(paths[0], paths[1], paths[2], "dvc.lock") == 1
    )
    assert capsys.readouterr().out.strip().endswith("dvc.lock: s@x")
    with open(paths[1]) as f:
        text = f.read()
    assert text.count("<<<<<<< ours") == 1
    assert "s/detect-inputs" not in text
    # Run records too, keeping each one whole
    runs = [
        {"a": _run(_entry("0"), "1")},
        {"a": _run(_entry("1"), "2")},
        {"a": _run(_entry("2"), "3")},
    ]
    paths = [write(n, json.dumps(r)) for n, r in zip(["b", "o", "t"], runs)]
    assert (
        calkit.merge.run_driver(
            paths[0], paths[1], paths[2], ".calkit/stage-runs.json"
        )
        == 1
    )
    with open(paths[1]) as f:
        text = f.read()
    assert text.count("<<<<<<< ours") == 1
    assert '"end_time": "2"' in text and '"end_time": "3"' in text
    runs[2] = runs[0] | {"b": _run(_entry("2"), "3")}
    paths = [write(n, json.dumps(r)) for n, r in zip(["b", "o", "t"], runs)]
    assert (
        calkit.merge.run_driver(
            paths[0], paths[1], paths[2], ".calkit/stage-runs.json"
        )
        == 0
    )
    with open(paths[1]) as f:
        assert json.load(f) == {"a": runs[1]["a"], "b": runs[2]["b"]}
    # A stage's detected inputs are never left in conflict: ours are kept
    # until detection, which reruns, finds them again
    found = [{"inputs": ["a.py"]}, {"inputs": ["b.py"]}, {"inputs": ["c.py"]}]
    paths = [
        write(n, json.dumps(r, indent=2))
        for n, r in zip(["b", "o", "t"], found)
    ]
    path = "sub/.calkit/detected-inputs/s/x.json"
    assert calkit.merge.run_driver(paths[0], paths[1], paths[2], path) == 0
    with open(paths[1]) as f:
        assert json.load(f) == found[1]
    # Anything it can't read gets Git's line-based merge
    paths = [
        write("b", "x\n-\ny\n"),
        write("o", "X\n-\ny\n"),
        write("t", "x\n-\nY\n"),
    ]
    assert (
        calkit.merge.run_driver(paths[0], paths[1], paths[2], "dvc.lock") == 0
    )
    with open(paths[1]) as f:
        assert f.read() == "X\n-\nY\n"
    paths[2] = write("t", "Z\n-\ny\n")
    assert (
        calkit.merge.run_driver(paths[0], paths[1], paths[2], "notes.txt") == 1
    )
    assert subprocess.call(["grep", "-q", "<<<<<<<", paths[1]]) == 0


def test_resolve_conflicts(tmp_dir):
    def write(path: str, text: str) -> None:
        with open(path, "w", newline="\n") as f:
            f.write(text)

    def git_(*args: str, **kwargs) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], capture_output=True, text=True, **kwargs
        )

    def commit(message: str, run: bool = True) -> None:
        if run:
            subprocess.check_call(["calkit", "run"])
        subprocess.check_call(["git", "add", "-A"])
        subprocess.check_call(["git", "commit", "-qm", message])

    def read_json(path: str) -> dict:
        with open(path) as f:
            return json.load(f)

    def get_stale() -> list[str]:
        out = subprocess.check_output(
            ["calkit", "status", "-c", "pipeline", "--json"]
        )
        return json.loads(out)["pipeline"]["stale_stage_names"]

    def write_helper(a: str, b: str) -> None:
        # Far enough apart for Git to combine edits to each
        write("helper.py", f"{a}\n\n\n\n\n{b}\n")

    subprocess.check_call(["calkit", "init"])
    with open(".gitignore", "a") as f:
        f.write("__pycache__/\n")
    write_helper("A = 1", "B = 1")
    write("extra_t.py", "A = 2\n")
    write("extra_o.py", "B = 4\n")
    for x in "ab":
        write(
            f"run_{x}.py",
            "import helper\n\n"
            f"with open('out-{x}.txt', 'w') as f:\n"
            "    f.write(str(helper.A + helper.B))\n",
        )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "each": {
                            "kind": "python-script",
                            "script_path": "run_{x}.py",
                            "environment": "_system",
                            "detect_inputs": True,
                            "iterate_over": [
                                {"arg_name": "x", "values": ["a", "b"]}
                            ],
                            "outputs": [
                                {"path": "out-{x}.txt", "storage": "git"}
                            ],
                        }
                    }
                }
            },
            f,
        )
    commit("Base")
    found_dir = posixpath.join(calkit.pipeline.DETECTED_INPUTS_DIR, "each")
    found_paths = [f"{found_dir}/{x}.json" for x in "ab"]
    assert read_json(found_paths[0]) == {"inputs": ["helper.py"]}
    # Git merges detected inputs with Calkit's driver, in subprojects and
    # stages' folders too
    attrs = git_(
        "check-attr",
        "merge",
        found_paths[0],
        posixpath.join("sub", calkit.pipeline.DETECTED_INPUTS_DIR, "x.json"),
    )
    assert attrs.stdout.count("merge: calkit") == 2, attrs.stdout
    # What one side changed is just taken
    main = git_("branch", "--show-current").stdout.strip()
    subprocess.check_call(["git", "checkout", "-qb", "one"])
    write_helper("A = 2", "B = 1")
    commit("One")
    subprocess.check_call(["git", "checkout", "-q", main])
    write("notes.txt", "notes\n")
    commit("Notes", run=False)
    assert git_("merge", "--no-edit", "one").returncode == 0
    assert get_stale() == []
    # When both sides change what the items read, so detection found
    # different inputs on each, only the items people choose for conflict
    subprocess.check_call(["git", "checkout", "-qb", "other"])
    write_helper("from extra_t import A", "B = 1")
    commit("Theirs")
    subprocess.check_call(["git", "checkout", "-q", main])
    write_helper("A = 2", "from extra_o import B")
    commit("Ours")
    ours_found = read_json(found_paths[0])
    assert ours_found == {"inputs": ["extra_o.py", "helper.py"]}
    repo = git.Repo(".")
    # Without Calkit on PATH, what was found is left for it to resolve
    git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
    path = os.pathsep.join([git_dir, "/bin", "/usr/bin"])
    if shutil.which("calkit", path=path) is None:
        env = os.environ | {"PATH": path}
        assert git_("merge", "other", env=env).returncode != 0
        assert set(found_paths) <= set(calkit.merge.get_unmerged_paths(repo))
        calkit.merge.resolve_conflicts(repo, prefer=calkit.merge.OURS)
        assert not set(found_paths) & set(
            calkit.merge.get_unmerged_paths(repo)
        )
        assert read_json(found_paths[0]) == ours_found
        subprocess.check_call(["git", "merge", "--abort"])
    assert git_("merge", "other").returncode != 0
    unmerged = calkit.merge.get_unmerged_paths(repo)
    assert "helper.py" not in unmerged
    assert not set(found_paths) & set(unmerged)
    for found_path in found_paths:
        assert read_json(found_path) == ours_found
    asked = []

    def choose(name: str, info: dict) -> str:
        asked.append(name)
        return {"each@a": OURS, "each@b": THEIRS}[name]

    result = calkit.merge.resolve_conflicts(repo, choose=choose)
    assert asked == ["each@a", "each@b"]
    assert result["choices"] == {"each@a": OURS, "each@b": THEIRS}
    assert result["unmerged"] == []
    # Detection is rerun, so the next run finds the inputs again, and the
    # items run with them
    lock = calkit.dvc.read_lock_stages()
    with open(calkit.STAGE_RUNS_FPATH) as f:
        runs = json.load(f)
    assert "each/detect-inputs" not in lock
    assert "each/detect-inputs" not in runs
    for n in ["each[a]", "each[b]"]:
        assert runs[n]["dvc_lock_hash"] == calkit.dvc.stage_lock_hash(lock[n])
    for x, text in [("a", "6"), ("b", "3")]:
        with open(f"out-{x}.txt") as f:
            assert f.read() == text
    stale = get_stale()
    assert {"each@a", "each@b"} <= set(stale), stale
    subprocess.check_call(["git", "commit", "-qm", "Merge"])
    subprocess.check_call(["calkit", "run"])
    for found_path in found_paths:
        assert read_json(found_path) == {
            "inputs": ["extra_o.py", "extra_t.py", "helper.py"]
        }
    for x in "ab":
        with open(f"out-{x}.txt") as f:
            assert f.read() == "6"
    assert get_stale() == []
    assert calkit.merge.is_merged_file("dvc.yaml")
    assert calkit.merge.is_merged_file("sub/dvc.yaml")
    # When dvc.lock is already resolved, stage-runs.json is auto-resolved
    # to match it without re-merging dvc.lock
    subprocess.check_call(["git", "checkout", "-qb", "runs_only"])
    write("extra_t.py", "A = 10\n")
    commit("Runs theirs")
    subprocess.check_call(["git", "checkout", "-q", main])
    write("extra_o.py", "B = 20\n")
    commit("Runs ours")
    assert git_("merge", "runs_only").returncode != 0
    subprocess.check_call(
        [
            "git",
            "checkout",
            "--theirs",
            "--",
            "dvc.lock",
            "out-a.txt",
            "out-b.txt",
        ]
    )
    subprocess.check_call(["git", "add", "dvc.lock", "out-a.txt", "out-b.txt"])
    result = calkit.merge.resolve_conflicts(repo)
    assert result["unmerged"] == []
    assert calkit.STAGE_RUNS_FPATH in result["resolved"]
    assert "dvc.lock" not in result["resolved"]
    subprocess.check_call(["calkit", "check", "stage-runs"])
    # A stage dropped from an already-resolved dvc.lock is dropped from
    # stage-runs.json too
    subprocess.check_call(
        ["git", "checkout", "-m", "--", calkit.STAGE_RUNS_FPATH]
    )
    with open("dvc.lock") as f:
        lock_data = calkit.ryaml.load(f)
    del lock_data["stages"]["each[a]"]
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(lock_data, f)
    subprocess.check_call(["git", "add", "dvc.lock"])
    result = calkit.merge.resolve_conflicts(repo)
    assert result["unmerged"] == []
    assert "each[a]" not in read_json(calkit.STAGE_RUNS_FPATH)
    assert "each[b]" in read_json(calkit.STAGE_RUNS_FPATH)
    subprocess.check_call(["git", "merge", "--abort"])
    # A dvc.yaml conflict when calkit.yaml has no stages removes dvc.yaml
    with open("calkit.yaml") as f:
        ck = calkit.ryaml.load(f)
    ck = {"name": "base", "description": "base", "title": "base"} | ck
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck, f)
    commit("Add metadata before empty pipeline test", run=False)
    subprocess.check_call(["git", "checkout", "-qb", "empty_pipe"])
    ck["pipeline"] = {"stages": {}}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck, f)
    os.remove("dvc.yaml")
    commit("Empty pipeline", run=False)
    subprocess.check_call(["git", "checkout", "-q", main])
    with open("calkit.yaml") as f:
        ck = calkit.ryaml.load(f)
    ck["name"] = "ours"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck, f)
    with open("dvc.yaml", "a") as f:
        f.write("# ours\n")
    commit("Update dvc.yaml", run=False)
    assert git_("merge", "empty_pipe").returncode != 0
    assert "dvc.yaml" in calkit.merge.get_unmerged_paths(repo)
    assert "calkit.yaml" not in calkit.merge.get_unmerged_paths(repo)
    result = calkit.merge.resolve_conflicts(repo)
    assert result["unmerged"] == []
    assert "dvc.yaml" in result["resolved"]
    assert not os.path.exists("dvc.yaml")
    subprocess.check_call(["git", "merge", "--abort"])
    # A subproject whose path sorts before dvc.yaml is still compiled before
    # its parent, so the parent's recursive compile never sees conflict markers
    os.makedirs("analysis", exist_ok=True)
    sub_ck = {
        "pipeline": {
            "stages": {
                "sub_stage": {
                    "kind": "shell-command",
                    "command": "echo base > sub.txt",
                    "description": "Sub stage",
                    "environment": "_system",
                    "outputs": [{"path": "sub.txt", "storage": "git"}],
                }
            }
        }
    }
    with open("analysis/calkit.yaml", "w") as f:
        calkit.ryaml.dump(sub_ck, f)
    with open("calkit.yaml") as f:
        ck = calkit.ryaml.load(f)
    ck["subprojects"] = [{"path": "analysis"}]
    ck["pipeline"] = {
        "stages": {
            "root_stage": {
                "kind": "shell-command",
                "command": "echo base > root.txt",
                "description": "Root stage",
                "environment": "_system",
                "outputs": [{"path": "root.txt", "storage": "git"}],
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck, f)
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    commit("Add subproject", run=False)
    subprocess.check_call(["git", "checkout", "-qb", "sub_dvc"])
    sub_ck["pipeline"]["stages"]["sub_stage"]["command"] = (
        "echo theirs > sub.txt"
    )
    with open("analysis/calkit.yaml", "w") as f:
        calkit.ryaml.dump(sub_ck, f)
    ck["pipeline"]["stages"]["root_stage"]["command"] = (
        "echo theirs > root.txt"
    )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck, f)
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    commit("Update subproject command", run=False)
    subprocess.check_call(["git", "checkout", "-q", main])
    with open("analysis/calkit.yaml") as f:
        sub_ck = calkit.ryaml.load(f)
    sub_ck["pipeline"]["stages"]["sub_stage"]["inputs"] = ["calkit.yaml"]
    with open("analysis/calkit.yaml", "w") as f:
        calkit.ryaml.dump(sub_ck, f)
    with open("calkit.yaml") as f:
        ck = calkit.ryaml.load(f)
    ck["pipeline"]["stages"]["root_stage"]["inputs"] = ["helper.py"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck, f)
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    commit("Add subproject inputs", run=False)
    assert git_("merge", "sub_dvc").returncode != 0
    assert calkit.merge.get_unmerged_paths(repo) == [
        "analysis/dvc.yaml",
        "dvc.yaml",
    ]
    result = calkit.merge.resolve_conflicts(repo)
    assert result["unmerged"] == []
    assert "analysis/dvc.yaml" in result["resolved"]
    assert "dvc.yaml" in result["resolved"]
    with open("analysis/dvc.yaml") as f:
        assert yaml.safe_load(f)["stages"] == calkit.pipeline.to_dvc(
            wdir="analysis", write=False
        )
    with open("dvc.yaml") as f:
        assert yaml.safe_load(f)["stages"] == calkit.pipeline.to_dvc(
            write=False
        )
    subprocess.check_call(["git", "merge", "--abort"])
