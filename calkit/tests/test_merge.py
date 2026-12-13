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
    # A stage generated for another changed on both sides isn't a choice of
    # its own: one detecting or hashing inputs reruns, since they're derived
    # from what the merge combined, and one recording an item's outputs
    # follows its item, which is named apart from it by its unsanitized name
    gen = ["s/detect-inputs", "s/inputs/x-y", "s/outputs/x-y"]
    base = {n: _entry("0") for n in ["s@x y", "s@z", "t"] + gen}
    ours = base | {n: _entry("1") for n in ["s@x y", "s@z"] + gen}
    theirs = base | {n: _entry("2") for n in ["s@x y", "s@z"] + gen}
    merged, sides, conflicts = calkit.merge.merge_stages(
        base, ours, theirs, choices={}
    )
    # Undecided while its item is, and kept in its place
    assert conflicts == ["s@x y", "s@z", "s/outputs/x-y"]
    assert sides["s/detect-inputs"] == sides["s/inputs/x-y"] == RERUN
    assert list(merged) == ["t"]
    for choice, expected in [(OURS, "1"), (THEIRS, "2"), (RERUN, None)]:
        merged, sides, conflicts = calkit.merge.merge_stages(
            base, ours, theirs, choices={"s@x y": choice, "s@z": OURS}
        )
        assert not conflicts
        assert sides["s/outputs/x-y"] == choice
        assert sides["s/detect-inputs"] == RERUN
        assert "s/detect-inputs" not in merged
        if expected is None:
            assert "s/outputs/x-y" not in merged
        else:
            assert merged["s/outputs/x-y"]["outs"][0]["md5"] == expected
            assert list(merged).index("s/outputs/x-y") > list(merged).index(
                "t"
            )
    # One whose item merged on its own takes the same side, and one whose
    # item is gone, or unchanged, reruns
    theirs["s@x y"] = base["s@x y"]
    merged, sides, conflicts = calkit.merge.merge_stages(
        base, ours, theirs, choices={"s@z": OURS}
    )
    assert not conflicts
    assert sides["s/outputs/x-y"] == OURS
    for item in [None, _entry("3")]:
        both = {k: v for k, v in base.items() if k != "s@x y"}
        if item is not None:
            both["s@x y"] = item
        merged, sides, conflicts = calkit.merge.merge_stages(
            {k: v for k, v in base.items() if k != "s@x y"},
            both | {n: _entry("1") for n in gen},
            both | {n: _entry("2") for n in gen},
            choices={},
        )
        assert not conflicts
        assert sides["s/outputs/x-y"] == RERUN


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
    # Without dvc.lock, one generated for another stage that ran on both
    # sides follows it as its dvc.lock entry does, so its record agrees
    gen = ["s/detect-inputs", "s/outputs/x"]
    base = {n: _run(e0, "1") for n in ["s@x"] + gen}
    ours = {n: _run(e1, "2") for n in ["s@x"] + gen}
    theirs = {n: _run(e2, "3") for n in ["s@x"] + gen}
    merged, conflicts = calkit.merge.merge_runs(base, ours, theirs)
    assert conflicts == ["s/outputs/x", "s@x"]
    assert list(merged) == []
    theirs["s@x"] = base["s@x"]
    merged, conflicts = calkit.merge.merge_runs(base, ours, theirs)
    assert not conflicts
    assert merged == {"s/outputs/x": ours["s/outputs/x"], "s@x": ours["s@x"]}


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
    # Only the stages people choose for are named, not those generated for
    # them
    gen = {"s@x": _entry("0"), "s/outputs/x": _entry("0")}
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
        assert f.read().count("<<<<<<< ours") == 2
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
    # What a stage found is never left in conflict, but left unknown where
    # both sides changed it, so DVC reruns the stage that finds it
    found = [
        {"inputs": ["a.py", "b.py"], "md5": {"a.py": "0", "b.py": "0"}},
        {"inputs": ["a.py", "b.py"], "md5": {"a.py": "1", "b.py": "0"}},
        {"inputs": ["a.py", "b.py"], "md5": {"a.py": "2", "b.py": "0"}},
    ]
    paths = [
        write(n, json.dumps(r, indent=2))
        for n, r in zip(["b", "o", "t"], found)
    ]
    path = "sub/.calkit/detected-inputs/s/x.json"
    assert calkit.merge.run_driver(paths[0], paths[1], paths[2], path) == 0
    with open(paths[1]) as f:
        merged = json.load(f)
    assert merged == {
        "inputs": ["a.py", "b.py"],
        "md5": {"a.py": None, "b.py": "0"},
    }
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


def test_merge_found():
    merge = calkit.merge.merge_found
    base = {"inputs": ["a", "b", "c"], "md5": {"a": "0", "b": "0", "c": "0"}}
    # A side changed alone is taken, and changes to different paths are
    # combined, for the detected inputs or the hashes of those made by
    # other stages
    ours = {"inputs": ["a", "b", "c"], "md5": {"a": "1", "b": "0", "c": "0"}}
    assert merge(base, ours, base) == merge(base, base, ours) == ours
    assert merge(base, ours, ours) == ours
    theirs = {"inputs": ["a", "b", "c"], "md5": {"a": "0", "b": "2", "c": "0"}}
    assert merge(base, ours, theirs) == {
        "inputs": ["a", "b", "c"],
        "md5": {"a": "1", "b": "2", "c": "0"},
    }
    assert merge({"md5": {}}, {"md5": {"x": "1"}}, {"md5": {"y": "2"}}) == {
        "md5": {"x": "1", "y": "2"}
    }
    # Paths keep what either side added and neither removed, and a hash
    # changed on both sides is unknown
    ours = {"inputs": ["b", "c", "d"], "md5": {"b": "1", "c": "0", "d": "1"}}
    theirs = {"inputs": ["a", "b", "e"], "md5": {"a": "0", "b": "2", "e": "2"}}
    assert merge(base, ours, theirs) == {
        "inputs": ["b", "d", "e"],
        "md5": {"b": None, "d": "1", "e": "2"},
    }
    # As is anything else both changed, so it matches neither side
    assert merge("a", "b", "c") is None
    assert merge(None, {"inputs": ["a"]}, {"inputs": ["b"]}) == {
        "inputs": ["a", "b"]
    }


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

    def write_helper(a: int, b: int) -> None:
        # Far enough apart for Git to combine edits to each
        write("helper.py", f"A = {a}\n\n\n\n\nB = {b}\n")

    subprocess.check_call(["calkit", "init"])
    with open(".gitignore", "a") as f:
        f.write("__pycache__/\n")
    write_helper(1, 1)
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
    found_path = posixpath.join(calkit.pipeline.DETECTED_INPUTS_DIR, "each")
    found_paths = [f"{found_path}/{x}.json" for x in "ab"]
    # Git merges what generated stages find with Calkit's driver, in
    # subprojects and stages' folders too
    attrs = git_(
        "check-attr",
        "merge",
        found_paths[0],
        posixpath.join("sub", calkit.pipeline.MADE_INPUTS_DIR, "s", "x.json"),
    )
    assert attrs.stdout.count("merge: calkit") == 2, attrs.stdout
    # What one side found again is just taken
    main = git_("branch", "--show-current").stdout.strip()
    subprocess.check_call(["git", "checkout", "-qb", "one"])
    write_helper(2, 1)
    commit("One")
    one_found = read_json(found_paths[0])
    subprocess.check_call(["git", "checkout", "-q", main])
    write("notes.txt", "notes\n")
    commit("Notes", run=False)
    assert git_("merge", "--no-edit", "one").returncode == 0
    assert read_json(found_paths[0]) == one_found
    assert get_stale() == []
    # When both sides change what a stage reads, so it found inputs with
    # different hashes on each, only the stages people choose for conflict
    subprocess.check_call(["git", "checkout", "-qb", "other"])
    write_helper(2, 4)
    commit("Theirs")
    side_md5s = [read_json(found_paths[0])["md5"]["helper.py"]]
    subprocess.check_call(["git", "checkout", "-q", main])
    write_helper(4, 1)
    commit("Ours")
    side_md5s.append(read_json(found_paths[0])["md5"]["helper.py"])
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
        assert read_json(found_paths[0])["md5"] == {"helper.py": None}
        subprocess.check_call(["git", "merge", "--abort"])
    assert git_("merge", "other").returncode != 0
    unmerged = calkit.merge.get_unmerged_paths(repo)
    assert "helper.py" not in unmerged
    assert not set(found_paths) & set(unmerged)
    # Neither side's hash is right for the combined file
    for found_path in found_paths:
        assert read_json(found_path) == {
            "inputs": ["helper.py"],
            "md5": {"helper.py": None},
        }
    asked = []

    def choose(name: str, info: dict) -> str:
        asked.append(name)
        return {"each@a": OURS, "each@b": THEIRS}[name]

    result = calkit.merge.resolve_conflicts(repo, choose=choose)
    assert asked == ["each@a", "each@b"]
    assert result["choices"] == {"each@a": OURS, "each@b": THEIRS}
    assert result["unmerged"] == []
    # Finding them is rerun, whichever side its stage took, so the next run
    # finds them again, and the items run with them
    lock = calkit.dvc.read_lock_stages()
    with open(calkit.STAGE_RUNS_FPATH) as f:
        runs = json.load(f)
    assert "each/detect-inputs" not in lock
    assert "each/detect-inputs" not in runs
    for n in ["each@a", "each@b"]:
        assert runs[n]["dvc_lock_hash"] == calkit.dvc.stage_lock_hash(lock[n])
    for x, text in [("a", "5"), ("b", "6")]:
        with open(f"out-{x}.txt") as f:
            assert f.read() == text
    assert read_json(found_paths[0])["md5"] == {"helper.py": None}
    stale = get_stale()
    assert {"each/detect-inputs", "each@a", "each@b"} <= set(stale), stale
    subprocess.check_call(["git", "commit", "-qm", "Merge"])
    subprocess.check_call(["calkit", "run"])
    for found_path in found_paths:
        md5 = read_json(found_path)["md5"]["helper.py"]
        assert isinstance(md5, str) and md5 not in side_md5s
    for x in "ab":
        with open(f"out-{x}.txt") as f:
            assert f.read() == "8"
    assert get_stale() == []
