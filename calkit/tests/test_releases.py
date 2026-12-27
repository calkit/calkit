"""Tests for the ``releases`` module."""

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import git
import pytest
from pytest_httpserver import HTTPServer

import calkit
from calkit.dvc.zip import write_zip_path_map
from calkit.releases import (
    add_bibtex_entry,
    add_doi_badge_to_readme,
    check_project_release_archive,
    create_bibtex,
    create_citation_cff,
    create_release_readme,
    fetch_dvc_paths,
    fetch_missing_paths,
    get_default_title,
    ls_files,
    parse_bibtex,
    prune_for_stage,
    read_authors_from_cff,
    remove_draft,
    set_cff_authors,
    zip_paths,
)


def test_ls_files(tmp_dir):
    subprocess.run(["calkit", "init"], check=True)
    # Create some files and add them to git and dvc
    (tmp_dir / "file1.txt").write_text("This is file 1.")
    (tmp_dir / "file2.txt").write_text("This is file 2.")
    subprocess.run(["git", "add", "file1.txt"], check=True)
    subprocess.run(["git", "commit", "-m", "Add file1.txt"], check=True)
    subprocess.run(["calkit", "dvc", "add", "file2.txt"], check=True)
    # Get the list of files to be released
    files = ls_files()
    assert "file1.txt" in files
    assert "file2.txt" in files
    # Now add some files in a git submodule and ensure they are included
    submodule_source = tmp_dir / "submodule-source"
    submodule_repo = git.Repo.init(submodule_source)
    (submodule_source / "submodule-file.txt").write_text(
        "This file lives in the submodule."
    )
    submodule_repo.git.add("submodule-file.txt")
    submodule_repo.index.commit("Add submodule file")
    subprocess.run(
        [
            "git",
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(submodule_source),
            "submodule",
        ],
        check=True,
    )
    subprocess.run(["git", "commit", "-m", "Add submodule"], check=True)
    # Ensure all .dvc/cache content is included by ls_files.
    os.makedirs(".dvc/cache/aa", exist_ok=True)
    os.makedirs(".dvc/cache/files/md5/bb", exist_ok=True)
    os.makedirs(".dvc/cache/runs/cc/hash", exist_ok=True)
    (tmp_dir / ".dvc" / "cache" / "aa" / "legacy").write_text("x")
    (
        tmp_dir / ".dvc" / "cache" / "files" / "md5" / "bb" / "modern"
    ).write_text("y")
    (tmp_dir / ".dvc" / "cache" / "runs" / "cc" / "hash" / "run").write_text(
        "z"
    )
    files = ls_files()
    assert "submodule/submodule-file.txt" in files
    assert ".dvc/cache/aa/legacy" in files
    assert ".dvc/cache/files/md5/bb/modern" in files
    assert ".dvc/cache/runs/cc/hash/run" in files
    # Ensure files from unzipped dvc-zip workspace folders are included;
    # these folders are ignored by both Git and DVC
    (tmp_dir / "my-zip-workspace" / "sub").mkdir(parents=True, exist_ok=True)
    (tmp_dir / "my-zip-workspace" / "data.txt").write_text("data")
    (tmp_dir / "my-zip-workspace" / "sub" / "nested.txt").write_text("nested")
    # Create the zip file and DVC-track it so the exclusion filter is exercised
    zip_dir = tmp_dir / ".calkit" / "zip" / "files"
    zip_dir.mkdir(parents=True, exist_ok=True)
    zip_fpath = zip_dir / "my-zip-workspace.zip"
    with zipfile.ZipFile(zip_fpath, "w") as zf:
        zf.writestr("data.txt", "data")
        zf.writestr("sub/nested.txt", "nested")
    subprocess.run(
        ["calkit", "dvc", "add", str(zip_fpath.relative_to(tmp_dir))],
        check=True,
    )
    write_zip_path_map(
        {"my-zip-workspace": ".calkit/zip/files/my-zip-workspace.zip"}
    )
    files = ls_files()
    assert "my-zip-workspace/data.txt" in files
    assert "my-zip-workspace/sub/nested.txt" in files
    assert ".calkit/zip/files/my-zip-workspace.zip" not in files


def test_check_project_release_archive_passes_when_pipeline_is_current(
    tmp_dir, monkeypatch
):
    zip_path = "archive.zip"
    with zipfile.ZipFile(zip_path, "w") as zipf:
        zipf.writestr("calkit.yaml", "title: Test\n")
        zipf.writestr("dvc.yaml", "stages: {}\n")

    calls = []

    def fake_run(cmd, cwd=None, check=True):
        calls.append((cmd, cwd, check))

    monkeypatch.setattr("calkit.releases.subprocess.run", fake_run)
    check_project_release_archive(zip_path)
    assert len(calls) == 1
    assert calls[0][0] == [sys.executable, "-m", "calkit", "run"]
    assert calls[0][2] is True
    assert calls[0][1] is not None


def test_check_project_release_archive_fails_when_stages_out_of_date(
    tmp_dir, monkeypatch
):
    zip_path = "archive.zip"
    with zipfile.ZipFile(zip_path, "w") as zipf:
        zipf.writestr("calkit.yaml", "title: Test\n")
        zipf.writestr("dvc.yaml", "stages: {}\n")

    def fake_run(cmd, cwd=None, check=True):
        raise subprocess.CalledProcessError(returncode=1, cmd=cmd)

    monkeypatch.setattr("calkit.releases.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="calkit run` failed"):
        check_project_release_archive(zip_path)


def test_create_bibtex():
    entry = create_bibtex(
        authors=[{"first_name": "Alice", "last_name": "Smith"}],
        release_date="2026-03-25",
        title="Test title",
        doi="10.1234/example",
        record_id="123",
    )
    entries = parse_bibtex(entry)
    assert len(entries) == 1
    entry = create_bibtex(
        authors=[{"first_name": "A", "last_name": "van der Waals"}],
        release_date="2026-03-25",
        title="Test title",
        doi="10.1234/example",
        record_id="abc-123",
    )
    entries = parse_bibtex(entry)
    assert len(entries) == 1
    entry = create_bibtex(
        authors=[{"first_name": "A", "last_name": "Smith"}],
        release_date="2026-03-25",
        title="Test title",
        doi=None,
        record_id=None,
    )
    entries = parse_bibtex(entry)
    assert len(entries) == 1


def test_create_release_readme():
    # An artifact release points back at the project release that built it
    readme = create_release_readme(
        release_kind="publication",
        name="thesis-v1",
        git_rev="a1b2c3d",
        title="A Dissertation",
    )
    assert readme.startswith("# A Dissertation\n\n")
    assert "This is the publication from project release thesis-v1" in readme
    assert "(Git rev: a1b2c3d)" in readme
    assert f"Calkit v{calkit.__version__}" in readme
    # A project release says so without repeating itself
    readme = create_release_readme(
        release_kind="project", name="v1", git_rev="a1b2c3d", title="Proj"
    )
    assert "This is project release v1 (Git rev: a1b2c3d)" in readme
    assert "from project release" not in readme
    # With no title, the release name heads it instead
    readme = create_release_readme(
        release_kind="project", name="v1", git_rev="a1b2c3d"
    )
    assert readme.startswith("# v1\n\n")


def test_get_default_title():
    ck_info = {
        "title": "My project",
        "publications": [
            {"path": "paper/paper.pdf", "title": "A paper"},
            {"path": "paper/notes.pdf"},
        ],
    }
    # What's released is titled with its own title and the release's name
    assert get_default_title("v0.1.1", ["."], ck_info) == "My project v0.1.1"
    assert (
        get_default_title("draft-1", ["./paper/paper.pdf"], ck_info)
        == "A paper draft-1"
    )
    # Nothing titles an untitled or undeclared path, or several paths
    assert get_default_title("v1", ["paper/notes.pdf"], ck_info) is None
    assert get_default_title("v1", ["data.csv"], ck_info) is None
    assert get_default_title("v1", ["."], {}) is None
    assert (
        get_default_title("v1", ["paper/paper.pdf", "data.csv"], ck_info)
        is None
    )


def test_parse_bibtex(monkeypatch):
    entry = create_bibtex(
        authors=[{"first_name": "Jane", "last_name": "Doe"}],
        release_date="2026-06-03",
        title="New release",
        doi="10.5281/zenodo.999",
        record_id="999",
    )
    # Whichever version of bibtexparser is installed, entries come back in
    # the same shape
    parsed = parse_bibtex(entry)
    assert len(parsed) == 1
    assert parsed[0]["ID"] == "Doe2026_999"
    assert parsed[0]["ENTRYTYPE"] == "misc"
    assert parsed[0]["doi"] == "10.5281/zenodo.999"
    assert parsed[0]["title"] == "New release"
    # biblatex's types, e.g., what Zenodo and GitHub export for software,
    # aren't dropped
    parsed = parse_bibtex("@software{tool, title = {Tool}}")
    assert [(e["ID"], e["ENTRYTYPE"]) for e in parsed] == [
        ("tool", "software")
    ]
    # Version 2 dropped `loads` in favor of `parse_string` and returns
    # objects, which is what broke releases before this was normalized
    import types

    class MockField:
        def __init__(self, key, value):
            self.key = key
            self.value = value

    class MockEntry:
        key = "Doe2026_999"
        entry_type = "misc"
        fields = [
            MockField("doi", "10.5281/zenodo.999"),
            MockField("title", "New release"),
        ]

    v2 = types.ModuleType("bibtexparser")
    v2.parse_string = lambda text: types.SimpleNamespace(entries=[MockEntry()])
    monkeypatch.setitem(sys.modules, "bibtexparser", v2)
    parsed = parse_bibtex(entry)
    assert parsed == [
        {
            "doi": "10.5281/zenodo.999",
            "title": "New release",
            "ID": "Doe2026_999",
            "ENTRYTYPE": "misc",
        }
    ]


def test_add_bibtex_entry():
    new_entry = create_bibtex(
        authors=[{"first_name": "Jane", "last_name": "Doe"}],
        release_date="2026-06-03",
        title="New release",
        doi="10.5281/zenodo.999",
        record_id="999",
    )
    # Appending to existing references preserves the original formatting
    # (e.g., tab-indented fields) byte-for-byte and only adds the new entry
    existing = (
        "@article{smith2020,\n"
        "\tauthor = {Smith, John},\n"
        "\tdoi = {10.1/abc},\n"
        "}\n"
    )
    appended = add_bibtex_entry(existing, new_entry, replace_ids=[])
    # The existing content is preserved byte-for-byte at the start, with a
    # single blank line separating it from the appended entry
    assert appended.startswith(existing)
    assert appended == existing + "\n" + new_entry.strip() + "\n"
    assert appended.count("@misc{Doe2026_999,") == 1
    assert parse_bibtex(appended)[0]["doi"] == "10.1/abc"
    # Appending to an empty/nonexistent file yields just the new entry
    from_empty = add_bibtex_entry("", new_entry, replace_ids=[])
    assert from_empty.strip().startswith("@misc{Doe2026_999,")
    # A matching entry (by citation key) is replaced, while other entries are
    # left untouched and keep their original formatting
    with_old = existing + (
        "\n@misc{old2021,\n"
        "\tauthor = {Doe, Jane},\n"
        "\ttitle = {Old release},\n"
        "\tdoi = {10.5281/zenodo.999},\n"
        "}\n"
    )
    replaced = add_bibtex_entry(with_old, new_entry, replace_ids=["old2021"])
    assert "Old release" not in replaced
    assert "@article{smith2020,\n\tauthor = {Smith, John}," in replaced
    assert replaced.count("@misc{Doe2026_999,") == 1


def test_add_doi_badge_to_readme():
    badge = "[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.999.svg)](https://doi.org/10.5281/zenodo.999)"  # noqa: E501
    # A README with a title and body gets the badge inserted directly beneath
    # the title with exactly one blank line on either side, and no content is
    # removed or duplicated
    readme = "# My Project\nSome description.\n\n## Section\nDetails here.\n"
    out = add_doi_badge_to_readme(readme, badge=badge, title="My Project")
    assert out.startswith(f"# My Project\n\n{badge}\n\nSome description.")
    assert out.count("# My Project\n") == 1
    assert "Some description." in out
    assert "## Section" in out
    assert "Details here." in out
    # The badge has exactly one blank line above and below it
    lines = out.split("\n")
    idx = lines.index(badge)
    assert lines[idx - 1] == ""
    assert lines[idx - 2] == "# My Project"
    assert lines[idx + 1] == ""
    assert lines[idx + 2].strip()
    # A title-only README does not duplicate the title
    title_only = add_doi_badge_to_readme(
        "# My Project\n", badge=badge, title="My Project"
    )
    assert title_only == f"# My Project\n\n{badge}"
    # An empty/missing README falls back to the provided project title
    from_empty = add_doi_badge_to_readme("", badge=badge, title="My Project")
    assert from_empty == f"# My Project\n\n{badge}"
    # An existing DOI badge is replaced, not duplicated, and sibling badges are
    # preserved in place
    other_badge = "[![CI](https://example.com/ci.svg)](https://example.com)"
    old_badge = "[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.111.svg)](https://doi.org/10.5281/zenodo.111)"  # noqa: E501
    with_old = f"# My Project\n{other_badge}\n\n{old_badge}\n\nBody.\n"
    refreshed = add_doi_badge_to_readme(
        with_old, badge=badge, title="My Project"
    )
    assert refreshed.count("[![DOI](") == 1
    assert badge in refreshed
    assert "zenodo.111" not in refreshed
    assert other_badge in refreshed
    assert "Body." in refreshed


def test_read_authors_from_cff(tmp_dir):
    # No file present yields an empty list
    assert read_authors_from_cff() == []
    cff = {
        "cff-version": "1.2.0",
        "title": "My project",
        "authors": [
            {
                "family-names": "Smith",
                "given-names": "Alice",
                "orcid": "https://orcid.org/0000-0001-2345-6789",
                "affiliation": "SomeU",
            },
            {"family-names": "Jones", "given-names": "Bob"},
            # An entity author without a family name should be skipped
            {"name": "The Research Software Project"},
        ],
    }
    with open("CITATION.cff", "w") as f:
        calkit.ryaml.dump(cff, f)
    authors = read_authors_from_cff()
    assert authors == [
        {
            "first_name": "Alice",
            "last_name": "Smith",
            "affiliation": "SomeU",
            # The full ORCID URL should be normalized to the bare identifier
            "orcid": "0000-0001-2345-6789",
        },
        {"first_name": "Bob", "last_name": "Jones"},
    ]
    # A round trip through create_citation_cff should be readable again
    ck_info = {"title": "My project", "authors": authors, "releases": {}}
    generated = create_citation_cff(
        ck_info=ck_info, release_name="v1", release_date="2026-01-01"
    )
    with open("CITATION.cff", "w") as f:
        calkit.ryaml.dump(generated, f)
    round_tripped = read_authors_from_cff()
    assert round_tripped[0]["first_name"] == "Alice"
    assert round_tripped[0]["last_name"] == "Smith"
    assert round_tripped[0]["orcid"] == "0000-0001-2345-6789"


def test_citation_cff_authors_round_trip(tmp_dir):
    # set_cff_authors writes a CITATION.cff from Calkit-format authors,
    # normalizing ORCIDs to full URLs and keeping affiliations
    set_cff_authors(
        [
            {
                "first_name": "Alice",
                "last_name": "Smith",
                "affiliation": "SomeU",
                "orcid": "0000-0001-2345-6789",
            },
            {"first_name": "Bob", "last_name": "Jones"},
        ],
        ck_info={"title": "My project"},
    )
    cff = calkit.ryaml.load(open("CITATION.cff"))
    assert cff["title"] == "My project"
    assert cff["authors"][0]["orcid"] == (
        "https://orcid.org/0000-0001-2345-6789"
    )
    assert cff["authors"][0]["affiliation"] == "SomeU"
    assert "affiliation" not in cff["authors"][1]
    # The authors are readable back as Calkit author dicts
    assert read_authors_from_cff() == [
        {
            "first_name": "Alice",
            "last_name": "Smith",
            "affiliation": "SomeU",
            "orcid": "0000-0001-2345-6789",
        },
        {"first_name": "Bob", "last_name": "Jones"},
    ]
    # create_citation_cff preserves the existing authors (the source of
    # truth) and ignores the provided fallback list, while refreshing the
    # version/date and adding DOIs from project releases
    ck_info = {
        "title": "My project",
        "releases": {
            "v1": {"kind": "project", "doi": "10.5281/zenodo.1"},
            "fig": {"kind": "figure", "doi": "10.5281/zenodo.2"},
        },
    }
    content = create_citation_cff(
        ck_info=ck_info,
        release_name="v2",
        release_date="2026-02-02",
        authors=[{"first_name": "Z", "last_name": "Ignored"}],
    )
    assert content["version"] == "v2"
    assert content["date-released"] == "2026-02-02"
    assert [a["family-names"] for a in content["authors"]] == [
        "Smith",
        "Jones",
    ]
    # Only project-release DOIs are included as identifiers
    doi_values = [i["value"] for i in content["identifiers"]]
    assert doi_values == ["10.5281/zenodo.1"]
    # With no existing CITATION.cff, the provided author list is used
    os.remove("CITATION.cff")
    content = create_citation_cff(
        ck_info={"title": "T", "releases": {}},
        release_name="v1",
        release_date="2026-01-01",
        authors=[{"first_name": "Carol", "last_name": "Lee"}],
    )
    assert content["authors"] == [
        {"family-names": "Lee", "given-names": "Carol"}
    ]


def test_zip_paths(tmp_dir):
    os.makedirs("data/sub", exist_ok=True)
    with open("data/sub/file.txt", "w") as f:
        f.write("hello")
    with open("root.txt", "w") as f:
        f.write("root")
    zip_path = "archive.zip"
    zip_paths(zip_path, ["data", "root.txt"])
    with zipfile.ZipFile(zip_path) as zipf:
        names = set(zipf.namelist())
        assert "data/sub/file.txt" in names
        assert "root.txt" in names
        assert zipf.getinfo("root.txt").compress_type == zipfile.ZIP_DEFLATED


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_archive_docker_images(tmp_dir):
    import calkit
    from calkit.releases import (
        DOCKER_IMAGES_FNAME,
        find_archived_docker_image,
        get_release_dir,
        save_docker_images,
    )

    image = "calkit-release-archive-test"
    with open("Dockerfile", "w") as f:
        f.write("FROM alpine:3.18\nRUN echo archived > /hi.txt\n")
    subprocess.check_call(["docker", "build", "-t", image, "."])
    try:
        calkit.save_calkit_info(
            {
                "environments": {
                    "main": {
                        "kind": "docker",
                        "path": "Dockerfile",
                        "image": image,
                    },
                    "py": {"kind": "uv-venv", "path": "pyproject.toml"},
                    # An environment named after someone else's image is
                    # one anyone can pull, and archiving it would put
                    # gigabytes no one owns into every release
                    "tex": {"kind": "docker", "image": "alpine:3.18"},
                },
                "releases": {
                    "v1": {"kind": "project", "record_id": 12345},
                },
            }
        )
        os.makedirs("files", exist_ok=True)
        images = save_docker_images("files")
        # Only Docker environments built from the project's own Dockerfile
        # are archived, and each carries enough to be matched back to a lock
        # file
        assert len(images) == 1
        image_id, entry = next(iter(images.items()))
        assert entry["environment"] == "main"
        assert entry["image"] == image
        assert entry["layers"]
        assert os.path.isfile(os.path.join("files", entry["path"]))
        release_dir = get_release_dir("v1")
        os.makedirs(release_dir, exist_ok=True)
        with open(os.path.join(release_dir, DOCKER_IMAGES_FNAME), "w") as f:
            calkit.ryaml.dump(images, f)
        # Layers identify the image exactly, so a lock file's layers are
        # enough to find the release that archived it
        found = find_archived_docker_image(entry["layers"])
        assert found is not None
        assert found[0] == "v1"
        assert found[1] == image_id
        assert find_archived_docker_image(["sha256:nope"]) is None
        assert find_archived_docker_image([]) is None
    finally:
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)


def test_prompt_authors(monkeypatch):
    import typer
    from typer.testing import CliRunner

    saved = []
    settings = calkit.config.Settings(
        first_name="Ada",
        last_name="Lovelace",
        affiliation="Analytical Engines",
        orcid="0000-0002-1825-0097",
    )
    monkeypatch.setattr(calkit.config, "read", lambda: settings)
    monkeypatch.setattr(
        calkit.config.Settings, "write", lambda self: saved.append(self)
    )
    app = typer.Typer()
    authors = []
    save_user = [True]

    @app.command()
    def main() -> None:
        authors.clear()
        authors.extend(calkit.releases.prompt_authors(save_user=save_user[0]))

    runner = CliRunner()

    def run(*answers: str) -> str:
        result = runner.invoke(app, input="".join(a + "\n" for a in answers))
        assert result.exit_code == 0, result.output
        return result.output

    # The user is prefilled as author 1, so Enter accepts each field; a
    # second author gets no defaults, and can go without an ORCID
    output = run("", "", "", "", "y", "Charles", "Babbage", "", "", "n")
    assert authors == [
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "affiliation": "Analytical Engines",
            "orcid": "0000-0002-1825-0097",
        },
        {"first_name": "Charles", "last_name": "Babbage"},
    ]
    # Nothing changed, so there's nothing to save or ask about
    assert not saved
    assert "Save author 1" not in output
    # A mistyped ORCID is caught and asked for again
    output = run("", "", "", "0000-0002-1825-0098", "0000-0002-1825-0097", "n")
    assert "check digit" in output
    assert authors[0]["orcid"] == "0000-0002-1825-0097"
    # A dry run doesn't offer to save a change
    save_user[0] = False
    output = run("", "", "Difference Engines", "", "n")
    assert "Save author 1" not in output
    assert not saved
    save_user[0] = True
    # A changed affiliation (and an ORCID given as a URL) is offered for
    # saving, and saved when accepted
    run(
        "",
        "",
        "Difference Engines",
        "https://orcid.org/0000-0002-1825-0097",
        "y",
        "n",
    )
    assert authors[0]["orcid"] == "0000-0002-1825-0097"
    assert len(saved) == 1
    assert settings.affiliation == "Difference Engines"
    # A '-' leaves out a prefilled value
    run("", "", "-", "", "n", "n")
    assert "affiliation" not in authors[0]
    assert authors[0]["orcid"] == "0000-0002-1825-0097"
    # Someone else as author 1 doesn't inherit the user's affiliation or
    # ORCID, and saving them as the user clears the ones left out
    output = run("Grace", "Hopper", "", "", "y", "n")
    assert authors == [{"first_name": "Grace", "last_name": "Hopper"}]
    assert settings.first_name == "Grace"
    assert settings.affiliation is None
    assert settings.orcid is None


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows ends a stopped process outright"
)
def test_publish_to_github(tmp_dir, tmp_path_factory, monkeypatch):
    import signal
    import time

    import calkit.github
    import calkit.releases

    def get_remote_refs() -> str:
        return subprocess.check_output(
            ["git", "ls-remote", remote_dir], text=True
        )

    def stop(*args, **kwargs) -> None:
        # The tag is up by the time GitHub is asked for the release
        assert "refs/tags/v1" in get_remote_refs()
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)

    # A local repo stands in for the one on GitHub
    remote_dir = str(tmp_path_factory.mktemp("remote") / "remote.git")
    github_url = "https://github.com/test-owner/test-project"
    with open("data.csv", "w") as f:
        f.write("x,y\n1,2\n")
    for cmd in [
        ["git", "init", "-q"],
        ["git", "init", "-q", "--bare", remote_dir],
        ["git", "remote", "add", "origin", github_url],
        ["git", "config", f"url.{remote_dir}.insteadOf", github_url],
        ["git", "add", "data.csv"],
        ["git", "commit", "-qm", "Add data"],
    ]:
        subprocess.check_call(cmd)
    # Stopped partway, e.g., by a canceled workflow run, it leaves no tag
    # here or on the remote
    monkeypatch.setattr(calkit.github, "create_release", stop)
    handler = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt):
        calkit.releases.publish_to_github("v1", ["data.csv"], {})
    assert not git.Repo().tags
    assert get_remote_refs() == ""
    assert signal.getsignal(signal.SIGTERM) is handler


def test_remove_draft(tmp_dir, monkeypatch, httpserver):
    monkeypatch.setenv(
        "CALKIT_INVENIO_BASE_URL_ZENODO", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    # A published record is served; a draft's only exists under /draft
    httpserver.expect_request("/records/pub1", method="GET").respond_with_json(
        {"id": "pub1"}
    )
    for record_id in ["draft2", "draft3", "draft4"]:
        httpserver.expect_request(
            f"/records/{record_id}", method="GET"
        ).respond_with_json({"message": "Not registered"}, status=404)
    for record_id in ["draft2", "draft4"]:
        httpserver.expect_request(
            f"/records/{record_id}/draft", method="DELETE"
        ).respond_with_data("", status=204)
    # Already deleted from the service's website
    httpserver.expect_request(
        "/records/draft3/draft", method="DELETE"
    ).respond_with_json({"message": "Not found"}, status=404)
    authors = [{"first_name": "Jane", "last_name": "Doe"}]

    def write_project(releases: dict, cited: str) -> str:
        badge_doi = releases[cited]["doi"]
        ck_info = {
            "title": "Test project",
            "releases": releases,
            "references": [{"path": "references.bib"}],
        }
        calkit.save_calkit_info(ck_info)
        if os.path.isdir(".calkit/releases"):
            shutil.rmtree(".calkit/releases")
        references = "@article{smith2020,\n\tdoi = {10.1/abc},\n}\n"
        for name, release in releases.items():
            if release.get("doi"):
                references += "\n" + create_bibtex(
                    authors=authors,
                    release_date=release["date"],
                    title=name,
                    doi=release["doi"],
                    record_id=release["record_id"],
                )
                references += "\n"
            os.makedirs(f".calkit/releases/{name}/files")
            with open(f".calkit/releases/{name}/files/archive.zip", "w") as f:
                f.write("zip")
        with open("references.bib", "w") as f:
            f.write(references)
        with open("README.md", "w") as f:
            f.write(
                "# Test project\n\n"
                f"[![DOI](https://zenodo.org/badge/DOI/{badge_doi}.svg)]"
                f"(https://doi.org/{badge_doi})\n\nSome text.\n"
            )
        if os.path.isfile("CITATION.cff"):
            os.remove("CITATION.cff")
        with open("CITATION.cff", "w") as f:
            calkit.ryaml.dump(
                create_citation_cff(
                    ck_info=ck_info,
                    release_name=cited,
                    release_date=releases[cited]["date"],
                    authors=authors,
                ),
                f,
            )
        return references

    def get_deleted() -> list[str]:
        return [
            request.path
            for request, _ in httpserver.log
            if request.method == "DELETE"
        ]

    releases = {
        "v1": {
            "kind": "project",
            "path": ".",
            "date": "2026-01-01",
            "publisher": "zenodo",
            "record_id": "pub1",
            "doi": "10.5072/zenodo.1",
        },
        "v2": {
            "kind": "project",
            "path": ".",
            "date": "2026-02-01",
            "publisher": "zenodo",
            "record_id": "draft2",
            "doi": "10.5072/zenodo.2",
        },
        "fig": {
            "kind": "figure",
            "path": "fig.png",
            "date": "2026-02-02",
            "publisher": "zenodo",
            "record_id": "draft3",
            "doi": "10.5072/zenodo.3",
        },
        "snapshot": {"kind": "project", "path": ".", "internal": True},
    }
    references = write_project(releases, cited="v2")
    # Nothing but a draft on an archival service is removed
    with pytest.raises(ValueError, match="does not exist"):
        remove_draft("nope")
    with pytest.raises(ValueError, match="not a draft"):
        remove_draft("snapshot")
    with pytest.raises(ValueError, match="published on Zenodo"):
        remove_draft("v1")
    assert get_deleted() == []
    assert set(calkit.load_calkit_info()["releases"]) == set(releases)
    # A draft goes from the service and from everything that cited it, which
    # goes back to citing the release before it
    paths = remove_draft("v2")
    assert get_deleted() == ["/records/draft2/draft"]
    assert sorted(paths) == [
        ".calkit/releases/v2",
        "CITATION.cff",
        "README.md",
        "calkit.yaml",
        "references.bib",
    ]
    assert set(calkit.load_calkit_info()["releases"]) == {
        "v1",
        "fig",
        "snapshot",
    }
    v2_entry = create_bibtex(
        authors=authors,
        release_date="2026-02-01",
        title="v2",
        doi="10.5072/zenodo.2",
        record_id="draft2",
    )
    with open("references.bib") as f:
        assert f.read() == references.replace(v2_entry + "\n\n", "")
    with open("README.md") as f:
        assert f.read() == (
            "# Test project\n\n"
            "[![DOI](https://zenodo.org/badge/DOI/10.5072/zenodo.1.svg)]"
            "(https://doi.org/10.5072/zenodo.1)\n\nSome text.\n"
        )
    with open("CITATION.cff") as f:
        cff = calkit.ryaml.load(f)
    assert cff["version"] == "v1"
    assert cff["date-released"] == "2026-01-01"
    assert [i["value"] for i in cff["identifiers"]] == ["10.5072/zenodo.1"]
    assert read_authors_from_cff()[0]["last_name"] == "Doe"
    assert not os.path.exists(".calkit/releases/v2")
    assert os.path.isfile(".calkit/releases/v1/files/archive.zip")
    # A draft already deleted from the service is still removed here, and
    # one that isn't a project's leaves the README and CITATION.cff alone
    paths = remove_draft("fig")
    assert get_deleted() == ["/records/draft2/draft", "/records/draft3/draft"]
    assert sorted(paths) == [
        ".calkit/releases/fig",
        "calkit.yaml",
        "references.bib",
    ]
    # The last entry goes without leaving a blank line at the end
    with open("references.bib") as f:
        assert f.read().endswith("zenodo.1},\n}\n")
    assert set(calkit.load_calkit_info()["releases"]) == {"v1", "snapshot"}
    with open("references.bib") as f:
        assert [e["doi"] for e in parse_bibtex(f.read())] == [
            "10.1/abc",
            "10.5072/zenodo.1",
        ]
    # With no release before it, nothing's left to cite
    write_project(
        {
            "v0": {
                "kind": "project",
                "path": ".",
                "date": "2026-02-01",
                "publisher": "zenodo",
                "record_id": "draft4",
                "doi": "10.5072/zenodo.4",
            },
            "snapshot": {"kind": "project", "path": ".", "internal": True},
        },
        cited="v0",
    )
    remove_draft("v0")
    assert get_deleted()[-1] == "/records/draft4/draft"
    with open("README.md") as f:
        assert f.read() == "# Test project\n\nSome text.\n"
    with open("CITATION.cff") as f:
        cff = calkit.ryaml.load(f)
    assert "version" not in cff
    assert "date-released" not in cff
    assert "identifiers" not in cff
    assert cff["authors"][0]["family-names"] == "Doe"
    with open("references.bib") as f:
        assert f.read() == "@article{smith2020,\n\tdoi = {10.1/abc},\n}\n"


def test_prune_for_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    for word in ["a", "b"]:
        with open(f"mod_{word}.py", "w") as f:
            f.write("VALUE = 1\n")
        with open(f"fit_{word}.py", "w") as f:
            f.write(
                f"import mod_{word}\n\n"
                f"with open('{word}.txt', 'w') as f:\n    f.write('1')\n"
            )
    iterate_over = [{"arg_name": "word", "values": ["a", "b"]}]
    ck_info = {
        "pipeline": {
            "stages": {
                # Its items compile to stages of their own, unlike the next's
                "fit": {
                    "kind": "python-script",
                    "script_path": "fit_{word}.py",
                    "environment": "_system",
                    "detect_inputs": True,
                    "iterate_over": iterate_over,
                    "outputs": [{"path": "{word}.txt", "storage": "git"}],
                },
                "copy": {
                    "kind": "shell-command",
                    "command": "cp {word}.txt {word}-copy.txt",
                    "environment": "_system",
                    "iterate_over": iterate_over,
                    "inputs": ["{word}.txt"],
                    "outputs": [{"path": "{word}-copy.txt", "storage": "git"}],
                },
                "other": {
                    "kind": "shell-command",
                    "command": "echo 1 > other.txt",
                    "environment": "_system",
                    "outputs": [{"path": "other.txt", "storage": "git"}],
                },
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["calkit", "save", "-am", "Run", "--no-push"])
    fit_names = {"fit/detect-inputs", "fit[a]", "fit[b]"}
    copy_names = {"copy@a", "copy@b"}
    for target, stage_names, lock_names in [
        ("fit", {"fit"}, fit_names),
        # Every item is kept with one, since calkit.yaml describes them all
        ("fit@a", {"fit"}, fit_names),
        ("copy", {"fit", "copy"}, fit_names | copy_names),
        ("other", {"other"}, {"other"}),
    ]:
        overrides, paths = prune_for_stage(calkit.load_calkit_info(), target)
        kept = {
            name: set(calkit.ryaml.load(text)["stages"])
            for name, text in overrides.items()
            if name.startswith("dvc.")
        }
        pruned = calkit.ryaml.load(overrides["calkit.yaml"])
        assert set(pruned["pipeline"]["stages"]) == stage_names, target
        assert kept["dvc.lock"] == lock_names, target
        assert kept["dvc.yaml"] == {
            "copy" if n in copy_names else n for n in lock_names
        }
        reads_fit = "fit" in stage_names
        for path in ["mod_a.py", "mod_b.py", "a.txt"]:
            assert (path in paths) == reads_fit, (target, path)


def test_fetch_dvc_paths(
    kit_project: None,
    monkeypatch: pytest.MonkeyPatch,
    httpserver: HTTPServer,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import stat

    import calkit.hub

    def get_release_url(name: str) -> str:
        return httpserver.url_for(
            f"/test-owner/test-project/releases/tag/{name}"
        )

    def get_download_path(name: str, asset_name: str) -> str:
        return (
            f"/test-owner/test-project/releases/download/{name}/{asset_name}"
        )

    def serve(
        name: str, asset_name: str, data: bytes, status: int = 200
    ) -> None:
        httpserver.expect_request(
            get_download_path(name, asset_name), method="GET"
        ).respond_with_data(data, status=status)

    def set_releases(releases: dict) -> None:
        ck_info = calkit.load_calkit_info()
        ck_info["releases"] = {
            name: {
                "publisher": "github",
                "git_rev": "abc1234",
                "url": get_release_url(name),
            }
            | release
            for name, release in releases.items()
        }
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)

    def remove(path: str, md5: str) -> None:
        # From the workspace and the cache, which is read-only
        cache_path = calkit.dvc.cache_path(md5)
        for file_path in [path, cache_path]:
            if file_path is not None and os.path.exists(file_path):
                os.chmod(file_path, stat.S_IWRITE)
                os.remove(file_path)

    def get_dvc_status() -> dict:
        repo = calkit.dvc.get_dvc_repo()
        try:
            return dict(repo.status())
        finally:
            repo.close()

    def get_request_paths() -> list[str]:
        return [req.path for req, _ in httpserver.log]

    def get_from_hub(path: str, **kwargs: object) -> dict:
        hub_requests.append(path)
        raise ValueError("No token found")

    # A local repo stands in for the one on GitHub, which is asked for its
    # tags, and nothing has a GitHub token
    remote_dir = str(tmp_path / "remote.git")
    github_url = "https://github.com/test-owner/test-project"
    for cmd in [
        ["git", "init", "-q", "--bare", remote_dir],
        ["git", "remote", "set-url", "origin", github_url],
        ["git", "config", f"url.{remote_dir}.insteadOf", github_url],
    ]:
        subprocess.check_call(cmd)
    monkeypatch.setenv(
        "CALKIT_GITHUB_API_URL", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    hub_requests: list[str] = []
    monkeypatch.setattr(calkit.hub, "get", get_from_hub)
    with open("data/raw.csv", "rb") as f:
        raw_data = f.read()
    raw_md5 = calkit.dvc.hash_file("data/raw.csv")["md5"]
    assert get_dvc_status() == {}
    # With no release that could have a missing file, nothing is asked for:
    # not one on an archival service, of its folder, of a copy carrying a
    # kit, of a file that's here, or one that's drafted and not published
    set_releases(
        {
            "archived": {"publisher": "zenodo", "path": "data/raw.csv"},
            "folder": {"path": "data"},
            "kit": {"path": "data/raw.csv", "includes_kit": True},
            "here": {"path": ["scripts/make.py", "figures/fig.pdf"]},
            "draft": {"path": "data/raw.csv", "draft": True},
        }
    )
    remove("data/raw.csv", raw_md5)
    assert fetch_dvc_paths() == []
    assert not httpserver.log
    assert not hub_requests
    # A release whose file has since changed is skipped, without
    # downloading it if its size shows that, newest release first
    set_releases(
        {"v1": {"path": "data/raw.csv"}, "v2": {"path": "data/raw.csv"}}
    )
    serve("v1", "raw.csv", raw_data[::-1])
    serve("v2", "raw.csv", raw_data + b"1,1\n")
    capsys.readouterr()
    assert fetch_dvc_paths() == []
    assert get_request_paths() == [
        get_download_path("v2", "raw.csv"),
        get_download_path("v1", "raw.csv"),
    ]
    out = capsys.readouterr().out
    assert out.count("has another version of data/raw.csv") == 2
    assert out.count("Fetching data/raw.csv") == 1
    assert not os.path.exists("data/raw.csv")
    assert calkit.dvc.cache_path(raw_md5) is None
    # The newest release that still has it restores it, to the cache too,
    # with no token, whether it was released alone or with other paths
    httpserver.clear_log()
    set_releases(
        {
            "v1": {"path": "data/raw.csv"},
            "v3": {"path": ["scripts/make.py", "data/raw.csv"]},
            "v2": {"path": "data/raw.csv"},
        }
    )
    serve("v3", "raw.csv", raw_data)
    assert fetch_dvc_paths() == ["data/raw.csv"]
    assert get_request_paths() == [
        get_download_path("v2", "raw.csv"),
        get_download_path("v3", "raw.csv"),
    ]
    assert not any("Authorization" in req.headers for req, _ in httpserver.log)
    assert not hub_requests
    with open("data/raw.csv", "rb") as f:
        assert f.read() == raw_data
    assert calkit.dvc.cache_path(raw_md5) is not None
    assert get_dvc_status() == {}
    # Nothing is missing now, so nothing is asked for
    httpserver.clear_log()
    assert fetch_dvc_paths() == []
    assert not httpserver.log
    # A draft is used once its record says it's published, only the paths
    # given are fetched, and a file with a space in its name is found under
    # the name GitHub gives it
    more_data = b"more data\n" * 100
    Path("data/more data.bin").write_bytes(more_data)
    subprocess.check_call(["dvc", "add", "-q", "data/more data.bin"])
    more_md5 = calkit.dvc.hash_file("data/more data.bin")["md5"]
    set_releases(
        {
            "d1": {
                "path": ["data/raw.csv", "data/more data.bin"],
                "draft": True,
            }
        }
    )
    serve("d1", "raw.csv", raw_data)
    serve("d1", "more.data.bin", more_data)
    remove("data/raw.csv", raw_md5)
    remove("data/more data.bin", more_md5)
    assert fetch_dvc_paths() == []
    assert not httpserver.log
    set_releases({"d1": {"path": ["data/raw.csv", "data/more data.bin"]}})
    assert fetch_dvc_paths(["data/more data.bin"]) == ["data/more data.bin"]
    assert get_request_paths() == [get_download_path("d1", "more.data.bin")]
    with open("data/more data.bin", "rb") as f:
        assert f.read() == more_data
    assert not os.path.exists("data/raw.csv")
    # A private repo refuses a download without a token
    httpserver.clear_log()
    set_releases({"private": {"path": "data/raw.csv"}})
    serve("private", "raw.csv", b"Not Found", status=404)
    capsys.readouterr()
    assert fetch_dvc_paths() == []
    assert hub_requests == ["/user/github-token"]
    assert (
        "Couldn't fetch data/raw.csv from GitHub release private: 404"
        in capsys.readouterr().out
    )
    # With one, the file comes from GitHub's API, which is all the token is
    # sent to
    httpserver.clear_log()
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    api_path = "/repos/test-owner/test-project/releases"
    httpserver.expect_request(
        f"{api_path}/tags/private", method="GET"
    ).respond_with_json(
        {
            "assets": [
                {"id": 3, "name": "fig.pdf"},
                {"id": 5, "name": "raw.csv"},
            ]
        }
    )
    httpserver.expect_request(
        f"{api_path}/assets/5",
        method="GET",
        headers={"Accept": "application/octet-stream"},
    ).respond_with_data(raw_data)
    assert fetch_dvc_paths() == ["data/raw.csv"]
    assert get_request_paths() == [
        get_download_path("private", "raw.csv"),
        f"{api_path}/tags/private",
        f"{api_path}/assets/5",
    ]
    assert [req.headers.get("Authorization") for req, _ in httpserver.log] == [
        None,
        "Bearer test-token",
        "Bearer test-token",
    ]
    with open("data/raw.csv", "rb") as f:
        assert f.read() == raw_data
    assert get_dvc_status() == {}
    # It's never sent for a release whose record names another host
    httpserver.clear_log()
    other_host = "127.0.0.1" if httpserver.host == "localhost" else "localhost"
    set_releases(
        {
            "private": {
                "path": "data/raw.csv",
                "url": get_release_url("private").replace(
                    httpserver.host, other_host
                ),
            }
        }
    )
    remove("data/raw.csv", raw_md5)
    assert fetch_dvc_paths() == []
    assert get_request_paths() == [get_download_path("private", "raw.csv")]
    assert not any("Authorization" in req.headers for req, _ in httpserver.log)
    # What a release needs is fetched from an earlier release too, so no
    # DVC remote is needed for it
    set_releases({"v3": {"path": "data/raw.csv"}})
    assert fetch_missing_paths(["data/raw.csv"]) == ["data/raw.csv"]
    with open("data/raw.csv", "rb") as f:
        assert f.read() == raw_data
    assert get_dvc_status() == {}
