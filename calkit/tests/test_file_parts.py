"""Tests for ``calkit.file_parts``."""

import datetime
import json
import os

import pytest

import calkit
import calkit.file_parts as file_parts
from calkit.core import _load_yaml_readonly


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
    assert file_parts.describe(
        [
            f"{root}/run.m/%2Alines%3A3-9.json",
            f"{root}/run.m/%2Alines%3A12.json",
        ]
    ) == ["run.m (lines 3-9; line 12)"]


def test_to_source():
    get_path = file_parts.get_path
    assert file_parts.to_source(get_path("a/b.yaml", "x.y")) == "a/b.yaml"
    assert file_parts.to_source("../" + get_path("b.py", "f")) == "../b.py"
    # Parts of calkit.yaml are bookkeeping, and other files aren't parts
    for path in [get_path("sub/calkit.yaml", "pipeline"), "data.csv"]:
        assert file_parts.to_source(path) == path
    # Unless what's wanted is the file to keep
    assert (
        file_parts.to_source(get_path("sub/calkit.yaml", "pipeline"), True)
        == "sub/calkit.yaml"
    )


def test_read_source():
    def get(text: str, source: str, key: str = "*") -> object:
        return file_parts.read_source(text.encode(), source)(key)

    def same(one: str, two: str, source: str = "c.yaml") -> bool:
        one, two = [
            file_parts.dump(get(t, source), sort_keys=False)
            for t in (one, two)
        ]
        return one == two

    text = "# Geometry\nturbine: {tilt: 6.0, cones: [1, 4]}\n1: one\n"
    assert get(text, "c.yaml", "turbine.tilt") == 6.0
    assert get(text, "c.yaml", "turbine.cones.1") == 4
    # Formatting isn't data, including line endings and a byte order mark
    assert same(
        text,
        "\ufeffturbine:\r\n  tilt: 6.00 # Up\r\n"
        "  cones:\r\n  - 1\r\n  - 4\r\n1: one\r\n",
    )
    assert same("a: b c", "a: >-\n  b\n  c\n")
    assert same(
        "a: &x {b: 1}\nc: {<<: *x, d: 2}", "a: {b: 1}\nc: {b: 1, d: 2}"
    )
    # But values any reader could take differently are, e.g., PyYAML, which
    # reads YAML 1.1, where the second of these isn't a number, or a date
    # isn't text
    for one, two in [
        ("a: 1.0e-5", "a: 1e-5"),
        ("a: yes", "a: true"),
        ("a: yes", "a: 'yes'"),
        ("a: 010", "a: 10"),
        ("a: 2026-01-02", "a: '2026-01-02'"),
        ("a: 12:30:45", "a: '12:30:45'"),
        ("a: 1", "a: '1'"),
        ("a: 1", "a: 1.0"),
        ("a: 1", "a: !custom 1"),
        ("1: a", "'1': a"),
        ("'!1': a", "1: a"),
        # Code can go through a file in order
        ("a: 1\nb: 2", "b: 2\na: 1"),
    ]:
        assert not same(one, two), (one, two)
    assert same("a: 0.00001", "a: 1.0e-5")
    # Keys that aren't text can still be named, unless it's unclear which
    for key, named in [
        ("1", "1"),
        ("true", "true"),
        ("on", "on"),
        ("2026-01-02", "2026-01-02"),
        ("'!x'", "!x"),
    ]:
        assert get(f"{key}: {{b: one}}", "c.yaml", f"{named}.b") == "one"
    with pytest.raises(ValueError, match="two keys are named '1'"):
        get("1: a\n'1': b", "c.yaml", "1")
    assert get("a: !custom {b: 1}", "c.yaml", "a.b") == 1
    assert get("", "c.yaml") is None
    assert get('{"a": {"b": null}}', "c.json", "a.b") is None
    assert get('{"!a": 1}', "c.json", "!a") == 1
    assert get("[a]\nb = 2\n", "c.toml", "a.b") == 2
    assert not same("a = 2026-01-02", "a = '2026-01-02'", "c.toml")
    # Half of an escaped character can still be written
    file_parts.dump(get('"\\ud800"', "c.json")).encode()
    for bad, key in [
        ("a: 1", "b"),
        ("a: 1.0e-5", "a.b"),
        ("a: 1e-5", "a.b"),
        ("a: [1]", "a.1"),
    ]:
        with pytest.raises(ValueError, match="c.yaml doesn't have key"):
            get(bad, "c.yaml", key)
    with pytest.raises(ValueError, match="m.py doesn't define 'g'"):
        get("def f(): pass", "m.py", "g")
    for bad in [("a: [", "c.yaml"), ("def f(:", "m.py"), ("{", "c.json")]:
        with pytest.raises(ValueError, match=f"Can't read {bad[1]}"):
            get(*bad)
    # A small file can't expand into an enormous one
    bomb = "a0: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"a{n}: &a{n} [{', '.join([f'*a{n - 1}'] * 10)}]\n"
        for n in range(1, 12)
    )
    with pytest.raises(ValueError, match="too much data"):
        get(bomb, "c.yaml")


def test_lines():
    key = file_parts.get_lines_key
    assert key("3-9") == key(" 3 - 9 ") == "*lines:3-9"
    assert key(4) == key("4-4") == "*lines:4"
    for bad in ["0-2", "5-3", "a", "", "1-2-3", True, -1]:
        with pytest.raises(ValueError, match="lines"):
            key(bad)
    assert file_parts.parse_lines_key("*lines:3-9") == (3, 9)
    assert file_parts.parse_lines_key("lines:3-9") is None
    assert file_parts.describe_key("*lines:4") == "line 4"
    assert file_parts.describe_key("tilt") == "tilt"
    text = "a = 1\r\nb = 2\r\nc = 3\r\n"
    # Any text file's lines, as text, without the line endings
    for source in ["run.m", "c.yaml", "m.py", "notes"]:
        get = file_parts.read_source(text.encode(), source)
        assert get("*lines:2-3") == ["b = 2", "c = 3"]
        with pytest.raises(ValueError, match="has 3 lines, so doesn't have"):
            get("*lines:3-4")
    # Only a key needs the file to be valid
    get = file_parts.read_source(b"x = [\n", "c.json")
    assert get("*lines:1") == ["x = ["]
    with pytest.raises(ValueError, match="Can't read c.json"):
        get("x")
    with pytest.raises(ValueError, match="as text"):
        file_parts.read_source(b"\xff\xfe", "run.m")("*lines:1")
    # Lines a part had, found elsewhere
    moved = file_parts.find_moved_lines
    text = "new\na = 1\nb = 2\n"
    assert moved(text, "*lines:1-2", ["a = 1", "b = 2"]) == "*lines:2-3"
    assert moved(text, "*lines:2-3", ["a = 1", "b = 2"]) is None
    assert moved(text, "*lines:1", ["gone"]) is None
    assert moved("a\n\n\nb\n", "*lines:1", [""]) is None


def test_fragments():
    # Marked with comments in the file's own language
    for source, start, end in [
        ("run.m", "% calkit fragment name=fit", "% /calkit fragment"),
        ("m.py", "# calkit fragment name=fit", "# /calkit fragment"),
        ("a.jl", "  ## calkit fragment name=fit", "  ## /calkit fragment"),
        ("a.c", "/* calkit fragment name=fit */", "/* /calkit fragment */"),
        ("a.cpp", "// calkit fragment name=fit", "//   /calkit fragment"),
        ("a.f90", "! calkit fragment name=fit", "! /calkit fragment"),
        ("c.toml", '#calkit fragment name="fit"', "#/calkit fragment"),
    ]:
        for newline in ["\n", "\r\n"]:
            lines = ["a = 1", start, "b = 2", "", "c = 3", end, "d = 4"]
            get = file_parts.read_source(newline.join(lines).encode(), source)
            assert get("*fragment:fit") == ["b = 2", "", "c = 3"]
            with pytest.raises(ValueError, match=r"'x' \(fragments: fit\)"):
                get("*fragment:x")
    assert file_parts.describe(
        [file_parts.get_path("run.m", "*fragment:fit")]
    ) == ["run.m (fragment=fit)"]
    # One in another is part of it, but its markers aren't
    text = """# calkit fragment name=a
x = 1
# calkit fragment name=b
y = 2
# /calkit fragment
# /calkit fragment
# Not a marker: calkit fragment name=c
"""
    assert file_parts.read_fragments(text, "a.R") == {
        "a": ["x = 1", "y = 2"],
        "b": ["y = 2"],
    }
    for bad, message in [
        ("# calkit fragment name=a\n", "'a' is not ended"),
        ("# /calkit fragment\n", "a.R:1: .* ends no fragment"),
        ("# calkit fragment\n", "takes a name"),
        ("# calkit fragment name=a x=1\n", "takes a name"),
        ("# calkit fragment name=a/b\n", "not valid"),
        (text + text, "a.R:8: fragment 'a' is already marked"),
    ]:
        with pytest.raises(ValueError, match=message):
            file_parts.read_fragments(bad, "a.R")
    with pytest.raises(ValueError, match="as text"):
        file_parts.read_source(b"\xff\xfe", "run.m")("*fragment:a")
    # The rest of the file needn't be code this version of Python reads
    get = file_parts.read_source(f"{text}not code!\n".encode(), "m.py")
    assert get("*fragment:b") == ["y = 2"]
    assert get("*lines:2") == ["x = 1"]
    with pytest.raises(ValueError, match="Can't read m.py"):
        get("x")
    # In a Markdown file, those in examples are left alone, and what another
    # file includes leaves out its values and what it includes itself
    text = """# Top
<!-- calkit fragment name=a -->
```python
# calkit fragment name=b
```
Is <!-- ckvalue r.json v -->3<!-- /ckvalue -->.
<!-- calkit include path=b.md -->
Copy.
<!-- /calkit include -->
<!-- /calkit fragment -->
"""
    get = file_parts.read_source(text.encode(), "a.md")
    lines = text.splitlines()[2:-1]
    assert get("*fragment:a") == lines
    with pytest.raises(ValueError, match="has no fragment 'b'"):
        get("*fragment:b")
    lines[3] = "Is <!-- ckvalue r.json v --><!-- /ckvalue -->."
    del lines[5]
    included = "\n".join(lines) + "\n"
    assert get("fragment=a") == "\n" + included + "\n"
    top = "\n# Top\n" + included + "\n"
    assert get("all") == get("section=top") == top
    assert file_parts.describe(
        [
            file_parts.get_path("a.md", "section=top"),
            file_parts.get_path("b.md", "all"),
        ]
    ) == ["a.md (section=top)", "b.md"]


def test_read_python():
    def get(text: str, key: str) -> dict | str:
        return file_parts.read_python(text.encode())(key)

    text = '''"""Helpers."""
import numpy as np, os
from settings import RHO
import matplotlib.pyplot as plt

SCALE = 2.0
UNUSED = 1
TABLE = {"a": 1}


def area(r):
    """The swept area."""
    return np.pi * r**2


def power(u, r=1.0):  # In W
    return SCALE * RHO * area(r) * u**3


def other():
    return UNUSED, os.getcwd(), plt


class Case:
    """A case."""

    size: int = 1
    """How big it is."""

    @property
    def table(self):
        return TABLE


if __name__ == "__main__":
    print(power(1))
'''
    assert set(get(text, "power")["definitions"]) == {
        "power",
        "SCALE",
        "RHO",
        "area",
        "np",
    }
    assert set(get(text, "Case")["definitions"]) == {"Case", "TABLE"}
    assert set(get(text, "SCALE")["definitions"]) == {"SCALE"}

    def changes(old: str, new: str, key: str = "power") -> bool:
        assert old in text
        return get(text.replace(old, new), key) != get(text, key)

    # Not what doesn't change what it does
    assert not changes("  # In W", "")
    assert not changes("The swept area.", "Swept area, in m^2.")
    assert not changes("SCALE * RHO * area(r)", "(SCALE*RHO\n  * area( r ))")
    assert not changes("UNUSED = 1", "UNUSED = 2")
    assert not changes("return UNUSED,", "return 2 * UNUSED,")
    assert not changes("size: int = 1", "size: int = 2")
    assert not changes("print(power(1))", "print(power(2))")
    assert not changes('"""How big it is."""', "", key="Case")
    assert not changes("SCALE = 2.0\nUNUSED = 1", "UNUSED = 1\nSCALE = 2.0")
    # But what it uses, however far back
    assert changes("u**3", "u**2")
    assert changes("np.pi * r**2", "np.pi * r")
    assert changes("SCALE = 2.0", "SCALE = 2")
    assert changes("SCALE = 2.0", "SCALE = 2.0\nSCALE = 3.0")
    assert changes("from settings import RHO", "from config import RHO")
    # And what runs on import, which can change anything, whatever it's
    # written as
    for line in [
        "np.random.seed(1)",
        "_ = np.random.seed(1)",
        "plt.rcParams['x'] = 1",
        "[np.random.seed(s) for s in [1]]",
        "x: int = np.random.seed(1)",
        "if (x := np.random.seed(1)): pass",
        "def g(x=np.random.seed(1)): pass",
        "@plt.register\ndef g(): pass",
        "class G(plt.Style): pass",
        "class G(metaclass=plt.Style): pass",
        "class G:\n    np.random.seed(1)",
        "try:\n    import fast\nexcept ImportError:\n    pass",
        # Nothing uses it, so it must be for what importing it does
        "import my_plot_style",
        "from my_plot_style import *",
    ]:
        assert changes("UNUSED = 1", f"UNUSED = 1\n{line}"), line
    # All of it, where everything counts but comments, formatting, and
    # docstrings
    assert not changes("  # In W", "", key="*")
    assert not changes("The swept area.", "", key="*")
    assert changes("UNUSED = 1", "UNUSED = 2", key="*")
    assert changes("print(power(1))", "print(power(2))", key="*")
    with pytest.raises(KeyError):
        get(text, "area.r")


def test_read_python_indirect_uses():
    # What 'run' does changes between each pair, without it, or anything it
    # names outright, being edited
    def get(text: str, key: str = "run") -> dict | str:
        return file_parts.read_python(text.encode(), "helpers")(key)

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
    subclasses = """
class Base:
    pass
class Child(Base):
    x = 1
def run():
    return [c.x for c in Base.__subclasses__()]
"""
    for text, old, new in [
        (registry, "return 1", "return 2"),
        (
            registry.replace("@register\n", "")
            + "CASES['baseline'] = baseline",
            "return 1",
            "return 2",
        ),
        (subclasses, "x = 1", "x = 2"),
        # The order statements are in
        (
            "X = [1]\nY = X[0]\nX[0] = 2\ndef run():\n    return Y",
            "Y = X[0]\nX[0] = 2",
            "X[0] = 2\nY = X[0]",
        ),
        (
            "X = 1\nY = X\nX = 2\ndef run():\n    return Y",
            "Y = X\nX = 2",
            "X = 2\nY = X",
        ),
        # Another name for the same object
        (
            "X = []\nY = X\nY.append(1)\ndef run():\n    return X",
            "append(1)",
            "append(2)",
        ),
        ("A, B = 1, 2\ndef run():\n    return B", "1, 2", "1, 3"),
        # Names looked up by their text
        ("X = 1\ndef run():\n    return eval('2 * X')", "X = 1", "X = 2"),
        (
            "X_1 = 1\ndef run(n):\n    return globals()[f'X_{n}']",
            "X_1 = 1",
            "X_1 = 2",
        ),
        (
            "import sys\nX_1 = 1\ndef run(n):\n"
            "    return getattr(sys.modules[__name__], f'X_{n}')",
            "X_1 = 1",
            "X_1 = 2",
        ),
        ("X = 1\ndef run(d):\n    return d.query('a > @X')", "= 1", "= 2"),
        # Defined in more than one place
        (
            "try:\n    from fast import run\nexcept ImportError:\n"
            "    def run():\n        return 1",
            "return 1",
            "return 2",
        ),
        # Docstrings the file reads
        ('"""A"""\ndef run():\n    return __doc__', "A", "B"),
        (
            'def f():\n    """A"""\ndef run():\n    return f.__doc__',
            "A",
            "B",
        ),
        # Text other code is given or asks for
        (
            "import inspect\ndef f():\n    'A'\ndef run():\n"
            "    return inspect.getdoc(f)",
            "'A'",
            "'B'",
        ),
        (
            "from lib import S\nclass Q(S):\n    'A'\ndef run():\n"
            "    return Q",
            "'A'",
            "'B'",
        ),
        (
            "from lib import tool\n@tool\ndef run():\n    'A'\n    f()",
            "'A'",
            "'B'",
        ),
        # A variable set from inside another function
        (
            "X = None\ndef init():\n    global X\n    X = 1\n"
            "def run():\n    return X",
            "X = 1",
            "X = 2",
        ),
        # Names looked up in the module
        *[
            (f"{start}def case_a():\n    return 1\n{end}", "1", "2")
            for start, end in [
                ("", "C = locals()\ndef run(n):\n    return C[n]()"),
                (
                    "import importlib\n",
                    "def run(n):\n"
                    "    m = importlib.import_module(__name__)\n"
                    "    return getattr(m, n)()",
                ),
                (
                    "",
                    "def run(n):\n    import helpers\n"
                    "    return getattr(helpers, n)()",
                ),
                ("", "def run(n):\n    return run.__globals__[n]()"),
            ]
        ],
        # None, True, and 1 aren't the same, though 1 == True
        ("run = 1", "1", "True"),
        ("run = None", "None", "'None'"),
        ("def run():\n    return f'{1:.2f}'", ".2f", ".3f"),
        ("def run():\n    return f''", " f''", ""),
    ]:
        assert old in text
        assert get(text) != get(text.replace(old, new)), text
    # The same on every machine, whichever Python it has
    assert get("run = f'{1:.2f}' '' f'a' 'b'")["definitions"] == {
        "run": "sha256:ffa9f1286fdf20f2224a9629261126d2fb26ec609da17339eff429fc17dbfebb"
    }


def test_read_python_order():
    # Where a definition is only counts if it can matter
    def get(text: str) -> str:
        get_part = file_parts.read_source(text.encode(), "m.py")
        return file_parts.get_text(get_part, "run")

    run = "def run():\n    return os, json, A, B\n"
    pieces = ["import os\n", "import json\n", "A = 1\n", "B = 2\n", run]
    expected = get("".join(pieces))
    assert get("".join(reversed(pieces))) == expected
    pieces[3] = "B = A\n"
    assert get("".join(pieces)) != expected


def test_part_updater(tmp_dir):
    updater = file_parts.PartUpdater()
    part = os.path.abspath(file_parts.get_path("c.yaml", "a"))
    assert updater.update(os.path.abspath("c.yaml")) is None
    assert updater.update(part) == os.path.abspath("c.yaml")
    for text in ["a: 1\n", "a: 23\n"]:
        with open("c.yaml", "w") as f:
            f.write(text)
        assert updater.update(part) is None
        with open(part) as f:
            assert f.read().strip() == text.split()[1]
    with open("c.yaml", "w") as f:
        f.write("other: 1\n")
    with pytest.raises(ValueError, match="doesn't have key 'a'"):
        updater.update(part)
    os.remove("c.yaml")
    assert updater.update(part) is not None
    assert not os.path.exists(part)
    # Nor does Calkit's own part of a calkit.yaml have a file to read it from
    own = os.path.abspath(file_parts.get_path("calkit.yaml", "questions"))
    assert updater.update(own) is None


def test_write_from_sources(tmp_dir, monkeypatch):
    read = []
    read_source = file_parts.read_source

    def record_read(content: bytes, source: str) -> object:
        read.append(source)
        return read_source(content, source)

    monkeypatch.setattr(file_parts, "read_source", record_read)
    # With nothing to write, nothing is
    file_parts.write_from_sources([])
    assert not os.path.exists(".calkit")
    os.makedirs("sub")
    with open("sub/c.yaml", "w") as f:
        f.write("a: 1\nb: 2\n")
    parts = [file_parts.get_path("sub/c.yaml", k) for k in ["a", "b"]]
    file_parts.write_from_sources(parts)
    assert read == ["sub/c.yaml"]
    with open(parts[1]) as f:
        assert f.read() == "2\n"
    # One that hasn't changed isn't read again
    read.clear()
    file_parts.write_from_sources(parts)
    assert read == []
    # Unless a part was removed, changed, or added
    os.remove(parts[0])
    file_parts.write_from_sources(parts)
    assert read and os.path.isfile(parts[0])
    with open(parts[0], "w") as f:
        f.write("wrong")
    file_parts.write_from_sources(parts)
    with open(parts[0]) as f:
        assert f.read() == "1\n"
    read.clear()
    parts.append(file_parts.get_path("sub/c.yaml", "*"))
    file_parts.write_from_sources(parts)
    assert read and os.path.isfile(parts[2])
    # Only a part that changed is written
    before = os.stat(parts[0]).st_mtime_ns
    with open("sub/c.yaml", "w") as f:
        f.write("a: 1\nb: 30\n")
    file_parts.write_from_sources(parts)
    with open(parts[1]) as f:
        assert f.read() == "30\n"
    assert os.stat(parts[0]).st_mtime_ns == before
    # A file replaced by another of the same size and age, e.g., by rsync,
    # is read
    stat = os.stat("sub/c.yaml")
    with open("sub/new.yaml", "w") as f:
        f.write("a: 1\nb: 40\n")
    os.utime("sub/new.yaml", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    os.replace("sub/new.yaml", "sub/c.yaml")
    file_parts.write_from_sources(parts)
    with open(parts[1]) as f:
        assert f.read() == "40\n"
    # One that fails partway isn't taken for done once it's put back
    with open("sub/c.yaml", "w") as f:
        f.write("a: 2\n")
    with pytest.raises(ValueError, match="doesn't have key 'b'"):
        file_parts.write_from_sources(parts)
    with open("sub/c.yaml", "w") as f:
        f.write("a: 1\nb: 40\n")
    file_parts.write_from_sources(parts)
    with open(parts[0]) as f:
        assert f.read() == "1\n"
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
    # A key a stage names is told apart from those, and read from the file
    # like any other's, so order and how a value is written count
    section = file_parts.get_input_section("sub/calkit.yaml", "procedures.a")
    assert section == "*key:procedures.a"
    assert file_parts.describe_key(section) == "procedures.a"
    assert file_parts.is_from_source("calkit.yaml", section)
    assert not file_parts.is_from_source("sub/calkit.yaml", "questions")
    assert file_parts.get_input_section("calkit.yaml", "*") == "*"
    texts = [
        file_parts.get_text(
            file_parts.read_source(text, "calkit.yaml"), section
        )
        for text in [
            b"procedures: {a: {x: 1, y: 1e-5}} # One",
            b"procedures:\n  a:\n    x: 1\n    y: 1e-5\n",
            b"procedures: {a: {y: 1e-5, x: 1}}",
            b"procedures: {a: {x: 1, y: 1.0e-5}}",
        ]
    ]
    assert texts[0] == texts[1]
    assert len(set(texts)) == 3
    # Data, not text: comments and formatting don't change a part, and
    # neither does the order keys are written in
    one = calkit.ryaml.load("a: 1  # A comment\nb:   [1, 2]\n")
    two = calkit.ryaml.load("b:\n  - 1\n  - 2\na: 1\n")
    assert file_parts.dump(one) == file_parts.dump(two)
    # Keys of different types can be sorted, and however a file was read, a
    # time is the same
    assert '"1": 2' in file_parts.dump({"a": 1, 1: 2})
    time = "a: 2001-12-14t21:59:43-05:00\n"
    assert file_parts.dump(calkit.ryaml.load(time)) == file_parts.dump(
        _load_yaml_readonly(time)
    )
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


def test_write_lines(tmp_dir, capsys):
    with open("run.m", "w") as f:
        f.write("% Run\ntilt = 6;\nyaw = 0;\n")
    parts = [file_parts.get_path("run.m", "*lines:2-3")]
    file_parts.write_from_sources(parts)
    with open(parts[0]) as f:
        assert json.load(f) == ["tilt = 6;", "yaw = 0;"]
    # Lines added above move the ones it had, which it warns about
    with open("run.m", "w") as f:
        f.write("% Run\n% By hand\ntilt = 6;\nyaw = 0;\n")
    file_parts.write_from_sources(parts)
    assert (
        "Lines 2-3 of run.m, which a stage depends on, are now lines 3-4"
        in (capsys.readouterr().err)
    )
    with open(parts[0]) as f:
        assert json.load(f) == ["% By hand", "tilt = 6;"]
    # But not about lines that only changed
    with open("run.m", "w") as f:
        f.write("% Run\n% By hand\ntilt = 0;\nyaw = 0;\n")
    file_parts.write_from_sources(parts)
    assert "which a stage depends on" not in capsys.readouterr().err


def test_read_tex_fragments():
    text = (
        "Before \\begin{ckfragment}{inline}five\\end{ckfragment}, and\n"
        "% \\begin{ckfragment}{commented}\n"
        "\\begin{verbatim}\n\\begin{ckfragment}{shown}\n\\end{verbatim}\n"
        "  \\begin{ckfragment}{outer} % the abstract\n"
        "One. 5\\% % a comment\n"
        "\\begin{ckfragment}{inner}\n\nTwo.\n\\end{ckfragment}\n"
        "Three.\n"
        "\\end{ckfragment}\n"
        "% calkit fragment name=rows\na & b \\\\\n% /calkit fragment\n"
    )
    assert file_parts.read_fragments(text, "a.tex") == {
        "inline": ["five"],
        "inner": ["", "Two."],
        "outer": ["One. 5\\% % a comment", "", "Two.", "Three."],
        "rows": ["a & b \\\\"],
    }
    # The space the commands skip goes with them, and what isn't run, or is
    # a % that isn't a comment, is left alone
    assert file_parts.read_fragments(
        "\\begin{ckfragment}{outer}\n"
        "(\\begin{ckfragment}{a}\nseven\n\\end{ckfragment}), then\n"
        "\\verb|\\begin{ckfragment}{x}| \\url{a%20b}"
        "\\begin{ckfragment}{b} eight \\end{ckfragment}, done\n"
        "\\iffalse\\begin{ckfragment}{x}\\fi\n"
        "\\end{ckfragment}\n\\end{document}\\begin{ckfragment}{x}\n",
        "a.tex",
    ) == {
        "a": ["seven"],
        "b": ["eight"],
        "outer": [
            "(seven), then",
            "\\verb|\\begin{ckfragment}{x}| \\url{a%20b}eight, done",
            "\\iffalse\\begin{ckfragment}{x}\\fi",
        ],
    }
    # It's only a command in LaTeX
    assert "inline" not in file_parts.read_fragments(text, "a.txt")
    begin, end = "\\begin{ckfragment}{a}\n", "\\end{ckfragment}\n"
    for bad, message in [
        (end, "a.tex:1: .* ends no fragment"),
        ("\n" + begin, "a.tex:2: fragment 'a' is not ended"),
        ((begin + end) * 2, "a.tex:3: fragment 'a' is already marked"),
        (begin + begin + end * 2, "a.tex:2: fragment 'a' is already marked"),
        ("\\begin{ckfragment}{../a}\n" + end, "name '../a' is not valid"),
        (
            begin + end + "% calkit fragment name=a\n% /calkit fragment\n",
            "'a' is marked twice",
        ),
    ]:
        with pytest.raises(ValueError, match=message):
            file_parts.read_fragments(bad, "a.tex")
