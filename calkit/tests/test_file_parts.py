"""Tests for ``calkit.file_parts``."""

import datetime
import os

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
