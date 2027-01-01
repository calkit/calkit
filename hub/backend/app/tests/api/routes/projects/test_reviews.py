"""Tests for the reviewed Word document routes.

The fixtures are the ones the CLI's round trip is tested with: a paper at
``paper/`` and ``returned.docx``, that paper's export marked up in Word
with two tracked changes and a comment.
"""

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import git
from fastapi.testclient import TestClient

import calkit.docx
import calkit.latex
import calkit.pptx

URL = "/projects/o/p/latex-reviews"
FIXTURES = Path(__file__).parents[7] / "test" / "docx"


def _make_repo(tmp_path):
    origin = git.Repo.init(tmp_path / "origin.git", bare=True)
    repo = git.Repo.init(tmp_path / "repo")
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Test")
        cw.set_value("user", "email", "test@example.com")
    wdir = Path(repo.working_dir)
    (wdir / "paper").mkdir()
    for name in ["main.tex", "methods.tex"]:
        shutil.copy(FIXTURES / name, wdir / "paper" / name)
    (wdir / "calkit.yaml").write_text("")
    repo.git.add(all=True)
    repo.git.commit("-m", "Initial")
    repo.create_remote("origin", str(origin.working_dir))
    repo.git.push("origin", repo.active_branch.name)
    return repo, origin


def _patches(repo: git.Repo, stored: dict[str, bytes]):
    fake_project = SimpleNamespace(
        owner_account_name="o", name="p", updated=None
    )
    mod = "app.api.routes.projects.reviews"
    return (
        patch(f"{mod}.app.projects.get_project", return_value=fake_project),
        patch(f"{mod}.get_repo", return_value=repo),
        patch(f"{mod}.record_project_update"),
        patch(
            f"{mod}._store",
            side_effect=lambda session, project, md5, data: stored.__setitem__(
                md5, data
            ),
        ),
    )


def test_review_round_trip(
    client: TestClient, normal_user_token_headers: dict[str, str], tmp_path
) -> None:
    repo, origin = _make_repo(tmp_path)
    wdir = Path(repo.working_dir)
    stored: dict[str, bytes] = {}
    p1, p2, p3, p4 = _patches(repo, stored)
    with p1, p2, p3, p4:
        # Nothing yet
        resp = client.get(URL, headers=normal_user_token_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json() == []
        # A document Calkit didn't export is refused and leaves no trace
        resp = client.post(
            URL,
            files={
                "file": (
                    "foreign.docx",
                    (FIXTURES / "word-import.docx").read_bytes(),
                    "application/octet-stream",
                )
            },
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 422, resp.text
        assert not (wdir / "reviews").exists()
        # A reviewed export lands under reviews/ in DVC and comes back
        # with what merging would do
        data = (FIXTURES / "returned.docx").read_bytes()
        resp = client.post(
            URL,
            files={
                "file": (
                    "PI comments.docx",
                    data,
                    "application/octet-stream",
                )
            },
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        plan = resp.json()
        assert plan["path"] == "reviews/PI-comments.docx"
        assert plan["source"] == "paper/main.tex"
        assert plan["storage"] == "dvc"
        assert plan["open_edits"] == 2 and plan["open_comments"] == 1
        assert plan["last_merged"] is None
        assert [e["status"] for e in plan["edits"]] == ["pending", "pending"]
        assert (wdir / "reviews/PI-comments.docx.dvc").is_file()
        assert repo.git.log("--format=%s", "-1") == (
            "Add reviews/PI-comments.docx"
        )
        assert origin.head.commit.hexsha == repo.head.commit.hexsha
        assert list(stored.values()) == [data]
        assert "reviews/PI-comments.docx" not in repo.git.ls_files().split(
            "\n"
        )
        # It's listed, and can be filtered by source
        resp = client.get(URL, headers=normal_user_token_headers)
        assert [r["path"] for r in resp.json()] == ["reviews/PI-comments.docx"]
        resp = client.get(
            URL,
            params={"source": "paper/other.tex"},
            headers=normal_user_token_headers,
        )
        assert resp.json() == []
        # Decide: take the edit in main.tex, decline the one in
        # methods.tex, keep the comment
        main_edit = next(
            e for e in plan["edits"] if e["path"] == "paper/main.tex"
        )
        methods_edit = next(
            e for e in plan["edits"] if e["path"] == "paper/methods.tex"
        )
        resp = client.post(
            f"{URL}/reviews/PI-comments.docx/merge",
            json={
                "accept": [main_edit["key"]],
                "reject": [methods_edit["key"]],
                "comments": [c["key"] for c in plan["comments"]],
            },
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        result = resp.json()
        assert result["commit"] == repo.head.commit.hexsha
        assert repo.git.log("--format=%s", "-1") == (
            "Merge 1 edit and 1 comment from reviews/PI-comments.docx"
        )
        assert {
            c["key"]: c["status"] for c in result["record"]["changes"]
        } == {
            main_edit["key"]: "applied",
            methods_edit["key"]: "rejected",
        }
        assert result["review"]["open_edits"] == 0
        assert result["review"]["open_comments"] == 0
        assert result["review"]["last_merged"] is not None
        main = (wdir / "paper/main.tex").read_text()
        assert "as shown by \\citet{smith2020}" in main
        assert "%   A. Reviewer" in main
        assert "sampling frequency" in (wdir / "paper/methods.tex").read_text()
        records = list((wdir / ".calkit/latex/docx-merges").iterdir())
        assert len(records) == 1
        assert json.loads(records[0].read_text())["docx"] == (
            "reviews/PI-comments.docx"
        )
        assert not repo.is_dirty(untracked_files=True)
        # The decisions stick
        resp = client.get(
            f"{URL}/reviews/PI-comments.docx",
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        assert {e["key"]: e["status"] for e in resp.json()["edits"]} == {
            main_edit["key"]: "already-applied",
            methods_edit["key"]: "rejected",
        }
        # Nothing to decide means no commit
        resp = client.post(
            f"{URL}/reviews/PI-comments.docx/merge",
            json={},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["commit"] is None
        # Unknown items are refused before anything is touched
        resp = client.post(
            f"{URL}/reviews/PI-comments.docx/merge",
            json={"accept": ["ck_nope_1"]},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 422
        # The bytes are fetched from storage when the checkout lacks them
        os.remove(wdir / "reviews/PI-comments.docx")
        md5 = next(iter(stored))
        with patch(
            "app.api.routes.projects.reviews.app.projects.find_out_object",
            return_value=(
                SimpleNamespace(fs=SimpleNamespace(open=open)),
                str(tmp_path / "blob"),
            ),
        ) as find_out_object:
            (tmp_path / "blob").write_bytes(stored[md5])
            resp = client.get(
                f"{URL}/reviews/PI-comments.docx",
                headers=normal_user_token_headers,
            )
            assert resp.status_code == 200, resp.text
            assert (wdir / "reviews/PI-comments.docx").read_bytes() == data
            # Looked up as the person asking, by the pointer's hash
            assert find_out_object.call_args.args[1]["md5"] == md5
            assert find_out_object.call_args.kwargs["current_user"].id


def test_merge_one_item_at_a_time(
    client: TestClient, normal_user_token_headers: dict[str, str], tmp_path
) -> None:
    repo, _ = _make_repo(tmp_path)
    wdir = Path(repo.working_dir)
    # A returned document with an equation edited too, which needs Pandoc
    doc = calkit.docx.Document(str(FIXTURES / "libreoffice-returned.docx"))
    original = doc.read_original()
    assert original is not None
    ((math, _),) = doc.equations(list(original.equations)).values()
    assert math is not None
    t = next(
        t
        for t in math.iter(calkit.docx._tag(calkit.docx.M, "t"))
        if (t.text or "").strip() == "8"
    )
    t.text = "9"
    doc.save(str(tmp_path / "returned.docx"))
    p1, p2, p3, p4 = _patches(repo, {})
    with p1, p2, p3, p4:
        resp = client.post(
            URL,
            files={
                "file": (
                    "returned.docx",
                    (tmp_path / "returned.docx").read_bytes(),
                    "application/octet-stream",
                )
            },
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        plan = resp.json()
        assert plan["warnings"] == []
        (equation,) = [e for e in plan["edits"] if e["kind"] == "equation"]
        assert equation["status"] == "applicable"
        n_edits, n_comments = plan["open_edits"], plan["open_comments"]
        assert n_edits > 1 and n_comments > 0
        # Each merge writes only what it names, and leaves the rest open
        main = (wdir / "paper/main.tex").read_text()
        resp = client.post(
            f"{URL}/{plan['path']}/merge",
            json={"accept": [equation["key"]]},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["review"]["open_edits"] == n_edits - 1
        assert resp.json()["review"]["open_comments"] == n_comments
        assert (wdir / "paper/main.tex").read_text() == main
        assert "{9 (1 + k x/D)^2}" in (wdir / "paper/methods.tex").read_text()
        comment = next(c for c in plan["comments"] if c["status"] == "new")
        resp = client.post(
            f"{URL}/{plan['path']}/merge",
            json={"comments": [comment["key"]]},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["review"]["open_edits"] == n_edits - 1
        assert resp.json()["review"]["open_comments"] == n_comments - 1
        assert (
            comment["entries"][0]["text"]
            in (wdir / comment["path"]).read_text()
        )


def test_merge_quarto_review(
    client: TestClient, normal_user_token_headers: dict[str, str], tmp_path
) -> None:
    repo, _ = _make_repo(tmp_path)
    wdir = Path(repo.working_dir)
    shutil.copytree(FIXTURES / "quarto", wdir / "report")
    repo.git.add(all=True)
    repo.git.commit("-m", "Add report")
    # A copy as exported, with one sentence edited and a comment on it
    doc = calkit.docx.Document(str(FIXTURES / "quarto" / "rendered.docx"))
    para = next(p for p in doc.paragraphs if "two speeds" in p.text)
    assert para.element is not None
    mark = calkit.latex.make_bookmark_name("report/methods.qmd", 3)
    doc.add_bookmark(para.element, mark, 9000)
    doc.write_original(
        calkit.docx.Original(
            "11111111-1111-1111-1111-111111111111",
            None,
            "report/paper.qmd",
            {p.bookmark: p.text for p in doc.paragraphs if p.bookmark},
            doc.media_hashes,
        )
    )
    t = next(
        t
        for t in para.element.iter(calkit.docx._tag(calkit.docx.W, "t"))
        if "two speeds" in (t.text or "")
    )
    t.text = (t.text or "").replace("two speeds", "three speeds")
    doc.add_comments([[("Ann", "Which ones?")]], [para.element])
    doc.save(str(tmp_path / "returned.docx"))
    p1, p2, p3, p4 = _patches(repo, {})
    with p1, p2, p3, p4:
        resp = client.post(
            URL,
            files={
                "file": (
                    "returned.docx",
                    (tmp_path / "returned.docx").read_bytes(),
                    "application/octet-stream",
                )
            },
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        plan = resp.json()
        edit = next(e for e in plan["edits"] if e["key"] == mark)
        assert edit["status"] == "applicable"
        (comment,) = plan["comments"]
        resp = client.post(
            f"{URL}/{plan['path']}/merge",
            json={"accept": [mark], "comments": [comment["key"]]},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["review"]["last_merged"]
        assert resp.json()["review"]["open_comments"] == 0
        text = (wdir / "report/methods.qmd").read_text()
        assert "We ran the tunnel at three speeds" in text
        assert "[>> Which ones?]" in text
        (record,) = (wdir / ".calkit/quarto/docx-merges").iterdir()
        assert repo.git.ls_files(str(record))
        # A deck it rendered to goes through the same way
        deck = calkit.pptx.Presentation(str(FIXTURES / "quarto" / "talk.pptx"))
        para = next(p for p in deck.paragraphs if "power" in p.text)
        assert para.element is not None
        mark = calkit.latex.make_bookmark_name("report/talk.qmd", 10)
        deck.add_bookmark(para.element, mark, 0)
        deck.write_original(
            calkit.docx.Original(
                "22222222-2222-2222-2222-222222222222",
                None,
                "report/talk.qmd",
                {mark: para.text},
                deck.media_hashes,
            )
        )
        slide = "ppt/slides/slide2.xml"
        deck.parts[slide] = deck.parts[slide].replace(
            b"wind farm power", b"wind farm energy"
        )
        deck.save(str(tmp_path / "talk.pptx"))
        resp = client.post(
            URL,
            files={
                "file": (
                    "talk.pptx",
                    (tmp_path / "talk.pptx").read_bytes(),
                    "application/octet-stream",
                )
            },
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        plan = resp.json()
        assert plan["path"] == "reviews/talk.pptx"
        edit = next(e for e in plan["edits"] if e["key"] == mark)
        assert edit["status"] == "applicable"
        resp = client.post(
            f"{URL}/{plan['path']}/merge",
            json={"accept": [mark], "comments": []},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        text = (wdir / "report/talk.qmd").read_text()
        assert "- Wakes cost a wind farm energy\n" in text


def test_review_paths_are_checked(
    client: TestClient, normal_user_token_headers: dict[str, str], tmp_path
) -> None:
    repo, _ = _make_repo(tmp_path)
    p1, p2, p3, p4 = _patches(repo, {})
    with p1, p2, p3, p4:
        resp = client.get(
            f"{URL}/../../etc/passwd.docx", headers=normal_user_token_headers
        )
        assert resp.status_code in (400, 404)
        resp = client.post(
            URL,
            data={"path": "reviews/notes.txt"},
            files={"file": ("notes.txt", b"hi", "text/plain")},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 400
        resp = client.get(
            f"{URL}/reviews/missing.docx", headers=normal_user_token_headers
        )
        assert resp.status_code == 404


def test_reviews_require_auth(client: TestClient) -> None:
    assert client.get(URL).status_code == 401
