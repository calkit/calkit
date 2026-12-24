"""Tests for syncing projects' files with Google Docs documents."""

import io
import os
from contextlib import contextmanager
from unittest.mock import patch

import git
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session

from app.tests.api.routes.projects.test_core import (
    _make_owner_with_project,
    _set_identity,
)
from calkit.tests.fake_google_doc import FakeDoc

URL = "https://docs.google.com/document/d/abc123/edit"
PATH = "docs/methods.md"
ROUTES = "app.api.routes.projects.core"


class FakeClient:
    """Google, with one document."""

    def __init__(self, doc: FakeDoc):
        self.doc = doc

    def get_file_info(self, file_id):
        assert file_id == "abc123"
        return {
            "id": file_id,
            "title": "Methods",
            "kind": "document",
            "url": URL,
            "modified_time": f"2026-12-24T00:00:{self.doc.revision:02d}Z",
        }

    def export_file(self, file_id, mime_type):
        assert mime_type == "text/markdown"
        return self.doc.to_markdown().encode()

    def get_document(self, file_id):
        document = self.doc.to_json()
        return {
            "revision_id": document["revisionId"],
            "n_tabs": 1,
            "body": document["body"],
            "text_width": document["text_width"],
            "image_sizes": document["image_sizes"],
        }

    def edit_document(self, file_id, requests, revision_id, images):
        self.doc.update(requests, revision_id, images)
        return self.get_file_info(file_id)


def make_image(color: str) -> bytes:
    f = io.BytesIO()
    Image.new("RGB", (20, 10), color).save(f, "PNG")
    return f.getvalue()


def test_post_project_google_docs_sync(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    doc = FakeDoc(["# Methods", "One two three.", "Four five.", "The end."])
    folder = tmp_path / "repo"
    (folder / "docs").mkdir(parents=True)
    repo = git.Repo.init(folder)
    _set_identity(repo)
    (folder / "calkit.yaml").write_text(
        "name: p\nsyncs:\n"
        + "".join(
            f"  - {{kind: google-docs, path: {p}, url: {url}, "
            "comments: false}\n"
            for p, url in [
                (PATH, URL),
                ("docs/link.md", URL.replace("abc123", "def456")),
            ]
        )
    )
    (folder / ".gitignore").write_text("/figures\n/.calkit/local\n")
    (folder / PATH).write_text(doc.to_markdown())
    # What a project's members can write mustn't reach outside of it, or be
    # imported
    secret = tmp_path / "secret.md"
    secret.write_text("Secret\n")
    os.symlink(secret, folder / "docs/link.md")
    (folder / "json.py").write_text("raise RuntimeError('Imported')\n")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Start"])
    remote = git.Repo.init(tmp_path / "remote", bare=True)
    repo.git.remote(["add", "origin", str(tmp_path / "remote")])
    repo.git.push(["-u", "origin", repo.active_branch.name])
    figures = {"figures/a.png": make_image("red")}
    stale: list[str] = []

    def read_project_file(path, **kwargs):
        return figures[path]

    @contextmanager
    def host_images(images, kind):
        yield images

    base = f"/projects/{project.owner_account_name}/{project.name}"

    def sync(status: int = 200, path: str = PATH) -> dict:
        resp = client.post(
            f"{base}/google-docs-syncs", json={"path": path}, headers=headers
        )
        assert resp.status_code == status, resp.text
        # Nothing is left behind, and what's committed is pushed
        assert not repo.git.status(["--porcelain"])
        assert not list((folder / "figures").glob("*"))
        assert remote.head.commit == repo.head.commit
        return resp.json()

    def edit(old: str, new: str) -> None:
        text = (folder / PATH).read_text()
        assert old in text
        (folder / PATH).write_text(text.replace(old, new))
        repo.git.commit(["-qam", "Edit"])
        repo.git.push()

    with (
        patch(f"{ROUTES}.get_repo", return_value=repo),
        patch(
            f"{ROUTES}.app.projects.get_project_google_client",
            return_value=FakeClient(doc),
        ),
        patch(f"{ROUTES}.app.projects.read_project_file", read_project_file),
        patch(f"{ROUTES}._get_stale_stages", lambda *args: stale),
        patch("app.users.host_google_images", host_images),
    ):
        # With nothing to change, only what they have in common is recorded
        assert sync() == {"pulled": False, "pushed": False, "warnings": []}
        head = repo.head.commit
        sync()
        assert repo.head.commit == head
        # Edits on each side end up on both, in one commit
        edit("One two", "One 2")
        doc.blocks[2].chars += [(c, {}) for c in " Six."]
        doc.revision += 1
        res = sync()
        assert (res["pulled"], res["pushed"]) == (True, True)
        assert "Four five. Six." in (folder / PATH).read_text()
        assert "One 2 three." in doc.to_markdown()
        assert repo.head.commit.message.strip() == (
            f"Sync {PATH} with Google Docs"
        )
        # A figure in DVC is sent, and sent again once it's changed, but not
        # left in the checkout
        edit("The end.", "The end.\n\n![](../figures/a.png)")
        assert sync()["pushed"]
        assert [i["data"] for i in doc.get_shown_images()] == [
            figures["figures/a.png"]
        ]
        figures["figures/a.png"] = make_image("blue")
        assert sync()["pushed"]
        assert [i["data"] for i in doc.get_shown_images()] == [
            figures["figures/a.png"]
        ]
        # An image added there is committed, as Google exports it
        doc.blocks[1].chars.append(doc.add_image(make_image("green")))
        doc.revision += 1
        assert sync()["pulled"]
        assert (folder / "docs/img/methods.md/1.png").read_bytes() == (
            b"copy of " + make_image("green")
        )
        # The same text changed on both sides is said, and changes nothing,
        # however many times it's tried
        head = repo.head.commit
        edit("The end.", "The last.")
        doc.blocks[3].chars = [(c, {}) for c in "The finish."]
        doc.revision += 1
        for _ in range(2):
            assert "changed the same text" in sync(409)["detail"]
            assert "The last." in (folder / PATH).read_text()
            assert "The finish." in doc.to_markdown()
        # As does something that can't be synced
        assert "outside the project" in sync(400, "docs/link.md")["detail"]
        assert "Secret" not in doc.to_markdown()
        assert "isn't synced" in sync(404, "docs/other.md")["detail"]
    # Only writers can
    resp = client.post(f"{base}/google-docs-syncs", json={"path": PATH})
    assert resp.status_code in (401, 403)
