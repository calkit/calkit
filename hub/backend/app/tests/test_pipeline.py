"""Tests for app.pipeline (pipeline staleness detection)."""

import hashlib
import json
import uuid

import git

from app.git import get_repo_tree_for_ref
from app.models import StorageResource
from app.pipeline import (
    StageStatus,
    _precompute_storage_presence,
    calc_overall_pipeline_status,
    color_mermaid_by_status,
    compute_stage_statuses,
    find_frozen_tainted_stages,
    find_stage_for_path,
    fold_generated_stage_statuses,
)
from app.storage import ProjectStorage


class FakeFS:
    """Minimal fsspec-like FS recording which md5s exist in object storage.

    Implements both access patterns the presence check uses: `find` for the
    per-directory listings it normally takes, and `exists` for the per-md5
    fallback. `find_error` forces the fallback.
    """

    def __init__(
        self,
        existing_md5s: set[str] | None = None,
        find_error: Exception | None = None,
    ) -> None:
        self._existing = existing_md5s or set()
        self._find_error = find_error
        self.find_calls = 0
        self.exists_calls = 0

    def exists(self, path: str) -> bool:
        self.exists_calls += 1
        return any(
            md5[:2] in path and md5[2:] in path for md5 in self._existing
        )

    def find(self, path: str) -> list[str]:
        self.find_calls += 1
        if self._find_error is not None:
            raise self._find_error
        # Both layouts put objects at <prefix>/<idx>/<rest>, and the presence
        # check lists one <prefix>/<idx> directory at a time
        return [
            f"{path}/{md5[2:]}"
            for md5 in self._existing
            if path.endswith(f"/{md5[:2]}")
        ]


def _make_storage_locations(fs: FakeFS) -> list[ProjectStorage]:
    return [ProjectStorage(backend="s3", fs=fs, data_prefix="s3://b/data")]


def _init_repo(repo_dir) -> git.Repo:
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    return repo


def _commit(repo: git.Repo, files: dict[str, str], msg: str) -> None:
    root = repo.working_dir
    paths = []
    for rel, content in files.items():
        full = f"{root}/{rel}"
        import os

        os.makedirs(os.path.dirname(full) or root, exist_ok=True)
        with open(full, "w") as f:
            f.write(content)
        paths.append(rel)
    repo.git.add(paths)
    repo.git.commit(["-m", msg])


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def test_up_to_date_stage(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(
        repo,
        {"script.py": script, "out.txt": "result\n"},
        "init",
    )
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "up-to-date"
    assert calc_overall_pipeline_status(statuses) == "up-to-date"


def test_compile_time_inputs(tmp_path):
    import calkit.file_parts as file_parts

    def part_md5(ck_info: dict, section: str, item: str | None) -> str:
        data = file_parts.get_calkit_yaml_data(ck_info, section, item)
        return _md5(file_parts.dump(data))

    repo = _init_repo(tmp_path / "repo")
    ck_info = {
        "description": "First",
        "questions": [{"name": "q1", "question": "Q?"}],
    }
    sub_info = {"pipeline": {"stages": {"s": {"kind": "command"}}}}
    question = file_parts.get_path("calkit.yaml", "questions", "q1")
    pipeline = file_parts.get_path("sub/calkit.yaml", "pipeline")
    period = ".calkit/local/current-periods/1-day-utc.txt"
    _commit(
        repo,
        {
            "calkit.yaml": json.dumps(ck_info),
            "sub/calkit.yaml": json.dumps(sub_info),
            "qa.tex": "qa\n",
            "sub/out.txt": "out\n",
        },
        "init",
    )
    dvc_yaml = {
        "stages": {
            "qa": {"cmd": "q", "deps": [question, period], "outs": ["qa.tex"]},
            "sub": {
                "cmd": "s",
                "wdir": "sub",
                "deps": [f"../{pipeline}"],
                "outs": ["out.txt"],
            },
        }
    }
    dvc_lock = {
        "stages": {
            "qa": {
                "cmd": "q",
                "deps": [
                    {
                        "path": question,
                        "md5": part_md5(ck_info, "questions", "q1"),
                    },
                    # A schedule's period, which the hub can't check
                    {"path": period, "md5": _md5("2026-11-28\n")},
                ],
                "outs": [{"path": "qa.tex", "md5": _md5("qa\n")}],
            },
            "sub": {
                "cmd": "s",
                "deps": [
                    {
                        "path": f"../{pipeline}",
                        "md5": part_md5(sub_info, "pipeline", None),
                    }
                ],
                "outs": [{"path": "out.txt", "md5": _md5("out\n")}],
            },
        }
    }

    def statuses() -> dict:
        tree = get_repo_tree_for_ref(repo, None)
        return compute_stage_statuses(
            dvc_yaml,
            dvc_lock,
            tree,
            "o",
            "p",
            _make_storage_locations(FakeFS()),
        )

    # Parts aren't committed, so they're worked out from the file they're
    # part of, and anything else written at compile time isn't missing
    got = statuses()
    assert got["qa"].status == "up-to-date", got["qa"]
    assert got["sub"].status == "up-to-date", got["sub"]
    # Editing another part of calkit.yaml leaves it up to date
    ck_info["description"] = "Second"
    _commit(repo, {"calkit.yaml": json.dumps(ck_info)}, "describe")
    assert statuses()["qa"].status == "up-to-date"
    # Editing the part it reads doesn't
    ck_info["questions"][0]["question"] = "Q again?"
    _commit(repo, {"calkit.yaml": json.dumps(ck_info)}, "edit question")
    got = statuses()
    assert got["qa"].status == "stale"
    assert got["qa"].modified_inputs == [question]
    sub_info["pipeline"]["stages"]["s"]["command"] = "true"
    _commit(repo, {"sub/calkit.yaml": json.dumps(sub_info)}, "edit sub")
    assert statuses()["sub"].modified_inputs == [f"../{pipeline}"]
    # Parts of other files a stage names as inputs are worked out the same
    # way, including one a subproject's stage takes from its parent
    config = "sub/" + file_parts.get_path("../config.yaml", "tilt")
    helper = file_parts.get_path("lib/helpers.py", "f")
    files = {
        "config.yaml": "tilt: 6\nplot: 1\n",
        "lib/helpers.py": "def f():\n    return 1\n",
        "docs/a.md": "# A\n\n## Install\n\nRun it.\n\n## Use\n\nUse it.\n",
    }
    # Including what one Markdown file includes from another
    install = "section=install"
    included = file_parts.get_path("docs/a.md", install)
    files["run.m"] = (
        "% calkit fragment name=k\nk = 1;\n% /calkit fragment\nx = 1;\n"
    )
    fragment = file_parts.get_path("run.m", "*fragment:k")
    _commit(repo, files, "add sources")
    dvc_yaml["stages"] = {
        "sim": {
            "cmd": "x",
            "deps": [config, helper, included, fragment],
            "outs": ["qa.tex"],
        }
    }
    dvc_lock["stages"] = {
        "sim": {
            "cmd": "x",
            "deps": [
                {
                    "path": path,
                    "md5": _md5(
                        file_parts.dump(
                            file_parts.read_source(
                                files[source].encode(), source
                            )(key),
                            sort_keys=False,
                        )
                    ),
                }
                for path, source, key in [
                    (config, "config.yaml", "tilt"),
                    (helper, "lib/helpers.py", "f"),
                    (included, "docs/a.md", install),
                    (fragment, "run.m", "*fragment:k"),
                ]
            ],
            "outs": [{"path": "qa.tex", "md5": _md5("qa\n")}],
        }
    }
    assert statuses()["sim"].status == "up-to-date"
    _commit(
        repo,
        {
            "config.yaml": "# Deg\ntilt: 6\nplot: 2\n",
            "lib/helpers.py": "def f():  # One\n    return 1\n",
            "docs/a.md": files["docs/a.md"].replace("Use it.", "Try it."),
            "run.m": "% Run\n" + files["run.m"].replace("x = 1", "x = 2"),
        },
        "edit what doesn't matter",
    )
    assert statuses()["sim"].status == "up-to-date"
    edited = files["docs/a.md"].replace("Run it.", "Run it twice.")
    _commit(repo, {"docs/a.md": edited}, "edit what's included")
    assert statuses()["sim"].modified_inputs == [included]
    _commit(repo, {"docs/a.md": files["docs/a.md"]}, "put it back")
    edited = files["run.m"].replace("k = 1", "k = 2")
    _commit(repo, {"run.m": edited}, "edit the fragment")
    assert statuses()["sim"].modified_inputs == [fragment]
    _commit(repo, {"run.m": files["run.m"]}, "put it back")
    _commit(repo, {"config.yaml": "tilt: 0\n"}, "edit tilt")
    assert statuses()["sim"].modified_inputs == [config]
    # One that's gone or can't be read isn't what the stage ran with, but
    # one kept with DVC can't be checked
    for text in ["plot: 1\n", "tilt: [\n", None]:
        if text is None:
            repo.git.rm("config.yaml")
            repo.git.commit("-m", "remove it")
        else:
            _commit(repo, {"config.yaml": text}, "break it")
        assert statuses()["sim"].modified_inputs == [config], text
    _commit(
        repo, {"config.yaml.dvc": "outs:\n- path: config.yaml\n"}, "use DVC"
    )
    assert statuses()["sim"].status == "up-to-date"
    # A section that isn't in a file included from is gone
    included = file_parts.get_path("README.md", "section=install")
    dvc_yaml["stages"]["sim"]["deps"] = [included]
    dvc_lock["stages"]["sim"]["deps"] = [{"path": included, "md5": "0"}]
    _commit(repo, {"README.md": "# Usage\n"}, "add README")
    assert statuses()["sim"].modified_inputs == [included]


def test_modified_command(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(
        repo,
        {"script.py": script, "out.txt": "result\n"},
        "init",
    )
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py --new",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "stale"
    assert statuses["run"].modified_command is True


def test_modified_input(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    _commit(
        repo,
        {"script.py": "print('new')\n", "out.txt": "result\n"},
        "init",
    )
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("print('old')\n")}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "stale"
    assert "script.py" in statuses["run"].modified_inputs


def test_missing_output_found_in_object_storage(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"script.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    out_md5 = _md5("result\n")
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["data/out.bin"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("x\n")}],
                "outs": [{"path": "data/out.bin", "md5": out_md5}],
            }
        }
    }
    fs = FakeFS(existing_md5s={out_md5})
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(fs)
    )
    assert statuses["run"].status == "up-to-date"


def test_missing_output_not_in_object_storage(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"script.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["data/out.bin"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("x\n")}],
                "outs": [{"path": "data/out.bin", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "stale"
    assert "data/out.bin" in statuses["run"].missing_outputs


def test_zip_stored_output_is_not_stale(tmp_path):
    """A dvc-zip-stored output lives under .calkit/zip, not files/md5, so the
    standard md5 presence check can't find it. It must not be flagged missing
    when .calkit/zip/paths.json maps it (calkit status sees it up to date).
    """
    import json

    repo = _init_repo(tmp_path / "repo")
    zip_paths = json.dumps({"data/mydir": ".calkit/zip/files/data/mydir.zip"})
    _commit(
        repo,
        {"script.py": "x\n", ".calkit/zip/paths.json": zip_paths},
        "init",
    )
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["data/mydir"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("x\n")}],
                "outs": [{"path": "data/mydir", "md5": f"{_md5('c')}.dir"}],
            }
        }
    }
    # FakeFS has no objects, so presence is False -- only the zip mapping
    # keeps this from being flagged stale.
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "up-to-date"
    assert not statuses["run"].missing_outputs


def test_cache_false_output_not_flagged_stale(tmp_path):
    """An out declared ``cache: false`` (e.g. calkit map-paths dir-to-dir) is
    never pushed to object storage and is often gitignored, so the hub can't
    observe it. It must not be flagged missing (calkit checks the workspace
    file and reports up to date)."""
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"script.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": [{"paper/figures": {"cache": False, "persist": True}}],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("x\n")}],
                "outs": [{"path": "paper/figures", "md5": f"{_md5('c')}.dir"}],
            }
        }
    }
    # FakeFS has no objects and paper/figures isn't in the tree, so without the
    # cache:false handling this would be wrongly flagged missing/stale.
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "up-to-date"
    assert not statuses["run"].missing_outputs


def test_orphaned_lock_stage_is_ignored(tmp_path):
    """A dvc.lock stage no longer in dvc.yaml (renamed/removed) isn't reported,
    even if its recorded outs would look missing/stale."""
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"script.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "keep": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "keep": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("x\n")}],
                "outs": [{"path": "out.txt", "md5": _md5("r\n")}],
            },
            "gone": {
                "cmd": "python old.py",
                "deps": [{"path": "old.py", "md5": "old"}],
                "outs": [{"path": "old.bin", "md5": "missing"}],
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS({_md5("r\n")})),
    )
    assert "gone" not in statuses
    assert statuses["keep"].status == "up-to-date"


def test_matrix_bare_lock_entry_is_ignored(tmp_path):
    """A matrix stage's bare lock entry is stale cruft; only name@... count."""
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"run.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "bench": {
                "matrix": {"n": [1]},
                "cmd": "python run.py ${item.n}",
                "deps": ["run.py"],
                "outs": ["out-${item.n}.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "bench": {  # stale bare entry: missing out would look stale
                "cmd": "python run.py",
                "deps": [{"path": "run.py", "md5": _md5("x\n")}],
                "outs": [{"path": "stale-out.txt", "md5": "missing"}],
            },
            "bench@1": {
                "cmd": "python run.py 1",
                "deps": [{"path": "run.py", "md5": _md5("x\n")}],
                "outs": [{"path": "out-1.txt", "md5": _md5("r\n")}],
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS({_md5("r\n")})),
    )
    assert "bench" not in statuses
    assert statuses["bench@1"].status == "up-to-date"


def test_leftover_matrix_expansion_is_ignored(tmp_path):
    """A lock @ entry from an old matrix value (no longer produced by the
    current dvc.yaml matrix) is skipped, even if its objects were gc'd. Only
    the current expansion is reported."""
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"run.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "bench": {
                "matrix": {"n": [1]},
                "cmd": "python run.py ${item.n}",
                "deps": ["run.py"],
                "outs": ["out-${item.n}.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "bench@1": {  # current matrix value
                "cmd": "python run.py 1",
                "deps": [{"path": "run.py", "md5": _md5("x\n")}],
                "outs": [{"path": "out-1.txt", "md5": _md5("r\n")}],
            },
            "bench@2": {  # leftover: n=2 no longer in the matrix, object gc'd
                "cmd": "python run.py 2",
                "deps": [{"path": "run.py", "md5": _md5("x\n")}],
                "outs": [{"path": "out-2.txt", "md5": "missing"}],
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS({_md5("r\n")})),
    )
    assert statuses["bench@1"].status == "up-to-date"
    assert "bench@2" not in statuses


def test_leftover_matrix_naming_change_is_ignored(tmp_path):
    """When DVC's matrix naming changes (a list-of-dicts matrix names its
    expansions ``@_arg0N``), old ``@v1-v2`` entries linger in the lock with the
    SAME output path. The leftover (old-named) entry must be dropped, not
    flagged stale, even though the current entry's object is present."""
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"run.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "bench": {
                "matrix": {"_arg0": [{"a": 1, "b": 3}]},
                "cmd": "run ${item._arg0.a}",
                "deps": ["run.py"],
                "outs": ["out"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "bench@_arg00": {  # current naming, object present
                "cmd": "run 1",
                "deps": [{"path": "run.py", "md5": _md5("x\n")}],
                "outs": [{"path": "out", "md5": _md5("r\n")}],
            },
            "bench@1-3": {  # old naming, same output path, object gc'd
                "cmd": "run 1",
                "deps": [{"path": "run.py", "md5": _md5("x\n")}],
                "outs": [{"path": "out", "md5": "gone"}],
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS({_md5("r\n")})),
    )
    assert statuses["bench@_arg00"].status == "up-to-date"
    assert "bench@1-3" not in statuses


def test_committed_dep_beats_stale_producer_out_md5(tmp_path):
    """A dep committed to git uses the committed content, not a producing
    stage's possibly-stale recorded out md5 (e.g. cleaned notebooks)."""
    repo = _init_repo(tmp_path / "repo")
    cleaned = "cleaned-content\n"
    _commit(repo, {"src.py": "x\n", "cleaned.ipynb": cleaned}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "consume": {
                "cmd": "python src.py",
                "deps": ["cleaned.ipynb"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "_clean": {  # producer recorded a STALE md5 for cleaned.ipynb
                "cmd": "clean",
                "outs": [{"path": "cleaned.ipynb", "md5": "staleproducermd5"}],
            },
            "consume": {  # dep md5 matches the committed content
                "cmd": "python src.py",
                "deps": [{"path": "cleaned.ipynb", "md5": _md5(cleaned)}],
                "outs": [{"path": "out.txt", "md5": _md5("r\n")}],
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS({_md5("r\n")})),
    )
    assert statuses["consume"].status == "up-to-date"
    assert "cleaned.ipynb" not in statuses["consume"].modified_inputs


def test_dead_lock_stage_does_not_resolve_a_dep(tmp_path):
    """A removed stage's leftover out entry doesn't define a dep's current md5.

    dvc.lock keeps entries for stages dropped from dvc.yaml, and one often
    claims the same out path as the stage that replaced it, holding whatever
    md5 it last produced. That entry must not win when resolving a gitignored
    dep's current hash, or every consumer of that path reads a hash nothing
    has produced lately and is reported stale while dvc/calkit call the
    pipeline clean.
    """
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"script.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    current = _md5("current-data\n")
    dvc_yaml = {
        "stages": {
            "produce": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["data.db"],
            },
            "consume": {
                "cmd": "python script.py",
                "deps": ["data.db"],
                "outs": ["out.txt"],
            },
        }
    }
    dvc_lock = {
        "stages": {
            "produce": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5("x\n")}],
                "outs": [{"path": "data.db", "md5": current}],
            },
            # Renamed away in dvc.yaml, but still in the lock, claiming the
            # same out with the md5 from the last time it ran. It comes after
            # the live producer, so it used to win the outs index.
            "produce-old": {
                "cmd": "python old.py",
                "outs": [{"path": "data.db", "md5": "oldproducermd5"}],
            },
            "consume": {
                "cmd": "python script.py",
                "deps": [{"path": "data.db", "md5": current}],
                "outs": [{"path": "out.txt", "md5": _md5("r\n")}],
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS({current, _md5("r\n")})),
    )
    assert "produce-old" not in statuses
    assert statuses["consume"].modified_inputs == []
    assert statuses["consume"].status == "up-to-date"


def test_not_run_stage(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"script.py": "x\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {"stages": {}}
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "not-run"
    assert calc_overall_pipeline_status(statuses) == "stale"


def _simple_pipeline(script: str):
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    return dvc_yaml, dvc_lock


def test_cache_token_short_circuits_recompute(tmp_path):
    """A repeat call with the same token returns the cached result, even when
    the inputs have since changed -- the token, not the lock bytes, governs."""
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(repo, {"script.py": script, "out.txt": "result\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml, dvc_lock = _simple_pipeline(script)
    token = "tok-shortcircuit"
    first = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS()),
        cache_token=token,
    )
    assert first["run"].status == "up-to-date"
    # A locked dep md5 that no longer matches the tree would be stale on a fresh
    # computation; with the same token the cached up-to-date result is served.
    stale_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": "deadbeef"}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    cached = compute_stage_statuses(
        dvc_yaml,
        stale_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS()),
        cache_token=token,
    )
    assert cached["run"].status == "up-to-date"
    # A different token recomputes and observes the staleness.
    fresh = compute_stage_statuses(
        dvc_yaml,
        stale_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS()),
        cache_token="tok-other",
    )
    assert fresh["run"].status == "stale"
    # Nor is another project's served, e.g., one that had this one's name at
    # that commit, in another folder
    tree.folder = "other"
    moved = compute_stage_statuses(
        dvc_yaml,
        stale_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS()),
        cache_token=token,
    )
    assert moved["run"].status == "stale"


def test_unobservable_dep_does_not_make_stage_stale(tmp_path):
    """A dep the hub can't see -- not in git, no .dvc pointer, not another
    stage's out, not in object storage -- must not mark the stage stale. This
    mirrors calkit cleaned notebooks, which are gitignored and cleaned on the
    fly, so they never appear in the pushed repo or remote."""
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"out.txt": "result\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "nb": {
                "cmd": "calkit nb execute",
                "deps": [".calkit/notebooks/cleaned/notebook.ipynb"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "nb": {
                "cmd": "calkit nb execute",
                "deps": [
                    {
                        "path": ".calkit/notebooks/cleaned/notebook.ipynb",
                        "md5": "deadbeef",
                    }
                ],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["nb"].status == "up-to-date"


def test_always_run_stage_is_not_stale(tmp_path):
    """A stage compiled with always_changed: true (calkit always_run) is not
    stale when that's its only change -- it's surfaced as 'always-run'."""
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(repo, {"script.py": script, "out.txt": "result\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
                "always_changed": True,
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "always-run"
    assert calc_overall_pipeline_status(statuses) == "up-to-date"


def test_always_run_stage_stays_always_run_despite_changes(tmp_path):
    """An always_run stage re-runs every time, so its staleness is moot: even a
    modified cmd and missing outputs read as ``always-run``, not stale (these
    stages often produce ephemeral outputs that aren't pushed to the hub)."""
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(repo, {"script.py": script, "out.txt": "result\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py --new-flag",
                "deps": ["script.py"],
                "outs": ["data/out"],
                "always_changed": True,
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                # output not in git, not in (empty) storage -> would be missing
                "outs": [{"path": "data/out", "md5": f"{_md5('c')}.dir"}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "always-run"


def test_frozen_stage_with_real_change_is_not_stale(tmp_path):
    """A frozen stage is pinned, so even a modified cmd reads as frozen."""
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(repo, {"script.py": script, "out.txt": "result\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py --new-flag",
                "deps": ["script.py"],
                "outs": ["out.txt"],
                "frozen": True,
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "frozen"


def test_declared_deps_and_outs_missing_from_lock(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    files = {"script.py": "print('hi')\n", "new.csv": "a\n", "out.txt": "r\n"}
    _commit(repo, files, "init")
    tree = get_repo_tree_for_ref(repo, None)
    locked = {
        "cmd": "python script.py",
        "deps": [{"path": "script.py", "md5": _md5(files["script.py"])}],
        "outs": [{"path": "out.txt", "md5": _md5(files["out.txt"])}],
    }
    dvc_lock = {
        "stages": {
            name: locked for name in ("added", "dropped", "frozen", "loop@a")
        }
    }
    # A dep dropped from dvc.yaml since, which has changed, e.g., calkit.yaml
    # once a stage stopped depending on it
    dvc_lock["stages"]["dropped-dep"] = {
        **locked,
        "deps": locked["deps"] + [{"path": "new.csv", "md5": _md5("old\n")}],
    }
    dvc_yaml = {
        "stages": {
            # A dep and an out declared since the last run, so with no hash
            "added": {
                "cmd": "python script.py",
                "deps": ["script.py", "new.csv"],
                "outs": ["out.txt", {"extra.txt": {"cache": False}}],
            },
            # Dropping a declaration leaves the locked hashes to compare,
            # which still match, so DVC doesn't call it changed
            "dropped": {"cmd": "python script.py", "outs": ["out.txt"]},
            "dropped-dep": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            },
            "frozen": {
                "cmd": "python script.py",
                "deps": ["script.py", "new.csv"],
                "outs": ["out.txt"],
                "frozen": True,
            },
            # A foreach stage declares under 'do', and a templated path can't
            # be compared without resolving it
            "loop": {
                "foreach": ["a"],
                "do": {
                    "cmd": "python script.py",
                    "deps": ["script.py", "${item}.csv"],
                    "outs": ["out.txt"],
                },
            },
        }
    }
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["added"].status == "stale"
    assert statuses["added"].modified_inputs == ["new.csv"]
    assert statuses["added"].modified_outputs == ["extra.txt"]
    assert statuses["dropped"].status == "up-to-date"
    assert statuses["dropped-dep"].status == "up-to-date"
    assert statuses["loop@a"].status == "up-to-date"
    # Frozen still reads as frozen, but its change keeps it tainted
    assert statuses["frozen"].status == "frozen"
    assert statuses["frozen"].modified_inputs == ["new.csv"]
    assert "frozen" in find_frozen_tainted_stages(dvc_yaml, dvc_lock, statuses)


def test_without_cache_token_always_recomputes(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(repo, {"script.py": script, "out.txt": "result\n"}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    dvc_yaml, dvc_lock = _simple_pipeline(script)
    up = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert up["run"].status == "up-to-date"
    stale_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": "deadbeef"}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    stale = compute_stage_statuses(
        dvc_yaml, stale_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert stale["run"].status == "stale"


def test_precompute_storage_presence_lists_then_falls_back() -> None:
    present = "a" * 32
    absent = "b" * 32
    dep_only = "c" * 32
    dvc_lock = {
        "stages": {
            "train": {
                "deps": [{"path": "in.csv", "md5": dep_only}],
                "outs": [
                    {"path": "model.pkl", "md5": present},
                    {"path": "out.pkl", "md5": absent},
                ],
            }
        }
    }
    # Normal path: only outs are looked up, by listing the directory each
    # md5 falls in, with the legacy layout tried only for what's still
    # missing, and no per-md5 probing at all
    fs = FakeFS(existing_md5s={present, dep_only})
    presence = _precompute_storage_presence(
        dvc_lock, "owner", "proj", _make_storage_locations(fs)
    )
    assert presence == {present: True, absent: False}
    assert fs.find_calls == 3
    assert fs.exists_calls == 0
    # When listing fails, fall back to probing each md5 and get the same
    # answer rather than reporting everything as missing
    fallback_fs = FakeFS(
        existing_md5s={present}, find_error=OSError("listing unavailable")
    )
    fallback = _precompute_storage_presence(
        dvc_lock, "owner", "proj", _make_storage_locations(fallback_fs)
    )
    assert fallback == presence
    assert fallback_fs.exists_calls > 0
    # A project that has pushed nothing reports everything missing
    empty = _precompute_storage_presence(
        dvc_lock, "owner", "proj", _make_storage_locations(FakeFS())
    )
    assert empty == {present: False, absent: False}
    # A project switched to HF storage still finds objects pushed to the
    # hub's own storage before the switch, and only the hub's own storage
    # is listed in the legacy layout
    hf_fs = FakeFS(existing_md5s={absent})
    internal_fs = FakeFS(existing_md5s={present})
    hf = ProjectStorage(
        backend="hf",
        fs=hf_fs,
        data_prefix="buckets/ns/b",
        resource=StorageResource(
            name="hf",
            kind="hf-bucket",
            bucket="ns/b",
            owner_account_id=uuid.uuid4(),
            credential_user_id=uuid.uuid4(),
        ),
    )
    storage_locations = [hf] + _make_storage_locations(internal_fs)
    switched = _precompute_storage_presence(
        dvc_lock, "owner", "proj", storage_locations
    )
    assert switched == {present: True, absent: True}
    assert hf_fs.find_calls == 2
    assert internal_fs.find_calls == 1
    # Probing falls back through the storage locations the same way
    hf_fs._find_error = OSError("listing unavailable")
    probed = _precompute_storage_presence(
        dvc_lock, "owner", "proj", storage_locations
    )
    assert probed == {present: True, absent: True}
    # Something that isn't an md5 never makes it into a storage path
    bad_lock = {"stages": {"s": {"outs": [{"path": "x", "md5": "../.."}]}}}
    bad_fs = FakeFS()
    assert _precompute_storage_presence(
        bad_lock, "o", "p", _make_storage_locations(bad_fs)
    ) == {"../..": False}
    assert bad_fs.find_calls == 0


def test_cached_missing_outputs_are_rechecked(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    script = "print('hi')\n"
    _commit(repo, {"script.py": script}, "init")
    tree = get_repo_tree_for_ref(repo, None)
    out_md5 = _md5("result\n")
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": ["script.py"],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "python script.py",
                "deps": [{"path": "script.py", "md5": _md5(script)}],
                "outs": [{"path": "out.txt", "md5": out_md5}],
            }
        }
    }
    token = "tok-missing-recheck"
    first = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS()),
        cache_token=token,
    )
    assert first["run"].status == "stale"
    assert first["run"].missing_outputs == ["out.txt"]
    # A repeat call is served from the cache after looking only for the
    # missing output, even when the inputs it would recompute from changed
    fs = FakeFS()
    cached = compute_stage_statuses(
        dvc_yaml,
        {"stages": {}},
        tree,
        "o",
        "p",
        _make_storage_locations(fs),
        cache_token=token,
    )
    assert cached["run"].missing_outputs == ["out.txt"]
    assert fs.find_calls == 2
    # Once the output is pushed, the next call sees it without a new token
    pushed = compute_stage_statuses(
        dvc_yaml,
        dvc_lock,
        tree,
        "o",
        "p",
        _make_storage_locations(FakeFS(existing_md5s={out_md5})),
        cache_token=token,
    )
    assert pushed["run"].status == "up-to-date"
    # And that result is cached outright, with nothing left to look for
    fs = FakeFS()
    again = compute_stage_statuses(
        dvc_yaml,
        {"stages": {}},
        tree,
        "o",
        "p",
        _make_storage_locations(fs),
        cache_token=token,
    )
    assert again["run"].status == "up-to-date"
    assert fs.find_calls == 0


def test_cleaned_notebook_dep_tracks_the_notebook(tmp_path):
    import json

    # The stage depends on the cleaned copy calkit makes on the fly, which
    # is never committed; its hash has to come from the notebook itself
    def notebook(source: str, outputs: list) -> str:
        return json.dumps(
            {
                "cells": [
                    {
                        "cell_type": "code",
                        "source": [source],
                        "outputs": outputs,
                        "execution_count": 3,
                        "metadata": {"tags": ["keep"], "scrolled": True},
                    }
                ],
                "metadata": {"kernelspec": {"name": "python3"}},
                "nbformat": 4,
            }
        )

    cleaned_dep = ".calkit/notebooks/cleaned/notebook.ipynb"
    lock_md5 = hashlib.md5(
        json.dumps(
            {
                "cells": [
                    {
                        "cell_type": "code",
                        "source": ["x = 1"],
                        "outputs": [],
                        "execution_count": None,
                        "metadata": {"tags": ["keep"]},
                    }
                ],
                "metadata": {},
                "nbformat": 4,
            },
            # As calkit run writes it, with keys sorted, which the editor's
            # order in the notebook isn't
            indent=2,
            sort_keys=True,
        ).encode()
    ).hexdigest()
    repo = _init_repo(tmp_path / "repo")
    dvc_yaml = {
        "stages": {
            "run": {
                "cmd": "calkit nb execute notebook.ipynb",
                "deps": [cleaned_dep],
                "outs": ["out.txt"],
            }
        }
    }
    dvc_lock = {
        "stages": {
            "run": {
                "cmd": "calkit nb execute notebook.ipynb",
                "deps": [{"path": cleaned_dep, "md5": lock_md5}],
                "outs": [{"path": "out.txt", "md5": _md5("result\n")}],
            }
        }
    }
    # Same code, new outputs: the cleaned copy is unchanged, so not stale
    _commit(
        repo,
        {
            "notebook.ipynb": notebook("x = 1", [{"output_type": "stream"}]),
            "out.txt": "result\n",
        },
        "init",
    )
    tree = get_repo_tree_for_ref(repo, None)
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "up-to-date"
    # An edit to a cell changes the cleaned copy, so the stage is stale
    _commit(repo, {"notebook.ipynb": notebook("x = 2", [])}, "edit")
    tree = get_repo_tree_for_ref(repo, None)
    statuses = compute_stage_statuses(
        dvc_yaml, dvc_lock, tree, "o", "p", _make_storage_locations(FakeFS())
    )
    assert statuses["run"].status == "stale"
    assert cleaned_dep in statuses["run"].modified_inputs


def test_find_frozen_tainted_stages() -> None:
    # collect (frozen) -> clean -> plot, with the plot reading the directory
    # rather than the file, and a summarize stage off on its own. A stage
    # dropped from dvc.yaml and one whose out nobody reads are both left out.
    dvc_yaml = {
        "stages": {
            "collect": {"cmd": "collect", "frozen": True},
            "clean": {"cmd": "clean"},
            "plot": {"cmd": "plot"},
            "summarize": {"cmd": "summarize"},
        }
    }
    dvc_lock = {
        "stages": {
            "collect": {"outs": [{"path": "data/raw.csv"}]},
            "clean": {
                "deps": [{"path": "data/raw.csv"}],
                "outs": [{"path": "data/clean"}],
            },
            "plot": {
                # Reads the whole directory the upstream stage writes into.
                "deps": [{"path": "data/clean/values.csv"}],
                "outs": [{"path": "figures/plot.png"}],
            },
            "summarize": {
                "deps": [{"path": "notes.md"}],
                "outs": [{"path": "results/summary.json"}],
            },
            "removed": {
                "deps": [{"path": "data/raw.csv"}],
                "outs": [{"path": "old.txt"}],
            },
        }
    }
    assert find_frozen_tainted_stages(dvc_yaml, dvc_lock) == {
        "collect",
        "clean",
        "plot",
    }
    # A frozen stage that still matches dvc.lock taints nothing, even with
    # its outputs missing from storage; one whose inputs moved does.
    assert (
        find_frozen_tainted_stages(
            dvc_yaml,
            dvc_lock,
            {
                "collect": StageStatus(
                    status="frozen", missing_outputs=["data/raw.csv"]
                )
            },
        )
        == set()
    )
    for changed in (
        StageStatus(status="frozen", modified_command=True),
        StageStatus(status="frozen", modified_inputs=["collect.py"]),
        StageStatus(status="frozen", modified_outputs=["data/raw.csv"]),
    ):
        assert find_frozen_tainted_stages(
            dvc_yaml, dvc_lock, {"collect": changed}
        ) == {"collect", "clean", "plot"}
    # Nothing frozen, nothing tainted -- including a cycle's worth of stages,
    # which the walk must not loop on.
    assert (
        find_frozen_tainted_stages(
            {"stages": {k: {"cmd": k} for k in ("a", "b")}},
            {
                "stages": {
                    "a": {
                        "deps": [{"path": "b.txt"}],
                        "outs": [{"path": "a.txt"}],
                    },
                    "b": {
                        "deps": [{"path": "a.txt"}],
                        "outs": [{"path": "b.txt"}],
                    },
                }
            },
        )
        == set()
    )


def test_color_mermaid_by_status() -> None:
    # Labels are escaped as Mermaid entity codes, which are matched decoded
    mermaid = "\n".join(
        [
            "flowchart TD",
            '\tnode1["plot"]',
            '\tnode2["say#34;hi#34;@1"]',
            '\tnode3["other"]',
        ]
    )
    colored = color_mermaid_by_status(
        mermaid,
        {
            "plot": StageStatus(status="stale"),
            'say"hi"@1': StageStatus(status="up-to-date"),
        },
    )
    assert "\tclass node1 stale" in colored
    assert "\tclass node2 up-to-date" in colored
    assert "node3 " not in colored.split("classDef", 1)[1]


def test_fold_generated_stage_statuses() -> None:
    # An item's own stage is the item, and one detecting a stage's inputs is
    # folded into it, which is as out of date as the worst of them, for all
    # their reasons, or into every item of an iterated stage
    folded = fold_generated_stage_statuses(
        {
            "run[a]": StageStatus(
                status="up-to-date", modified_inputs=["x.csv"]
            ),
            "run[b]": StageStatus(status="up-to-date"),
            "run/detect-inputs": StageStatus(
                status="stale", modified_inputs=["src/helper.py", "x.csv"]
            ),
            "sim@x": StageStatus(status="up-to-date"),
            "plot": StageStatus(status="frozen"),
            "plot/detect-inputs": StageStatus(
                status="stale", modified_command=True
            ),
            "gone/detect-inputs": StageStatus(status="not-run"),
        }
    )
    assert folded == {
        "run@a": StageStatus(
            status="stale", modified_inputs=["x.csv", "src/helper.py"]
        ),
        "run@b": StageStatus(
            status="stale", modified_inputs=["src/helper.py", "x.csv"]
        ),
        "sim@x": StageStatus(status="up-to-date"),
        "plot": StageStatus(status="frozen", modified_command=True),
        "gone": StageStatus(status="not-run"),
    }
    # What an item's own stage makes is the item's, as stages are shown
    dvc_lock = {
        "stages": {
            "run[a]": {"outs": [{"path": "fig.png"}]},
            "run/detect-inputs": {
                "outs": [{"path": ".calkit/detected-inputs/run/a.json"}]
            },
        }
    }
    assert find_stage_for_path("fig.png", dvc_lock) == "run@a"
    for valid_stages in [{"run@a"}, {"other"}]:
        assert (
            find_stage_for_path("fig.png", dvc_lock, valid_stages=valid_stages)
            == "run@a"
        )
    assert (
        find_stage_for_path(".calkit/detected-inputs/run/a.json", dvc_lock)
        == "run"
    )
    assert find_stage_for_path("other.png", dvc_lock) is None
    # A frozen item and what reads it are named as they're shown
    dvc_yaml = {
        "stages": {
            "run[a]": {"cmd": "r", "frozen": True, "outs": ["fig.png"]},
            "plot": {"cmd": "p", "deps": ["fig.png"]},
        }
    }
    dvc_lock = {
        "stages": {
            "run[a]": {"cmd": "r", "outs": [{"path": "fig.png"}]},
            "plot": {"cmd": "p", "deps": [{"path": "fig.png"}]},
        }
    }
    for modified_inputs, expected in [
        (["x.csv"], {"run@a", "plot"}),
        ([], set()),
    ]:
        statuses = {
            "run@a": StageStatus(
                status="frozen", modified_inputs=modified_inputs
            ),
            "plot": StageStatus(status="up-to-date"),
        }
        assert (
            find_frozen_tainted_stages(dvc_yaml, dvc_lock, statuses)
            == expected
        )
