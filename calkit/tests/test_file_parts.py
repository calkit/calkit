"""Tests for ``calkit.file_parts``."""

import datetime
import os

import pytest

import calkit
import calkit.file_parts as file_parts


def test_paths():
    # A part is named for its source, section, and item, each one path
    # component, so a source in a folder or a name with a slash can't be
    # read as another part
    root = ".calkit/local/file-parts"
    assert file_parts.get_path("calkit.yaml", "owner") == (
        f"{root}/calkit.yaml/owner.json"
    )
    assert file_parts.get_path("calkit.yaml", "procedures", "a/b c") == (
        f"{root}/calkit.yaml/procedures/a%2Fb%20c.json"
    )
    assert file_parts.get_path("sub/calkit.yaml", "pipeline") == (
        f"{root}/sub%2Fcalkit.yaml/pipeline.json"
    )
    for source, section, item in [
        ("calkit.yaml", "owner", None),
        ("calkit.yaml", "procedures", "a/b c"),
        ("sub/calkit.yaml", "pipeline", None),
    ]:
        path = file_parts.get_path(source, section, item)
        assert file_parts.parse_path(path) == (source, section, item)
    # Seen from a stage's wdir, or under a subproject, the source is too
    assert file_parts.parse_path(
        f"../{root}/sub%2Fcalkit.yaml/pipeline.json"
    ) == ("../sub/calkit.yaml", "pipeline", None)
    assert file_parts.parse_path(f"sub/{root}/calkit.yaml/owner.json") == (
        "sub/calkit.yaml",
        "owner",
        None,
    )
    # Anything else isn't a part
    for path in [
        "calkit.yaml",
        ".calkit/local/current-periods/1-day-utc.txt",
        f"{root}/calkit.yaml/a/b/c.json",
        f"{root}/calkit.yaml/owner.txt",
    ]:
        assert file_parts.parse_path(path) is None


def test_describe():
    root = ".calkit/local/file-parts"
    assert file_parts.describe(
        [
            "data.csv",
            f"{root}/calkit.yaml/questions/q1.json",
            "script.py",
            f"{root}/calkit.yaml/questions/2.json",
            f"{root}/calkit.yaml/owner.json",
            f"{root}/sub%2Fcalkit.yaml/pipeline.json",
        ]
    ) == [
        "data.csv",
        "calkit.yaml (questions: q1, 2; owner)",
        "script.py",
        "sub/calkit.yaml (pipeline)",
    ]
    assert file_parts.describe([]) == []
    # All of a file, compared as data, is just that file
    assert file_parts.describe(
        [
            f"{root}/cfg.yaml/%2A.json",
            f"{root}/a%2Fb.yaml/turbine.tilt.json",
        ]
    ) == ["cfg.yaml", "a/b.yaml (turbine.tilt)"]


def test_to_source():
    get_path = file_parts.get_path
    assert file_parts.to_source(get_path("a/b.yaml", "x.y")) == "a/b.yaml"
    assert file_parts.to_source("../" + get_path("b.py", "f")) == "../b.py"
    # Parts of calkit.yaml are bookkeeping, and other files aren't parts
    for path in [get_path("sub/calkit.yaml", "pipeline"), "data.csv"]:
        assert file_parts.to_source(path) == path


def test_get_source_data():
    def get(text: str, source: str, key: str = "*") -> object:
        return file_parts.get_source_data(text.encode(), source, key)

    text = "# Geometry\nturbine: {tilt: 6.0, cones: [1, 4]}\n1: one\n"
    assert get(text, "c.yaml", "turbine.tilt") == 6.0
    assert get(text, "c.yaml", "turbine.cones.1") == 4
    # A key that isn't text can still be named, and sorted among others
    assert get(text, "c.yaml", "1") == "one"
    assert '"1": "one"' in file_parts.dump(get(text, "c.yaml"))
    # Formatting isn't data, including line endings and a byte order mark
    reformatted = (
        "\ufeff1: one\r\nturbine:\r\n  tilt: 6.00 # Up\r\n"
        "  cones:\r\n  - 1\r\n  - 4\r\n"
    )
    assert file_parts.dump(get(text, "c.yaml")) == file_parts.dump(
        get(reformatted, "c.yml")
    )
    # YAML 1.2, so these differ, as they would to what reads the file
    assert get("a: yes", "c.yaml") != get("a: true", "c.yaml")
    assert get('{"a": {"b": null}}', "c.json", "a.b") is None
    assert get("[a]\nb = 2\n", "c.toml", "a.b") == 2
    with pytest.raises(ValueError, match="c.yaml doesn't have key 'turbine.y"):
        get(text, "c.yaml", "turbine.yaw")
    with pytest.raises(ValueError, match="m.py doesn't define 'g'"):
        get("def f(): pass", "m.py", "g")
    for bad in [("a: [", "c.yaml"), ("def f(:", "m.py"), ("{", "c.json")]:
        with pytest.raises(ValueError, match=f"Can't read {bad[1]}"):
            get(*bad)


def test_get_python_data():
    get = file_parts.get_python_data
    text = '''"""Helpers."""
import numpy as np, os
from settings import RHO
import matplotlib.pyplot as plt

SCALE = 2.0
UNUSED = 1
TABLE = {"a": 1}
TABLE["b"] = 2


def area(r):
    """The swept area."""
    return np.pi * r**2


def power(u, r=1.0):  # In W
    return SCALE * RHO * area(r) * u**3


def other():
    return UNUSED, os.getcwd()


class Case:
    """A case."""

    table = TABLE


if __name__ == "__main__":
    print(power(1))
'''
    power = get(text, "power")
    assert set(power) == {"power", "SCALE", "RHO", "area", "np"}
    assert set(get(text, "Case")) == {"Case", "TABLE"}
    assert set(get(text, "SCALE")) == {"SCALE"}

    def changes(old: str, new: str, key: str = "power") -> bool:
        assert old in text
        return get(text.replace(old, new), key) != get(text, key)

    # Not what doesn't change what it does
    assert not changes("  # In W", "")
    assert not changes("The swept area.", "Swept area, in m^2.")
    assert not changes("SCALE * RHO * area(r)", "(SCALE*RHO\n  * area( r ))")
    assert not changes("UNUSED = 1", "UNUSED = 2")
    assert not changes("as np, os", "as np, os, sys")
    assert not changes("print(power(1))", "print(power(2))")
    # But what it uses, however far back
    assert changes("u**3", "u**2")
    assert changes("np.pi * r**2", "np.pi * r")
    assert changes("SCALE = 2.0", "SCALE = 2")
    assert changes("from settings import RHO", "from config import RHO")
    assert changes('TABLE["b"] = 2', 'TABLE["b"] = 3', key="Case")
    # And what runs on import, which can change anything
    assert changes("UNUSED = 1", "UNUSED = 1\nnp.random.seed(1)")
    assert changes("UNUSED = 1", "plt.rcParams['x'] = 1")
    # All of it, where everything counts but comments, formatting, and
    # docstrings
    assert not changes("  # In W", "", key="*")
    assert not changes("The swept area.", "", key="*")
    assert changes("UNUSED = 1", "UNUSED = 2", key="*")
    assert changes("print(power(1))", "print(power(2))", key="*")
    # A file that reads its docstrings keeps them
    assert get('"""A"""\nx = __doc__', "*") != get('"""B"""\nx = __doc__', "*")
    # A function a decorator from the same file adds to a registry counts
    # for what uses the registry
    registry = """
CASES = {}
def register(f):
    CASES[f.__name__] = f
    return f
@register
def baseline():
    return 1
def run(name):
    return CASES[name]()
"""
    assert get(registry, "run") != get(
        registry.replace("return 1", "return 2"), "run"
    )
    # None, True, and 1 aren't the same, though 1 == True
    assert get("x = 1", "x") != get("x = True", "x")
    assert get("x = None", "x") != get("x = 'None'", "x")
    # The same on every machine, whichever Python it has
    assert get("x = f'{1:.2f}'", "x") == {
        "x": "sha256:dfedc7052118efaa266a1cd6617828294f9f8a967099045d666c2f8296409039"
    }
    with pytest.raises(KeyError):
        get(text, "area.r")


def test_write_from_sources(tmp_dir, monkeypatch):
    read = []
    get_source_data = file_parts.get_source_data

    def record_read(content: bytes, source: str, key: str) -> object:
        read.append((source, key))
        return get_source_data(content, source, key)

    monkeypatch.setattr(file_parts, "get_source_data", record_read)
    # With nothing to write, nothing is
    file_parts.write_from_sources([])
    assert not os.path.exists(".calkit")
    os.makedirs("sub")
    with open("sub/c.yaml", "w") as f:
        f.write("a: 1\nb: 2\n")
    parts = [file_parts.get_path("sub/c.yaml", k) for k in ["a", "b"]]
    file_parts.write_from_sources(parts)
    assert read == [("sub/c.yaml", "a"), ("sub/c.yaml", "b")]
    with open(parts[1]) as f:
        assert f.read() == "2\n"
    # One that hasn't changed isn't read again
    read.clear()
    file_parts.write_from_sources(parts)
    assert read == []
    # Unless a part was removed or added
    os.remove(parts[0])
    file_parts.write_from_sources(parts)
    assert read and os.path.isfile(parts[0])
    read.clear()
    parts.append(file_parts.get_path("sub/c.yaml", "*"))
    file_parts.write_from_sources(parts)
    assert ("sub/c.yaml", "*") in read
    # Only a part that changed is written
    before = os.stat(parts[0]).st_mtime_ns
    with open("sub/c.yaml", "w") as f:
        f.write("a: 1\nb: 30\n")
    file_parts.write_from_sources(parts)
    with open(parts[1]) as f:
        assert f.read() == "30\n"
    assert os.stat(parts[0]).st_mtime_ns == before
    # One whose file is gone is too
    os.remove("sub/c.yaml")
    file_parts.write_from_sources(parts)
    assert not any(os.path.exists(p) for p in parts)


def test_calkit_yaml_parts(tmp_dir):
    ck_info = {
        "owner": "o",
        "questions": [
            "Bare?",
            {
                "name": "q1",
                "question": "Named?",
                "verifications": [{"date": datetime.date(2026, 11, 29)}],
            },
        ],
        "procedures": {"prep": {"title": "Prep"}},
        "references": [
            {
                "path": "refs.bib",
                "values": {"liu2025": {"sigma": {"value": 0.3}}},
            }
        ],
    }
    get = file_parts.get_calkit_yaml_data
    assert get(ck_info, "owner") == "o"
    assert get(ck_info, "name") is None
    assert get(ck_info, "questions", "1") == {
        "position": 1,
        "question": "Bare?",
    }
    assert get(ck_info, "questions", "q1")["position"] == 2
    assert get(ck_info, "questions", "2") is None
    assert get(ck_info, "procedures", "prep") == {"title": "Prep"}
    assert get(ck_info, "reference-values", "liu2025") == {"sigma": 0.3}
    assert get(ck_info, "reference-collections") == ["refs.bib"]
    # A stage can name a key within it, or all of the questions
    assert get(ck_info, "procedures.prep.title") == "Prep"
    assert get(ck_info, "questions")[0] == "Bare?"
    # Data, not text: comments and formatting don't change a part, and
    # neither does the order keys are written in
    one = calkit.ryaml.load("a: 1  # A comment\nb:   [1, 2]\n")
    two = calkit.ryaml.load("b:\n  - 1\n  - 2\na: 1\n")
    assert file_parts.dump(one) == file_parts.dump(two)
    # A date is written as its text
    assert '"date": "2026-11-29"' in file_parts.dump(
        get(ck_info, "questions", "q1")
    )
    # Only written when it changes, so what goes by timestamps reruns
    # nothing, and removed when nothing reads it, except the values quoted
    # from references, which documents read, and the pipeline, which a
    # parent project's wrapper stage reads
    owner = file_parts.get_path("calkit.yaml", "owner")
    assert file_parts.write(owner, "o")
    assert not file_parts.write(owner, "o")
    assert file_parts.write(owner, "p")
    procedure = file_parts.get_path("calkit.yaml", "procedures", "prep")
    values = file_parts.get_path("calkit.yaml", "reference-values", "liu2025")
    file_parts.write(procedure, {"title": "Prep"})
    pipeline = file_parts.get_path("calkit.yaml", "pipeline")
    file_parts.write(values, {"sigma": 0.3})
    file_parts.write(pipeline, {"stages": {}})
    file_parts.remove_unused({owner})
    for path in [owner, values, pipeline]:
        assert os.path.isfile(path)
    assert not os.path.exists(os.path.dirname(procedure))
