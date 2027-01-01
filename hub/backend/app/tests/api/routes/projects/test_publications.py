"""Tests for publication routes: the Overleaf import and its components."""

import hashlib
import io
import json
import os
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import git
from fastapi.testclient import TestClient

import calkit.environments.texlive
from app.core import ryaml

URL = "/projects/o/p/publications"


def _make_repo(
    tmp_path: Path, files: dict[str, bytes], ck_info: dict[str, Any]
) -> tuple[git.Repo, git.Repo]:
    """A Git repo with a local bare origin, standing in for a project's clone."""
    root = tmp_path / uuid.uuid4().hex[:8]
    origin = git.Repo.init(root / "origin.git", bare=True)
    repo = git.Repo.init(root / "repo")
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Test")
        cw.set_value("user", "email", "test@example.com")
    for rel_path, data in files.items():
        fpath = root / "repo" / rel_path
        os.makedirs(fpath.parent, exist_ok=True)
        fpath.write_bytes(data)
    with open(root / "repo" / "calkit.yaml", "w") as f:
        ryaml.dump(ck_info, f)
    repo.git.add(all=True)
    repo.git.commit("-m", "Initial")
    repo.create_remote("origin", str(origin.working_dir))
    repo.git.push("origin", repo.active_branch.name)
    return repo, origin


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_post_project_overleaf_publication_replace_existing(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    # A project resembling the wizard's template: a placeholder paper fed
    # by a figures copy and a results-to-LaTeX stage
    png = b"\x89PNG\r\n\x1a\n" + b"x" * 32
    ck_info: dict[str, Any] = {
        "name": "p",
        "environments": {
            "tex": {"kind": "docker", "image": "texlive/texlive:latest-full"}
        },
        "pipeline": {
            "stages": {
                "figs-to-paper": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "dir-to-dir-replace",
                            "src": "figures",
                            "dest": "paper/figures",
                        }
                    ],
                },
                "results-to-tex": {
                    "kind": "json-to-latex",
                    "inputs": ["results/summary.json"],
                    "outputs": ["paper/results.tex"],
                },
                "build-paper": {
                    "kind": "latex",
                    "target_path": "paper/paper.tex",
                    "environment": "tex",
                    "inputs": [
                        {"from_stage_outputs": "figs-to-paper"},
                        {"from_stage_outputs": "results-to-tex"},
                        "paper/references.bib",
                    ],
                    "outputs": ["paper/paper.pdf"],
                },
            }
        },
        "publications": [
            {
                "path": "paper/paper.pdf",
                "title": "Template paper",
                "kind": "journal-article",
                "stage": "build-paper",
            }
        ],
        "references": [{"path": "paper/references.bib"}],
        "showcase": [{"publication": "paper/paper.pdf"}],
    }
    files = {
        "figures/x.png": png,
        "results/summary.json": b'{"r": 1}\n',
        "paper/paper.tex": b"\\documentclass{article}\n",
        "paper/references.bib": b"@article{old}\n",
        "paper/figures/x.png": png,
        "paper/results.tex": b"\\newcommand{\\r}{1}\n",
    }
    repo, origin = _make_repo(tmp_path, files, ck_info)
    wdir = str(repo.working_dir)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    zip_data = _zip_bytes(
        {
            "main.tex": (
                b"\\documentclass{article}\n\\title{New paper}\n"
                b"\\begin{document}\\maketitle\\end{document}\n"
            ),
            "refs.bib": b"@article{new}\n",
        }
    )
    form = {"path": "paper", "kind": "journal-article"}
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
    ):
        # Without opting in, the existing folder is refused
        resp = client.post(
            f"{URL}/overleaf",
            data=form,
            files={"file": ("paper.zip", zip_data, "application/zip")},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "already exists" in resp.json()["detail"]
        assert os.path.isfile(os.path.join(wdir, "paper", "paper.tex"))
        # Replacing empties the folder and rewires the paper to the feeders
        resp = client.post(
            f"{URL}/overleaf",
            data=form | {"replace_existing": "true"},
            files={"file": ("paper.zip", zip_data, "application/zip")},
            headers=normal_user_token_headers,
        )
    assert resp.status_code == 200, resp.text
    pub = resp.json()
    assert pub["path"] == "paper/main.pdf"
    assert pub["title"] == "New paper"
    assert pub["stage"] == "build-paper"
    # Old files are gone and the Overleaf ones are in their place
    for old in ["paper.tex", "references.bib", "figures/x.png", "results.tex"]:
        assert not os.path.exists(os.path.join(wdir, "paper", old)), old
    assert os.path.isfile(os.path.join(wdir, "paper", "main.tex"))
    assert os.path.isfile(os.path.join(wdir, "paper", "refs.bib"))
    tracked = repo.git.ls_files("paper").splitlines()
    assert "paper/main.tex" in tracked
    assert "paper/paper.tex" not in tracked
    assert "paper/figures/x.png" not in tracked
    assert not repo.is_dirty(untracked_files=True)
    assert origin.head.commit.hexsha == repo.head.commit.hexsha
    # The feeder files outside the folder are untouched
    assert os.path.isfile(os.path.join(wdir, "figures", "x.png"))
    with open(os.path.join(wdir, "calkit.yaml")) as f:
        ck = ryaml.load(f)
    stages = ck["pipeline"]["stages"]
    assert "figs-to-paper" in stages
    assert "results-to-tex" in stages
    assert (
        stages["figs-to-paper"]
        == ck_info["pipeline"]["stages"]["figs-to-paper"]
    )
    # The old build stage was dropped, so the default name is free again
    build = stages["build-paper"]
    assert build["kind"] == "latex"
    assert build["target_path"] == "paper/main.tex"
    assert build["environment"] == "tex"
    assert {"from_stage_outputs": "figs-to-paper"} in build["inputs"]
    assert {"from_stage_outputs": "results-to-tex"} in build["inputs"]
    plain_inputs = [i for i in build["inputs"] if isinstance(i, str)]
    assert plain_inputs == ["paper/refs.bib"]
    assert [p["path"] for p in ck["publications"]] == ["paper/main.pdf"]
    assert ck["publications"][0]["stage"] == "build-paper"
    # The old reference isn't in the Overleaf project, so it's gone
    assert ck["references"] == []
    assert ck["showcase"] == [{"publication": "paper/main.pdf"}]
    assert "overleaf_sync" not in ck
    assert "tex" in ck["environments"]
    # The compiled pipeline feeds the paper from the kept stages
    with open(os.path.join(wdir, "dvc.yaml")) as f:
        dvc_deps = ryaml.load(f)["stages"]["build-paper"]["deps"]
    assert "paper/figures" in dvc_deps
    assert "paper/results.tex" in dvc_deps
    assert "paper/refs.bib" in dvc_deps


def test_get_project_publication_components(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"x" * 32
    hand_png = b"\x89PNG\r\n\x1a\n" + b"h" * 32
    ck_info: dict[str, Any] = {
        "name": "p",
        "pipeline": {
            "stages": {
                "figs-to-paper": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-file",
                            "src": "figures/gen.png",
                            "dest": "paper/figures/gen.png",
                        },
                        {
                            "kind": "dir-to-dir-merge",
                            "src": "figures/sub",
                            "dest": "paper/figures/sub",
                        },
                    ],
                },
                "results-to-tex": {
                    "kind": "json-to-latex",
                    "inputs": ["results/summary.json"],
                    "outputs": ["paper/results.tex"],
                },
                "build-paper": {
                    "kind": "latex",
                    "target_path": "paper/paper.tex",
                    "environment": "tex",
                    # Read from outside the folder: a directory to walk,
                    # a single file, and another stage's outputs (which
                    # are in the folder, so already covered)
                    "inputs": [
                        "data/tables",
                        "data/table.csv",
                        {"from_stage_outputs": "figs-to-paper"},
                    ],
                    "outputs": ["paper/paper.pdf"],
                },
            }
        },
        "figures": [
            {"path": "figures/x.png", "title": "X"},
            {"path": "figures/gen.png", "title": "Gen"},
        ],
        "datasets": [
            {
                "path": "data/table.csv",
                "imported_from": {"url": "https://example.org/table.csv"},
            }
        ],
        "misc": [
            {
                "path": "paper/photo.jpg",
                "created_by": [{"email": "a@example.com"}],
            },
            # Exported, so a person can't be its origin
            {
                "path": "paper/figures/hand.png",
                "created_by": [{"email": "a@example.com"}],
            },
            {
                "path": "paper/logo.png",
                "imported_from": {"url": "https://example.org/logo.png"},
            },
        ],
        "publications": [
            {
                "path": "paper/paper.pdf",
                "title": "Paper",
                "kind": "journal-article",
                "stage": "build-paper",
            }
        ],
    }
    files = {
        "figures/x.png": png,
        "figures/gen.png": b"gen",
        "figures/sub/a.png": b"a",
        "results/summary.json": b"{}",
        "data/table.csv": b"a,b\n",
        "data/tables/t1.csv": b"1,2\n",
        "paper/paper.tex": b"\\documentclass{article}\n",
        "paper/refs.bib": b"@article{x}\n",
        # A copy of a figure made without a map-paths stage
        "paper/figures/x.png": png,
        "paper/figures/hand.png": hand_png,
        "paper/figures/gen.png": b"gen",
        "paper/figures/sub/a.png": b"a",
        "paper/results.tex": b"\\newcommand{\\r}{1}\n",
        "paper/photo.jpg": b"jpg",
        "paper/logo.png": b"logo",
        "paper/paper.pdf": b"%PDF",
        "paper/paper.aux": b"aux",
        "paper/main.synctex.gz": b"gz",
        "paper/.gitignore": b"*.aux\n",
        "paper/.hidden/secret.txt": b"s",
    }
    repo, _ = _make_repo(tmp_path, files, ck_info)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
    ):
        resp = client.get(
            f"{URL}/components",
            params={"path": "paper/paper.pdf"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["folder"] == "paper"
        by_path = {item["path"]: item for item in body["items"]}
        assert sorted(by_path) == [
            "data/table.csv",
            "data/tables/t1.csv",
            "paper/figures/gen.png",
            "paper/figures/hand.png",
            "paper/figures/sub/a.png",
            "paper/figures/x.png",
            "paper/logo.png",
            "paper/paper.tex",
            "paper/photo.jpg",
            "paper/refs.bib",
            "paper/results.tex",
        ]
        assert by_path["paper/figures/gen.png"] == {
            "path": "paper/figures/gen.png",
            "kind": "produced",
            "via": "folder",
            "stage": "figs-to-paper",
            "stage_kind": "map-paths",
            "source": None,
            "matching_figure": None,
            "size": 3,
        }
        assert by_path["paper/figures/sub/a.png"]["kind"] == "produced"
        assert by_path["paper/figures/sub/a.png"]["stage"] == "figs-to-paper"
        assert by_path["paper/results.tex"]["kind"] == "produced"
        assert by_path["paper/results.tex"]["stage"] == "results-to-tex"
        assert by_path["paper/results.tex"]["stage_kind"] == "json-to-latex"
        # The build stage's inputs from outside the folder are components
        # too, classified the same way
        assert by_path["data/table.csv"]["via"] == "input"
        assert by_path["data/table.csv"]["kind"] == "imported"
        assert by_path["data/tables/t1.csv"]["via"] == "input"
        assert by_path["data/tables/t1.csv"]["kind"] == "unknown"
        assert all(
            item["via"] == "folder"
            for p, item in by_path.items()
            if p.startswith("paper/")
        )
        assert by_path["paper/photo.jpg"]["kind"] == "attested"
        assert by_path["paper/logo.png"]["kind"] == "imported"
        for authored in ["paper/paper.tex", "paper/refs.bib"]:
            assert by_path[authored]["kind"] == "authored"
            assert by_path[authored]["source"] == "git"
        assert by_path["paper/figures/x.png"]["kind"] == "unknown"
        assert (
            by_path["paper/figures/x.png"]["matching_figure"]
            == "figures/x.png"
        )
        assert by_path["paper/figures/x.png"]["size"] == len(png)
        assert by_path["paper/figures/hand.png"]["kind"] == "unknown"
        assert by_path["paper/figures/hand.png"]["matching_figure"] is None
        assert body["n_unknown"] == 3
        # A folder synced with Overleaf is where its sources are edited
        ck_info["overleaf_sync"] = {
            "paper": {"url": "https://www.overleaf.com/project/abc123"}
        }
        with open(os.path.join(repo.working_dir, "calkit.yaml"), "w") as f:
            ryaml.dump(ck_info, f)
        resp = client.get(
            f"{URL}/components",
            params={"path": "paper/paper.pdf"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        by_path = {item["path"]: item for item in resp.json()["items"]}
        assert by_path["paper/paper.tex"]["source"] == "overleaf"
        assert by_path["paper/figures/x.png"]["source"] is None
        # What calkit.sty's commands include is listed where it comes from,
        # rather than as Calkit's copies beside the document
        wdir = repo.working_dir
        with open(os.path.join(wdir, "paper", "paper.tex"), "w") as f:
            f.write(
                "\\documentclass{article}\n\\usepackage{calkit}\n"
                "\\ckvalue{results/summary.json}{n}\n\\ckfigure{figures/gen}\n"
                "\\ckfigure{data/table.csv}\n"
            )
        os.makedirs(os.path.join(wdir, "paper", "_calkit", "figures"))
        for rel in [
            "calkit.sty",
            "_calkit/values.tex",
            "_calkit/README.md",
            "_calkit/figures/gen.png",
        ]:
            with open(os.path.join(wdir, "paper", rel), "w") as f:
                f.write("Written by Calkit")
        resp = client.get(
            f"{URL}/components",
            params={"path": "paper/paper.pdf"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        by_path = {item["path"]: item for item in resp.json()["items"]}
        assert not any(
            p == "paper/calkit.sty" or p.startswith("paper/_calkit/")
            for p in by_path
        )
        assert by_path["results/summary.json"]["via"] == "included"
        assert by_path["figures/gen.png"]["via"] == "included"
        # One that's already an input is listed once
        assert by_path["data/table.csv"]["via"] == "input"
        # What Calkit writes for other formats, and the files a page's build
        # puts beside it, aren't listed, and code written by hand is authored
        for rel in [
            "_extensions/calkit/calkit.lua",
            "sub/_extensions/calkit/_extension.yml",
            "calkit.typ",
            "_plugins/calkit.mjs",
            "paper_files/libs/quarto.js",
            "filter.lua",
            "_quarto.yml",
        ]:
            os.makedirs(
                os.path.dirname(os.path.join(wdir, "paper", rel)),
                exist_ok=True,
            )
            with open(os.path.join(wdir, "paper", rel), "w") as f:
                f.write("x")
        resp = client.get(
            f"{URL}/components",
            params={"path": "paper/paper.pdf"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        by_path = {item["path"]: item for item in resp.json()["items"]}
        assert not any(
            "_extensions/calkit/" in p
            or p.endswith(("calkit.typ", "calkit.mjs"))
            or p.startswith("paper/paper_files/")
            for p in by_path
        )
        for authored in ["paper/filter.lua", "paper/_quarto.yml"]:
            assert by_path[authored]["kind"] == "authored", authored
        # A path leaving the project is refused
        resp = client.get(
            f"{URL}/components",
            params={"path": "../paper.pdf"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 400, resp.text


def test_post_project_overleaf_publication_creates_tex_env(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    repo, _ = _make_repo(tmp_path, {"README.md": b"Hi\n"}, {"name": "p"})
    wdir = str(repo.working_dir)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    zip_data = _zip_bytes(
        {
            "main.tex": (
                b"\\documentclass{article}\n\\title{A paper}\n"
                b"\\begin{document}\\maketitle\\end{document}\n"
            ),
        }
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
    ):
        for path in ["paper", "talk"]:
            resp = client.post(
                f"{URL}/overleaf",
                data={"path": path, "kind": "journal-article"},
                files={"file": ("paper.zip", zip_data, "application/zip")},
                headers=normal_user_token_headers,
            )
            assert resp.status_code == 200, resp.text
    with open(os.path.join(wdir, "calkit.yaml")) as f:
        ck = ryaml.load(f)
    # Built with TeX Live, and found again by the second import rather than
    # duplicated
    assert ck["environments"] == {
        "tex": dict(calkit.environments.texlive.DEFAULT_ENVIRONMENT)
    }
    stages = ck["pipeline"]["stages"]
    assert {s["environment"] for s in stages.values()} == {"tex"}


def test_get_project_publications_latex_diffs(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    ck_info: dict[str, Any] = {
        "name": "p",
        "pipeline": {
            "stages": {
                "build-paper": {
                    "kind": "latex",
                    "target_path": "paper/main.tex",
                    "environment": "tex",
                    "diffs": ["v1", ["v1", "v2"]],
                },
                # Found by its PDF, relative to its working directory
                "build-notes": {
                    "kind": "latex",
                    "target_path": "notes.tex",
                    "output_dir": "build",
                    "wdir": "notes",
                    "environment": "tex",
                    "diffs": ["v1"],
                },
                "build-other": {
                    "kind": "latex",
                    "target_path": "other/main.tex",
                    "environment": "tex",
                },
            }
        },
        "publications": [
            {
                "path": "paper/main.pdf",
                "title": "Paper",
                "stage": "build-paper",
            },
            {"path": "notes/build/notes.pdf", "title": "Notes"},
            {"path": "other/main.pdf", "title": "Other"},
        ],
    }
    files = {
        "paper/main.tex": b"\\documentclass{article}\n",
        "paper/main.pdf": b"%PDF paper",
        ".calkit/latex-diffs/v1/paper/main.pdf": b"%PDF diff",
        "notes/notes.tex": b"\\documentclass{article}\n",
        "other/main.tex": b"\\documentclass{article}\n",
    }
    repo, _ = _make_repo(tmp_path, files, ck_info)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
        file_locks=[],
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
    ):
        resp = client.get(URL, headers=normal_user_token_headers)
    assert resp.status_code == 200, resp.text
    pubs = {pub["path"]: pub for pub in resp.json()}
    paper_diffs = pubs["paper/main.pdf"]["latex_diffs"]
    assert [(d["from_ref"], d["to_ref"]) for d in paper_diffs] == [
        ("v1", "HEAD"),
        ("v1", "v2"),
    ]
    assert paper_diffs[0]["path"] == ".calkit/latex-diffs/v1/paper/main.pdf"
    assert paper_diffs[0]["stage"] == "build-paper-diff-v1"
    assert paper_diffs[0]["storage"] == "git"
    assert paper_diffs[0]["content"] is not None
    # Not built yet, but still listed
    assert (
        paper_diffs[1]["path"] == ".calkit/latex-diffs/v1..v2/paper/main.pdf"
    )
    assert paper_diffs[1]["stage"] == "build-paper-diff-v1-v2"
    assert paper_diffs[1]["content"] is None
    assert paper_diffs[1]["url"] is None
    notes_diffs = pubs["notes/build/notes.pdf"]["latex_diffs"]
    assert [d["path"] for d in notes_diffs] == [
        "notes/.calkit/latex-diffs/v1/notes.pdf"
    ]
    assert notes_diffs[0]["stage"] == "build-notes-diff-v1"
    assert pubs["other/main.pdf"]["latex_diffs"] == []


def test_post_project_latex_components(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    main_tex = (
        "\\documentclass{article}\n\\usepackage{calkit}\n"
        "\\begin{document}\n\\input{sections/results}\n"
        "\\ckfigure{figures/plot}\n\\ckfigure{figures/stored.png}\n"
        "\\ckfigure{figures/missing.png}\n\\end{document}\n"
    )
    files = {
        "results/m.json": b'{"x": 1.5, "y": 2}',
        "figures/plot.png": b"png",
        "paper/main.tex": main_tex.encode(),
        "paper/sections/results.tex": b"\\ckvalue[.1f]{results/m.json}{x}\n",
    }
    repo, _ = _make_repo(tmp_path, files, {"name": "p"})
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    # A figure stored with DVC, which the caller fetches like any other
    dvc_outs = {"figures/stored.png": {"md5": "a" * 32, "size": 3}}
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
        patch(
            "app.api.routes.projects.core.app.projects.dvc_outputs_from_tree",
            return_value=dvc_outs,
        ),
    ):

        def post(sources: dict[str, str] | None = None) -> dict[str, Any]:
            resp = client.post(
                "/projects/o/p/latex-components",
                json={"path": "paper/main.tex", "sources": sources or {}},
                headers=normal_user_token_headers,
            )
            assert resp.status_code == 200, resp.text
            return resp.json()

        # What calkit latex build would write beside the document, with
        # values read here and copies named for the caller to fetch
        body = post()
        assert body["loads_calkit"]
        assert "Calkit project components" in body["style"]
        assert "\\cksetvalue{results/m.json}{x}{n}{1.5}" in body["values"]
        assert "\\cksetfile{figures/plot}{figures/plot.png}" in body["values"]
        # Components link back to the project here
        assert "/o/p}" in body["values"]
        assert "\\cklinkbase{" in body["values"]
        assert body["copies"] == ["figures/plot.png", "figures/stored.png"]
        assert body["problems"] == [
            "figures/missing.png is not in the project yet"
        ]
        # The editor's unsaved text is read instead of what's committed
        body = post(
            {"paper/sections/results.tex": "\\ckvalue{results/m.json}{y}\n"}
        )
        assert "{results/m.json}{y}{n}{2}" in body["values"]
        assert "{results/m.json}{x}" not in body["values"]
        assert body["fragments"] == {}
        # A fragment of a file comes as its text, with the values it uses,
        # as the editor has it if that's where it is
        body = post(
            {
                "paper/main.tex": main_tex.replace(
                    "\\input{sections/results}",
                    "\\ckinclude[fragment=x]{paper/sections/results}",
                ),
                "paper/sections/results.tex": (
                    "\\begin{ckfragment}{x}\n"
                    "Is \\ckvalue{results/m.json}{y}.\n"
                    "\\end{ckfragment}\n"
                ),
            }
        )
        assert body["fragments"] == {
            "fragments/paper/sections/results.tex/x.tex": (
                "Is \\ckvalue{results/m.json}{y}.\n"
            )
        }
        assert "{results/m.json}{y}{n}{2}" in body["values"]
        assert "paper/sections/results.tex" not in body["copies"]
        # And a document that doesn't load calkit.sty needs nothing
        body = post({"paper/main.tex": "\\documentclass{article}\n"})
        assert body == {
            "loads_calkit": False,
            "style": None,
            "values": None,
            "copies": [],
            "fragments": {},
            "problems": [],
        }


def test_post_project_quarto_components(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    report = (
        "---\ntitle: R\n---\n\n"
        "Fit {{< ckvalue results/m.json x .1f >}}.\n\n"
        '::: {#fig-plot .ckfigure src="figures/plot.png"}\nPlot\n:::\n\n'
        '::: {#fig-stored .ckfigure src="figures/stored.png"}\nStored\n:::\n'
    )
    files = {
        "results/m.json": b'{"x": 1.5}',
        "figures/plot.png": b"png",
        "site/_quarto.yml": b"project:\n  type: default\n",
        "site/report.qmd": report.encode(),
        "site/nb/fit.ipynb": b"{}",
        "site/nb/fit.html": b"<html></html>",
        "site/report.html": b"<html></html>",
    }
    ck_info = {
        "name": "p",
        "results": [{"name": "fit", "path": "results/m.json"}],
        "references": [
            {
                "path": "refs.bib",
                "values": {"liu2025": {"sigma": {"value": 0.25}}},
            }
        ],
    }
    repo, _ = _make_repo(tmp_path, files, ck_info)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    dvc_outs = {"figures/stored.png": {"md5": "a" * 32, "size": 3}}
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
        patch(
            "app.api.routes.projects.core.app.projects.dvc_outputs_from_tree",
            return_value=dvc_outs,
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_storage_locations_for_project",
            return_value=[],
        ),
    ):

        def post(sources: dict[str, str] | None = None) -> dict[str, Any]:
            resp = client.post(
                "/projects/o/p/quarto-components",
                json={"path": "site/report.qmd", "sources": sources or {}},
                headers=normal_user_token_headers,
            )
            assert resp.status_code == 200, resp.text
            return resp.json()

        # The extension goes in the document's Quarto project, and what its
        # values and components read is named for the caller to fetch,
        # including a figure stored with DVC
        body = post()
        assert sorted(body["extension"]) == [
            "site/_extensions/calkit/_extension.yml",
            "site/_extensions/calkit/calkit.lua",
            "site/_extensions/calkit/provenance.js",
            "site/_extensions/calkit/provenance.lua",
        ]
        assert body["files"] == [
            "calkit.yaml",
            "results/m.json",
            "figures/plot.png",
            "figures/stored.png",
        ]
        assert body["problems"] == []
        assert (
            body["provenance_path"]
            == ".calkit/local/provenance/site/report.qmd.json"
        )
        assert set(body["provenance"]["components"]) == {
            "figures/plot.png",
            "figures/stored.png",
        }
        assert "results/m.json:x" in body["provenance"]["values"]
        # The editor's unsaved text is read instead, and counted as the
        # document, so it doesn't show as changed
        text = "{{< ckvalue results/missing.json y >}}\n"
        body = post({"site/report.qmd": text})
        assert body["files"] == ["calkit.yaml"]
        assert body["problems"] == [
            "results/missing.json is not in the project yet"
        ]
        assert (
            body["provenance"]["source_sha1"]
            == hashlib.sha1(text.encode()).hexdigest()
        )
        # Values read through a declared result name, and quoted from a
        # reference, written as the CLI would before rendering
        text = "{{< ckvalue fit x >}} and {{< ckrefval liu2025 sigma >}}.\n"
        body = post({"site/report.qmd": text})
        assert body["problems"] == []
        quoted = (
            ".calkit/local/file-parts/calkit.yaml/reference-values/"
            "liu2025.json"
        )
        assert json.loads(body["extension"][quoted]) == {"sigma": 0.25}
        assert body["files"] == ["calkit.yaml", "results/m.json"]
        # Notebooks it embeds outputs from, relative to it or, with a slash
        # first, to its Quarto project
        text = (
            "{{< embed nb/fit.ipynb#fig-a >}}\n\n"
            "{{< embed /nb/fit.ipynb#fig-b >}}\n\n"
            "{{< embed gone.ipynb#fig-c >}}\n"
        )
        body = post({"site/report.qmd": text})
        assert body["files"] == [
            "calkit.yaml",
            "site/nb/fit.ipynb",
            "site/nb/fit.html",
        ]
        assert body["problems"] == [
            "site/gone.ipynb is not in the project yet"
        ]
        # A document showing nothing from the project needs only the
        # extension
        body = post({"site/report.qmd": "Just text.\n"})
        assert body["provenance"] is None
        assert body["files"] == ["calkit.yaml"]
        # Code cells get the page it was rendered to, for their outputs
        body = post({"site/report.qmd": "```{r}\nplot(1)\n```\n"})
        assert body["files"] == ["calkit.yaml", "site/report.html"]


def test_post_project_typst_components(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    paper = (
        '#import "calkit.typ": *\n'
        '#include "intro.typ"\n'
        'Fit #ckvalue("fit", "x", format: ".1f").\n'
        '#ckfigure("figures/plot.png") <fig-plot>\n'
        '#ckfigure("figures/stored.png") <fig-stored>\n'
    )
    files = {
        "results/m.json": b'{"x": 1.5}',
        "figures/plot.png": b"png",
        "paper/paper.typ": paper.encode(),
        "paper/intro.typ": b'#cktable("results/fits.csv")\n',
        "results/fits.csv": b"a,b\n1,2\n",
        "paper/nest.typ": b'#include "parts/deep.typ"\n',
        "paper/parts/deep.typ": b'#ckfigure("figures/plot.png")\n',
    }
    ck_info = {
        "name": "p",
        "results": [{"name": "fit", "path": "results/m.json"}],
        "references": [
            {
                "path": "refs.bib",
                "values": {"liu2025": {"sigma": {"value": 0.25}}},
            }
        ],
    }
    repo, _ = _make_repo(tmp_path, files, ck_info)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    dvc_outs = {"figures/stored.png": {"md5": "a" * 32, "size": 3}}
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
        patch(
            "app.api.routes.projects.core.app.projects.dvc_outputs_from_tree",
            return_value=dvc_outs,
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_storage_locations_for_project",
            return_value=[],
        ),
    ):

        def post(
            sources: dict[str, str] | None = None,
            path: str = "paper/paper.typ",
            status: int = 200,
        ) -> dict[str, Any]:
            resp = client.post(
                "/projects/o/p/typst-components",
                json={"path": path, "sources": sources or {}},
                headers=normal_user_token_headers,
            )
            assert resp.status_code == status, resp.text
            return resp.json()

        # Calkit's library goes beside the document, and what it and the
        # files it includes read is named for the caller to fetch,
        # including a figure stored with DVC
        body = post()
        assert list(body["written"]) == ["paper/calkit.typ"]
        assert body["written"]["paper/calkit.typ"].startswith(
            "// Written by Calkit"
        )
        assert body["files"] == [
            "calkit.yaml",
            "paper/intro.typ",
            "results/m.json",
            "figures/plot.png",
            "figures/stored.png",
            "results/fits.csv",
        ]
        assert body["problems"] == []
        assert set(body["provenance"]["components"]) == {
            "figures/plot.png",
            "figures/stored.png",
            "results/fits.csv",
        }
        assert "results/m.json:x" in body["provenance"]["values"]
        # The editor's unsaved text is read instead, with values quoted
        # from references written as the pipeline would
        text = (
            '#ckvalue("results/missing.json", "y")\n'
            '#ckrefval("liu2025", "sigma")\n'
        )
        body = post({"paper/paper.typ": text})
        quoted = (
            ".calkit/local/file-parts/calkit.yaml/reference-values/"
            "liu2025.json"
        )
        assert json.loads(body["written"][quoted]) == {"sigma": 0.25}
        assert body["files"] == ["calkit.yaml"]
        assert body["missing"] == ["results/missing.json"]
        assert body["problems"] == [
            "results/missing.json is not in the project yet"
        ]
        # Files included by those it includes are read from the project,
        # or the editor's unsaved text, not the server's folder
        body = post({"paper/paper.typ": '#include "nest.typ"\n'})
        assert body["files"] == [
            "calkit.yaml",
            "paper/nest.typ",
            "paper/parts/deep.typ",
            "figures/plot.png",
        ]
        body = post(
            {
                "paper/paper.typ": '#include "a.typ"\n',
                "paper/a.typ": '#include "b.typ"\n',
                "paper/b.typ": '#ckfigure("figures/plot.png")\n',
            }
        )
        assert body["files"] == ["calkit.yaml", "figures/plot.png"]
        assert set(body["provenance"]["components"]) == {"figures/plot.png"}
        # The library goes wherever a file imports it from, too
        body = post(
            {
                "paper/paper.typ": '#import "/calkit.typ": *\n'
                '#include "parts/x.typ"\n',
                "paper/parts/x.typ": '#import "calkit.typ": *\n',
            }
        )
        assert sorted(body["written"]) == [
            "calkit.typ",
            "paper/calkit.typ",
            "paper/parts/calkit.typ",
        ]
        # A document showing nothing from the project needs only the
        # library
        body = post({"paper/paper.typ": "Just text.\n"})
        assert body["provenance"] is None
        assert body["files"] == ["calkit.yaml"]
        post(path="paper/paper.md", status=422)
        # A path named many times is listed once, and more unsaved text
        # than an editor sends is refused
        body = post({"paper/paper.typ": '#ckfigure("figures/x.png")\n' * 50})
        assert body["missing"] == ["figures/x.png"]
        assert len(body["problems"]) == 1
        post({f"paper/{i}.typ": "" for i in range(201)}, status=422)
        post({"paper/paper.typ": "x" * 8_000_001}, status=422)


def test_post_project_myst_components(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    paper = (
        "# Paper\n\n"
        "Fit {ckvalue}`results/m.json x .1f`, "
        "and {ckvalue}`results/m.json nope`.\n\n"
        ":::{ckfigure} figures/plot.png\n:label: fig-plot\nPlot\n:::\n"
    )
    files = {
        "results/m.json": b'{"x": 1.5}',
        "figures/plot.png": b"png",
        "paper/myst.yml": b"version: 1\nproject:\n  title: P\n",
        "paper/index.md": paper.encode(),
        "results/broken.yaml": b"a: [1, 2\n",
    }
    ck_info = {
        "name": "p",
        "results": [{"name": "fit", "path": "results/m.json"}],
        "references": [
            {
                "path": "refs.bib",
                "values": {"liu2025": {"sigma": {"value": 0.25}}},
            }
        ],
    }
    repo, _ = _make_repo(tmp_path, files, ck_info)
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
        patch(
            "app.api.routes.projects.core.app.projects.dvc_outputs_from_tree",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_storage_locations_for_project",
            return_value=[],
        ),
    ):

        def post(path: str, sources: dict[str, str] | None = None) -> Any:
            return client.post(
                "/projects/o/p/myst-components",
                json={"path": path, "sources": sources or {}},
                headers=normal_user_token_headers,
            )

        # The plugin goes beside myst.yml, values are formatted here, one
        # that can't be is a problem rather than a failure, and what the
        # plugin reads is named for the caller to fetch
        resp = post("paper/index.md")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert sorted(body["plugin"]) == [
            "paper/_plugins/calkit.css",
            "paper/_plugins/calkit.mjs",
        ]
        assert body["files"] == [
            "calkit.yaml",
            "results/m.json",
            "figures/plot.png",
        ]
        assert body["problems"] == [
            "paper/index.md:3: 'results/m.json' has no key 'nope'"
        ]
        roles = body["provenance"]["roles"]["ckvalue"]
        assert roles["results/m.json x .1f"]["text"] == "1.5"
        assert "results/m.json nope" not in roles
        assert set(body["provenance"]["components"]) == {"figures/plot.png"}
        # Values read through a declared result name, and quoted from a
        # reference, which the CLI writes before building
        text = "{ckvalue}`fit x` and {ckrefval}`liu2025 sigma`.\n"
        body = post("paper/index.md", {"paper/index.md": text}).json()
        assert body["problems"] == []
        roles = body["provenance"]["roles"]
        assert roles["ckvalue"]["fit x"]["text"] == "1.5"
        assert roles["ckrefval"]["liu2025 sigma"]["text"] == "0.25"
        # The editor's unsaved text is read instead
        body = post(
            "paper/index.md", {"paper/index.md": "Just text.\n"}
        ).json()
        assert body["provenance"] is None
        assert body["files"] == ["calkit.yaml"]
        # A results file that doesn't parse, or provenance that can't be
        # worked out, is a problem rather than a failure
        text = "{ckvalue}`results/broken.yaml a`\n"
        resp = post("paper/index.md", {"paper/index.md": text})
        assert resp.status_code == 200, resp.text
        (problem,) = resp.json()["problems"]
        assert problem.startswith("paper/index.md:1: ")
        with patch(
            "app.api.routes.projects.core.calkit.quarto."
            "get_provenance_records",
            side_effect=ValueError("bad"),
        ):
            resp = post("paper/index.md")
        assert resp.status_code == 200, resp.text
        assert resp.json()["provenance"] is None
        assert (
            "Can't tell where components came from: bad"
            in (resp.json()["problems"])
        )
        # Only Markdown, for now
        assert post("paper/nb.ipynb").status_code == 422


def test_post_project_components_odd_calkit_yaml(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    files = {
        "results/m.json": b'{"x": 1.5}',
        "figures/plot.png": b"png",
        "plot.py": b"print(1)\n",
        "site/report.qmd": (
            b"{{< ckvalue results/m.json x >}}\n\n"
            b'::: {.ckfigure src="figures/plot.png"}\nPlot\n:::\n'
        ),
        "paper/paper.typ": (
            b'#ckvalue("results/m.json", "x")\n#ckfigure("figures/plot.png")\n'
        ),
        "paper/index.md": (
            b"{ckvalue}`results/m.json x`\n\n:::{ckfigure} figures/plot.png\n"
            b":::\n"
        ),
    }
    stage = {"kind": "python-script", "script_path": "plot.py"}
    # Shapes calkit.yaml doesn't allow, which people write by hand
    shapes: list[dict[str, Any]] = [
        {"pipeline": ["plot"]},
        {"pipeline": {"stages": ["plot"]}},
        {"pipeline": {"stages": {"plot": stage | {"target_path": 5}}}},
        {"pipeline": {"stages": {"plot": stage | {"wdir": ["site"]}}}},
        {"results": 5},
        {"results": [{"name": ["fit"], "path": "results/m.json"}]},
        {"references": 5},
    ]
    for ck_info in shapes:
        repo, _ = _make_repo(tmp_path, files, {"name": "p"} | ck_info)
        fake_project = SimpleNamespace(
            former_locations=[],
            path=None,
            owner_account_name="o",
            address="p",
            name="p",
            id=uuid.uuid4(),
            owner_github_name="o",
            git_repo_url="https://github.com/o/p",
        )
        with (
            patch(
                "app.api.routes.projects.core.app.projects.get_project",
                return_value=fake_project,
            ),
            patch("app.api.routes.projects.core.get_repo", return_value=repo),
            patch(
                "app.api.routes.projects.core.app.projects."
                "dvc_outputs_from_tree",
                return_value={},
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "get_storage_locations_for_project",
                return_value=[],
            ),
        ):
            for kind, path in [
                ("quarto", "site/report.qmd"),
                ("typst", "paper/paper.typ"),
                ("myst", "paper/index.md"),
            ]:
                resp = client.post(
                    f"/projects/o/p/{kind}-components",
                    json={"path": path},
                    headers=normal_user_token_headers,
                )
                assert resp.status_code == 200, (ck_info, kind, resp.text)
                assert "figures/plot.png" in resp.json()["files"]


def test_post_project_components_in_repo_folder(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    lock = (
        "schema: '2.0'\nstages:\n  plot:\n    cmd: python plot.py\n"
        "    deps:\n    - path: plot.py\n      md5: " + "a" * 32 + "\n"
        "    outs:\n    - path: figures/plot.png\n      md5: "
        + "b" * 32
        + "\n"
    )
    files = {
        "sub/calkit.yaml": (
            b"name: sub\npipeline:\n  stages:\n    plot:\n"
            b"      kind: python-script\n      script_path: plot.py\n"
            b"      outputs: [figures/plot.png]\n"
        ),
        "sub/dvc.yaml": (
            b"stages:\n  plot:\n    cmd: python plot.py\n    deps: [plot.py]\n"
            b"    outs: [figures/plot.png]\n"
        ),
        "sub/dvc.lock": lock.encode(),
        "sub/plot.py": b"print(1)\n",
        "sub/figures/plot.png": b"png",
        "sub/paper/paper.typ": b'#ckfigure("figures/plot.png")\n',
    }
    repo, _ = _make_repo(tmp_path, files, {"name": "root"})
    fake_project = SimpleNamespace(
        former_locations=[],
        path="sub",
        owner_account_name="o",
        address="sub",
        name="sub",
        id=uuid.uuid4(),
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
        patch(
            "app.api.routes.projects.core.app.projects.dvc_outputs_from_tree",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_storage_locations_for_project",
            return_value=[],
        ),
    ):
        resp = client.post(
            "/projects/o/p/typst-components",
            json={"path": "paper/paper.typ"},
            headers=normal_user_token_headers,
        )
    assert resp.status_code == 200, resp.text
    # Paths are the project's, and links to files on GitHub are the repo's
    assert resp.json()["files"] == ["calkit.yaml", "figures/plot.png"]
    sha = repo.head.commit.hexsha
    provenance = json.dumps(resp.json()["provenance"])
    assert f"https://github.com/o/p/blob/{sha}/sub/plot.py" in provenance
