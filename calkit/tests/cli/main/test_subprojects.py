"""Integration tests for subproject support."""

import contextlib
import json
import os
import subprocess
from types import SimpleNamespace

import dvc.repo

import calkit
import calkit.dvc
import calkit.pipeline


def write_ck_info(path, data):
    with open(path, "w") as f:
        calkit.ryaml.dump(data, f)


def make_stage(cmd, inputs=None, outputs=None):
    s = {"kind": "command", "environment": "_system", "command": cmd}
    if inputs:
        s["inputs"] = inputs
    if outputs:
        s["outputs"] = outputs
    return s


def test_inline_subproject(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # --- sub1 setup ---
    os.makedirs("sub1")
    write_ck_info(
        "sub1/calkit.yaml",
        {
            "pipeline": {
                "stages": {
                    "produce": make_stage(
                        'echo "from sub1" > a.txt',
                        outputs=[{"path": "a.txt", "storage": "git"}],
                    ),
                    "derive": make_stage(
                        "cat a.txt > b.txt",
                        inputs=["a.txt"],
                        outputs=[{"path": "b.txt", "storage": "git"}],
                    ),
                }
            }
        },
    )
    # --- parent setup ---
    write_ck_info(
        "calkit.yaml",
        {
            "subprojects": [{"path": "sub1"}],
            "pipeline": {
                "stages": {
                    "consume": make_stage(
                        "cat sub1/a.txt > merged.txt",
                        inputs=["sub1/a.txt"],
                        outputs=[{"path": "merged.txt", "storage": "git"}],
                    )
                }
            },
        },
    )
    # DVC pipeline compilation should produce sub1/dvc.yaml and root dvc.yaml
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    assert os.path.isfile("sub1/dvc.yaml")
    with open("sub1/dvc.yaml") as f:
        sub1_dvc = calkit.ryaml.load(f)
    assert "produce" in sub1_dvc["stages"]
    assert "derive" in sub1_dvc["stages"]
    with open("dvc.yaml") as f:
        root_dvc = calkit.ryaml.load(f)
    # No wrapper stage for inline subprojects
    assert "_subproject-sub1" not in root_dvc.get("stages", {})
    assert "consume" in root_dvc["stages"]
    # --- full run ---
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("sub1/a.txt")
    assert os.path.isfile("sub1/b.txt")
    assert os.path.isfile("merged.txt")
    with open("merged.txt") as f:
        assert "from sub1" in f.read()
    # --- pipeline should be up to date ---
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert not status.is_stale
    # --- stale detection: change sub1's upstream command ---
    ck_sub1 = calkit.load_calkit_info(wdir="sub1")
    ck_sub1["pipeline"]["stages"]["produce"]["command"] = (
        'echo "updated" > a.txt'
    )
    write_ck_info("sub1/calkit.yaml", ck_sub1)
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert status.is_stale
    stale_names = set(status.stale_stage_names)
    # sub1 produce is stale due to changed command; derive + consume downstream
    assert any("produce" in n for n in stale_names)
    # --- target shorthand: run just sub1 ---
    subprocess.check_call(["calkit", "run", "sub1"])
    assert os.path.isfile("sub1/a.txt")
    with open("sub1/a.txt") as f:
        assert "updated" in f.read()
    # merged.txt should still have old content (parent not yet re-run)
    with open("merged.txt") as f:
        assert "from sub1" in f.read()
    # --- target shorthand: run a specific sub1 stage ---
    # Reset to make produce stale again
    ck_sub1["pipeline"]["stages"]["produce"]["command"] = 'echo "v2" > a.txt'
    write_ck_info("sub1/calkit.yaml", ck_sub1)
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    subprocess.check_call(["calkit", "run", "sub1:produce"])
    with open("sub1/a.txt") as f:
        assert "v2" in f.read()


def test_single_item_skips_unrelated_subproject_preparation(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("sub1")
    write_ck_info(
        "sub1/calkit.yaml",
        {
            "pipeline": {
                "stages": {
                    "subproject-only": make_stage(
                        'echo "subproject" > subproject.txt'
                    )
                }
            }
        },
    )
    write_ck_info(
        "calkit.yaml",
        {
            "subprojects": [{"path": "sub1"}],
            "pipeline": {
                "stages": {
                    "parent-only": make_stage('echo "parent" > parent.txt')
                }
            },
        },
    )
    result = subprocess.run(
        ["calkit", "run", "--single-item", "parent-only"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert os.path.isfile("parent.txt")
    assert "Checking environments for subproject" not in result.stdout
    selected_subproject = subprocess.run(
        ["calkit", "run", "--single-item", "sub1:subproject-only"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert os.path.isfile("sub1/subproject.txt")
    assert "Checking environments for subproject: sub1" in (
        selected_subproject.stdout
    )

    # A DVC-style inline target should still prepare the selected subproject.
    write_ck_info(
        "sub1/calkit.yaml",
        {
            "pipeline": {
                "stages": {
                    "subproject-only": make_stage(
                        'echo "dvc target" > subproject.txt'
                    )
                }
            }
        },
    )
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    selected_inline_dvc_target = subprocess.run(
        [
            "calkit",
            "run",
            "--single-item",
            "sub1/dvc.yaml:subproject-only",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    with open("sub1/subproject.txt") as f:
        assert "dvc target" in f.read()
    assert "Checking environments for subproject: sub1" in (
        selected_inline_dvc_target.stdout
    )


def init_isolated_subproject(path, stages):
    os.makedirs(path, exist_ok=True)
    subprocess.check_call(["git", "init"], cwd=path)
    subprocess.check_call(
        ["git", "config", "user.email", "test@test.com"], cwd=path
    )
    subprocess.check_call(["git", "config", "user.name", "Test"], cwd=path)
    subprocess.check_call(["dvc", "init"], cwd=path)
    write_ck_info(
        os.path.join(path, "calkit.yaml"),
        {"pipeline": {"stages": stages}},
    )
    calkit.pipeline.to_dvc(wdir=path, write=True, manage_gitignore=False)


def test_isolated_subproject(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # --- isolated sub2 ---
    init_isolated_subproject(
        "sub2",
        {
            "make-file": make_stage(
                'echo "hello from sub2" > out.txt',
                outputs=[{"path": "out.txt", "storage": "git"}],
            ),
            "derive": make_stage(
                "cat out.txt > derived.txt",
                inputs=["out.txt"],
                outputs=[{"path": "derived.txt", "storage": "git"}],
            ),
        },
    )
    # --- parent setup ---
    write_ck_info(
        "calkit.yaml",
        {
            "subprojects": [{"path": "sub2"}],
            "pipeline": {
                "stages": {
                    "consume": make_stage(
                        "cat sub2/out.txt > parent.txt",
                        inputs=["sub2/out.txt"],
                        outputs=[{"path": "parent.txt", "storage": "git"}],
                    )
                }
            },
        },
    )
    # --- wrapper stage generation ---
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    with open("dvc.yaml") as f:
        root_dvc = calkit.ryaml.load(f)
    assert "sub2" in root_dvc["stages"]
    wrapper = root_dvc["stages"]["sub2"]
    assert wrapper["cmd"] == "calkit dvc repro"
    assert wrapper["wdir"] == "sub2"
    # It depends on the subproject's pipeline, a part of its calkit.yaml
    # kept with this project's parts, not all of it
    part = ".calkit/local/file-parts/sub2%2Fcalkit.yaml/pipeline.json"
    assert f"../{part}" in wrapper["deps"]
    assert "calkit.yaml" not in wrapper["deps"]
    with open(part) as f:
        assert set(json.load(f)["stages"]) == {"make-file", "derive"}
    # out.txt must appear in wrapper outs (as cache:false, persist:true)
    wrapper_out_paths = [
        list(o.keys())[0] if isinstance(o, dict) else o
        for o in wrapper["outs"]
    ]
    assert "out.txt" in wrapper_out_paths
    assert "derived.txt" in wrapper_out_paths
    # --- initial status: all stages stale ---
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert status.is_stale
    stale_names = set(status.stale_stage_names)
    # Wrapper stage displayed as ``sub2 (subproject)`` or expanded sub2 stage
    # names
    assert any("sub2" in n for n in stale_names)
    # --- full run via parent ---
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("sub2/out.txt")
    assert os.path.isfile("sub2/derived.txt")
    assert os.path.isfile("parent.txt")
    with open("parent.txt") as f:
        assert "hello from sub2" in f.read()
    # --- after full run, pipeline is up to date ---
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert not status.is_stale
    # Nor does describing the subproject make it stale
    with open("sub2/calkit.yaml") as f:
        sub_info = calkit.ryaml.load(f)
    sub_info["description"] = "Makes a file"
    write_ck_info("sub2/calkit.yaml", sub_info)
    status = calkit.pipeline.get_status(check_environments=False)
    assert not status.is_stale, status.stale_stages
    # --- stale paths must be parent-relative ---
    # Removing sub2/out.txt makes sub2 stale again.
    os.remove("sub2/out.txt")
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert status.is_stale
    for stage_name, stage_info in status.stale_stages.items():
        if "sub2" not in stage_name:
            continue
        for path in stage_info.stale_outputs + stage_info.modified_inputs:
            # All paths must be parent-relative (start with "sub2/")
            assert path.startswith("sub2/") or path.startswith("sub2"), (
                f"Path '{path}' in stage '{stage_name}' is not parent-relative"
            )
    # --- target shorthand: ck run sub2 → wrapper stage ---
    # out.txt was removed above; re-run via shorthand.
    subprocess.check_call(["calkit", "run", "sub2"])
    assert os.path.isfile("sub2/out.txt")
    with open("sub2/out.txt") as f:
        assert "hello from sub2" in f.read()
    # parent.txt should not have been re-run (we only targeted sub2)
    with open("parent.txt") as f:
        assert "hello from sub2" in f.read()
    # --- target shorthand: ck run sub2:stage → runs inside sub2 ---
    # Remove sub2's output again to make the specific stage stale.
    os.remove("sub2/out.txt")
    subprocess.check_call(["calkit", "run", "sub2:make-file"])
    assert os.path.isfile("sub2/out.txt")
    with open("sub2/out.txt") as f:
        assert "hello from sub2" in f.read()
    # --- wrapper stage removed when subproject is removed from calkit.yaml ---
    write_ck_info("calkit.yaml", {"pipeline": {"stages": {}}})
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    with open("dvc.yaml") as f:
        updated_dvc = calkit.ryaml.load(f)
    assert "sub2" not in (updated_dvc or {}).get("stages", {})


def test_isolated_subproject_external_dep(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # The parent produces shared.txt which the isolated subproject reads.
    init_isolated_subproject(
        "solver",
        {
            "solve": make_stage(
                "cat ../shared.txt > solution.txt",
                inputs=["../shared.txt"],
                outputs=[{"path": "solution.txt", "storage": "git"}],
            ),
        },
    )
    write_ck_info(
        "calkit.yaml",
        {
            "subprojects": [{"path": "solver"}],
            "pipeline": {
                "stages": {
                    "make-shared": make_stage(
                        'echo "mesh data" > shared.txt',
                        outputs=[{"path": "shared.txt", "storage": "git"}],
                    ),
                    "post-process": make_stage(
                        "cat solver/solution.txt > final.txt",
                        inputs=["solver/solution.txt"],
                        outputs=[{"path": "final.txt", "storage": "git"}],
                    ),
                }
            },
        },
    )
    # Compile and verify wrapper structure
    calkit.pipeline.to_dvc(write=True, manage_gitignore=False)
    with open("dvc.yaml") as f:
        root_dvc = calkit.ryaml.load(f)
    wrapper = root_dvc["stages"]["solver"]
    wrapper_dep_set = set(wrapper.get("deps", []))
    wrapper_out_paths = {
        list(o.keys())[0] if isinstance(o, dict) else o
        for o in wrapper.get("outs", [])
    }
    # shared.txt (via ../shared.txt relative to solver/) must be a dep only
    assert "../shared.txt" in wrapper_dep_set
    assert "../shared.txt" not in wrapper_out_paths
    assert not wrapper_dep_set & wrapper_out_paths, "wrapper dep/out overlap"
    # Full run must produce all outputs
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("shared.txt")
    assert os.path.isfile("solver/solution.txt")
    assert os.path.isfile("final.txt")
    with open("final.txt") as f:
        assert "mesh data" in f.read()
    # After run, pipeline should be up to date
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert not status.is_stale


def test_isolated_subproject_dir_dep(tmp_dir):
    # A parent stage depending on a *directory* inside an isolated
    # subproject: DVC prunes nested repos when walking, so without calkit's
    # workaround the directory hashes as empty on status (but not always on
    # repro), leaving the stage forever stale and blind to subproject changes.
    def write_sub(b_content):
        # Create the output directory here, since mkdir -p doesn't work in
        # cmd.exe on Windows
        os.makedirs("sub/figs", exist_ok=True)
        write_ck_info(
            "sub/calkit.yaml",
            {
                "pipeline": {
                    "stages": {
                        "make-figs": make_stage(
                            "echo a > figs/a.txt && "
                            f"echo {b_content} > figs/b.txt",
                            outputs=[
                                {"path": "figs/a.txt", "storage": "git"},
                                {"path": "figs/b.txt", "storage": "git"},
                            ],
                        )
                    }
                }
            },
        )
        calkit.pipeline.to_dvc(wdir="sub", write=True, manage_gitignore=False)

    subprocess.check_call(["calkit", "init"])
    init_isolated_subproject("sub", {})
    write_sub("b")
    write_ck_info(
        "calkit.yaml",
        {
            "subprojects": [{"path": "sub"}],
            "pipeline": {
                "stages": {
                    "consume": make_stage(
                        "cat sub/figs/* > parent.txt",
                        inputs=["sub/figs/"],
                        outputs=[{"path": "parent.txt", "storage": "git"}],
                    )
                }
            },
        },
    )
    subprocess.check_call(["calkit", "run"])
    # Windows' echo leaves trailing spaces, so compare tokens
    with open("parent.txt") as f:
        assert f.read().split() == ["a", "b"]
    # The lock must record the directory's real contents, not an empty dir
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    figs_dep = [
        d
        for d in lock["stages"]["consume"]["deps"]
        if d["path"] == "sub/figs/"
    ][0]
    assert figs_dep["nfiles"] == 2
    # And status must agree with the lock
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert not status.is_stale
    # Hashing must not depend on whether the index walk (which registers the
    # subrepo in DVC's ignore trie) ran first
    repo = calkit.dvc.get_dvc_repo()
    list(repo.index.stages)
    found = sorted(
        os.path.relpath(p)
        for p in repo.dvcignore.find(repo.fs, os.path.abspath("sub/figs"))
    )
    assert found == [
        os.path.join("sub", "figs", "a.txt"),
        os.path.join("sub", "figs", "b.txt"),
    ]
    # The index walk still keeps the subproject's own pipeline out of the
    # parent's index
    assert {s.addressing for s in repo.index.stages} == {"sub", "consume"}
    # A change inside the subproject propagates to the parent stage
    write_sub("c")
    subprocess.check_call(["calkit", "run"])
    with open("parent.txt") as f:
        assert f.read().split() == ["a", "c"]
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert not status.is_stale
    # Editing a file in the directory makes the parent stage stale
    with open("sub/figs/a.txt", "w") as f:
        f.write("z\n")
    status = calkit.pipeline.get_status(
        check_environments=False, compile_to_dvc=False
    )
    assert status.is_stale
    assert [
        p.rstrip("/") for p in status.stale_stages["consume"].modified_inputs
    ] == ["sub/figs"]


def test_targeted_status_uses_full_subproject_status_for_stage_targets(
    tmp_dir, monkeypatch
):
    os.makedirs("solver/.dvc", exist_ok=True)
    root_ck = {
        "subprojects": [{"path": "solver"}],
        "pipeline": {
            "stages": {
                "post-process": {
                    "outputs": [{"path": "final.txt", "storage": "git"}]
                }
            }
        },
    }
    solver_ck = {
        "pipeline": {
            "stages": {
                "package-paper": {
                    "outputs": [{"path": "paper.txt", "storage": "git"}]
                }
            }
        }
    }

    class FakeRepo:
        index = SimpleNamespace(outs=[])

        def status(self, targets=None):
            if targets is None:
                return {
                    "solver/dvc.yaml:package-paper": ["always changed"],
                    "post-process": [
                        {"changed deps": {"solver/docs/figs": "modified"}}
                    ],
                }
            return {}

    monkeypatch.setattr(
        dvc.repo, "lock_repo", lambda repo: contextlib.nullcontext()
    )
    monkeypatch.setattr(
        calkit,
        "load_calkit_info",
        lambda wdir=None: solver_ck if wdir == "solver" else root_ck,
    )
    monkeypatch.setattr(calkit.dvc, "get_dvc_repo", lambda *args: FakeRepo())
    monkeypatch.setattr(calkit.dvc, "status_as_posix", lambda status: status)
    status = calkit.pipeline.get_status(
        ck_info=root_ck,
        targets=["post-process"],
        check_environments=False,
        clean_notebooks=False,
        compile_to_dvc=False,
    )
    assert status.is_stale
    assert status.stale_stage_names == ["post-process"]


def test_subproject_checks(tmp_dir, monkeypatch):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("sub")
    with open("sub/requirements.txt", "w") as f:
        f.write("")
    with open("sub/ready", "w") as f:
        f.write("")
    subprocess.check_call(["git", "add", "sub/ready"])
    write_ck_info(
        "sub/calkit.yaml",
        {
            "requirements": [
                {"kind": "env-var", "name": "SUBPROJECT_ONLY_VAR"},
                # Only passes when checked from the subproject
                {
                    "kind": "setup",
                    "name": "ready",
                    "check_command": "git ls-files --error-unmatch ready",
                },
            ],
            "environments": {
                "sub-env": {
                    "kind": "uv-venv",
                    "path": "requirements.txt",
                    "python": "3.12",
                }
            },
            "pipeline": {
                "stages": {
                    "produce": make_stage(
                        'echo "from sub" > a.txt',
                        outputs=[{"path": "a.txt", "storage": "git"}],
                    )
                }
            },
        },
    )
    # A nested subproject, whose environment only exists once a run from
    # the root builds it
    os.makedirs("sub/nested")
    with open("sub/nested/requirements.txt", "w") as f:
        f.write("")
    write_ck_info(
        "sub/nested/calkit.yaml",
        {
            "environments": {
                "nested-env": {
                    "kind": "uv-venv",
                    "path": "requirements.txt",
                    "python": "3.12",
                }
            },
            "pipeline": {
                "stages": {
                    "nested-produce": {
                        "kind": "command",
                        "environment": "nested-env",
                        "command": "python -c \"open('b.txt', 'w')\"",
                        "outputs": [{"path": "b.txt", "storage": "git"}],
                    }
                }
            },
        },
    )
    sub_ck = calkit.load_calkit_info(wdir="sub")
    sub_ck["subprojects"] = [{"path": "nested"}]
    write_ck_info("sub/calkit.yaml", sub_ck)
    # The parent has nothing of its own: everything it runs is the
    # subproject's
    write_ck_info("calkit.yaml", {"subprojects": [{"path": "sub"}]})
    monkeypatch.delenv("SUBPROJECT_ONLY_VAR", raising=False)

    def run(*args):
        return subprocess.run(
            ["calkit"] + list(args),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )

    # The subproject's pipeline is the project's pipeline
    res = run("check", "pipeline")
    assert res.returncode == 0
    # Its requirements are checked, and named so it's clear whose they are
    res = run("check", "reqs")
    assert res.returncode != 0
    assert "subproject 'sub'" in res.stderr
    assert "SUBPROJECT_ONLY_VAR" in res.stderr
    res = run("check", "env-vars")
    assert res.returncode != 0
    assert "SUBPROJECT_ONLY_VAR" in res.stderr
    # Status reports rather than enforces, naming it as it's set, from here
    res = run("status")
    assert (
        "Missing environmental variable(s): SUBPROJECT_ONLY_VAR."
        in res.stdout + res.stderr
    )
    # A run stops on an unmet requirement instead of starting work it
    # can't finish
    res = run("run")
    assert res.returncode != 0
    assert "SUBPROJECT_ONLY_VAR" in res.stderr
    assert not os.path.isfile("sub/a.txt")
    # With it set, everything passes and the stage runs
    monkeypatch.setenv("SUBPROJECT_ONLY_VAR", "set")
    res = run("check", "reqs")
    assert res.returncode == 0, res.stderr
    # The run builds the nested subproject's environment itself
    subprocess.check_call(["calkit", "run"])
    with open("sub/a.txt") as f:
        assert "from sub" in f.read()
    assert os.path.isfile("sub/nested/b.txt")
    res = run("check", "environments")
    assert res.returncode == 0, res.stderr
    assert "sub-env" in res.stdout
    assert "sub/nested:nested-env" in res.stdout


def test_neighbors_and_subprojects_data(tmp_dir, tmp_path):
    subprocess.check_call(["calkit", "init"])
    root_remote = tmp_path / "root-remote"
    neighbor_remote = tmp_path / "neighbor-remote"
    subprocess.check_call(
        ["dvc", "remote", "add", "-d", "origin", str(root_remote)]
    )
    stages = {"make": make_stage("echo hi > out.txt", outputs=["out.txt"])}
    for path in ["sub", "neighbor", "fresh"]:
        os.makedirs(path)
    write_ck_info("calkit.yaml", {"subprojects": [{"path": "sub"}]})
    write_ck_info(
        "sub/calkit.yaml",
        {
            "pipeline": {
                "stages": {
                    "make": make_stage(
                        "echo sub > out.txt", outputs=["out.txt"]
                    )
                }
            }
        },
    )
    for path in ["neighbor", "fresh"]:
        write_ck_info(f"{path}/calkit.yaml", {"pipeline": {"stages": stages}})
    for path in ["sub", "neighbor"]:
        subprocess.check_call(["dvc", "init", "--subdir"], cwd=path)
    subprocess.check_call(
        ["dvc", "remote", "add", "-d", "own", str(neighbor_remote)],
        cwd="neighbor",
    )
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("sub/out.txt")
    assert not os.path.exists("neighbor/out.txt")
    # A neighbor gets its own DVC repo rather than storing its data as the
    # other project's, but a subproject never does
    subprocess.check_call(["calkit", "-C", "fresh", "run"])
    assert os.path.isfile("fresh/.dvc/config")
    # Pushing covers subprojects, whose remote is the superproject's, and
    # leaves neighbors to be pushed on their own
    subprocess.check_call(["calkit", "-C", "neighbor", "run"])
    push = ["push", "--no-git", "--no-check-auth"]
    subprocess.check_call(["calkit", *push])
    pushed = [
        p.read_text().strip() for p in root_remote.rglob("*") if p.is_file()
    ]
    assert "sub" in pushed
    assert "hi" not in pushed
    assert not neighbor_remote.exists()
    subprocess.check_call(["calkit", "-C", "neighbor", "dvc", "push"])
    assert any(
        p.read_text().strip() == "hi"
        for p in neighbor_remote.rglob("*")
        if p.is_file()
    )
    for path in ["sub", "neighbor"]:
        os.remove(f"{path}/out.txt")
        calkit.git.rmtree(f"{path}/.dvc/cache")
    subprocess.check_call(["calkit", "--directory=neighbor", "dvc", "pull"])
    assert os.path.isfile("neighbor/out.txt")
    subprocess.check_call(["calkit", "pull", "--no-git", "--no-check-auth"])
    assert os.path.isfile("sub/out.txt")
    # Options DVC takes aren't taken by Calkit
    out = subprocess.check_output(
        ["calkit", "-C", "neighbor", "dvc", "push", "--help"], text=True
    )
    assert "--run-cache" in out


def test_save_in_folder_of_repo(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    for path in ["a", "b"]:
        os.makedirs(path)
        write_ck_info(f"{path}/calkit.yaml", {"name": path})
        with open(f"{path}/tracked.txt", "w") as f:
            f.write("one")
        subprocess.check_call(["dvc", "init", "-q", "--subdir"], cwd=path)
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-qm", "Add projects"])
    for path in ["a", "b"]:
        os.makedirs(f"{path}/.calkit/env-locks")
        for fname in [".calkit/env-locks/new.txt", "tracked.txt"]:
            with open(f"{path}/{fname}", "w") as f:
                f.write("two")
        os.makedirs(f"{path}/.ipynb_checkpoints")
        with open(f"{path}/.ipynb_checkpoints/x.ipynb", "w") as f:
            f.write("{}")
    # New files are saved as well as changed ones, and only this project's
    subprocess.check_call(
        ["calkit", "-C", "a", "save", "-am", "Save", "--no-push"]
    )
    saved = subprocess.check_output(
        ["git", "show", "--name-only", "--format=", "HEAD"], text=True
    ).split()
    assert {"a/.calkit/env-locks/new.txt", "a/tracked.txt"} <= set(saved)
    assert all(p.startswith("a/") for p in saved), saved
    assert not any("checkpoints" in p for p in saved)
    repo = calkit.git.get_repo()
    assert "b/tracked.txt" in calkit.git.get_changed_files(repo=repo)
    assert "b/.calkit/env-locks/new.txt" in repo.untracked_files


def test_save_and_push_data_in_folder_of_repo(tmp_dir, tmp_path_factory):
    remotes = tmp_path_factory.mktemp("remotes")
    git_remote = remotes / "git"
    subprocess.check_call(["git", "init", "-q", "--bare", str(git_remote)])
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(["git", "remote", "add", "origin", str(git_remote)])
    stages = {"make": make_stage("echo hi > out.txt", outputs=["out.txt"])}
    for path in ["a", "b", "c"]:
        os.makedirs(path)
        write_ck_info(f"{path}/calkit.yaml", {"pipeline": {"stages": stages}})
    for path in ["a", "b"]:
        subprocess.check_call(["dvc", "init", "-q", "--subdir"], cwd=path)
        subprocess.check_call(
            ["dvc", "remote", "add", "-q", "-d", "r", str(remotes / path)],
            cwd=path,
        )
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-qm", "Add projects"])

    def get_saved() -> list[str]:
        return subprocess.check_output(
            ["git", "show", "--name-only", "--format=", "HEAD"], text=True
        ).split()

    # The data goes with the commit that has its hash, and what a run in
    # another project staged isn't in it
    for path in ["a", "b"]:
        subprocess.check_call(["calkit", "-C", path, "run"])
    subprocess.check_call(["git", "add", "b/dvc.lock"])
    subprocess.check_call(["calkit", "-C", "a", "save", "-am", "Save"])
    assert "a/dvc.lock" in get_saved()
    assert all(p.startswith("a/") for p in get_saved())
    assert any(p.is_file() for p in (remotes / "a").rglob("*"))
    assert not (remotes / "b").exists()
    # From a folder in a project, all of the project is saved
    for fname in ["b/top.txt", "b/scripts/s.txt"]:
        os.makedirs(os.path.dirname(fname), exist_ok=True)
        with open(fname, "w") as f:
            f.write("new")
    subprocess.check_call(["calkit", "-C", "b/scripts", "save", "-am", "Save"])
    assert {"b/top.txt", "b/scripts/s.txt", "b/dvc.lock"} <= set(get_saved())
    # A project's first data doesn't go in the DVC repo it's below
    with open("c/raw.bin", "w") as f:
        f.write("raw")
    subprocess.check_call(["calkit", "-C", "c", "add", "--to=dvc", "raw.bin"])
    assert os.path.isfile("c/.dvc/config")
    # A subproject that can't be pushed doesn't hold up this project's push,
    # nor does it get args meant for this one
    write_ck_info("calkit.yaml", {"subprojects": [{"path": "a"}]})
    # A folder can't be made below a file
    (remotes / "file").touch()
    subprocess.check_call(
        ["dvc", "remote", "modify", "r", "url", str(remotes / "file" / "a")],
        cwd="a",
    )
    subprocess.check_call(
        ["dvc", "remote", "add", "-q", "-d", "top", str(remotes / "top")]
    )
    subprocess.check_call(["git", "commit", "-qam", "Nest a"])
    subprocess.check_call(["calkit", "push", "--dvc-arg", "a.txt", "--no-dvc"])
    subprocess.check_call(["git", "commit", "-q", "--allow-empty", "-m", "x"])
    result = subprocess.run(
        ["calkit", "push", "--no-check-auth"], capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "DVC push failed in subprojects: a" in result.stderr + result.stdout
    n_unpushed = subprocess.check_output(
        ["git", "rev-list", "--count", "@{u}..HEAD"], text=True
    )
    assert n_unpushed.strip() == "0"


def test_save_kinds_of_changes_in_folder_of_repo(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    for path in ["inl", "nb", "nbd"]:
        os.makedirs(f"{path}/sub")
        write_ck_info(f"{path}/calkit.yaml", {"name": path})
        for fname in ["f.txt", "é.txt", "gone.txt"]:
            with open(f"{path}/{fname}", "w", encoding="utf-8") as f:
                f.write(f"one {fname}\n" * 20)
    write_ck_info("calkit.yaml", {"subprojects": [{"path": "inl"}]})
    subprocess.check_call(["dvc", "init", "-q", "--subdir"], cwd="nbd")
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-qm", "Add projects"])
    with open(".gitignore", "a") as f:
        f.write("ignored\n")
    subprocess.check_call(["git", "add", ".gitignore"])

    def get_tracked(path: str) -> list[str]:
        listed = subprocess.check_output(
            ["git", "ls-tree", "-rz", "--name-only", "HEAD", "--", path]
        )
        return listed.decode().split("\0")

    for path in ["inl", "nbd"]:
        # Both sides of a rename, other alphabets, and deletions
        subprocess.check_call(["git", "mv", "f.txt", "g.txt"], cwd=path)
        with open(f"{path}/é.txt", "a", encoding="utf-8") as f:
            f.write("two\n")
        os.remove(f"{path}/gone.txt")
        with open(f"{path}/sub/ü.txt", "w", encoding="utf-8") as f:
            f.write("new\n")
        subprocess.check_call(
            ["calkit", "-C", path, "save", "-am", "Save", "--no-push"]
        )
        tracked = get_tracked(path)
        assert f"{path}/g.txt" in tracked
        assert f"{path}/f.txt" not in tracked
        assert f"{path}/gone.txt" not in tracked
        assert f"{path}/sub/ü.txt" in tracked
        shown = subprocess.check_output(
            ["git", "show", f"HEAD:{path}/é.txt"]
        ).decode()
        assert shown.splitlines()[-1] == "two"
        status = subprocess.check_output(
            ["git", "status", "--porcelain", "--", path], text=True
        )
        assert status == ""
    # What was staged above is still staged
    staged = subprocess.check_output(
        ["git", "diff", "--staged", "--name-only"], text=True
    ).split()
    assert staged == [".gitignore"]


def test_save_dvc_data_by_project(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    for path in ["inl", "iso", "nb", "nbd"]:
        os.makedirs(f"{path}/sub")
        write_ck_info(f"{path}/calkit.yaml", {"name": path})
    os.makedirs("scripts")
    write_ck_info(
        "calkit.yaml", {"subprojects": [{"path": "inl"}, {"path": "iso"}]}
    )
    for path in ["iso", "nbd"]:
        subprocess.check_call(["dvc", "init", "-q", "--subdir"], cwd=path)
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-qm", "Add projects"])

    def write(fpath: str, text: str) -> None:
        with open(fpath, "w") as f:
            f.write(text)

    def save(path: str) -> None:
        subprocess.check_call(
            ["calkit", "-C", path, "save", "-am", "Save", "--no-push"]
        )

    def has_data(dvc_dir: str, text: str) -> bool:
        cache = os.path.join(dvc_dir, ".dvc", "cache", "files")
        for root, _, fnames in os.walk(cache):
            for fname in fnames:
                with open(os.path.join(root, fname), "rb") as f:
                    if f.read() == text.encode():
                        return True
        return False

    # From a folder of a project, new data elsewhere in it
    write("top.h5", "top")
    save("scripts")
    assert os.path.isfile("top.h5.dvc") and has_data(".", "top")
    # Changed data of a subproject that shares the superproject's DVC repo,
    # leaving that of the superproject
    write("inl/a.h5", "a")
    save("inl")
    write("inl/a.h5", "a2")
    write("top.h5", "top2")
    save("inl")
    assert has_data(".", "a2")
    assert not has_data(".", "top2")
    # From below a neighbor with no DVC repo, it gets one
    write("nb/sub/z.h5", "z")
    save("nb/sub")
    assert os.path.isfile("nb/.dvc/config")
    assert has_data("nb", "z") and not has_data(".", "z")
    # From the top, data goes in the DVC repo of the project it's in
    for path in ["iso", "nbd"]:
        write(f"{path}/sub/big.h5", path)
    save(".")
    for path in ["iso", "nbd"]:
        assert os.path.isfile(f"{path}/sub/big.h5.dvc")
        assert has_data(path, path) and not has_data(".", path)
    # Nor does DVC itself, run through Calkit, use another project's repo
    os.makedirs("nb2")
    write_ck_info("nb2/calkit.yaml", {"name": "nb2"})
    write("nb2/z.h5", "z2")
    result = subprocess.run(
        ["calkit", "-C", "nb2", "dvc", "add", "z.h5"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "no DVC repo of its own" in result.stderr + result.stdout
