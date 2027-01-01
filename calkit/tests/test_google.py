import io
import json
import os
import shlex
import subprocess
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
from typer.testing import CliRunner

import calkit
import calkit.google
import calkit.google as gs
import calkit.google_docs
import calkit.latex
import calkit.models.pipeline
from calkit.cli.export import export_app
from calkit.cli.import_ import import_app
from calkit.cli.main import app
from calkit.cli.new import new_app
from calkit.google import (
    get_file_response,
    get_hub_response,
    link_file,
    record_edit_times,
)
from calkit.presentations import ProjectRef

runner = CliRunner()


class FakeResponse:
    def __init__(self, status_code=200, body=None, content=b""):
        self.status_code = status_code
        self.ok = status_code < 400
        self._body = body if body is not None else {}
        self.content = content
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.headers = {}

    def _respond(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        for (m, prefix), resp in self.routes.items():
            if m == method and url == prefix:
                return resp(kwargs) if callable(resp) else resp
        raise AssertionError(f"Unexpected {method} {url}")

    def get(self, url, **kwargs):
        return self._respond("get", url, **kwargs)

    def post(self, url, **kwargs):
        return self._respond("post", url, **kwargs)

    def delete(self, url, **kwargs):
        return self._respond("delete", url, **kwargs)

    def patch(self, url, **kwargs):
        return self._respond("patch", url, **kwargs)


def test_paths_and_ids(tmp_path):
    pid = "1AbCdEfGhIjKlMnOpQrStUvWxYz_-012"
    for kind, url_part in [
        ("presentation", "presentation"),
        ("drawing", "drawings"),
        ("document", "document"),
        ("spreadsheet", "spreadsheets"),
    ]:
        url = f"https://docs.google.com/{url_part}/d/{pid}/edit#slide=id.p"
        assert gs.get_file_id(url) == pid
        assert gs.get_file_kind(url) == kind
        assert gs.get_file_url(kind, pid).endswith(f"/{url_part}/d/{pid}/edit")
    assert gs.get_file_id(pid) == pid
    # From someone signed in to more than one account
    url = f"https://docs.google.com/document/u/1/d/{pid}/edit"
    assert gs.get_file_id(url) == pid
    assert gs.get_file_kind(url) == "document"
    for bad in [
        "https://docs.google.com/forms/d/x/edit",
        f"https://drive.google.com/file/d/{pid}/view",
        f"https://example.com/drawings/d/{pid}/edit",
        "short",
    ]:
        with pytest.raises(ValueError, match="Not a Google Slides"):
            gs.get_file_id(bad)
    # A published copy isn't the file, though its URL looks like one's
    for get in [gs.get_file_id, gs.get_file_kind]:
        with pytest.raises(ValueError, match="published copy"):
            get("https://docs.google.com/drawings/d/e/2PACX-1vT/pub?w=960")
    with pytest.raises(ValueError, match="Not a Google Slides"):
        gs.get_file_kind(pid)
    assert gs.get_edit_time_path(pid) == f".calkit/google/{pid}.json"
    assert gs.get_figure_mime_type("a.JPG") == "image/jpeg"
    with pytest.raises(ValueError, match="PNG, JPEG, or GIF"):
        gs.get_figure_mime_type("a.pdf")
    assert gs.get_export_mime_type("presentation", "p.PDF") == (
        "application/pdf"
    )
    assert gs.get_export_mime_type("drawing", "d.svg") == "image/svg+xml"
    assert gs.get_export_mime_type("document", "d.md") == "text/markdown"
    assert gs.get_export_mime_type("spreadsheet", "s.csv") == "text/csv"
    with pytest.raises(ValueError, match="Google Slides can't export p.png"):
        gs.get_export_mime_type("presentation", "p.png")
    # Writing the same edit time again changes nothing, so DVC sees no
    # change either
    path = str(tmp_path / "sub" / "edit.json")
    assert gs.write_edit_time(path, "2026-11-09T00:00:00Z")
    assert not gs.write_edit_time(path, "2026-11-09T00:00:00Z")
    assert gs.write_edit_time(path, "2026-11-09T01:00:00Z")
    with open(path) as f:
        assert json.load(f) == {"modified_time": "2026-11-09T01:00:00Z"}


def test_add_file():
    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    # A presentation's PDF is a presentation, and its PowerPoint copy is
    # exported next to it
    deck = {
        "id": pid,
        "title": "Poster",
        "kind": "presentation",
        "url": gs.get_file_url("presentation", pid),
    }
    ck_info: dict = {}
    gs.add_slides_presentation(
        ck_info, deck, "poster/poster.pdf", kind="poster", figures=["a.png"]
    )
    assert ck_info["presentations"] == [
        {"path": "poster/poster.pdf", "title": "Poster", "kind": "poster"}
    ]
    assert ck_info["pipeline"]["stages"]["export-poster"] == {
        "kind": "google-slides-export",
        "url": deck["url"],
        "inputs": ["a.png"],
        "outputs": ["poster/poster.pdf", "poster/poster.pptx"],
    }
    # A drawing's exports are figures
    drawing = {
        "id": "1DrAwInGiDdDdDdDdDdDdD",
        "title": "Overview",
        "kind": "drawing",
        "url": gs.get_file_url("drawing", "1DrAwInGiDdDdDdDdDdDdD"),
    }
    name = gs.add_file(ck_info, drawing, ["docs/img/overview.png"])
    assert name == "export-overview"
    assert ck_info["figures"] == [
        {"path": "docs/img/overview.png", "title": "Overview"}
    ]
    # A spreadsheet's are only the stage's outputs
    sheet = drawing | {
        "kind": "spreadsheet",
        "url": gs.get_file_url("spreadsheet", "1DrAwInGiDdDdDdDdDdDdD"),
    }
    gs.add_file(ck_info, sheet, ["data/cases.csv"], stage_name="get-cases")
    assert len(ck_info["figures"]) == 1
    assert ck_info["pipeline"]["stages"]["get-cases"]["outputs"] == [
        "data/cases.csv"
    ]
    for args, kwargs, match in [
        ((drawing, ["docs/img/overview.png"]), {}, "already exists"),
        ((drawing, ["other.png"]), {"stage_name": "get-cases"}, "exists"),
        ((drawing, ["data/cases.csv"]), {}, "can't export"),
        ((drawing, []), {}, "at least one"),
        ((deck, ["poster/poster.pdf"]), {"stage_name": "x"}, "already an"),
        ((deck, ["p.pdf"]), {"presentation_kind": "talk"}, "slides' or"),
        # One stage exporting a presentation whole records what it shows
        ((deck, ["handout.pdf"]), {"stage_name": "b"}, "both export"),
    ]:
        with pytest.raises(ValueError, match=match):
            gs.add_file(ck_info, *args, **kwargs)


def test_client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pid = "deck"
    file_url = f"{gs.DRIVE_API_URL}/{pid}"
    slides_url = f"{gs.SLIDES_API_URL}/{pid}"
    info = FakeResponse(
        body={
            "id": pid,
            "name": "Poster",
            "mimeType": gs.FILE_KINDS["presentation"].mime_type,
            "modifiedTime": "t1",
        }
    )
    tag = "calkit:figures/a.png?kind=figure"
    # A tagged image inside a group, and another tagged with a different
    # figure, which is left alone
    deck = FakeResponse(
        body={
            "slides": [
                {
                    "objectId": "s1",
                    "pageElements": [
                        {
                            "objectId": "g1",
                            "elementGroup": {
                                "children": [
                                    {
                                        "objectId": "img1",
                                        "image": {},
                                        "title": tag,
                                    }
                                ]
                            },
                        },
                        {
                            "objectId": "img2",
                            "image": {},
                            "title": "calkit:figures/b.png?kind=figure",
                        },
                        {
                            "objectId": "img3",
                            "image": {},
                            "title": "calkit://calkit.io/alice/wake/"
                            "figures/a.png?kind=figure",
                        },
                        {
                            "objectId": "img4",
                            "image": {},
                            "title": "calkit://calkit.io/bob/x/"
                            "figures/a.png?kind=figure",
                        },
                        {
                            "objectId": "img5",
                            "image": {},
                            "title": "calkit://calkit.io/alice/wake/"
                            "figures/a.png?kind=figure&rev=v1",
                        },
                        {
                            "objectId": "img6",
                            "image": {},
                            "title": "calkit:figures/d.png?kind=figure&rev=v1",
                        },
                    ],
                }
            ]
        }
    )
    batches = []

    def batch_update(kwargs):
        batches.append(kwargs["json"]["requests"])
        return FakeResponse()

    routes = {
        ("get", file_url): info,
        ("post", gs.DRIVE_API_URL): info,
        ("get", slides_url): deck,
        ("post", f"{slides_url}:batchUpdate"): batch_update,
    }
    client = gs.Client("token")
    client.http = FakeHttp(routes)  # type: ignore[assignment]
    expected = {
        "id": pid,
        "title": "Poster",
        "kind": "presentation",
        "url": gs.get_file_url("presentation", pid),
        "modified_time": "t1",
    }
    assert client.get_file_info(pid) == expected
    assert client.create_presentation("Poster") == expected
    # A linked image is replaced where it is, whether its link names the
    # project or, written before links did, none, but not one linked to
    # another project's figure, nor one locked to a version
    here = ProjectRef("calkit.io", "alice", "wake")
    resp = client.put_figure(
        pid, "figures/a.png", "https://signed/a.png", here
    )
    assert resp == {"replaced": 2, "added": False, "modified_time": "t1"}
    assert [
        r["replaceImage"]["imageObjectId"]
        for r in batches[-1]
        if "replaceImage" in r
    ] == ["img1", "img3"]
    assert batches[-1][0] == {
        "replaceImage": {
            "imageObjectId": "img1",
            "url": "https://signed/a.png",
            "imageReplaceMethod": "CENTER_INSIDE",
        }
    }
    # Each keeps its link, which replacing its image can drop
    assert [
        r["updatePageElementAltText"]
        for r in batches[-1]
        if "updatePageElementAltText" in r
    ] == [
        {"objectId": "img1", "title": tag},
        {
            "objectId": "img3",
            "title": "calkit://calkit.io/alice/wake/figures/a.png?kind=figure",
        },
    ]
    # Shown only by a locked image, it's not added again
    n_batches = len(batches)
    resp = client.put_figure(
        pid, "figures/d.png", "https://signed/d.png", here
    )
    assert (resp["replaced"], resp["added"]) == (0, False)
    assert len(batches) == n_batches
    # A figure shown nowhere yet is added to the first slide, linked to the
    # project, so the presentation keeps its trail back
    resp = client.put_figure(
        pid, "figures/c.gif", "https://signed/c.gif", here
    )
    assert resp["added"] and resp["replaced"] == 0
    create, alt_text = batches[-1]
    assert create["createImage"]["elementProperties"] == {"pageObjectId": "s1"}
    assert alt_text["updatePageElementAltText"] == {
        "objectId": create["createImage"]["objectId"],
        "title": "calkit://calkit.io/alice/wake/figures/c.gif?kind=figure",
    }
    # Without a project, e.g., from a released CLI, the link is relative
    client.put_figure(pid, "figures/c.gif", "https://signed/c.gif")
    assert batches[-1][1]["updatePageElementAltText"]["title"] == (
        "calkit:figures/c.gif?kind=figure"
    )
    # What Slides says is wrong with an image is passed on
    routes[("post", f"{slides_url}:batchUpdate")] = FakeResponse(
        400, {"error": {"message": "Bad image"}}
    )
    with pytest.raises(gs.GoogleError, match="Bad image"):
        client.put_figure(pid, "figures/a.png", "https://signed/a.png")
    # Too big for the export API, so the file's export link is used
    export_url = f"{file_url}/export"
    routes[("get", export_url)] = FakeResponse(
        403, {"error": {"errors": [{"reason": "exportSizeLimitExceeded"}]}}
    )
    routes[("get", file_url)] = FakeResponse(
        body={"exportLinks": {"application/pdf": "https://export/pdf"}}
    )
    routes[("get", "https://export/pdf")] = FakeResponse(content=b"%PDF")
    assert client.export_file(pid, "application/pdf") == b"%PDF"
    # What Google refuses says what to do about it
    routes[("get", file_url)] = FakeResponse(
        403,
        {"error": {"errors": [{"reason": "insufficientPermissions"}]}},
    )
    with pytest.raises(gs.GoogleError, match="Connect Google Drive") as e:
        client.get_file_info(pid)
    assert e.value.status_code == 401
    routes[("get", file_url)] = FakeResponse(404, {"error": {}})
    with pytest.raises(gs.GoogleError, match="it created") as e:
        client.get_file_info(pid)
    assert e.value.status_code == 404
    routes[("get", file_url)] = FakeResponse(
        body={"id": pid, "mimeType": "application/pdf", "modifiedTime": "t"}
    )
    with pytest.raises(gs.GoogleError, match="isn't from Google Slides"):
        client.get_file_info(pid)
    # Sharing lets a collaborator edit it, without emailing them, or anyone
    # with the link view it, which can be undone
    permissions_url = f"{file_url}/permissions"
    routes[("post", permissions_url)] = FakeResponse(body={"id": "p1"})
    assert client.share_file(pid, "a@example.com") == "p1"
    client.share_file(pid)
    shares = [c for c in client.http.calls if c[1] == permissions_url]  # type: ignore[attr-defined]
    assert [(c[2]["json"], c[2]["params"]) for c in shares] == [
        (
            {
                "type": "user",
                "role": "writer",
                "emailAddress": "a@example.com",
            },
            {"sendNotificationEmail": "false", "supportsAllDrives": "true"},
        ),
        (
            {"type": "anyone", "role": "reader", "allowFileDiscovery": False},
            {"supportsAllDrives": "true"},
        ),
    ]
    anyone_url = f"{permissions_url}/anyoneWithLink"
    routes[("delete", anyone_url)] = FakeResponse(204)
    client.unshare_file(pid)
    # Not being shared already is fine, but not seeing the file isn't, since
    # Drive says the same of both
    routes[("delete", anyone_url)] = FakeResponse(404, {"error": {}})
    routes[("get", file_url)] = info
    client.unshare_file(pid)
    routes[("get", file_url)] = FakeResponse(404, {"error": {}})
    with pytest.raises(gs.GoogleError, match="it created"):
        client.unshare_file(pid)
    # Who it's shared with is found by email, or anyone with the link, on
    # any page, so it can be changed or taken back
    pages = {
        None: {
            "permissions": [
                {"id": "o", "type": "user", "emailAddress": "o@example.com"},
                {"id": "anyoneWithLink", "type": "anyone", "role": "reader"},
            ],
            "nextPageToken": "n",
        },
        "n": {
            "permissions": [
                {
                    "id": "p1",
                    "type": "user",
                    "emailAddress": "A@example.com",
                    "role": "reader",
                }
            ]
        },
    }
    routes[("get", permissions_url)] = lambda kw: FakeResponse(
        body=pages[kw["params"].get("pageToken")]
    )
    assert client.get_permission(pid, "a@example.com") == {
        "id": "p1",
        "role": "reader",
    }
    assert client.get_permission(pid, "b@example.com") is None
    assert client.get_permission(pid)["id"] == "anyoneWithLink"  # type: ignore[index]
    routes[("patch", f"{permissions_url}/p1")] = FakeResponse(body={})
    client.set_permission_role(pid, "p1", "writer")
    assert client.http.calls[-1][2]["json"] == {"role": "writer"}  # type: ignore[attr-defined]
    routes[("delete", f"{permissions_url}/p1")] = FakeResponse(204)
    client.unshare_file(pid, "p1")
    assert client.http.calls[-1][:2] == ("delete", f"{permissions_url}/p1")  # type: ignore[attr-defined]
    # Readers are shared it as readers
    client.share_file(pid, "r@example.com", role="reader")
    assert client.http.calls[-1][2]["json"]["role"] == "reader"  # type: ignore[attr-defined]
    # Files in shared drives are only found when asked for, which exporting
    # and creating don't need
    drive_calls = [
        c
        for c in client.http.calls  # type: ignore[attr-defined]
        if c[1].startswith(file_url) and c[1] != export_url
    ]
    assert {c[0] for c in drive_calls} == {"get", "post", "patch", "delete"}
    for call in drive_calls:
        assert call[2]["params"]["supportsAllDrives"] == "true"
    # Not reaching Google is a Google error
    client = gs.Client("token")
    with patch.object(
        requests.Session,
        "request",
        side_effect=requests.ConnectionError("down"),
    ):
        with pytest.raises(gs.GoogleError, match="Failed to reach Google"):
            client.get_file_info(pid)


def test_is_same_export():
    import io
    import zipfile

    def pdf(date, doc_id, text):
        return (
            b"%PDF-1.4\n1 0 obj << /Producer (Skia/PDF) "
            b"/CreationDate (D:" + date + b") /ModDate <" + doc_id + b"> "
            b">> endobj\n<x:xmpmeta><xmp:CreateDate>" + date + b"</xmp:"
            b"CreateDate><xmpMM:DocumentID>uuid:" + doc_id + b"</xmpMM:"
            b"DocumentID></x:xmpmeta>\nBT (" + text + b") Tj ET\ntrailer "
            b"<< /ID [<" + doc_id + b"> <" + doc_id + b">] >>\n%%EOF"
        )

    def pptx(date, title, slide):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "docProps/core.xml",
                f'<dc:title>{title}</dc:title><dcterms:modified xsi:type="W3"'
                f">{date}</dcterms:modified>",
            )
            z.writestr("ppt/slides/slide1.xml", slide)
        return buf.getvalue()

    old = pdf(b"20261109000000Z", b"AB12", b"Rates")
    assert gs.is_same_export(old, old, "p.pdf")
    # Only its dates and IDs differ
    assert gs.is_same_export(
        old, pdf(b"20261110120000Z", b"CD34", b"Rates"), "p.pdf"
    )
    assert not gs.is_same_export(
        old, pdf(b"20261110120000Z", b"CD34", b"Arrhenius"), "p.pdf"
    )
    old = pptx("2026-11-09T00:00:00Z", "Poster", "<p>Rates</p>")
    assert gs.is_same_export(
        old, pptx("2026-11-10T12:00:00Z", "Poster", "<p>Rates</p>"), "p.pptx"
    )
    assert not gs.is_same_export(
        old, pptx("2026-11-10T12:00:00Z", "Talk", "<p>Rates</p>"), "p.pptx"
    )
    assert not gs.is_same_export(
        old, pptx("2026-11-09T00:00:00Z", "Poster", "<p>Arr</p>"), "p.pptx"
    )
    # Anything that can't be read counts as changed
    assert not gs.is_same_export(b"not a zip", b"not a zip!", "p.pptx")
    assert not gs.is_same_export(b"a", b"b", "p.png")


def test_slide_figures(tmp_path):
    import io

    import pypdfium2 as pdfium

    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    url = gs.get_file_url("presentation", pid)
    assert gs.get_slide_id(f"{url}#slide=id.g2c3a1b9_0_12") == "g2c3a1b9_0_12"
    assert gs.get_slide_id(f"{url}?usp=sharing#slide=id.p") == "p"
    assert gs.get_slide_id(url) is None
    assert gs.get_slide_id(f"{url}?slide=id.g123") == "g123"
    assert gs.get_slide_export_format("figures/a.PNG") == "png"
    with pytest.raises(ValueError, match=".pdf or .png"):
        gs.get_slide_export_format("figures/a.svg")
    # A presentation's figures go in the stage already exporting it
    ck_info = {
        "pipeline": {
            "stages": {
                "export-poster": {
                    "kind": "google-slides-export",
                    "url": url,
                    "outputs": ["poster.pdf"],
                },
                "plot": {"kind": "python-script", "outputs": ["fig.pdf"]},
                "plot2": {
                    "kind": "python-script",
                    "wdir": "figures",
                    "outputs": ["d.pdf"],
                },
            }
        }
    }
    assert gs.get_export_stage_name(ck_info, pid, "Poster") == "export-poster"
    assert (
        gs.get_export_stage_name({}, pid, "My Diagrams!")
        == "export-my-diagrams"
    )
    info = {"id": pid, "url": url}
    gs.add_slide_figure(ck_info, info, "s1", "figures/a.pdf", "export-poster")
    gs.add_slide_figure(ck_info, info, "s2", "figures/b.png", "new-stage")
    stages = ck_info["pipeline"]["stages"]
    assert stages["export-poster"]["outputs"] == [
        "poster.pdf",
        {"path": "figures/a.pdf", "slide": "s1"},
    ]
    assert stages["new-stage"] == {
        "kind": "google-slides-export",
        "url": url,
        "outputs": [{"path": "figures/b.png", "slide": "s2"}],
    }
    # Linking it to another slide replaces its slide
    gs.add_slide_figure(ck_info, info, "s9", "figures/b.png", "new-stage")
    assert stages["new-stage"]["outputs"] == [
        {"path": "figures/b.png", "slide": "s9"}
    ]
    for path, stage_name, match in [
        ("fig.pdf", "export-poster", "Stage 'plot' already makes"),
        ("./figures/d.pdf", "export-poster", "Stage 'plot2' already makes"),
        ("figures/c.pdf", "plot", "doesn't export this presentation"),
        ("figures/c.svg", "export-poster", ".pdf or .png"),
    ]:
        with pytest.raises(ValueError, match=match):
            gs.add_slide_figure(ck_info, info, "s3", path, stage_name)
    # A slide is cut out of the deck's PDF, cropped to what's drawn on it,
    # with a margin for outlines, which is kept on the page
    doc = pdfium.PdfDocument.new()
    doc.new_page(720, 405)
    doc.new_page(720, 405)
    buf = io.BytesIO()
    doc.save(buf)
    deck_pdf = buf.getvalue()
    bounds = [200.0, 100.0, 560.0, 220.0]
    pdf = gs.get_slide_export(deck_pdf, 1, bounds, [720.0, 405.0], "a.pdf")
    page = pdfium.PdfDocument(pdf)[0]
    assert page.get_size() == pytest.approx((368, 128))
    png = gs.get_slide_export(
        deck_pdf, 0, bounds, [720.0, 405.0], "a.png", dpi=72, margin=0
    )
    from PIL import Image

    assert Image.open(io.BytesIO(png)).size == (360, 120)
    # The same slide exports to the same bytes, so nothing downstream reruns,
    # even a second later, since the time it's saved is left out
    import time

    time.sleep(1.1)
    assert (
        gs.get_slide_export(deck_pdf, 1, bounds, [720.0, 405.0], "a.pdf")
        == pdf
    )
    whole = gs.get_slide_export(
        deck_pdf, 0, [0, 0, 720, 405], [720.0, 405.0], "a.pdf"
    )
    assert pdfium.PdfDocument(whole)[0].get_size() == pytest.approx((720, 405))


def test_client_slides():
    pid = "deck"
    slides_url = f"{gs.SLIDES_API_URL}/{pid}"
    emu = gs.EMU_PER_POINT

    def size(w, h):
        return {
            "width": {"magnitude": w * emu, "unit": "EMU"},
            "height": {"magnitude": h * emu, "unit": "EMU"},
        }

    def notes(text, notes_id):
        content = [{"textRun": {"content": text}}] if text else []
        return {
            "notesPage": {
                "notesProperties": {"speakerNotesObjectId": notes_id},
                "pageElements": [
                    {
                        "objectId": notes_id,
                        "shape": {"text": {"textElements": content}},
                    }
                ],
            }
        }

    deck = {
        "pageSize": size(720, 405),
        "slides": [
            {
                # Only empty placeholders, so nothing is drawn
                "objectId": "title",
                "pageElements": [
                    {
                        "objectId": "t",
                        "size": size(600, 100),
                        "shape": {"placeholder": {"type": "TITLE"}},
                    }
                ],
                "slideProperties": notes("", "n1"),
            },
            {
                "objectId": "diagram",
                "pageElements": [
                    # A box in EMU, and a group moved by its own transform,
                    # whose child is scaled, in points
                    {
                        "objectId": "box",
                        "size": size(100, 50),
                        "transform": {
                            "scaleX": 1,
                            "scaleY": 1,
                            "translateX": 200 * emu,
                            "translateY": 100 * emu,
                            "unit": "EMU",
                        },
                        "shape": {"shapeType": "RECTANGLE"},
                    },
                    {
                        "objectId": "group",
                        "transform": {
                            "scaleX": 1,
                            "scaleY": 1,
                            "translateX": 400,
                            "translateY": 150,
                            "unit": "PT",
                        },
                        "elementGroup": {
                            "children": [
                                {
                                    "objectId": "child",
                                    "size": {
                                        "width": {
                                            "magnitude": 50,
                                            "unit": "PT",
                                        },
                                        "height": {
                                            "magnitude": 20,
                                            "unit": "PT",
                                        },
                                    },
                                    "transform": {
                                        "scaleX": 2,
                                        "scaleY": 2,
                                        "unit": "PT",
                                    },
                                }
                            ]
                        },
                    },
                    # Hanging off the slide's right edge
                    {
                        "objectId": "arrow",
                        "size": size(100, 10),
                        "transform": {
                            "scaleX": 1,
                            "scaleY": 1,
                            "translateX": 680 * emu,
                            "translateY": 120 * emu,
                            "unit": "EMU",
                        },
                    },
                ],
                "slideProperties": notes("calkit:figures/a.pdf\n", "n2")
                | {"isSkipped": True},
            },
        ],
    }
    batches = []

    def batch_update(kwargs):
        batches.append(kwargs["json"]["requests"])
        return FakeResponse()

    client = gs.Client("token")
    client.http = FakeHttp(  # type: ignore[assignment]
        {
            ("get", slides_url): FakeResponse(body=deck),
            ("post", f"{slides_url}:batchUpdate"): batch_update,
        }
    )
    assert client.get_slides(pid) == {
        "page_size": [720.0, 405.0],
        "slides": [
            {
                "id": "title",
                "notes": "",
                "notes_id": "n1",
                "is_skipped": False,
                "bounds": None,
            },
            {
                "id": "diagram",
                "notes": "calkit:figures/a.pdf\n",
                "notes_id": "n2",
                "is_skipped": True,
                "bounds": [200.0, 100.0, 720.0, 190.0],
            },
        ],
    }
    # Only the tags not already in a slide's notes are added
    tags = {
        "figures/a.pdf": "diagram",
        "figures/a.png": "diagram",
        "figures/b.pdf": "title",
        "figures/c.pdf": "missing",
    }
    assert client.tag_slides(pid, tags) == 2
    assert batches[-1] == [
        {
            "insertText": {
                "objectId": "n2",
                "insertionIndex": 0,
                "text": "calkit:figures/a.png\n",
            }
        },
        {
            "insertText": {
                "objectId": "n1",
                "insertionIndex": 0,
                "text": "calkit:figures/b.pdf\n",
            }
        },
    ]
    n_batches = len(batches)
    assert client.tag_slides(pid, {"figures/a.pdf": "diagram"}) == 0
    assert len(batches) == n_batches


def test_components(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tag = "calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f"
    # A presentation's components are found by their alt text titles
    pid = "deck"
    slides_url = f"{gs.SLIDES_API_URL}/{pid}"

    def text(content):
        return {"textElements": [{"textRun": {"content": c}} for c in content]}

    def cell(content):
        return {"text": text(content)}

    deck = {
        "slides": [
            {
                "objectId": "s1",
                "pageElements": [
                    {
                        "objectId": "img",
                        "title": "calkit:figures/rates.png?kind=figure",
                        "image": {},
                    },
                    {
                        "objectId": "box",
                        "title": tag,
                        "shape": {"text": text(["0.11\n"])},
                    },
                    {"objectId": "plain", "shape": {"text": text(["Hi\n"])}},
                    {
                        "objectId": "own",
                        "title": "calkit://calkit.io/me/wake/figures/a.png"
                        "?kind=figure",
                        "image": {},
                    },
                    {
                        "objectId": "other",
                        "title": "calkit://calkit.io/bob/x/figures/a.png"
                        "?kind=figure",
                        "image": {},
                    },
                    {
                        "objectId": "group",
                        "elementGroup": {
                            "children": [
                                {
                                    "objectId": "empty",
                                    "title": "calkit:results/wake.json?kind=value&key=case.n",
                                    "shape": {},
                                }
                            ]
                        },
                    },
                    {
                        "objectId": "tbl",
                        "title": "calkit:t.csv?kind=table",
                        "table": {
                            "tableRows": [
                                {"tableCells": [cell(["a\n"]), cell(["\n"])]}
                            ]
                        },
                    },
                    {
                        "objectId": "named",
                        "title": "calkit:?kind=value&name=n",
                        "shape": {"text": text(["2\n"])},
                    },
                    {
                        "objectId": "res",
                        "title": "calkit:?kind=result&name=wake",
                        "table": {
                            "tableRows": [
                                {"tableCells": [cell(["n\n"]), cell(["2\n"])]}
                            ]
                        },
                    },
                    {
                        "objectId": "one",
                        "title": "calkit:?kind=result&name=wake&key=n",
                        "shape": {"text": text(["1\n"])},
                    },
                ],
            }
        ]
    }
    http = FakeHttp(
        {
            ("get", slides_url): FakeResponse(body=deck),
            ("get", f"{gs.DRIVE_API_URL}/{pid}"): FakeResponse(
                body={
                    "id": pid,
                    "name": "Deck",
                    "mimeType": gs.FILE_KINDS["presentation"].mime_type,
                    "modifiedTime": "t2",
                }
            ),
            ("post", f"{slides_url}:batchUpdate"): FakeResponse(),
        }
    )
    client = gs.Client("token")
    client.http = http
    # Names aren't looked up, nor projects checked, since the hub finding
    # them doesn't hold the project, and only the kinds released CLIs know
    # are found unless more are asked for
    found = {c["element_id"]: c for c in client.get_components(pid)}
    assert set(found) == {
        "img",
        "box",
        "own",
        "other",
        "empty",
        "tbl",
        "named",
    }
    assert (found["named"]["name"], found["named"]["path"]) == ("n", "")
    assert found["own"]["path"] == "figures/a.png"
    assert found["own"]["project"] == "calkit://calkit.io/me/wake"
    assert found["img"]["kind"] == "figure"
    assert found["box"] == {
        "kind": "value",
        "path": "results/wake.json",
        "name": None,
        "key": "mean_deficit",
        "format": ".2f",
        "project": None,
        "slide_id": "s1",
        "element_id": "box",
        "tag": tag,
        "text": "0.11",
    }
    found = {
        c["element_id"]: c for c in client.get_components(pid, ["result"])
    }
    assert set(found) == {"res", "one"}
    # One that's a single value is text
    assert found["one"]["text"] == "1" and "rows" not in found["one"]
    assert (found["res"]["name"], found["res"]["path"]) == ("wake", "")
    found = {c["element_id"]: c for c in client.get_components(pid)}
    assert found["empty"]["text"] == ""
    assert found["tbl"]["rows"] == [["a", ""]]
    # What's already right is left alone, so an unchanged presentation
    # isn't edited
    n_calls = len(http.calls)
    resp = client.put_components(pid, values={tag: "0.11"}, tables={})
    assert resp["values"] == 0
    assert not any(c[0] == "post" for c in http.calls[n_calls:])
    # Values replace a text box's text, keeping its style, and tables grow
    # to fit their rows and columns
    resp = client.put_components(
        pid,
        values={
            tag: "0.12",
            "calkit:results/wake.json?kind=value&key=case.n": "3",
            "calkit:?kind=value&name=n": "2",
            "calkit:?kind=result&name=wake&key=n": "2",
        },
        tables={
            "calkit:t.csv?kind=table": [["a", "b"], ["1", "2"]],
            "calkit:?kind=result&name=wake": [["n", "2"]],
        },
    )
    # Results are put in too, here unchanged
    assert resp == {"values": 3, "tables": 1, "modified_time": "t2"}
    batch = http.calls[-2][2]["json"]["requests"]
    assert batch[:2] == [
        {
            "insertText": {
                "objectId": "box",
                "text": "0.12",
                "insertionIndex": 0,
            }
        },
        {
            "deleteText": {
                "objectId": "box",
                "textRange": {"type": "FROM_START_INDEX", "startIndex": 4},
            }
        },
    ]
    assert batch[2] == {"insertText": {"objectId": "empty", "text": "3"}}
    assert batch[3] == {
        "insertTableRows": {
            "tableObjectId": "tbl",
            "cellLocation": {"rowIndex": 0},
            "insertBelow": True,
            "number": 1,
        }
    }
    assert {
        "insertText": {"objectId": "one", "text": "2", "insertionIndex": 0}
    } in batch
    cells_set = [
        (r[k]["cellLocation"]["rowIndex"], r[k]["cellLocation"]["columnIndex"])
        for r in batch[4:]
        for k in r
        if k == "insertText" and "cellLocation" in r[k]
    ]
    assert cells_set == [(0, 1), (1, 0), (1, 1)]


def test_get_cached_figures(tmp_path: Path) -> None:
    path = str(tmp_path / "main.tex")
    with open(path, "w") as f:
        f.write("a")
    n_finds = 0

    def find(record):
        nonlocal n_finds
        n_finds += 1
        record(path)
        return []

    key = ("test", path)
    # Just written, it could change again within its timestamps' tick, so
    # it's read every time
    gs.get_cached_figures(key, find)
    gs.get_cached_figures(key, find)
    assert n_finds == 2
    # Once older than that, it's read again only when it changes
    old = time.time() - 10
    os.utime(path, (old, old))
    gs.get_cached_figures(key, find)
    gs.get_cached_figures(key, find)
    assert n_finds == 3
    with open(path, "w") as f:
        f.write("bb")
    os.utime(path, (old + 1, old + 1))
    gs.get_cached_figures(key, find)
    assert n_finds == 4


def test_get_figure_stages(tmp_path: Path) -> None:
    from calkit.markdown import expand_ck_info

    deck = "https://docs.google.com/presentation/d/deck1/edit"
    drawing = "https://docs.google.com/drawings/d/draw1/edit"
    drawing2 = "https://docs.google.com/drawings/d/draw2/edit"
    sheet = "https://docs.google.com/spreadsheets/d/sheet1/edit"
    doc = "https://docs.google.com/document/d/doc1/edit"
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{calkit}\n"
        "\\begin{document}\n"
        f"\\ckfigure[width=1cm,google-slides={{{deck}#slide=id.g1}}]"
        "{figures/setup.png}\n"
        "\\input{methods}\n"
        "% \\ckfigure[google-drawings=https://x]{figures/commented.png}\n"
        "\\ckfigure[width=1cm]{figures/plot.png}\n"
        "\\end{document}\n"
    )
    # Two slides of one deck are one stage's, named for the first, and one
    # written in another command's argument has its # escaped
    (tmp_path / "paper" / "methods.tex").write_text(
        f"\\ckfigure[google-slides={deck}, slide=id.g2]{{figures/rig.pdf}}\n"
        f"\\fbox{{\\ckfigure[google-drawings={drawing}\\#x]"
        "{figures/sketch.svg}}\n"
        # A macro's parameter is only known where it's used
        "\\newcommand{\\myfig}[1]"
        f"{{\\ckfigure[google-drawings={drawing}]{{#1}}}}\n"
        # Nor is one shown as code, left out, or commented after a line
        # break a figure
        "\\begin{verbatim}\n"
        "\\ckfigure[google-drawings=https://x]{figures/code.png}\n"
        "\\end{verbatim}\n"
        "\\iffalse\\ckfigure[google-drawings=https://x]{figures/no.png}\\fi\n"
        "a \\\\% \\ckfigure[google-drawings=https://x]{figures/br.png}\n"
    )
    # Another document showing the same figure from the same source doesn't
    # export it again, and since it isn't frozen, neither is the export
    (tmp_path / "talk").mkdir()
    (tmp_path / "talk" / "main.tex").write_text(
        "\\documentclass{beamer}\n"
        "\\usepackage{calkit}\n"
        f"\\ckfigure[google-slides={deck},slide=g1]{{figures/setup.png}}\n"
    )
    (tmp_path / "report.qmd").write_text(
        "# Report\n\n"
        f'::: {{.ckfigure src="figures/table.pdf" google-sheets="{sheet}"}}\n'
        "Table\n:::\n\n"
        # A second file's figure of the same name is given another, and a
        # name is made from one that can't start a stage's
        f'::: {{.ckfigure src="figures/b/table.pdf" google-docs="{doc}" '
        'stage-name="notes"}\n:::\n\n'
        '::: {.ckfigure src="figures/_sketch.png" '
        f'google-drawings="{drawing2}"}}\n:::\n\n'
        "```\n"
        f'::: {{.ckfigure src="figures/example.pdf" google-docs="{doc}"}}\n'
        "```\n"
    )
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "myst.yml").write_text("version: 1\nproject: {}\n")
    # Figures in a file an entry only includes are found, as are those in
    # one with a named value
    (tmp_path / "site" / "index.md").write_text(":::{include} part.md\n:::\n")
    (tmp_path / "site" / "part.md").write_text(
        "# Site\n\n"
        "We ran {ckvalue}`metrics n` trials.\n\n"
        "```{ckfigure} figures/doc.pdf\n"
        f":google-docs: {doc}\n"
        "```\n"
    )
    ck_info: dict = {
        "results": [{"name": "metrics", "path": "results/metrics.json"}],
        "pipeline": {
            "stages": {
                "paper": {
                    "kind": "latex",
                    "environment": "_system",
                    "target_path": "paper/main.tex",
                    "frozen": True,
                },
                "talk": {
                    "kind": "latex",
                    "environment": "_system",
                    "target_path": "talk/main.tex",
                },
                "report": {
                    "kind": "quarto",
                    "environment": "_system",
                    "target_path": "report.qmd",
                },
                "site": {
                    "kind": "myst",
                    "environment": "_system",
                    "target_path": "site",
                },
            }
        },
    }
    expected = {
        "paper/setup": {
            "kind": "google-slides-export",
            "url": deck,
            "outputs": [
                {"path": "figures/setup.png", "storage": "git", "slide": "g1"},
                {"path": "figures/rig.pdf", "storage": "git", "slide": "g2"},
            ],
        },
        "paper/sketch": {
            "kind": "google-drawings-export",
            "url": drawing,
            "outputs": [{"path": "figures/sketch.svg", "storage": "git"}],
            "frozen": True,
        },
        "report/table": {
            "kind": "google-sheets-export",
            "url": sheet,
            "outputs": [{"path": "figures/table.pdf", "storage": "git"}],
        },
        "report/notes": {
            "kind": "google-docs-export",
            "url": doc,
            "outputs": [{"path": "figures/b/table.pdf", "storage": "git"}],
        },
        "report/sketch": {
            "kind": "google-drawings-export",
            "url": drawing2,
            "outputs": [{"path": "figures/_sketch.png", "storage": "git"}],
        },
        "site/doc": {
            "kind": "google-docs-export",
            "url": doc,
            "outputs": [{"path": "figures/doc.pdf", "storage": "git"}],
        },
    }
    assert gs.get_figure_stages(ck_info, wdir=str(tmp_path)) == expected
    assert gs.get_document_stages(ck_info, wdir=str(tmp_path)) == expected
    # They're added to the pipeline like any other stage
    stages = expand_ck_info(ck_info, wdir=str(tmp_path)).ck_info["pipeline"][
        "stages"
    ]
    assert {k: stages[k] for k in expected} == expected
    assert "paper" in stages
    # Expanding again finds the same stages
    again = expand_ck_info(
        {"pipeline": {"stages": stages}}, wdir=str(tmp_path)
    )
    assert again.ck_info["pipeline"]["stages"] == stages
    # What several documents show is frozen once they all are, and always
    # runs if any does
    both = {"frozen": True, "always_run": True}
    shared = gs.get_figure_stages(
        {
            "pipeline": {
                "stages": ck_info["pipeline"]["stages"]
                | {"talk": ck_info["pipeline"]["stages"]["talk"] | both}
            }
        },
        wdir=str(tmp_path),
    )
    assert shared["paper/setup"] == expected["paper/setup"] | both
    assert "always_run" not in shared["paper/sketch"]
    # A figure another kind of stage makes can't be exported too
    with pytest.raises(
        ValueError,
        match="paper/methods.tex, line 2: figures/sketch.svg is also made "
        "by stage 'draw'",
    ):
        gs.get_figure_stages(
            {
                "pipeline": {
                    "stages": {
                        "draw": {
                            "kind": "shell-command",
                            "outputs": ["figures/sketch.svg"],
                        }
                    }
                    | ck_info["pipeline"]["stages"]
                }
            },
            wdir=str(tmp_path),
        )
    # But not one from another source
    talk = (tmp_path / "talk" / "main.tex").read_text()
    (tmp_path / "talk" / "main.tex").write_text(talk.replace("g1", "g3"))
    with pytest.raises(
        ValueError, match="Stage 'talk': .* different source by stage 'paper'"
    ):
        gs.get_figure_stages(ck_info, wdir=str(tmp_path))
    # Restored to the same size, it's only seen as changed if its time is,
    # which on Windows can be within the clock's resolution
    talk_path = tmp_path / "talk" / "main.tex"
    talk_path.write_text(talk)
    stat = talk_path.stat()
    os.utime(talk_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    # What's wrong with one is said where it's written
    main = (tmp_path / "paper" / "main.tex").read_text()
    for option, match in [
        (f"google-drawings={deck}", "so give it with google-slides="),
        (f"google-slides={deck},google-docs={doc}", "more than one source"),
        ("slide=g1", "not its presentation"),
        (f"google-drawings={drawing},slide=g1", "Only a presentation"),
        ("google-docs=https://example.com/a", "Not a Google"),
        (
            f"google-slides={deck},slide=g5,stage-name=a]{{x.png}}"
            f"\\ckfigure[google-slides={deck},slide=g6,stage-name=b",
            "named both 'a' and 'b'",
        ),
    ]:
        (tmp_path / "paper" / "main.tex").write_text(
            main.replace("width=1cm]{figures/plot.png}", option + "]{a.png}")
        )
        with pytest.raises(ValueError, match=match) as e:
            gs.get_figure_stages(ck_info, wdir=str(tmp_path))
        assert "Stage 'paper': paper/main.tex, line 7" in str(e.value)
    (tmp_path / "paper" / "main.tex").write_text(
        main.replace(
            "width=1cm]{figures/plot.png}", f"google-docs={doc}]{{a}}"
        )
    )
    with pytest.raises(ValueError, match="needs its extension"):
        gs.get_figure_stages(ck_info, wdir=str(tmp_path))
    # A later figure can name its file's stage
    (tmp_path / "paper" / "main.tex").write_text(
        main.replace(
            "width=1cm]{figures/plot.png}",
            f"google-slides={deck},slide=g5,stage-name=deck]{{x.png}}",
        )
    )
    renamed = gs.get_figure_stages(ck_info, wdir=str(tmp_path))
    assert "paper/setup" not in renamed
    assert len(renamed["paper/deck"]["outputs"]) == 3
    # Including what's only known once figures are grouped, and in a file
    # with line breaks only some tools count
    (tmp_path / "paper" / "main.tex").write_text(
        main.replace("\\begin{document}", "\\begin{document}\f\u2028").replace(
            "width=1cm]{figures/plot.png}", f"google-docs={doc}]{{a.png}}"
        ),
        encoding="utf-8",
    )
    with pytest.raises(
        ValueError,
        match="paper/main.tex, line 7: Google Docs can't export a.png",
    ):
        gs.get_figure_stages(ck_info, wdir=str(tmp_path))
    (tmp_path / "paper" / "main.tex").write_text(main)
    # As it is in Quarto and MyST
    report = (tmp_path / "report.qmd").read_text()
    (tmp_path / "report.qmd").write_text(
        report.replace('google-sheets="', 'google-docs="')
    )
    with pytest.raises(
        ValueError, match="report.qmd, line 3: .* google-sheets="
    ):
        gs.get_figure_stages(ck_info, wdir=str(tmp_path))
    (tmp_path / "report.qmd").write_text(report)
    part = (tmp_path / "site" / "part.md").read_text()
    (tmp_path / "site" / "part.md").write_text(
        part.replace(":google-docs:", ":slide: g1\n:google-docs:")
    )
    with pytest.raises(ValueError, match="site/part.md, line 5: Only a"):
        gs.get_figure_stages(ck_info, wdir=str(tmp_path))
    (tmp_path / "site" / "part.md").write_text(part)
    # A figure a stage in the pipeline or a Markdown file already exports
    # from the same source is left to it
    (tmp_path / "README.md").write_text(
        f"<!-- calkit google-drawings-export {drawing} -->\n"
        "![Sketch](figures/sketch.svg)\n"
    )
    others: dict[str, dict] = {
        "export-rig": {
            "kind": "google-slides-export",
            "url": deck,
            "outputs": [{"path": "figures/rig.pdf", "slide": "g2"}],
        },
        "readme": {"kind": "markdown", "target_path": "README.md"},
    }
    with_others: dict = {
        "environments": None,
        "pipeline": {"stages": ck_info["pipeline"]["stages"] | others},
    }
    figure_stages = gs.get_figure_stages(with_others, wdir=str(tmp_path))
    assert "paper/sketch" not in figure_stages
    assert figure_stages["paper/setup"]["outputs"] == [
        {"path": "figures/setup.png", "storage": "git", "slide": "g1"}
    ]
    stages = expand_ck_info(with_others, wdir=str(tmp_path)).ck_info[
        "pipeline"
    ]["stages"]
    assert "readme/sketch" in stages and "paper/sketch" not in stages
    others["export-rig"]["outputs"][0]["slide"] = "g7"
    with pytest.raises(
        ValueError,
        match="paper/methods.tex, line 1: .* by stage 'export-rig'",
    ):
        gs.get_figure_stages(with_others, wdir=str(tmp_path))
    # A stage of the same name is a conflict
    ck_info["pipeline"]["stages"]["paper/sketch"] = {"kind": "shell-command"}
    with pytest.raises(ValueError, match="conflicts with an existing"):
        expand_ck_info(ck_info, wdir=str(tmp_path))
    # A document that doesn't load calkit.sty can't show any
    (tmp_path / "paper" / "main.tex").write_text(
        main.replace("\\usepackage{calkit}\n", "")
    )
    del ck_info["pipeline"]["stages"]["paper/sketch"]
    assert "paper/setup" not in gs.get_figure_stages(
        ck_info, wdir=str(tmp_path)
    )


def test_cli_files(tmp_dir, monkeypatch):
    subprocess.run(["calkit", "init"], check=True)
    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    url = f"https://docs.google.com/presentation/d/{pid}/edit"
    other = "2AbCdEfGhIjKlMnOpQrStUv"
    decks = {
        pid: {
            "id": pid,
            "title": "Poster",
            "kind": "presentation",
            "url": url,
            "modified_time": "t1",
        },
        other: {
            "id": other,
            "title": "Talk",
            "kind": "presentation",
            "url": f"https://docs.google.com/presentation/d/{other}/edit",
            "modified_time": "t1",
        },
    }
    posted = []

    # What the presentation shows, which is nothing at first
    components = []
    put = []

    def hub_get(path, **kwargs):
        if path.endswith("/components"):
            # Released CLIs ask for only the first kinds there were
            assert "values" in kwargs["params"]["kinds"]
            return [dict(c) for c in components]
        if path.endswith("/export"):
            fmt = kwargs["params"]["format"]

            class Resp:
                content = f"{fmt} of {decks[pid]['modified_time']}".encode()

            return Resp()
        return dict(decks[path.split("/")[-1]])

    def hub_post(path, **kwargs):
        posted.append((path, kwargs))
        if path == "/user/google/presentations":
            return dict(decks[pid], title=kwargs["json"]["title"])
        # Putting a figure in edits the presentation
        decks[pid]["modified_time"] = "t2"
        return {"replaced": 0, "added": True, "modified_time": "t2"}

    def hub_put(path, **kwargs):
        put.append((path, kwargs["json"]))
        return {
            "values": len(kwargs["json"]["values"]),
            "tables": len(kwargs["json"]["tables"]),
            "modified_time": decks[pid]["modified_time"],
        }

    monkeypatch.setattr(calkit.hub, "get", hub_get)
    monkeypatch.setattr(calkit.hub, "post", hub_post)
    monkeypatch.setattr(calkit.hub, "put", hub_put)
    monkeypatch.setattr(calkit.google, "EDIT_WAIT_SECONDS", 0)
    os.makedirs("figures")
    with open("figures/rates.png", "wb") as f:
        f.write(b"png")
    res = runner.invoke(
        new_app,
        [
            "google-slides",
            "--title",
            "My poster",
            "--path",
            "poster/poster.pdf",
            "--kind",
            "poster",
            "--figure",
            "figures/rates.png",
        ],
    )
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["presentations"] == [
        {
            "path": "poster/poster.pdf",
            "title": "My poster",
            "kind": "poster",
        }
    ]
    assert ck_info["pipeline"]["stages"]["export-poster"] == {
        "kind": "google-slides-export",
        "url": url,
        "inputs": ["figures/rates.png"],
        "outputs": ["poster/poster.pdf", "poster/poster.pptx"],
    }
    edit_time_path = f".calkit/google/{pid}.json"
    with open(edit_time_path) as f:
        assert json.load(f) == {"modified_time": "t1"}
    repo = calkit.git.get_repo()
    assert (
        repo.head.commit.message.strip()
        == "Add poster/poster.pdf from Google Slides"
    )
    assert not repo.git.status("--porcelain", edit_time_path)
    # The same path or stage can't be added twice
    res = runner.invoke(
        import_app, ["google-slides", url, "-o", "poster/poster.pdf"]
    )
    assert res.exit_code != 0
    assert "already exists" in res.output
    # Nor can an output of another stage, and a presentation that can't be
    # added isn't created first
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"]["stages"]["build-notes"] = {
        "kind": "shell-command",
        "command": "echo",
        "environment": "_system",
        "outputs": ["notes.pptx"],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    n_posted = len(posted)
    res = runner.invoke(
        new_app, ["google-slides", "--title", "Notes", "--path", "notes.pdf"]
    )
    assert res.exit_code != 0
    assert "notes.pptx is already an output of stage 'build-notes'" in (
        res.output
    )
    assert len(posted) == n_posted
    res = runner.invoke(
        import_app,
        [
            "google-slides",
            decks[other]["url"],
            "-o",
            "talk.pdf",
            "--no-commit",
            "--no-run",
        ],
    )
    assert res.exit_code == 0, res.output
    stages = calkit.load_calkit_info()["pipeline"]["stages"]
    assert stages["export-talk"]["outputs"] == ["talk.pdf"]
    # Exporting puts the figures in first, then records that edit
    res = runner.invoke(
        export_app,
        [
            "google-slides",
            url,
            "-o",
            "poster/poster.pdf",
            "-o",
            "poster/poster.pptx",
            "--figure",
            "figures/rates.png",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Added figures/rates.png to the first slide" in res.output
    assert posted[-1][1]["params"] == {"path": "figures/rates.png"}
    with open("poster/poster.pdf") as f:
        assert f.read() == "pdf of t2"
    with open("poster/poster.pptx") as f:
        assert f.read() == "pptx of t2"
    with open(edit_time_path) as f:
        assert json.load(f) == {"modified_time": "t2"}
    # Exporting what's already there keeps the file, so nothing downstream
    # of it reruns
    mtime = os.path.getmtime("poster/poster.pdf")
    res = runner.invoke(
        export_app, ["google-slides", url, "-o", "poster/poster.pdf"]
    )
    assert res.exit_code == 0, res.output
    assert "poster/poster.pdf is unchanged, so it was kept" in res.output
    assert os.path.getmtime("poster/poster.pdf") == mtime

    # The edit time recorded is from before exporting, so an edit made while
    # exporting is seen next time
    def hub_get_edited(path, **kwargs):
        resp = hub_get(path, **kwargs)
        if path.endswith("/export"):
            decks[pid]["modified_time"] = "t4"
        return resp

    monkeypatch.setattr(calkit.hub, "get", hub_get_edited)
    res = runner.invoke(
        export_app, ["google-slides", url, "-o", "poster/poster.pdf"]
    )
    assert res.exit_code == 0, res.output
    with open(edit_time_path) as f:
        assert json.load(f) == {"modified_time": "t2"}
    monkeypatch.setattr(calkit.hub, "get", hub_get)
    # Only a presentation edited since is reported
    ck_info = calkit.load_calkit_info()
    assert record_edit_times(ck_info) == ["export-poster"]
    assert record_edit_times(ck_info) == []
    decks[other]["modified_time"] = "t3"
    assert record_edit_times(ck_info) == ["export-talk"]
    # Only the stages asked about are checked, e.g., those a run can reach
    decks[other]["modified_time"] = "t4"
    assert record_edit_times(ck_info, stage_names={"export-poster"}) == []
    # Nor is a frozen stage's file, which an edit doesn't rerun
    stages = ck_info["pipeline"]["stages"]
    frozen = {"export-talk": stages["export-talk"] | {"frozen": True}}
    assert (
        record_edit_times(ck_info | {"pipeline": {"stages": stages | frozen}})
        == []
    )
    # A quick check, e.g., in calkit status, skips files checked recently
    decks[other]["modified_time"] = "t5"
    assert record_edit_times(ck_info, quick=True) == []
    monkeypatch.setattr(calkit.google, "QUICK_CHECK_TTL_SECONDS", 0)
    assert record_edit_times(ck_info, quick=True) == ["export-talk"]

    # One that can't be checked doesn't stop the others being recorded
    def hub_get_failing(path, **kwargs):
        if path.endswith(other):
            raise RuntimeError("404: Not found")
        return hub_get(path, **kwargs)

    decks[pid]["modified_time"] = "t5"
    monkeypatch.setattr(calkit.hub, "get", hub_get_failing)
    with pytest.raises(RuntimeError, match="404"):
        record_edit_times(ck_info)
    with open(edit_time_path) as f:
        assert json.load(f) == {"modified_time": "t5"}
    # Nor is one that failed a quick check asked for again straight away
    with pytest.raises(RuntimeError, match="404"):
        record_edit_times(ck_info, quick=True)
    monkeypatch.setattr(calkit.google, "QUICK_CHECK_TTL_SECONDS", 300)
    assert record_edit_times(ck_info, quick=True) == []
    monkeypatch.setattr(calkit.google, "QUICK_CHECK_TTL_SECONDS", 0)
    monkeypatch.setattr(calkit.hub, "get", hub_get)
    # A subproject's presentations are checked too
    os.makedirs("sub")
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "export-sub": {
                            "kind": "google-slides-export",
                            "url": url,
                            "outputs": ["sub.pdf"],
                        }
                    }
                }
            },
            f,
        )
    ck_info["subprojects"] = [{"path": "sub"}]
    decks[pid]["modified_time"] = "t6"
    assert record_edit_times(ck_info) == [
        "export-poster",
        "sub/dvc.yaml:export-sub",
    ]
    with open(f"sub/.calkit/google/{pid}.json") as f:
        assert json.load(f) == {"modified_time": "t6"}
    res = runner.invoke(app, ["pull", "google"])
    assert res.exit_code == 0, res.output
    assert "Git pulling" not in res.output
    assert "No Google files were edited" in res.output
    # A drawing is exported like any other file, its exports are figures,
    # and nothing can be put in it
    did = "3DrAwInGiDdDdDdDdDdDdD"
    drawing_url = f"https://docs.google.com/drawings/d/{did}/edit"
    decks[did] = {
        "id": did,
        "title": "Overview",
        "kind": "drawing",
        "url": drawing_url,
        "modified_time": "t1",
    }
    res = runner.invoke(
        import_app,
        [
            "google-drawings",
            drawing_url,
            "-o",
            "docs/img/overview.png",
            "--no-run",
        ],
    )
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["figures"] == [
        {"path": "docs/img/overview.png", "title": "Overview"}
    ]
    assert ck_info["pipeline"]["stages"]["export-overview"] == {
        "kind": "google-drawings-export",
        "url": drawing_url,
        "outputs": ["docs/img/overview.png"],
    }
    assert repo.head.commit.message.strip() == (
        "Add docs/img/overview.png from Google Drawings"
    )
    res = runner.invoke(
        export_app,
        ["google-drawings", drawing_url, "-o", "docs/img/overview.png"],
    )
    assert res.exit_code == 0, res.output
    with open("docs/img/overview.png") as f:
        assert f.read() == f"png of {decks[pid]['modified_time']}"
    with open(f".calkit/google/{did}.json") as f:
        assert json.load(f) == {"modified_time": "t1"}
    for args, match in [
        (["-o", "o.csv"], "Google Drawings can't export o.csv"),
        (["-o", "o.png", "--figure", "figures/rates.png"], "No such option"),
    ]:
        res = runner.invoke(
            export_app, ["google-drawings", drawing_url] + args
        )
        assert res.exit_code != 0
        assert match in res.output
    res = runner.invoke(
        import_app,
        ["google-drawings", drawing_url, "-o", "o.png", "--kind", "poster"],
    )
    assert res.exit_code != 0
    assert "No such option" in res.output
    # Each command takes only its own app's files
    for cli, args in [
        (export_app, ["google-slides", drawing_url, "-o", "o.pdf"]),
        (import_app, ["google-docs", url, "-o", "o.pdf"]),
    ]:
        res = runner.invoke(cli, args)
        assert res.exit_code != 0
        assert "Not a Google" in res.output
    # Figures Slides can't show are refused before anything is sent
    n_posted = len(posted)
    res = runner.invoke(
        export_app,
        ["google-slides", url, "-o", "p.pdf", "--figure", "figures/rates.pdf"],
    )
    assert res.exit_code != 0
    assert "PNG, JPEG, or GIF" in res.output
    assert len(posted) == n_posted
    # Text boxes and tables tagged with values and tables from the inputs
    # are filled in, and what it shows is recorded for the hub
    os.makedirs("results", exist_ok=True)
    with open("results/wake.json", "w") as f:
        json.dump({"mean_deficit": 0.12345}, f)
    with open("results/cases.csv", "w") as f:
        f.write("case,u\nA,1.5\n")
    value_tag = (
        "calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f"
    )
    components += [
        {
            "kind": "figure",
            "path": "figures/rates.png",
            "key": None,
            "format": None,
            "slide_id": "s1",
            "element_id": "img",
            "tag": "calkit:figures/rates.png?kind=figure",
        },
        {
            "kind": "value",
            "path": "results/wake.json",
            "key": "mean_deficit",
            "format": ".2f",
            "slide_id": "s1",
            "element_id": "box",
            "tag": value_tag,
            "text": "0.11",
        },
        {
            "kind": "table",
            "path": "results/cases.csv",
            "key": None,
            "format": None,
            "slide_id": "s2",
            "element_id": "tbl",
            "tag": "calkit:results/cases.csv?kind=table",
            "rows": [["old"]],
        },
    ]
    # Anyone who can edit it can tag a text box with any path, so only the
    # stage's inputs are read, e.g., not a file outside the project
    with open("../secret.json", "w") as f:
        json.dump({"token": "s3cret"}, f)
    for path in ["../secret.json", os.path.abspath("../secret.json")]:
        components.append(
            {
                "kind": "value",
                "path": path,
                "key": "token",
                "format": None,
                "slide_id": "s2",
                "element_id": "leak",
                "tag": f"calkit:{path}?kind=value&key=token",
                "text": "",
            }
        )
    res = runner.invoke(
        export_app,
        [
            "google-slides",
            url,
            "-o",
            "poster/poster.pdf",
            "--input",
            "results/wake.json",
        ],
    )
    assert res.exit_code == 0, res.output
    assert put[-1][1] == {"values": {value_tag: "0.12"}, "tables": {}}
    assert "Updated 1 value(s) and 0 table(s)" in res.output
    assert "results/cases.csv isn't an input of the stage" in res.output
    assert "../secret.json?kind=value&key=token' doesn't name a file in" in (
        res.output
    )
    assert "s3cret" not in json.dumps(put)
    os.remove("../secret.json")
    del components[-2:]
    # Declared, it's filled in too
    res = runner.invoke(
        export_app,
        [
            "google-slides",
            url,
            "-o",
            "poster/poster.pdf",
            "--input",
            "results/wake.json",
            "--input",
            "./results/cases.csv",
        ],
    )
    assert res.exit_code == 0, res.output
    assert put[-1][1] == {
        "values": {value_tag: "0.12"},
        "tables": {
            "calkit:results/cases.csv?kind=table": [
                ["case", "u"],
                ["A", "1.5"],
            ]
        },
    }
    assert "Updated 1 value(s) and 1 table(s)" in res.output
    with open(f".calkit/google/{pid}-components.json") as f:
        assert json.load(f) == [
            {
                k: c[k]
                for k in ["kind", "path", "key", "format", "slide_id"]
                + ["element_id"]
            }
            for c in components
        ]
    # A key that isn't there says where it's shown
    components[1] = dict(
        components[1], tag="calkit:results/wake.json?kind=value&key=nope"
    )
    components[1]["key"] = "nope"
    res = runner.invoke(
        export_app,
        [
            "google-slides",
            url,
            "-o",
            "poster/poster.pdf",
            "--input",
            "results/wake.json",
        ],
    )
    assert res.exit_code != 0
    assert "results/wake.json has no nope" in res.output
    assert (
        "text box linked to 'calkit:results/wake.json?kind=value&key=nope'"
        in res.output
    )
    # Names are looked up here, since the hub doesn't hold the project, and
    # results and values are filled in too
    components[1] = dict(components[1], tag=value_tag, key="mean_deficit")
    with open("results/fit.json", "w") as f:
        json.dump({"slope": 2.5, "case": {"n": 3}}, f)
    ck_info = calkit.load_calkit_info()
    ck_info["results"] = [{"path": "results/fit.json", "name": "fit"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    linked = {
        "res": "calkit:?kind=result&name=fit",
        "nested": "calkit:results/fit.json?kind=values&key=case",
        "unnamed": "calkit:?kind=value&name=missing",
        "one": "calkit:?kind=result&name=fit&key=slope&format=.2f",
    }
    for element_id, tag in linked.items():
        kind = tag.partition("kind=")[2].partition("&")[0]
        components.append(
            {
                "kind": kind,
                "path": "results/fit.json" if element_id == "nested" else "",
                "slide_id": "s3",
                "element_id": element_id,
                "tag": tag,
                # As the hub gives them, with nothing for the other shape
                "text": "" if element_id in ("unnamed", "one") else None,
                "rows": None if element_id in ("unnamed", "one") else [[""]],
            }
        )
    res = runner.invoke(
        export_app,
        [
            "google-slides",
            url,
            "-o",
            "poster/poster.pdf",
            "--input",
            "results/wake.json",
            "--input",
            "results/fit.json",
        ],
    )
    assert res.exit_code == 0, res.output
    assert put[-1][1] == {
        "values": {value_tag: "0.12", linked["one"]: "2.50"},
        "tables": {
            linked["res"]: [["slope", "2.5"], ["case.n", "3"]],
            linked["nested"]: [["n", "3"]],
        },
    }
    assert "no value is named 'missing'" in res.output
    components.clear()
    # Without Google connected, someone at a terminal is sent to connect it,
    # and the request is made again once they have
    import webbrowser

    import requests

    connected = [False, False, True]
    opened = []

    def hub_get_accounts(path, **kwargs):
        assert path == "/user/connected-accounts"
        return {"google": connected.pop(0) if len(connected) > 1 else True}

    def hub_post_once(path, **kwargs):
        if not opened:
            resp = requests.Response()
            resp.status_code = 403
            raise requests.HTTPError(
                "403: Connect Google Drive", response=resp
            )
        return {"ok": True}

    monkeypatch.setattr(calkit.hub, "get", hub_get_accounts)
    monkeypatch.setattr(calkit.hub, "post", hub_post_once)
    monkeypatch.setattr(calkit.hub, "get_hub_url", lambda: "http://hub/")
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr("calkit.core.is_tty", lambda: False)
    with pytest.raises(requests.HTTPError):
        get_hub_response("post", "/user/google/presentations")
    assert not opened
    monkeypatch.setattr("calkit.core.is_tty", lambda: True)
    assert get_hub_response("post", "/user/google/presentations") == {
        "ok": True
    }
    assert opened == [
        "http://hub/settings?tab=connected-accounts&connect=google"
    ]
    assert not connected[:-1]
    # A 403 with Google connected is some other refusal, so it's raised
    opened.clear()
    with pytest.raises(requests.HTTPError):
        get_hub_response("post", "/user/google/presentations")
    assert not opened
    # With the project on the hub, the presentation is asked for there, so
    # it's reached through whoever linked it, and through the user's own
    # Google account if the hub doesn't know the project
    asked = []

    def hub_get_project(path, **kwargs):
        asked.append(path)
        if path.startswith("/projects/me/unknown/"):
            resp = requests.Response()
            resp.status_code = 404
            raise requests.HTTPError("404: Not Found", response=resp)
        return {"modified_time": "t9"}

    monkeypatch.setattr(calkit.hub, "get", hub_get_project)
    monkeypatch.setattr(calkit, "detect_project_name", lambda **kw: "me/known")
    assert get_file_response("get", pid, "/export") == {"modified_time": "t9"}
    assert asked == [f"/projects/me/known/google/files/{pid}/export"]
    monkeypatch.setattr(
        calkit, "detect_project_name", lambda **kw: "me/unknown"
    )
    asked.clear()
    get_file_response("get", pid, connect=False)
    assert asked == [
        f"/projects/me/unknown/google/files/{pid}",
        f"/user/google/files/{pid}",
    ]
    asked.clear()
    get_file_response("get", pid, "/edits", connect=False, service="docs")
    assert asked == [
        f"/projects/me/unknown/google/docs/{pid}/edits",
        f"/user/google/docs/{pid}/edits",
    ]
    # A file Calkit can't open yet, e.g., one made in Google Drive, is
    # selected for it in the hub's Google file picker
    selected = []

    def hub_get_unselected(path, **kwargs):
        if path.startswith("/projects/") or not opened:
            resp = requests.Response()
            resp.status_code = 404
            raise requests.HTTPError("404: Not Found", response=resp)
        selected.append(path)
        return {"modified_time": "t10"}

    opened.clear()
    monkeypatch.setattr(calkit.hub, "get", hub_get_unselected)
    assert get_file_response("get", pid) == {"modified_time": "t10"}
    assert opened == [
        f"http://hub/settings?tab=connected-accounts&select_google={pid}"
    ]
    assert selected == [f"/user/google/files/{pid}"] * 2

    # One Google never lets Calkit open says why that may be, once, while
    # waiting, and again when giving up
    def hub_get_blocked(path, **kwargs):
        resp = requests.Response()
        resp.status_code = 404
        raise requests.HTTPError("404: Not Found", response=resp)

    clock = [0.0]
    echoed = []
    with monkeypatch.context() as m:
        m.setattr(calkit.hub, "get", hub_get_blocked)
        m.setattr(time, "monotonic", lambda: clock[0])
        m.setattr(time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
        m.setattr("typer.echo", lambda msg="", **kw: echoed.append(msg))
        with pytest.raises(RuntimeError, match="may also block Calkit"):
            get_file_response("get", pid)
    assert len([e for e in echoed if "may also block Calkit" in e]) == 1
    # Without anyone here to select it, the 404 is raised, saying where to
    opened.clear()
    monkeypatch.setattr("calkit.core.is_tty", lambda: False)
    with pytest.raises(requests.HTTPError) as e:
        get_file_response("get", pid)
    assert str(e.value) == (
        "404: Not Found; select the file for Calkit at "
        f"http://hub/settings?tab=connected-accounts&select_google={pid}"
    )
    assert e.value.response.status_code == 404
    assert not opened

    # Checking for edits before running connects Google for someone at a
    # terminal, after which the other files go through
    def hub_get_unconnected(path, **kwargs):
        if path == "/user/connected-accounts":
            return {"google": bool(opened)}
        resp = requests.Response()
        if path.startswith("/projects/"):
            resp.status_code = 404
            raise requests.HTTPError("404: Not Found", response=resp)
        if not opened:
            resp.status_code = 403
            raise requests.HTTPError("403: Connect Google", response=resp)
        return {"modified_time": "t11"}

    monkeypatch.setattr(calkit.hub, "get", hub_get_unconnected)
    ck_info = calkit.load_calkit_info()
    with pytest.raises(RuntimeError, match="403"):
        record_edit_times(ck_info, connect=True)
    with pytest.raises(RuntimeError, match="403"):
        record_edit_times(ck_info)
    assert not opened
    monkeypatch.setattr("calkit.core.is_tty", lambda: True)
    with pytest.raises(RuntimeError, match="403"):
        record_edit_times(ck_info)
    assert not opened
    assert "export-poster" in record_edit_times(ck_info, connect=True)
    assert opened == [
        "http://hub/settings?tab=connected-accounts&connect=google"
    ]
    with open(edit_time_path) as f:
        assert json.load(f) == {"modified_time": "t11"}
    # Adding one links it to the project on the hub, which a hub that
    # doesn't know the project quietly doesn't
    linked = []

    def hub_post_link(path, **kwargs):
        linked.append(path)
        if "unknown" in path:
            resp = requests.Response()
            resp.status_code = 404
            raise requests.HTTPError("404: Not Found", response=resp)
        return {}

    monkeypatch.setattr(calkit.hub, "post", hub_post_link)
    link_file(pid)
    monkeypatch.setattr(calkit, "detect_project_name", lambda **kw: "me/known")
    link_file(pid)
    assert linked == [
        f"/projects/me/unknown/google/files/{pid}",
        f"/projects/me/known/google/files/{pid}",
    ]
    # So is one only the user's own account reaches, when asked for, e.g.,
    # by an export of one a Markdown file shows, but not one the project
    # reaches already
    linked.clear()

    def hub_get_unlinked(path, **kwargs):
        if path.startswith("/projects/me/known/"):
            resp = requests.Response()
            resp.status_code = 404
            raise requests.HTTPError("404: Not Found", response=resp)
        return {"modified_time": "t12"}

    monkeypatch.setattr(calkit.hub, "get", hub_get_unlinked)
    get_file_response("get", pid)
    assert linked == []
    get_file_response("get", pid, link=True)
    assert linked == [f"/projects/me/known/google/files/{pid}"]
    monkeypatch.setattr(calkit.hub, "get", lambda path, **kw: {})
    get_file_response("get", pid, link=True)
    assert len(linked) == 1


def test_cli_slide_figures(tmp_dir, monkeypatch):
    import io

    import pypdfium2 as pdfium

    subprocess.run(["calkit", "init"], check=True)
    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    url = f"https://docs.google.com/presentation/d/{pid}/edit"
    doc = pdfium.PdfDocument.new()
    doc.new_page(720, 405)
    doc.new_page(720, 405)
    buf = io.BytesIO()
    doc.save(buf)
    slides = [
        {
            "id": "title",
            "notes": "",
            "notes_id": "n1",
            "is_skipped": False,
            "bounds": None,
        },
        {
            "id": "s2",
            "notes": "",
            "notes_id": "n2",
            "is_skipped": False,
            "bounds": [200.0, 100.0, 560.0, 220.0],
        },
    ]
    tagged = []
    # The edit times Google gives, the last of them from then on
    edit_times = ["t1"]

    def hub_get(path, **kwargs):
        if path.endswith("/components"):
            return []
        if path.endswith("/slides"):
            return {"page_size": [720.0, 405.0], "slides": slides}
        if path.endswith("/export"):
            return SimpleNamespace(content=buf.getvalue())
        return {
            "id": pid,
            "title": "Diagrams",
            "kind": "presentation",
            "url": url,
            "modified_time": edit_times.pop(0)
            if len(edit_times) > 1
            else edit_times[0],
        }

    def hub_post(path, **kwargs):
        tagged.append(kwargs["json"]["tags"])
        return {"tagged": 1}

    monkeypatch.setattr(calkit.hub, "get", hub_get)
    monkeypatch.setattr(calkit.hub, "post", hub_post)
    monkeypatch.setattr(calkit.google, "EDIT_WAIT_SECONDS", 0)
    # The figure's slide comes from the URL of the slide being viewed
    res = runner.invoke(
        new_app,
        [
            "figure",
            "figures/setup.pdf",
            "--title",
            "Setup",
            "--google-slide",
            url,
        ],
    )
    assert res.exit_code != 0
    assert "doesn't say which slide" in res.output
    for path in ["figures/setup.pdf", "figures/setup.png"]:
        res = runner.invoke(
            new_app,
            [
                "figure",
                path,
                "--title",
                "Setup",
                "--google-slide",
                f"{url}#slide=id.s2",
            ],
        )
        assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["pipeline"]["stages"]["export-diagrams"] == {
        "kind": "google-slides-export",
        "url": url,
        "outputs": [
            {"path": "figures/setup.pdf", "slide": "s2"},
            {"path": "figures/setup.png", "slide": "s2"},
        ],
    }
    assert ck_info["figures"][0] == {
        "path": "figures/setup.pdf",
        "title": "Setup",
    }
    # Its stage is found from the slides the stage exports
    assert (
        calkit.pipeline.get_stage_for_output("figures/setup.pdf", ck_info)
        == "export-diagrams"
    )
    repo = calkit.git.get_repo()
    assert not repo.git.status("--porcelain", ".calkit/google")
    res = runner.invoke(
        new_app,
        [
            "figure",
            "figures/other.pdf",
            "--title",
            "Other",
            "--google-slide",
            f"{url}#slide=id.missing",
        ],
    )
    assert res.exit_code != 0
    assert "no slide 'missing'" in res.output
    # Exporting tags the slide, and crops it to what's drawn, plus a margin
    args = [
        "google-slides",
        url,
        "--slide",
        "figures/setup.pdf=s2",
        "--slide",
        "figures/setup.png=s2",
    ]
    res = runner.invoke(export_app, args)
    assert res.exit_code == 0, res.output
    # Google can be slow to say Calkit's own edit happened, so it's waited
    # for, or the presentation would look edited by someone next time
    slept: list[float] = []
    monkeypatch.setattr(calkit.google, "EDIT_WAIT_SECONDS", 10)
    monkeypatch.setattr(time, "sleep", slept.append)
    edit_times[:] = ["t1", "t1", "t1", "t2"]
    res = runner.invoke(export_app, args)
    assert res.exit_code == 0, res.output
    assert slept == [1, 1]
    with open(f".calkit/google/{pid}.json") as f:
        assert json.load(f) == {"modified_time": "t2"}
    monkeypatch.setattr(calkit.google, "EDIT_WAIT_SECONDS", 0)
    assert tagged[-1] == {
        "figures/setup.pdf": "s2",
        "figures/setup.png": "s2",
    }
    assert pdfium.PdfDocument("figures/setup.pdf")[0].get_size() == (
        pytest.approx((368, 128))
    )
    assert os.path.getsize("figures/setup.png") > 0
    # A slide deleted since is reported, pointing at one tagged for it
    slides[1]["id"] = "copied"
    slides[1]["notes"] = "calkit:figures/setup.pdf\n"
    res = runner.invoke(export_app, args)
    assert res.exit_code != 0
    assert "is 'copied'" in res.output
    res = runner.invoke(export_app, ["google-slides", url, "--slide", "bad"])
    assert res.exit_code != 0
    assert "its figure's path and its ID" in res.output
    # Nothing drawn on the slide can't make a figure
    res = runner.invoke(
        export_app, ["google-slides", url, "--slide", "figures/t.pdf=title"]
    )
    assert res.exit_code != 0
    assert "Nothing is drawn" in res.output


def make_docx(paragraphs: list[str], comments: list[dict]) -> bytes:
    """A Word file as Google exports one, with ``paragraphs`` as XML, and
    comments with IDs from 0.
    """
    ns = (
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/'
        'main" xmlns:w14="http://schemas.microsoft.com/office/word/2010/'
        'wordml" xmlns:w15="http://schemas.microsoft.com/office/word/2012/'
        'wordml"'
    )
    parts = {
        "word/document.xml": f"<w:document {ns}><w:body>"
        + "".join(f"<w:p>{p}</w:p>" for p in paragraphs)
        + "</w:body></w:document>",
        "word/comments.xml": f"<w:comments {ns}>"
        + "".join(
            f'<w:comment w:id="{i}" w:author="{c["author"]}" '
            f'w:date="2026-12-22T17:0{c["minute"]}:00Z">'
            # Known by its last paragraph
            + "".join(
                f'<w:p w14:paraId="{pid}"><w:r><w:t>{t}</w:t></w:r></w:p>'
                for pid, t in zip(
                    [
                        *(
                            f"x{i}_{n}"
                            for n in range(len(c["text"].split("|")) - 1)
                        ),
                        str(i),
                    ],
                    c["text"].split("|"),
                )
            )
            + "</w:comment>"
            for i, c in enumerate(comments)
        )
        + "</w:comments>",
        "word/commentsExtended.xml": f"<w15:commentsEx {ns}>"
        + "".join(
            f'<w15:commentEx w15:paraId="{i}" '
            f'w15:done="{int(c.get("done", False))}"'
            + (f' w15:paraIdParent="{c["parent"]}"' if "parent" in c else "")
            + "/>"
            for i, c in enumerate(comments)
        )
        + "</w15:commentsEx>",
        "word/commentsIds.xml": "<w16cid:commentsIds xmlns:w16cid="
        '"http://schemas.microsoft.com/office/word/2016/wordml/cid">'
        + "".join(
            f'<w16cid:commentId w16cid:paraId="{i}" '
            f'w16cid:durableId="{i + 10:08X}"/>'
            for i in range(len(comments))
        )
        + "</w16cid:commentsIds>",
        "word/tasks.xml": '<Tasks xmlns="http://schemas.microsoft.com/office/'
        'tasks/2019/documenttasks">'
        + "".join(
            f'<Task><Anchor><Comment id="{i + 10}"/></Anchor><History>'
            + "".join(
                f'<Event><Assign userId="{email}"/></Event>'
                if email
                else "<Event><UnassignAll/></Event>"
                for email in c["assigned"]
            )
            + "</History></Task>"
            for i, c in enumerate(comments)
            if "assigned" in c
        )
        + "</Tasks>",
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, content in parts.items():
            z.writestr(name, content)
    return out.getvalue()


def get_run(text: str, *comment_ids: int) -> str:
    return (
        "".join(f'<w:commentRangeStart w:id="{i}"/>' for i in comment_ids)
        + f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'
        + "".join(
            f'<w:commentRangeEnd w:id="{i}"/><w:r><w:commentReference '
            f'w:id="{i}"/></w:r>'
            for i in comment_ids
        )
    )


def test_add_docx_comments():
    markdown = (
        "# Title\n\nUse n\\_blades of 3, not 3.\n\n"
        "1. First\n2. Same\n\n"
        "| Case | Goal |\n| :---- | :---- |\n| Gust | Same |\n"
        "| Ice | **Same** |\n\nSame\n"
    )
    docx = make_docx(
        [
            get_run("Title"),
            get_run("Use n_blades of 3, not ")
            + get_run("3", 0)
            + get_run("."),
            get_run("First"),
            get_run("Same"),
            get_run("Case"),
            get_run("Goal"),
            get_run("Gust", 2, 3),
            get_run("Same"),
            get_run("Ice", 4, 5),
            get_run("Same", 6),
            get_run("Same", 1),
        ],
        [
            {"author": "Ann", "minute": 1, "text": "Why --> 3?"},
            {"author": "Ann", "minute": 2, "text": "Last", "done": True},
            # One thread covering two rows, which Google repeats
            {"author": "Bo", "minute": 3, "text": "Combine these?"},
            {"author": "Ann", "minute": 4, "text": "Yes", "parent": 2},
            {"author": "Bo", "minute": 3, "text": "Combine these?"},
            {"author": "Ann", "minute": 4, "text": "Yes", "parent": 4},
            {"author": "Bo", "minute": 5, "text": "Second row"},
        ],
    )
    out = gs.add_docx_comments(markdown, docx)
    lines = out.split("\n")
    threads = calkit.latex.parse_comments(lines, "x.md")
    assert [
        (
            t.messages(),
            t.highlight,
            t.highlight_occ,
            t.resolved,
            t.attrs,
            lines[t.lineno - 1 + t.nlines][:6],
        )
        for t in threads
    ] == [
        ([("Ann", "Why -- > 3?")], "3", 1, False, {}, "Use n\\"),
        (
            [("Bo", "Combine these?"), ("Ann", "Yes")],
            "Gust",
            0,
            False,
            {"also": "Ice"},
            "<!-- C",
        ),
        ([("Bo", "Second row")], "Same", 1, False, {}, "| Case"),
        ([("Ann", "Last")], None, 0, True, {}, "Same"),
    ]
    assert threads[0].entries[0].date == "2026-12-22 17:01"
    # Threads keep their IDs from one export to the next, and nothing else
    # changes
    assert len({t.id for t in threads}) == 4
    assert gs.add_docx_comments(markdown, docx) == out
    for t in reversed(threads):
        del lines[t.lineno - 1 : t.lineno - 1 + t.nlines]
    assert "\n".join(lines) == markdown
    # Nothing to add leaves it alone
    assert gs.add_docx_comments(markdown, make_docx([], [])) == markdown
    assert gs.add_docx_comments("", docx) == ""


def test_add_docx_comments_image():
    """One on an image goes above it, not above its data at the end."""
    images = "[image1]: <data:x>\n\n[image2]: <data:y>"
    markdown = f"One\n\n![][image1]\n\nTwo\n\n![][image2]\n\n{images}"
    for n, image in [(1, "![][image1]"), (3, "![][image2]")]:
        paragraphs = [get_run(t) for t in ["One", "", "Two", ""]]
        paragraphs[n] = get_run("", 0)
        docx = make_docx(
            paragraphs, [{"author": "Ann", "minute": 1, "text": "Source?"}]
        )
        out = gs.add_docx_comments(markdown, docx)
        assert f"    Source?\n-->\n{image}\n" in out
        # Nothing moves in a sync with nothing to do
        assert calkit.google_docs.merge(out, out, out).text == out
    # Several in a row are told apart by which comes first
    markdown = f"One\n\n![][image1]\n\n![][image2]\n\nTwo\n\n{images}"
    drawing = "<w:r><w:drawing/></w:r>"
    for n, image in [(1, "![][image1]"), (3, "![][image2]")]:
        paragraphs = [get_run("One"), drawing, "", drawing, get_run("Two")]
        paragraphs[n] = get_run("", 0) + drawing
        docx = make_docx(
            paragraphs, [{"author": "Ann", "minute": 1, "text": "Source?"}]
        )
        out = gs.add_docx_comments(markdown, docx)
        assert f"    Source?\n-->\n{image}\n" in out


def test_add_docx_comments_assigned():
    docx = make_docx(
        [get_run("One", 0), get_run("Two", 2), get_run("Three", 3)],
        [
            {
                "author": "Ann",
                "minute": 1,
                "text": "Check this|Assigned to a@b.edu",
                "assigned": ["old@b.edu", "a@b.edu"],
                "done": True,
            },
            # Several paragraphs don't make a reply a thread of its own
            {"author": "Bo", "minute": 2, "text": "Yes|Done", "parent": 0},
            # A reply can assign it
            {"author": "Ann", "minute": 3, "text": "Who?"},
            {
                "author": "Ann",
                "minute": 4,
                "text": "Not now",
                "assigned": ["a@b.edu", None],
            },
            {
                "author": "Bo",
                "minute": 5,
                "text": "You",
                "parent": 2,
                "assigned": ["c@d.edu"],
            },
        ],
    )
    out = gs.add_docx_comments("One\n\nTwo\n\nThree\n", docx)
    lines = out.split("\n")
    threads = calkit.latex.parse_comments(lines, "x.md")
    assert [(t.messages(), t.assignee, t.resolved) for t in threads] == [
        ([("Ann", "Check this"), ("Bo", "Yes Done")], "a@b.edu", True),
        ([("Ann", "Who?"), ("Bo", "You")], "c@d.edu", False),
        ([("Ann", "Not now")], None, False),
    ]
    assert " resolved=true assignee=a@b.edu\n" in out
    # Listed with its thread, and kept when it's written again
    listed = calkit.latex.comment_to_dict("x.md", threads[0], [])
    assert listed["assignee"] == "a@b.edu" and not listed["attrs"]
    before = list(lines)
    calkit.latex.write_comment(lines, threads[0])
    assert lines == before


def test_get_comments(monkeypatch):
    from calkit.google import Client

    client = Client("token")
    author = {"displayName": "Ian"}
    made = {"author": author, "createdTime": "2026-12-22T10:00:09.123Z"}
    pages = {
        None: {
            "comments": [
                {
                    "id": "b",
                    **made,
                    "createdTime": "2026-12-23T10:00:00.000Z",
                    "content": "Later",
                    "resolved": True,
                },
                {"id": "gone", **made, "deleted": True},
            ],
            "nextPageToken": "2",
        },
        "2": {
            "comments": [
                {
                    "id": "a",
                    **made,
                    "content": "Why\nso?",
                    "assigneeEmailAddress": "pete@x.test",
                    "quotedFileContent": {
                        "mimeType": "text/html",
                        "value": "<b>a</b> &amp;\nb",
                    },
                    "replies": [
                        {**made, "content": "Because."},
                        {**made, "deleted": True},
                        {**made, "action": "reopen"},
                    ],
                }
            ]
        },
    }

    def get(url, params, timeout):
        assert url.endswith("/files/d/comments")
        # Without which Google refuses it
        assert params["fields"]
        page = pages[params.get("pageToken")]
        return SimpleNamespace(ok=True, status_code=200, json=lambda: page)

    monkeypatch.setattr(client.http, "get", get)
    message = {"author": "Ian", "created": "2026-12-22T10:00:09.123Z"}
    assert client.get_comments("d") == [
        {
            "id": "a",
            **message,
            "text": "Why so?",
            "resolved": False,
            "assignee": "pete@x.test",
            "quoted": "a & b",
            "replies": [{**message, "text": "Because."}],
        },
        {
            "id": "b",
            "author": "Ian",
            "created": "2026-12-23T10:00:00.000Z",
            "text": "Later",
            "resolved": True,
            "assignee": None,
            "quoted": None,
            "replies": [],
        },
    ]


def test_add_detached_comments():
    from calkit.google import add_detached_comments

    def make(id_, author, created, text, **kwargs):
        return {
            "id": id_,
            "author": author,
            "created": created,
            "text": text,
            "resolved": False,
            "replies": [],
            **kwargs,
        }

    exported = (
        "# Title\n\n<!-- COMMENT id=c1 assignee=pete@x.test\n"
        "  Ian (2026-12-22 10:00):\n    @pete@x.test Why?\n-->\nText.\n"
    )
    on_text = "2026-12-22T09:59:59.900Z"
    # One that's on text isn't added again, however Google writes it here
    for comment in [
        make("a", "Ian", on_text, "@pete@x.test Why? Assigned to pete@x.test"),
        make("a", "Ian", on_text, "@Pete Why?"),
        make("a", "Ian B.", on_text, "@pete@x.test Why?"),
        make("r", "Ian", "2026-12-20T10:00:00Z", "Old", resolved=True),
    ]:
        assert add_detached_comments(exported, [comment]) == exported
    # One that isn't goes at the top, with what was said since
    reply = {"author": "Pete", "created": "2026-12-23T08:00:00Z", "text": "OK"}
    detached = make("x", "Ben", "2026-12-21T10:00:00Z", "Hm", replies=[reply])
    out = add_detached_comments(exported, [detached])
    assert out.endswith("-->\n" + exported)
    header, *lines = out.removesuffix(exported).splitlines()
    assert header.endswith(" highlight={detached: true}")
    assert lines == [
        "  Ben (2026-12-21 10:00):",
        "    Hm",
        "  Pete (2026-12-23 08:00):",
        "    OK",
        "-->",
    ]
    # As the same thread as it was in the file
    known = (
        "Text.\n\n<!-- COMMENT id=c9\n  Ben (2026-12-21 10:00):\n    Hm\n"
        "-->\nMore.\n"
    )
    assert "id=c9 " in add_detached_comments(exported, [detached], known)
    # With what it was on, from the file or else from Google
    known = known.replace("id=c9", 'id=c9 highlight={text: "ore."}')
    quoted = {**detached, "quoted": "x" * 200}
    for comment, in_file, expected in [
        (detached, known, "ore."),
        (quoted, known, "ore."),
        (quoted, "", "x" * 97 + "..."),
    ]:
        out = add_detached_comments(exported, [comment], in_file)
        highlight = f'highlight={{text: "{expected}", detached: true}}'
        assert highlight in out.split("-->")[0]
        assert add_detached_comments(exported, [detached], out) == out
    # Those in the file are kept if they can't be read, without the others
    assert add_detached_comments(exported, None, known) == exported
    assert add_detached_comments(exported, None, out) == out


def test_add_docx_comments_reactions():
    # Google puts reactions in a comment's text, which isn't the comment
    at = "at 12/25/2026, 12:16 AM UTC"
    prose = "Note: 2 total reactions where A reacted with B"
    paragraphs = [get_run("One", 0), get_run("Two", 2), get_run("Three", 3)]
    plain_docx = make_docx(
        paragraphs,
        [
            {"author": "Ann", "minute": 1, "text": "Check this"},
            {"author": "Bo", "minute": 2, "text": "Yes", "parent": 0},
            {
                "author": "Ann",
                "minute": 3,
                "text": "Who?|Assigned to a@b.edu",
                "assigned": ["a@b.edu"],
            },
            {"author": "Ann", "minute": 4, "text": prose},
        ],
    )
    reacted_docx = make_docx(
        paragraphs,
        [
            {
                "author": "Ann",
                "minute": 1,
                "text": f"Check this|1 total reaction Bo reacted with 👍 {at}",
            },
            {
                "author": "Bo",
                "minute": 2,
                "text": f"Yes|1 total reaction Ann reacted with 👍 {at}",
                "parent": 0,
            },
            {
                "author": "Ann",
                "minute": 3,
                "text": f"Who?|2 total reactions Bo reacted with 👍 {at},"
                f" Cy reacted with ❤ {at}|Assigned to a@b.edu",
                "assigned": ["a@b.edu"],
            },
            {"author": "Ann", "minute": 4, "text": prose},
        ],
    )
    md = "One\n\nTwo\n\nThree\n"
    plain_out = gs.add_docx_comments(md, plain_docx)
    out = gs.add_docx_comments(md, reacted_docx)
    plain_threads = calkit.latex.parse_comments(plain_out.split("\n"), "x.md")
    threads = calkit.latex.parse_comments(out.split("\n"), "x.md")
    assert [t.messages() for t in threads] == [
        [("Ann", "Check this"), ("Bo", "Yes")],
        [("Ann", "Who?")],
        [("Ann", prose)],
    ]
    # Adding reactions keeps each thread's ID the same
    assert [t.id for t in threads] == [t.id for t in plain_threads]
    assert "total reaction Bo" not in out
    assert "Cy reacted" not in out


def test_import_docs(tmp_dir, monkeypatch):
    subprocess.run(["calkit", "init"], check=True)
    did = "4DoCuMeNtDdDdDdDdDdDdD"
    url = f"https://docs.google.com/document/d/{did}/edit"
    docx = make_docx(
        [get_run("Hello", 0)], [{"author": "Ann", "minute": 1, "text": "Hi"}]
    )

    def hub_get(path, **kwargs):
        if path.endswith("/export"):
            fmt = kwargs["params"]["format"]
            return SimpleNamespace(
                content={"docx": docx, "md": b"Hello\n", "pdf": b"%PDF"}[fmt]
            )
        return {
            "id": did,
            "title": "Methods",
            "kind": "document",
            "url": url,
            "modified_time": "t1",
        }

    ran = []

    def run_stage(targets, single_item):
        # As DVC does, but in this process, so it reaches the fake hub
        ran.append((targets, single_item))
        stage = calkit.models.pipeline.GoogleDocsExportStage.model_validate(
            calkit.load_calkit_info()["pipeline"]["stages"][targets[0]]
        )
        args = shlex.split(stage.dvc_cmd)
        res = runner.invoke(export_app, args[2:])
        assert res.exit_code == 0, res.output
        with open("dvc.lock", "a") as f:
            f.write("# Ran\n")

    monkeypatch.setattr(calkit.hub, "get", hub_get)
    monkeypatch.setattr(calkit.hub, "post", lambda path, **kwargs: {})
    monkeypatch.setattr("calkit.cli.main.core.run", run_stage)
    # Importing exports it, with its comments, and commits what it made
    res = runner.invoke(import_app, ["google-docs", url, "-o", "docs/m.md"])
    assert res.exit_code == 0, res.output
    assert ran == [(["export-m"], True)]
    stages = calkit.load_calkit_info()["pipeline"]["stages"]
    assert stages["export-m"] == {
        "kind": "google-docs-export",
        "url": url,
        "outputs": [{"path": "docs/m.md", "storage": "git"}],
        "comments": True,
    }
    with open("docs/m.md") as f:
        content = f.read()
    assert content.startswith("<!-- COMMENT id=")
    assert "    Hi\n-->\nHello\n" in content
    repo = calkit.git.get_repo()
    assert repo.head.commit.message.strip() == "Export docs/m.md"
    assert set(repo.head.commit.stats.files) == {"docs/m.md", "dvc.lock"}
    # A presentation's record of what it shows is committed with its export
    pid = "1PrEsEnTaTiOnIdDdDdDdD"
    deck_url = f"https://docs.google.com/presentation/d/{pid}/edit"
    deck = {
        "id": pid,
        "title": "Talk",
        "kind": "presentation",
        "url": deck_url,
    }
    components_path = gs.get_components_path(pid)

    def run_deck_stage(targets, single_item):
        with open("talk.pdf", "wb") as f:
            f.write(b"%PDF")
        gs.write_components(components_path, [])
        with open("dvc.lock", "a") as f:
            f.write("# Ran deck\n")

    with monkeypatch.context() as m:
        m.setattr(
            calkit.hub,
            "get",
            lambda path, **kw: deck | {"modified_time": "t1"},
        )
        m.setattr("calkit.cli.main.core.run", run_deck_stage)
        res = runner.invoke(
            import_app, ["google-slides", deck_url, "-o", "talk.pdf"]
        )
    assert res.exit_code == 0, res.output
    assert repo.head.commit.message.strip() == "Export talk.pdf"
    assert components_path in repo.head.commit.stats.files
    assert not repo.git.status("--porcelain")
    # Someone's uncommitted changes to the pipeline's files are left alone
    with open("dvc.lock", "a") as f:
        f.write("# Mine\n")
    res = runner.invoke(
        import_app,
        [
            "google-docs",
            url,
            "-o",
            "plain.md",
            "--no-comments",
            "--stage",
            "export-plain",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "not committed" in res.output
    with open("plain.md") as f:
        assert f.read() == "Hello\n"
    assert repo.head.commit.message.strip() == "Add plain.md from Google Docs"
    # Or it can be left for later
    n_ran = len(ran)
    res = runner.invoke(
        import_app, ["google-docs", url, "-o", "n.pdf", "--no-run"]
    )
    assert res.exit_code == 0, res.output
    assert len(ran) == n_ran and not os.path.exists("n.pdf")
    stages = calkit.load_calkit_info()["pipeline"]["stages"]
    assert "comments" not in stages["export-plain"]
    assert "comments" not in stages["export-n"]


def test_edit_document(monkeypatch):
    """What's asked of the Docs API, and what's refused."""
    from types import SimpleNamespace

    from calkit.google import Client, GoogleError

    client = Client("token")
    revision = "r1"
    posted = []

    def respond(status_code, body):
        return SimpleNamespace(
            ok=status_code < 400, status_code=status_code, json=lambda: body
        )

    def get(url, params, timeout):
        if "docs.googleapis" not in url:
            return respond(
                200,
                {
                    "id": "d",
                    "name": "Doc",
                    "mimeType": "application/vnd.google-apps.document",
                    "modifiedTime": "t1",
                },
            )
        assert params["suggestionsViewMode"] == "SUGGESTIONS_INLINE"
        size = {"width": {"magnitude": 90}, "height": {"magnitude": 45}}
        image = {"size": size, "imageProperties": {"contentUri": "secret"}}
        tab = {
            "documentTab": {
                "body": {"content": [1]},
                "documentStyle": {
                    "pageSize": {"width": {"magnitude": 612}},
                    "marginLeft": {"magnitude": 72},
                    "marginRight": {"magnitude": 72},
                },
                "inlineObjects": {
                    "a": {"inlineObjectProperties": {"embeddedObject": image}},
                    "b": {},
                },
            }
        }
        return respond(
            200, {"revisionId": revision, "tabs": [{**tab, "childTabs": [1]}]}
        )

    def post(url, json, timeout):
        posted.append(json)
        ok = json["writeControl"]["requiredRevisionId"] == revision
        return respond(200 if ok and json["requests"] else 400, {})

    monkeypatch.setattr(client.http, "get", get)
    monkeypatch.setattr(client.http, "post", post)
    assert client.get_document("d") == {
        "revision_id": "r1",
        "n_tabs": 2,
        "body": {"content": [1]},
        "text_width": 468,
        "image_sizes": {"a": [90, 45], "b": [0, 0]},
    }
    edits = [{"insertText": {}}]
    assert client.edit_document("d", edits, "r1")["modified_time"] == "t1"
    # Someone else's edit is told apart from a mistake
    for edits_i, revision_id, status_code in [
        (edits, "r0", 409),
        ([], "r1", 400),
    ]:
        with pytest.raises(GoogleError) as e:
            client.edit_document("d", edits_i, revision_id)
        assert e.value.status_code == status_code
    # Only what a sync needs is let through
    n = len(posted)
    for request in [{"insertPageBreak": {}}, {}, {"insertText": 1, "x": 2}]:
        with pytest.raises(GoogleError, match="Only a document"):
            client.edit_document("d", [request], "r1")
    # Including images from anywhere else
    urls = {"a.png": "https://objects.test/a"}
    for request in [
        {"insertInlineImage": {"uri": "https://x.test/a.png"}},
        {"replaceImage": {"uri": "b.png"}},
        {"replaceImage": {}},
        {"replaceImage": {"uri": ["a.png"]}},
        {"replaceImage": 1},
    ]:
        with pytest.raises(GoogleError, match="No image was sent"):
            client.edit_document("d", [request], "r1", urls)
    assert len(posted) == n
    request = {"insertInlineImage": {"uri": "a.png", "location": 1}}
    client.edit_document("d", [request], "r1", urls)
    assert posted[-1]["requests"] == [
        {"insertInlineImage": {"uri": urls["a.png"], "location": 1}}
    ]
