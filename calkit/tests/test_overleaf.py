"""Tests for the ``overleaf`` module."""

import json
import os
import shutil
import subprocess

import git
import pytest

import calkit


def _commit_all(repo: git.Repo, message: str) -> None:
    repo.git.add(["-A"])
    repo.git.commit(["-m", message])


def test_get_sync_status(tmp_dir):
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    os.makedirs(os.path.join("paper", "figures"))
    with open(os.path.join("paper", "main.tex"), "w") as f:
        f.write(
            "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
        )
    fig_path = os.path.join("paper", "figures", "fig.png")
    with open(fig_path, "wb") as fb:
        fb.write(b"figure version 1")
    ck_info = calkit.load_calkit_info()
    ck_info["figures"] = [
        {"path": "paper/figures/fig.png", "title": "A figure"}
    ]
    ck_info["overleaf_sync"] = {
        "paper": {"url": "https://www.overleaf.com/project/abc123"}
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    _commit_all(repo, "Add paper")
    # Stand up a repo to stand in for the Overleaf project, which starts out
    # with only the TeX file, so the figure has never been pushed
    overleaf_dir = tmp_dir / "overleaf"
    os.makedirs(overleaf_dir)
    overleaf_repo = git.Repo.init(path=overleaf_dir)
    with open(os.path.join(overleaf_dir, "main.tex"), "w") as f:
        f.write(
            "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
        )
    _commit_all(overleaf_repo, "Initial commit")
    sync_info = calkit.overleaf.get_sync_info()["paper"]
    assert sync_info["project_id"] == "abc123"
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert status["overleaf_project_id"] == "abc123"
    assert not status["in_sync"]
    assert status["commits_from_overleaf"] == 0
    pushes = {f["path"]: f for f in status["files_to_push"]}
    assert pushes["figures/fig.png"]["state"] == "new"
    assert pushes["figures/fig.png"]["figure"]
    assert pushes["figures/fig.png"]["project_path"] == "paper/figures/fig.png"
    # The TeX file matches on both sides, so it isn't pending a push, and
    # wouldn't be flagged as a figure regardless
    assert "main.tex" not in pushes
    # Calkit's own files don't, since the document doesn't load calkit.sty
    assert set(pushes) == {"figures/fig.png"}
    # Push by hand to represent a completed sync
    for rel in pushes:
        os.makedirs(os.path.dirname(overleaf_dir / rel), exist_ok=True)
        shutil.copy(os.path.join("paper", rel), overleaf_dir / rel)
    _commit_all(overleaf_repo, "Add figure")
    sync_info["last_sync_commit"] = overleaf_repo.head.commit.hexsha
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert status["in_sync"]
    assert status["files_to_push"] == []
    assert status["files_to_delete"] == []
    # Regenerating the figure locally leaves Overleaf out of date
    with open(fig_path, "wb") as fb:
        fb.write(b"figure version 2, which is longer")
    _commit_all(repo, "Update figure")
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert not status["in_sync"]
    pushes = {f["path"]: f for f in status["files_to_push"]}
    assert pushes["figures/fig.png"]["state"] == "modified"
    assert pushes["figures/fig.png"]["figure"]
    # A same-size edit still counts as modified, since sizes only serve to
    # skip reading files that obviously match
    with open(fig_path, "wb") as fb:
        fb.write(b"figure version 3, which is longer")
    _commit_all(repo, "Update figure again")
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert [f["path"] for f in status["files_to_push"]] == ["figures/fig.png"]
    # Edits made on Overleaf show up as commits waiting to come back
    with open(os.path.join(overleaf_dir, "main.tex"), "a") as f:
        f.write("\n% Edited in Overleaf\n")
    _commit_all(overleaf_repo, "Edit on Overleaf")
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert status["commits_from_overleaf"] == 1
    assert status["overleaf_commit"] == overleaf_repo.head.commit.hexsha
    assert status["project_commit"] == repo.head.commit.hexsha
    # A file removed from the project should be deleted from Overleaf
    os.remove(fig_path)
    ck_info = calkit.load_calkit_info()
    ck_info["figures"] = []
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    _commit_all(repo, "Remove figure")
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    deletes = [f["path"] for f in status["files_to_delete"]]
    assert deletes == ["figures/fig.png"]
    assert status["files_to_delete"][0]["figure"]


def test_sync_ck_components(tmp_dir):
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    os.makedirs("figures")
    with open(os.path.join("figures", "plot.png"), "wb") as fb:
        fb.write(b"png")
    os.makedirs("results")
    with open(os.path.join("results", "m.json"), "w") as f:
        f.write('{"x": 1.5}')
    # Linked to Overleaf before anything is included
    os.makedirs("paper")
    plain_tex = (
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
    )
    with open(os.path.join("paper", "main.tex"), "w") as f:
        f.write(plain_tex)
    ck_info = calkit.load_calkit_info()
    ck_info["overleaf_sync"] = {
        "paper": {"url": "https://www.overleaf.com/project/abc123"}
    }
    ck_info["environments"] = {"tex": {"kind": "docker", "image": "texlive"}}
    ck_info["pipeline"] = {
        "stages": {
            "build-paper": {
                "kind": "latex",
                "environment": "tex",
                "target_path": "paper/main.tex",
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    calkit.pipeline.to_dvc(write=True)
    _commit_all(repo, "Link paper")
    overleaf_dir = tmp_dir / "overleaf"
    os.makedirs(overleaf_dir)
    overleaf_repo = git.Repo.init(path=overleaf_dir)
    with open(os.path.join(overleaf_dir, "main.tex"), "w") as f:
        f.write(plain_tex)
    _commit_all(overleaf_repo, "Initial commit")
    sync_info = calkit.overleaf.get_sync_info()["paper"]
    sync_info["last_sync_commit"] = overleaf_repo.head.commit.hexsha

    def status() -> dict:
        return calkit.overleaf.get_sync_status(
            main_repo=repo,
            overleaf_repo=overleaf_repo,
            path_in_project="paper",
            sync_info_for_path=sync_info,
        )

    def sync() -> dict:
        res = calkit.overleaf.sync(
            main_repo=repo,
            overleaf_repo=overleaf_repo,
            path_in_project="paper",
            sync_info_for_path=sync_info,
            push=lambda _: None,
        )
        sync_info.update(calkit.overleaf.get_sync_info()["paper"])
        return res

    def on_overleaf() -> set[str]:
        return set(calkit.git.ls_files(overleaf_repo))

    # Nothing of Calkit's goes to Overleaf for a document that doesn't load
    # calkit.sty
    assert status()["files_to_push"] == []
    sync()
    assert not os.path.exists(os.path.join("paper", "calkit.sty"))
    assert on_overleaf() == {"main.tex"}
    # Loading it and including something on Overleaf brings both in after
    # one sync
    main_tex = (
        "\\documentclass{article}\n\\usepackage{calkit}\n"
        "\\begin{document}\n\\ckfigure{figures/plot.png}\n"
        "\\ckvalue{results/m.json}{x}\n\\end{document}\n"
    )
    with open(os.path.join(overleaf_dir, "main.tex"), "w") as f:
        f.write(main_tex)
    _commit_all(overleaf_repo, "Update on Overleaf.")
    assert sync()["component_problems"] == []
    assert {
        "calkit.sty",
        "_calkit/README.md",
        "_calkit/values.tex",
        "_calkit/figures/plot.png",
    } <= on_overleaf()
    with open(overleaf_dir / "_calkit" / "values.tex") as f:
        assert "{1.5}" in f.read()
    assert status()["in_sync"]
    # The paper's stage reads what it now shows, committed with the sync
    with open("dvc.yaml") as f:
        deps = calkit.ryaml.load(f)["stages"]["build-paper"]["deps"]
    assert {"figures/plot.png", "results/m.json"} <= set(deps)
    assert not repo.git.status("--porcelain", "--", "dvc.yaml")
    # What Calkit writes is pushed, but kept out of the project's Git
    assert "paper/calkit.sty" not in calkit.git.ls_files(repo)
    assert repo.ignored("paper/calkit.sty")
    assert repo.ignored("paper/_calkit/values.tex")
    # Edits made on Overleaf to what Calkit writes aren't pulled back, even
    # where nothing ignores them, as in a fresh clone on the hub
    shutil.rmtree(os.path.join("paper", "_calkit"))
    calkit.git.ensure_path_is_not_ignored(repo, "paper/calkit.sty")
    assert not repo.ignored("paper/calkit.sty")
    assert not repo.ignored("paper/_calkit/values.tex")
    paths = calkit.overleaf.OverleafSyncPaths(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert not {"calkit.sty", "_calkit/values.tex"} & set(
        paths.files_to_copy_from_overleaf
    )
    # A new result is waiting to be pushed
    with open(os.path.join("results", "m.json"), "w") as f:
        f.write('{"x": 2.5}')
    pushes = {f["path"] for f in status()["files_to_push"]}
    assert pushes == {"_calkit/values.tex"}
    # One still included but not here, e.g., stored with DVC and not pulled,
    # as on the hub, stays on Overleaf rather than being deleted
    os.rename(os.path.join("figures", "plot.png"), "plot.png.bak")
    assert status()["files_to_delete"] == []
    os.rename("plot.png.bak", os.path.join("figures", "plot.png"))
    # A figure no longer included is deleted from Overleaf
    with open(os.path.join("paper", "main.tex"), "w") as f:
        f.write(main_tex.replace("\\ckfigure{figures/plot.png}\n", ""))
    _commit_all(repo, "Drop figure")
    deletes = [f["path"] for f in status()["files_to_delete"]]
    assert deletes == ["_calkit/figures/plot.png"]
    # A release cited on Overleaf before it's made prints as missing, and
    # is cited by its entry in the references once it's recorded
    sync()
    with open(os.path.join(overleaf_dir, "main.tex")) as f:
        synced_tex = f.read()
    with open(os.path.join(overleaf_dir, "main.tex"), "w") as f:
        f.write(
            synced_tex.replace(
                "\\end{doc",
                "\\ckrelease\n\\bibliography{references}\n\\end{doc",
            )
        )
    _commit_all(overleaf_repo, "Update on Overleaf.")
    assert sync()["component_problems"] == [
        "The project has no release with a DOI to cite"
    ]
    with open(overleaf_dir / "_calkit" / "values.tex") as f:
        assert "cksetrelease" not in f.read()
    ck_info = calkit.load_calkit_info()
    ck_info["references"] = [{"path": "paper/references.bib"}]
    ck_info["releases"] = {
        "v1": {"kind": "project", "date": "2026-12-01", "doi": "10.0000/a"}
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open(os.path.join("paper", "references.bib"), "w") as f:
        f.write("@misc{Doe2026_1,\n  doi = {10.0000/a},\n}\n")
    _commit_all(repo, "Create new project release v1")
    pushes = {f["path"] for f in status()["files_to_push"]}
    assert pushes == {"_calkit/values.tex", "references.bib"}
    assert sync()["component_problems"] == []
    with open(overleaf_dir / "_calkit" / "values.tex") as f:
        assert "\\cksetrelease{}{Doe2026_1}\n" in f.read()
    assert status()["in_sync"]


def test_record_home(tmp_dir):
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tex = "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
    os.makedirs("paper")
    with open(os.path.join("paper", "main.tex"), "w") as f:
        f.write(tex)
    _commit_all(repo, "Add paper")
    overleaf_dir = tmp_dir / "overleaf"
    os.makedirs(overleaf_dir)
    overleaf_repo = git.Repo.init(path=overleaf_dir)
    with open(overleaf_dir / "main.tex", "w") as f:
        f.write(tex)
    _commit_all(overleaf_repo, "Initial commit")
    record_path = "_calkit/info.yaml"
    sync_info = {
        "project_id": "abc123",
        "last_sync_commit": overleaf_repo.head.commit.hexsha,
    }

    def sync(**info) -> dict:
        ck_info = calkit.load_calkit_info() | info
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)
        res = calkit.overleaf.sync(
            main_repo=repo,
            overleaf_repo=overleaf_repo,
            path_in_project="paper",
            sync_info_for_path=sync_info,
            push=lambda _: None,
        )
        sync_info.update(calkit.overleaf.get_sync_info()["paper"])
        return res

    # A project with no owner or web remote has no URL others could find
    sync()
    assert calkit.git.ls_files(overleaf_repo) == ["main.tex"]
    # A remote is recorded without its credentials, even if the document
    # uses nothing from the project
    repo.create_remote("origin", "https://x:secret@github.com/alice/wake.git")
    assert sync()["committed_overleaf"]
    repo_url = "https://github.com/alice/wake"
    assert calkit.overleaf.get_homes(overleaf_dir) == [
        {"git_repo_url": repo_url, "path": "paper"}
    ]
    # Naming the project adds its hub URL to the same entry
    assert sync(owner="alice", name="wake")["committed_overleaf"]
    home = {
        "project_url": "https://calkit.io/alice/wake",
        "git_repo_url": repo_url,
        "path": "paper",
    }
    assert calkit.overleaf.get_homes(overleaf_dir) == [home]
    assert record_path in calkit.git.ls_files(overleaf_repo)
    with open(overleaf_dir / record_path) as f:
        assert "secret" not in f.read()
    # It's only on Overleaf, and neither deleted nor written again
    assert not os.path.exists(os.path.join("paper", record_path))
    status = calkit.overleaf.get_sync_status(
        main_repo=repo,
        overleaf_repo=overleaf_repo,
        path_in_project="paper",
        sync_info_for_path=sync_info,
    )
    assert status["in_sync"], status
    assert not sync()["committed_overleaf"]
    # Another project's entry is kept, and this one's follows its hub
    other = {"project_url": "https://calkit.io/bob/spectra", "path": "tex"}
    with open(overleaf_dir / record_path, "w") as f:
        calkit.ryaml.dump({"homes": [other, home]}, f)
    _commit_all(overleaf_repo, "Sync with Calkit project")
    sync()
    assert calkit.overleaf.get_homes(overleaf_dir) == [other, home]
    sync(hub="https://hub.example.org")
    moved = home | {"project_url": "https://hub.example.org/alice/wake"}
    assert calkit.overleaf.get_homes(overleaf_dir) == [other, moved]
    # One folder for each project, so a moved paper's old one goes
    ck_info = calkit.load_calkit_info()
    calkit.overleaf.record_home(overleaf_dir, ck_info, "docs/paper", repo_url)
    moved["path"] = "docs/paper"
    assert calkit.overleaf.get_homes(overleaf_dir) == [other, moved]
    # A remote that isn't a web URL isn't recorded
    for url in [str(tmp_dir / "upstream"), "git@gitlab.com:alice/x.git"]:
        calkit.overleaf.record_home(overleaf_dir, {}, "paper", url)
        assert len(calkit.overleaf.get_homes(overleaf_dir)) == 2
    # Another clone's remote, e.g., SSH or a fork, doesn't replace the
    # recorded repo URL, but one declared in calkit.yaml does
    for url in ["git@gitlab.com:alice/wake.git", "https://github.com/b/wake"]:
        calkit.overleaf.record_home(overleaf_dir, ck_info, "docs/paper", url)
        assert calkit.overleaf.get_homes(overleaf_dir) == [other, moved]
    declared = "https://gitlab.com/alice/wake"
    ck_info["git_repo_url"] = declared
    calkit.overleaf.record_home(overleaf_dir, ck_info, "docs/paper")
    moved["git_repo_url"] = declared
    assert calkit.overleaf.get_homes(overleaf_dir) == [other, moved]
    # What this version doesn't know is kept, e.g., from a newer Calkit
    with open(overleaf_dir / record_path) as f:
        info = calkit.ryaml.load(f)
    info["version"] = 2
    info["homes"][1]["kind"] = "paper"
    info["homes"].append({"repo": "https://example.org/x"})
    with open(overleaf_dir / record_path, "w") as f:
        calkit.ryaml.dump(info, f)
    ck_info["name"] = "wake2"
    calkit.overleaf.record_home(overleaf_dir, ck_info, "docs/paper")
    with open(overleaf_dir / record_path) as f:
        info = calkit.ryaml.load(f)
    assert info["version"] == 2
    assert info["homes"][1:] == [
        moved
        | {
            "kind": "paper",
            "project_url": "https://hub.example.org/alice/wake2",
        },
        {"repo": "https://example.org/x"},
    ]
    # Something else written there reads as nothing
    for text in [
        "homes: [",
        "homes: alice/wake",
        "- a",
        "homes: [1, {}]",
        "homes:\n- project: calkit://calkit.io/alice/wake\n",
    ]:
        with open(overleaf_dir / record_path, "w") as f:
            f.write(text)
        assert calkit.overleaf.get_homes(overleaf_dir) == []


def test_write_sync_info_without_calkit_dir(tmp_dir):
    """A repo that has never used Calkit locally has no ``.calkit`` dir.

    That is the hub's normal case: it clones a project and imports an
    Overleaf document into it, so nothing has created the directory yet.
    """
    fpath = calkit.overleaf.write_sync_info(
        synced_path="paper",
        info={"project_id": "abc123"},
        wdir=os.getcwd(),
    )
    assert os.path.isfile(fpath)
    with open(fpath) as f:
        written = json.load(f)
    assert written["paper"]["project_id"] == "abc123"


def test_pull(tmp_dir):
    # Stand up a repo for the Overleaf project and clone it
    overleaf_dir = tmp_dir / "overleaf"
    overleaf_repo = git.Repo.init(overleaf_dir)
    (overleaf_dir / "main.tex").write_text("v1")
    _commit_all(overleaf_repo, "Initial commit")
    clone = git.Repo.clone_from(overleaf_dir, tmp_dir / "clone")
    clone_dir = tmp_dir / "clone"
    # Leave the clone diverged and dirty, like after a sync whose push failed,
    # with a conflicting edit made on Overleaf in the meantime
    (clone_dir / "main.tex").write_text("local")
    _commit_all(clone, "Sync with Calkit project")
    (clone_dir / "main.tex").write_text("uncommitted")
    (clone_dir / "leftover.tex").write_text("untracked")
    (clone_dir / ".gitignore").write_text("*.bib\n")
    (clone_dir / "refs.bib").write_text("ignored")
    (overleaf_dir / "main.tex").write_text("v2")
    _commit_all(overleaf_repo, "Edit on Overleaf")
    calkit.overleaf.pull(clone)
    assert clone.head.commit == overleaf_repo.head.commit
    assert (clone_dir / "main.tex").read_text() == "v2"
    assert not (clone_dir / "leftover.tex").exists()
    assert not (clone_dir / "refs.bib").exists()
    assert not clone.is_dirty(untracked_files=True)
    # A fetch failure should show Git's error, without the token, and only
    # give token advice for authentication failures
    clone.git.remote("set-url", "origin", f"file://{tmp_dir}/missing")
    with pytest.raises(RuntimeError) as e:
        calkit.overleaf.pull(clone)
    msg = str(e.value)
    assert "Failed to pull from Overleaf" in msg
    assert "missing" in msg
    assert "overleaf_token" not in msg
    clone.git.remote(
        "set-url", "origin", "https://git:secret@127.0.0.1:9/project"
    )
    with pytest.raises(RuntimeError) as e:
        calkit.overleaf.pull(clone)
    msg = str(e.value)
    assert "127.0.0.1" in msg
    assert "secret" not in msg
    # Overleaf rejecting the token should be told apart from other failures
    rejected = git.GitCommandError(
        ["git", "fetch"],
        128,
        stderr="fatal: Authentication failed for 'https://git.overleaf.com/x/'",
    )
    err = calkit.overleaf._git_error(rejected, "pull")
    assert isinstance(err, calkit.overleaf.AuthError)
    assert "expired" in str(err)
    assert not isinstance(
        calkit.overleaf._git_error(
            git.GitCommandError(["git", "fetch"], 128, stderr="nope"), "pull"
        ),
        calkit.overleaf.AuthError,
    )


def test_lock(tmp_dir):
    from filelock import FileLock, Timeout

    lock_path = calkit.overleaf.get_project_dir("abc123") + ".lock"
    # Another process can't take the lock while a sync holds it
    with calkit.overleaf.lock("abc123"):
        with pytest.raises(Timeout):
            FileLock(lock_path).acquire(timeout=0)
    # It's released afterwards, even if the sync fails
    with pytest.raises(RuntimeError):
        with calkit.overleaf.lock("abc123"):
            raise RuntimeError("Sync failed")
    other = FileLock(lock_path)
    other.acquire(timeout=0)
    other.release()


def test_sync_paths_under_folder():
    def get_paths(folder):
        sync = calkit.overleaf.OverleafSyncPaths(None, None, folder, {})  # type: ignore[arg-type]
        return sync._rel_under_folder(
            ["main.tex", "data/raw.csv", "paper/main.tex", "paper/figs/a.png"]
        )

    # A folder's files are named from inside it
    assert get_paths("paper") == {"main.tex", "figs/a.png"}
    # The project's own folder holds all of them, however it's written
    for root in (".", "./", ""):
        assert get_paths(root) == {
            "main.tex",
            "data/raw.csv",
            "paper/main.tex",
            "paper/figs/a.png",
        }


def test_web_client():
    import io
    import zipfile
    from types import SimpleNamespace

    def response(text="", status=200, url="https://www.overleaf.com/x", **kw):
        return SimpleNamespace(
            ok=status < 400,
            status_code=status,
            url=url,
            text=text,
            content=kw.get("content", text.encode()),
            iter_content=lambda _: [kw.get("content", text.encode())],
            close=lambda: None,
            json=lambda: kw.get("json"),
        )

    class Http:
        def __init__(self, responses):
            self.responses = responses
            self.requests = []

        def request(self, method, url, **kwargs):
            self.requests.append((method, url, kwargs))
            for (m, part), resp in self.responses.items():
                if m == method and part in url:
                    return resp() if callable(resp) else resp
            return response()

        def get(self, url, **kwargs):
            return self.request("GET", url, **kwargs)

        def post(self, url, **kwargs):
            return self.request("POST", url, **kwargs)

        def delete(self, url, **kwargs):
            return self.request("DELETE", url, **kwargs)

    client = calkit.overleaf.WebClient("overleaf_session2=abc ")
    assert client.http.cookies["overleaf_session2"] == "abc"
    # The CSRF token comes from the project dashboard
    page = '<meta name="ol-csrfToken" content="tok123">'
    client.http = Http({("GET", "/project"): response(page)})
    assert client.csrf_token == "tok123"
    # A session Overleaf doesn't accept is sent to the login page
    client = calkit.overleaf.WebClient("expired")
    client.http = Http(
        {("GET", "/project"): response(url="https://www.overleaf.com/login")}
    )
    with pytest.raises(calkit.overleaf.AuthError):
        client.csrf_token
    # A new project is created with the CSRF token, and named
    client = calkit.overleaf.WebClient("abc")
    client.http = Http(
        {
            ("POST", "/project/new"): response(json={"project_id": "p9"}),
            ("GET", "/project"): response(page),
        }
    )
    assert client.create_project("My paper") == "p9"
    method, url, kwargs = client.http.requests[-1]
    assert url == "https://www.overleaf.com/project/new"
    assert kwargs["json"]["projectName"] == "My paper"
    assert kwargs["headers"] == {"X-CSRF-Token": "tok123"}
    client.http.responses[("POST", "/project/new")] = response(json={})
    with pytest.raises(RuntimeError):
        client.create_project("My paper")
    # Downloads must actually be zip archives
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("main.tex", "Hi")
    client.http = Http(
        {("GET", "/download/zip"): response(content=buf.getvalue())}
    )
    assert client.download("p1") == buf.getvalue()
    with pytest.raises(TimeoutError):
        client.download("p1", timeout=-1)
    client.http = Http({("GET", "/download/zip"): response("<html>")})
    with pytest.raises(calkit.overleaf.AuthError):
        client.download("p1")
    # The file tree arrives over socket.io long polling, possibly after
    # other messages, framed together, including a heartbeat to answer
    root = {"_id": "root", "docs": [], "fileRefs": [], "folders": []}
    join = json.dumps(
        {
            "name": "joinProjectResponse",
            "args": [{"project": {"rootFolder": [root]}}],
        }
    )
    accepted = '5:::{"name":"connectionAccepted"}'
    frames = [
        "1::",
        f"�{len(accepted)}�{accepted}�3�2::",
        f"5:::{join}",
    ]
    client.http = Http(
        {
            ("GET", "/socket.io/1/xhr-polling/sid9"): lambda: response(
                frames.pop(0)
            ),
            ("GET", "/socket.io/1/"): response("sid9:60:60:xhr-polling"),
        }
    )
    assert client.get_root_folder("p1") == root
    sent = [
        (m, kw.get("data")) for m, _, kw in client.http.requests if m == "POST"
    ]
    assert sent == [("POST", "2::"), ("POST", "0::")]
    assert all(
        kw["params"]["projectId"] == "p1"
        for m, _, kw in client.http.requests
        if m == "GET"
    )
    rejected = '5:::{"name":"connectionRejected","args":["not authorized"]}'
    client.http = Http(
        {
            ("GET", "/socket.io/1/xhr-polling/"): response(rejected),
            ("GET", "/socket.io/1/"): response("sid9:60:60:xhr-polling"),
        }
    )
    with pytest.raises(calkit.overleaf.AuthError):
        client.get_root_folder("p1")
    # Uploads go to the root folder, with Overleaf creating any folders on
    # the way to the file
    client.csrf_token = "tok123"
    client.http = Http({("POST", "/upload"): response(json={"success": True})})
    client.upload("p1", "root", "figs/a.png", b"png")
    _, url, kw = client.http.requests[0]
    assert url.endswith("/project/p1/upload")
    assert kw["params"] == {"folder_id": "root"}
    assert kw["data"] == {"name": "a.png", "relativePath": "figs/a.png"}
    assert kw["files"]["qqfile"][1] == b"png"
    assert kw["headers"]["X-CSRF-Token"] == "tok123"
    client.upload("p1", "root", "main.tex", b"Hi")
    assert client.http.requests[1][2]["data"] == {"name": "main.tex"}
    client.http = Http(
        {
            ("POST", "/upload"): response(
                json={"success": False, "error": "invalid_filename"}
            )
        }
    )
    with pytest.raises(RuntimeError, match="invalid_filename"):
        client.upload("p1", "root", "bad", b"")
    # Entities are found by path for deleting
    tree = {
        "docs": [{"name": "main.tex", "_id": "d1"}],
        "fileRefs": [],
        "folders": [
            {
                "name": "figs",
                "docs": [],
                "fileRefs": [{"name": "a.png", "_id": "f1"}],
                "folders": [],
            }
        ],
    }
    assert calkit.overleaf._find_entity(tree, "main.tex") == ("doc", "d1")
    assert calkit.overleaf._find_entity(tree, "figs/a.png") == ("file", "f1")
    assert calkit.overleaf._find_entity(tree, "figs/b.png") is None
    assert calkit.overleaf._find_entity(tree, "other/a.png") is None


def test_pull_mirror(tmp_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import zipfile

    files = {"main.tex": "Hi\n", "figs/a.png": "png"}

    class Overleaf:
        def download(self, project_id: str, timeout: float = 300) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("figs/", "")
                for name, text in files.items():
                    z.writestr(name, text)
            return buf.getvalue()

    def pull() -> str:
        calkit.overleaf.pull_mirror(mirror, Overleaf(), "p1")  # type: ignore
        return mirror.head.commit.hexsha

    mirror = calkit.overleaf.get_mirror("p1", dest="mirror")
    first = pull()
    assert mirror.git.rev_parse(calkit.overleaf.MIRROR_REF) == first
    # Unchanged on Overleaf, it's left as it is, with Git only asked about it
    commands = []
    real_execute = git.cmd.Git.execute

    def execute(self, command, *args, **kwargs):  # type: ignore
        commands.append(command[1])
        return real_execute(self, command, *args, **kwargs)

    monkeypatch.setattr(git.cmd.Git, "execute", execute)
    assert pull() == first
    assert set(commands) <= {"rev-parse", "status", "cat-file"}
    monkeypatch.undo()
    # Unless something was left in it, e.g., by a sync that failed partway
    with open(os.path.join(mirror.working_dir, "left.txt"), "w") as f:
        f.write("Left\n")
    assert pull() == first
    assert not os.path.exists(os.path.join(mirror.working_dir, "left.txt"))
    # A change on Overleaf is committed
    files["main.tex"] = "Hi there\n"
    second = pull()
    assert second != first
    assert mirror.git.show(f"{second}:main.tex") == "Hi there"


def test_pull_from_editor(tmp_dir: str) -> None:
    import hashlib

    def get_sha(text: str) -> str:
        data = text.encode()
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()

    mirror = calkit.overleaf.get_mirror("p1", dest="mirror")
    calkit.overleaf.pull_mirror(
        mirror, None, "p1", files={"main.tex": b"Hi\n", "a.png": b"png"}
    )
    first = mirror.head.commit
    shas = {"main.tex": get_sha("Hi\n"), "a.png": get_sha("png")}
    # Overleaf has what's here, so nothing changes
    assert calkit.overleaf.pull_from_editor(mirror, shas, {})
    assert mirror.head.commit == first
    # A document edited there is committed from its text
    shas["main.tex"] = get_sha("Hi there\n")
    assert calkit.overleaf.pull_from_editor(
        mirror, shas, {"main.tex": "Hi there\n"}
    )
    second = mirror.head.commit
    assert second != first
    assert mirror.git.show(f"{second}:main.tex") == "Hi there"
    assert mirror.git.rev_parse(calkit.overleaf.MIRROR_REF) == second.hexsha
    # Unless its text isn't what Overleaf's hash says, or something else,
    # e.g., an image, changed too, which only a download can bring
    shas["main.tex"] = get_sha("Hi again\n")
    assert not calkit.overleaf.pull_from_editor(
        mirror, shas, {"main.tex": "Hello\n"}
    )
    shas["a.png"] = get_sha("new png")
    assert not calkit.overleaf.pull_from_editor(
        mirror, shas, {"main.tex": "Hi again\n"}
    )
    assert mirror.head.commit == second
    # A file deleted on Overleaf is deleted here, and anything left in the
    # mirror, e.g., by a failed sync, is cleared
    del shas["a.png"]
    with open(os.path.join(mirror.working_dir, "left.txt"), "w") as f:
        f.write("Left\n")
    assert calkit.overleaf.pull_from_editor(
        mirror, shas, {"main.tex": "Hi again\n"}
    )
    assert mirror.git.ls_files().split() == ["main.tex"]
    assert not os.path.exists(os.path.join(mirror.working_dir, "left.txt"))
    # A Git integration clone that has the files is reset to what it
    # fetched, e.g., from a commit a status check put on top, but otherwise
    # has to fetch
    clone = git.Repo.clone_from(mirror.working_dir, "clone")
    fetched = clone.head.commit
    with open(os.path.join(clone.working_dir, "main.tex"), "w") as f:
        f.write("On top\n")
    clone.git.commit("-qam", "On top", "--author", "T <t@example.com>")
    shas = {"main.tex": get_sha("Hi again\n")}
    assert calkit.overleaf.pull_from_editor(clone, shas, {})
    assert clone.head.commit == fetched
    assert not calkit.overleaf.pull_from_editor(
        clone, {"main.tex": get_sha("New\n")}, {"main.tex": "New\n"}
    )
    assert clone.git.show("HEAD:main.tex") == "Hi again"


def test_ensure_sync_base(tmp_dir: str) -> None:
    import io
    import tempfile
    import zipfile

    class Overleaf:
        def download(self, project_id: str, timeout: float = 300) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("main.tex", "On Overleaf now\n")
                # Put there by Calkit, though the project can't make it,
                # e.g., the copy of a figure stored with DVC
                z.writestr("_calkit/figures/fit.png", "png")
            return buf.getvalue()

    def ensure(last_sync_commit: str, missing_ok: bool = False) -> str | None:
        return calkit.overleaf.ensure_sync_base(
            mirror,
            main_repo=repo,
            path_in_project=".",
            last_sync_commit=last_sync_commit,
            print_info=lambda _: None,
            missing_ok=missing_ok,
        )

    def record(path: str, last_sync_commit: str, message: str) -> None:
        calkit.overleaf.write_sync_info(
            path, {"project_id": "p1", "last_sync_commit": last_sync_commit}
        )
        repo.git.add(".")
        repo.git.commit(["-m", message])

    repo = git.Repo.init()
    with open("main.tex", "w") as f:
        f.write("Synced\n")
    # A folder synced at the project root
    record(".", "a" * 40, "Sync . with Overleaf project")
    # Later commits mentioning the same checkpoint, e.g., for another folder
    # synced with the same Overleaf project, aren't where it was set
    with open("main.tex", "w") as f:
        f.write("Edited in the project\n")
    record("other", "a" * 40, "Sync other with Overleaf project")
    mirror = calkit.overleaf.get_mirror(
        "p1", dest=os.path.join(tempfile.mkdtemp(), "mirror")
    )
    calkit.overleaf.pull_mirror(mirror, Overleaf(), "p1")  # type: ignore
    base = ensure("a" * 40)
    assert base is not None
    assert mirror.git.show(f"{base}:main.tex") == "Synced"
    assert mirror.head.commit.parents[0].hexsha == base
    assert mirror.head.commit.tree["main.tex"].data_stream.read() == (
        b"On Overleaf now\n"
    )
    # Built once, so checking again doesn't add to the history
    n_commits = len(list(mirror.iter_commits()))
    assert ensure("a" * 40) == base
    assert len(list(mirror.iter_commits())) == n_commits
    # What Calkit puts on Overleaf is taken as unchanged there, and a change
    # only to it doesn't come back into the project
    assert mirror.git.show(f"{base}:_calkit/figures/fit.png") == "png"

    def n_changes() -> int:
        return len(calkit.overleaf.get_commits_since_last_sync(mirror, base))

    assert n_changes() == 1
    os.makedirs(os.path.join(mirror.working_dir, "_calkit"), exist_ok=True)
    with open(
        os.path.join(mirror.working_dir, "_calkit", "values.tex"), "w"
    ) as f:
        f.write("values\n")
    mirror.git.add("-f", "_calkit/values.tex")
    mirror.git.commit("-m", "Update on Overleaf.")
    assert n_changes() == 1
    # A checkpoint saved in a commit made by hand may hold edits that were
    # never on Overleaf
    record(".", "b" * 40, "Save the sync")
    with pytest.raises(RuntimeError, match="Calkit didn't make"):
        ensure("b" * 40)
    assert ensure("b" * 40, missing_ok=True) is None
