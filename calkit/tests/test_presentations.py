import hashlib
import json

import git
import pytest

import calkit.presentations as pr


def test_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Links name the kind, a path, and for a value, its key and format, as
    # a URI
    assert pr.get_figure_tag("figures/./a.png") == (
        "calkit:figures/a.png?kind=figure"
    )
    assert pr.get_figure_tag("r/t.csv") == "calkit:r/t.csv?kind=table"
    tag = pr.get_value_tag("results/wake.json", "mean_deficit", ".2f")
    assert tag == (
        "calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f"
    )
    assert pr.get_value_tag("r.json", "x", "+.2f") == (
        "calkit:r.json?kind=value&key=x&format=%2B.2f"
    )
    assert pr.get_figure_tag("figures/a b.png") == (
        "calkit:figures/a%20b.png?kind=figure"
    )
    assert pr.get_component(tag) == pr.Component(
        "value", "results/wake.json", "mean_deficit", ".2f"
    )
    assert pr.get_component(tag).tag == tag
    assert pr.get_component("calkit:./t.TSV?kind=table") == pr.Component(
        "table", "t.TSV"
    )
    assert pr.get_component("calkit:a/../b.png?kind=figure").path == "b.png"
    assert (
        pr.get_component("calkit:figures/a%20b.png?kind=figure").path
        == "figures/a b.png"
    )
    # A template's characters are encoded, and settings a version doesn't
    # know are kept in order
    template = (
        "calkit:r.json?kind=value&key=x&format=%7Bvalue%3A.1f%7D+m%2Fs&rows=3"
    )
    c = pr.get_component(template)
    assert (c.format, c.options) == ("{value:.1f} m/s", (("rows", "3"),))
    assert c.tag == template
    assert pr.get_component(
        "calkit:r.json?rows=3&format=.1f&key=x&kind=value"
    ).tag == ("calkit:r.json?kind=value&key=x&format=.1f&rows=3")
    # One locked to a version is read as it is, whichever project it's to
    locked = "calkit://calkit.io/a/b/r.png?kind=figure&rev=abc123"
    c = pr.get_component(locked)
    assert (c.path, c.rev, c.options, c.tag) == ("r.png", "abc123", (), locked)
    c = pr.get_component("calkit:?rev=v1&name=gone&kind=value")
    assert (c.path, c.tag) == ("", "calkit:?kind=value&name=gone&rev=v1")
    # A named component is linked by its name rather than its path, and a
    # named value needs no key
    names = {
        "result": {"wake": ("results/wake.json", None)},
        "value": {"u": ("results/wake.json", "case.u")},
    }
    named = "calkit:?kind=result&name=wake"
    c = pr.get_component(named, names)
    assert (c.kind, c.path, c.key, c.name, c.tag) == (
        "result",
        "results/wake.json",
        None,
        "wake",
        named,
    )
    with pytest.raises(ValueError, match="no result is named"):
        pr.get_component(named)
    # Names are unique within a kind, so a result's isn't values'
    with pytest.raises(
        ValueError, match="no values is named 'wake', but a result is"
    ):
        pr.get_component("calkit:?kind=values&name=wake", names)
    c = pr.get_component("calkit:?kind=value&name=u&format=.1f", names)
    assert (c.path, c.key, c.format) == ("results/wake.json", "case.u", ".1f")
    assert c.tag == "calkit:?kind=value&name=u&format=.1f"
    # A key picks what's in a named result, which can itself be part of a
    # file, and only the link's part of the key is written back
    names["result"]["best"] = ("sweep.json", "runs.best")
    for named, path, key in [
        (
            "calkit:?kind=result&name=wake&key=case.u&format=.1f",
            "results/wake.json",
            "case.u",
        ),
        ("calkit:?kind=result&name=best", "sweep.json", "runs.best"),
        ("calkit:?kind=result&name=best&key=x", "sweep.json", "runs.best.x"),
    ]:
        c = pr.get_component(named, names)
        assert (c.path, c.key, c.tag) == (path, key, named)
    # Values are also linked by their file's path, with a key picking those
    # nested in it
    c = pr.get_component("calkit:results/wake.json?kind=values&key=case")
    assert (c.kind, c.path, c.key) == ("values", "results/wake.json", "case")
    # A link names its project's hub, owner, and name, and is only read as
    # one to the project holding the deck if that's what it's called, or
    # was called
    here = pr.ProjectRef("calkit.io", "alice", "wake")
    absolute = pr.get_figure_tag("figures/a.png", here)
    assert absolute == (
        "calkit://calkit.io/alice/wake/figures/a.png?kind=figure"
    )
    c = pr.get_component(absolute, local=[here])
    assert (c.kind, c.path, c.project) == ("figure", "figures/a.png", here)
    assert c.tag == absolute
    assert (
        pr.get_component(
            "calkit://Calkit.IO/alice/wake/figures/a.png?kind=figure",
            local=[here],
        )
        == c
    )
    assert pr.is_local(c, [here])
    # Another project's is as its link has it, its name not looked up here
    bob = pr.ProjectRef("calkit.io", "bob", "wake")
    for tag in [absolute, "calkit://calkit.io/alice/wake?kind=value&name=u"]:
        c = pr.get_component(tag, names, [bob])
        assert (c.project, c.tag) == (here, tag)
        assert not pr.is_local(c, [bob])
    assert c.path == ""
    # Nor is one locked to a version, even here
    assert not pr.is_local(pr.get_component(absolute + "&rev=v1"), [here])
    named = "calkit://calkit.io/alice/wake?kind=result&name=wake"
    c = pr.get_component(named, names, [here])
    assert (c.path, c.name, c.project, c.tag) == (
        "results/wake.json",
        "wake",
        here,
        named,
    )
    assert pr.parse_project_uri(here.uri) == here
    for bad_uri in [None, "", "calkit://calkit.io/alice", "calkit:alice/w"]:
        assert pr.parse_project_uri(bad_uri) is None
    for bad in [
        "Photo of the tank",
        "calkit:",
        "calkit:figures/a.png",
        "calkit:figures/a.png?kind=plot",
        "calkit:r.json?kind=figure&key=x",
        "calkit:r.json?kind=value",
        "calkit:../secret.csv?kind=table",
        "calkit:a/../../b.png?kind=figure",
        "calkit:/etc/passwd?kind=value&key=x",
        "calkit:C:/x.png?kind=figure",
        "calkit:..?kind=figure",
        "calkit:results/wake.json#mean_deficit:.2f",
        "calkit://calkit.io/alice?kind=figure",
        "calkit://calkit.io/alice/wake/../b.png?kind=figure",
        # Never both a name and a path
        "calkit:r.json?kind=values&name=wake",
        "calkit:a.png?kind=figure&name=a",
        # A named value has its own key
        "calkit:?kind=value&name=u&key=x",
        "calkit:?kind=values",
        "calkit:?kind=figure&key=x",
        "calkit:r.json?kind=values&format=.2f",
        "calkit:?kind=result",
        "calkit:r.json?kind=result&name=wake",
        "calkit:?kind=parameters",
    ]:
        with pytest.raises(ValueError):
            pr.get_component(bad, names, [here])
    assert pr.get_project_ref() is None
    (tmp_path / "calkit.yaml").write_text("owner: alice\nname: wake\n")
    assert pr.get_project_ref() == here
    (tmp_path / "calkit.yaml").write_text(
        "owner: alice\nname: wake\nhub: http://localhost:8000/\n"
    )
    assert pr.get_project_ref() == pr.ProjectRef(
        "localhost:8000", "alice", "wake"
    )
    (tmp_path / "calkit.yaml").unlink()
    # Values are read and formatted as \ckvalue does
    (tmp_path / "results").mkdir()
    (tmp_path / "results/wake.json").write_text(
        json.dumps({"mean_deficit": 0.12345, "case": {"name": "A", "n": 3}})
    )
    assert pr.get_value_text("results/wake.json", "mean_deficit", ".2f") == (
        "0.12"
    )
    assert pr.get_value_text("results/wake.json", "mean_deficit", ".2r") == (
        "0.12"
    )
    # Scientific notation as text, since slides don't read Markdown math
    assert pr.get_value_text("results/wake.json", "mean_deficit", ".1m") == (
        "1.2 × 10⁻¹"
    )
    assert pr.get_value_text("results/wake.json", "case.name", ".2f") == "A"
    assert pr.get_value_text("results/wake.json", "case.n") == "3"
    assert pr.get_value_text(
        "results/wake.json", "mean_deficit", "{value:.1f} m/s"
    ) == ("0.1 m/s")
    with pytest.raises(KeyError):
        pr.get_value_text("results/wake.json", "missing")
    with pytest.raises(ValueError, match="is a set of values"):
        pr.get_value_text("results/wake.json", "case")
    # Values show each key beside its value, a nested one's keys joined to
    # its own
    assert pr.get_values_rows("results/wake.json") == [
        ["mean_deficit", "0.12345"],
        ["case.name", "A"],
        ["case.n", "3"],
    ]
    assert pr.get_values_rows("results/wake.json", "case") == [
        ["name", "A"],
        ["n", "3"],
    ]
    with pytest.raises(ValueError, match="is a single value"):
        pr.get_values_rows("results/wake.json", "case.n")
    c = pr.get_component("calkit:results/wake.json?kind=values&key=case")
    assert pr.get_rows(c) == [["name", "A"], ["n", "3"]]
    c = pr.get_component("calkit:results/wake.json?kind=result&key=case")
    assert pr.get_rows(c) == [["name", "A"], ["n", "3"]]
    c = pr.get_component("calkit:results/wake.json?kind=value&key=case.n")
    assert pr.get_text(c) == "3"
    # A result can also be a single value, shown as text with a format, or
    # one picked by a key, or the only one in its file
    (tmp_path / "rmse.json").write_text("0.12345")
    for tag, text in [
        ("calkit:results/wake.json?kind=result&key=case.n", "3"),
        ("calkit:rmse.json?kind=result&format=.2f", "0.12"),
    ]:
        assert pr.get_text(pr.get_component(tag)) == text
    for tag in [
        "calkit:results/wake.json?kind=result",
        "calkit:results/wake.json?kind=result&key=case",
    ]:
        with pytest.raises(ValueError, match="is a set of values"):
            pr.get_text(pr.get_component(tag))
    with pytest.raises(ValueError, match="only for a single value"):
        pr.get_rows(
            pr.get_component("calkit:results/wake.json?kind=result&format=.2f")
        )
    # A list's items are separated by commas
    (tmp_path / "results/list.json").write_text(json.dumps({"a": [1, 2.5]}))
    assert pr.get_value_text("results/list.json", "a") == "1, 2.5"
    (tmp_path / "t.csv").write_text("a,b\n1,2\n3,4\n")
    assert pr.get_table_rows("t.csv") == [["a", "b"], ["1", "2"], ["3", "4"]]
    with pytest.raises(ValueError, match="CSV or TSV"):
        pr.get_table_rows("t.xlsx")
    # One of only blank lines has no table
    (tmp_path / "blank.csv").write_text("\n\n")
    with pytest.raises(ValueError, match="is empty"):
        pr.get_table_rows("blank.csv")
    # A result with a key is part of its file, and a stage's outputs name
    # results and values, where one naming values isn't a result unless it
    # says so
    (tmp_path / "calkit.yaml").write_text(
        "figures:\n  - {path: figures/fit.png, name: fit}\n"
        "tables:\n  - {path: data/cal.csv, name: cal}\n"
        "results:\n"
        "  - {path: data/params.json, key: n, name: n-points}\n"
        "  - {path: results/all.json, name: everything}\n"
        "pipeline:\n  stages:\n    fit:\n      kind: python-script\n"
        "      wdir: sub\n      outputs:\n        - figures/plain.png\n"
        "        - path: fit.json\n          kind: result\n"
        "          name: fit-results\n          values:\n"
        "            - {name: fit-slope, key: fit.slope}\n"
        "        - path: other.json\n          name: other\n"
        "          values:\n            - {name: other-x, key: x}\n"
    )
    assert pr.get_names(str(tmp_path)) == {
        "figure": {"fit": ("figures/fit.png", None)},
        "table": {"cal": ("data/cal.csv", None)},
        "value": {
            "fit-slope": ("sub/fit.json", "fit.slope"),
            "other-x": ("sub/other.json", "x"),
        },
        "result": {
            "n-points": ("data/params.json", "n"),
            "everything": ("results/all.json", None),
            "fit-results": ("sub/fit.json", None),
        },
    }
    (tmp_path / "calkit.yaml").write_text("results: [\n")
    assert pr.get_names(str(tmp_path)) == {}


def test_alt_text_and_inline_values():
    a = pr.get_figure_tag("a.png")
    # Only the title holds a link, so the description stays for people
    assert pr.read_tag(f" {a} ") == a
    assert pr.read_tag("A plot") is None
    assert pr.read_tag(None) is None
    tag = pr.get_value_tag("a.json", "k")
    assert pr.get_marker(tag) == "{{" + tag + "}}"
    # Values in sentences are found where they were, nearest first
    value = pr.InlineValue(tag, "0.45", 9)
    assert pr.read_inline_values(pr.write_inline_values([value])) == [value]
    assert (
        pr.read_inline_values('[{"tag": "x", "text": "1", "start": 0}]') == []
    )
    assert pr.read_inline_values("not json") == []
    assert pr.locate_inline_value("0.45 and 0.45", value) == 9
    assert pr.locate_inline_value("xx 0.45 and", value) == 3
    assert pr.locate_inline_value("0.46", value) is None


def test_file_sources(tmp_path):
    def write(path, content):
        full_path = tmp_path / "repo" / path
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_bytes(content)
        return hashlib.md5(content).hexdigest()

    def get(path, project_dir="proj"):
        return pr.get_file_source(path, str(tmp_path / "repo" / project_dir))

    # Outside a repo, a file's content is all there is to go by
    write("proj/calkit.yaml", b"name: proj\n")
    write("proj/a.png", b"a")
    sha256 = hashlib.sha256(b"a").hexdigest()
    assert get("a.png") == {"sha256": sha256, "commit": None, "dirty": None}
    # In one, each file is compared with what's committed: in Git, by a .dvc
    # file, in dvc.lock, whose paths are from their stage's folder, or in a
    # folder DVC tracks
    repo = git.Repo.init(tmp_path / "repo")
    with repo.config_writer() as config:
        config.set_value("user", "name", "Test")
        config.set_value("user", "email", "test@test.com")
    repo.create_remote("origin", "git@github.com:me/mono.git")
    data_md5 = write("proj/data.png", b"data")
    plot_md5 = write("proj/figs/plot.png", b"plot")
    item_md5 = write("proj/out/sub/item.png", b"item")
    write("proj/lost/item.png", b"item")
    write("proj/ignored.png", b"ignored")
    write(
        "proj/data.png.dvc",
        f"outs: [{{md5: {data_md5}, path: data.png}}]".encode(),
    )
    write("proj/dvc.yaml", b"stages: {plot: {cmd: x, wdir: figs}}")
    write(
        "proj/dvc.lock",
        (
            "stages: {"
            f"plot@1: {{outs: [{{md5: {plot_md5}, path: plot.png}}]}}, "
            "out: {outs: [{md5: abc.dir, path: out}, "
            "{md5: def.dir, path: lost}]}}"
        ).encode(),
    )
    write(
        "proj/.dvc/cache/files/md5/ab/c.dir",
        json.dumps([{"md5": item_md5, "relpath": "sub/item.png"}]).encode(),
    )
    write(
        ".gitignore",
        b"data.png\nplot.png\nitem.png\nignored.png\ncache/\n",
    )
    repo.git.add(A=True)
    repo.git.commit("-m", "Add")
    tracked = ["a.png", "data.png", "figs/plot.png", "out/sub/item.png"]
    for path in tracked:
        assert get(path) == {
            "sha256": get(path)["sha256"],
            "commit": repo.head.commit.hexsha,
            "dirty": False,
            "git_repo_url": "https://github.com/me/mono",
            "project_path": "proj",
        }
    # One that isn't tracked isn't in the commit, and one in a folder whose
    # list of files isn't here can't be told
    assert get("ignored.png")["dirty"] is True
    assert get("lost/item.png")["dirty"] is None
    for path in tracked:
        write(f"proj/{path}", b"changed")
        assert get(path)["dirty"] is True, path
    # Which repo it's in comes from calkit.yaml first
    write("proj/calkit.yaml", b"git_repo_url: https://u:p@example.com/x.git\n")
    assert get("a.png")["git_repo_url"] == "https://example.com/x"


def test_backup_names():
    from calkit.presentations import (
        get_backup_name,
        get_shown_name,
        read_backup_name,
    )

    # As office-addin/src/core/tags.test.ts has them
    base = "calkit://calkit.io/alice/wake"
    for name, link, label in [
        (
            "Picture 2",
            f"{base}/figures/a%20(1).png?kind=figure",
            "figures/a (1).png",
        ),
        ("Google Shape;55;p13", "calkit:r.csv?kind=table", "r.csv"),
        ("Content Placeholder 5", f"{base}?kind=result&name=fit", "fit"),
        ("TextBox 3", "calkit:r.json?kind=value&key=n", "r.json, n"),
        # Linked to something else since
        (
            "old.png (calkit:old.png?kind=figure)",
            "calkit:r.csv?kind=table",
            "r.csv",
        ),
    ]:
        backup = get_backup_name(name, link)
        assert backup == f"{label} ({link})"
        assert read_backup_name(backup) == link
        assert get_shown_name(backup) == label
        assert get_backup_name(backup, link) == backup
    # A name someone chose is left alone, as is one with a bad link
    for name in ["!!curve", "Power curve", "Picture 2 (final)"]:
        assert get_backup_name(name, "calkit:r.csv?kind=table") == name
        assert read_backup_name(name) is None
        assert get_shown_name(name) == name
    assert (
        get_backup_name("Picture 2", "calkit:r.csv?kind=nope") == "Picture 2"
    )


def test_get_updated_source():
    committed = {"sha256": "1", "commit": "abc", "dirty": False}
    dirty = {"sha256": "1", "commit": "abc", "dirty": True}
    # Kept through unrelated commits, and until what it shows is committed
    later = committed | {"commit": "def"}
    assert pr.get_updated_source(None, dirty) == dirty
    assert pr.get_updated_source(committed, later) is None
    assert pr.get_updated_source(committed, later | {"dirty": True}) is None
    assert pr.get_updated_source(dirty, dirty | {"commit": "def"}) is None
    assert pr.get_updated_source(dirty, later) == later
    # New content is recorded, as is a repo that wasn't known, for the commit
    # already there
    changed = dirty | {"sha256": "2"}
    assert pr.get_updated_source(committed, changed) == changed
    repo = {"git_repo_url": "https://github.com/a/b", "project_path": "sub"}
    assert pr.get_updated_source(committed, later | repo) == committed | repo
    assert pr.get_updated_source(committed | repo, later) is None
    # What a tag holds is read back, skipping what isn't a source
    text = pr.write_sources({"calkit:a.png?kind=figure": committed})
    assert pr.read_sources(text) == {"calkit:a.png?kind=figure": committed}
    for bad in [None, "", "[]", "{", '{"a": 1, "b": {"commit": "abc"}}']:
        assert pr.read_sources(bad) == {}
