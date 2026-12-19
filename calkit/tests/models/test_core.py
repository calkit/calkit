"""Tests for ``calkit.models.core``."""

import pytest
from pydantic import ValidationError

from calkit.models.core import (
    ProjectInfo,
    Publication,
    Question,
    SetupRequirement,
    ShowcaseApp,
    ShowcaseFigure,
    StaticHtmlApp,
)


def test_publication_kind_no_longer_allows_presentation():
    # Presentations are a separate top-level concept now.
    with pytest.raises(ValidationError):
        Publication(
            path="p.pdf",
            title="P",
            kind="presentation",  # type: ignore[arg-type]
        )
    # A normal kind still validates.
    Publication(path="p.pdf", title="P", kind="journal-article")


def test_publication_reads_legacy_type_as_kind():
    # The web app wrote `type` before it was renamed to `kind`, so existing
    # projects still have that spelling on disk
    assert (
        Publication.model_validate(
            {"path": "p.pdf", "type": "journal-article"}
        ).kind
        == "journal-article"
    )
    # An explicit kind wins over a stale type
    assert (
        Publication.model_validate(
            {"path": "p.pdf", "kind": "report", "type": "book"}
        ).kind
        == "report"
    )
    # A type this model has no kind for stays ignored rather than refused,
    # e.g. the poster the web app used to offer, which is a presentation here
    assert (
        Publication.model_validate({"path": "p.pdf", "type": "poster"}).kind
        is None
    )


def test_project_info_has_results_and_presentations():
    info = ProjectInfo.model_validate(
        {
            "results": [{"path": "results/metrics.json", "key": "mean"}],
            "presentations": [{"path": "slides/talk.pdf", "title": "Talk"}],
        }
    )
    assert info.results[0].path == "results/metrics.json"
    assert info.results[0].key == "mean"
    # Both title and name are optional, since the path and key identify it
    assert info.results[0].title is None
    assert info.results[0].name is None
    assert info.presentations[0].path == "slides/talk.pdf"


def test_project_info_hub():
    # Not declaring a hub is valid and means the default (calkit.io)
    info = ProjectInfo.model_validate({"title": "T"})
    assert info.hub is None
    # A declared hub is a full base URL and round-trips
    info = ProjectInfo.model_validate({"hub": "https://calkit.io"})
    assert info.hub == "https://calkit.io"
    assert info.model_dump()["hub"] == "https://calkit.io"


def test_question_accepts_publication_evidence():
    q = Question.model_validate(
        {
            "question": "Does the paper support this?",
            "answer": "Yes.",
            "evidence": [
                {"kind": "publication", "path": "paper/paper.pdf"},
                {
                    "kind": "publication",
                    "path": "paper/supplement.pdf",
                    "explanation": "See Table 1.",
                },
            ],
        }
    )
    assert q.evidence is not None
    assert q.evidence[0].kind == "publication"
    assert q.evidence[0].path == "paper/paper.pdf"
    assert q.evidence[1].explanation == "See Table 1."


def test_question_evidence_kinds():
    from calkit.models.core import (
        DocumentEvidence,
        FileEvidence,
        ResultsEvidence,
    )

    def evidence(*entries: dict) -> list:
        q = Question.model_validate(
            {"question": "Q?", "answer": "A.", "evidence": list(entries)}
        )
        return q.evidence or []

    # A plain file has no kind, or a null one, and can cite lines
    parsed = evidence(
        {"path": "results/run/RESULTS.md", "lines": 8},
        {"kind": None, "path": "logs/agent.txt", "lines": "8-12"},
        {"path": "scripts/fit.py", "explanation": "The fit."},
        {"kind": "document", "path": "docs/write-up.md"},
    )
    assert [type(ev) for ev in parsed] == [
        FileEvidence,
        FileEvidence,
        FileEvidence,
        DocumentEvidence,
    ]
    assert [ev.lines for ev in parsed[:3]] == [8, "8-12", None]
    assert parsed[0].kind is None
    # Without a kind, a key or values still make it a result
    parsed = evidence(
        {"path": "results/fit.json", "key": "E"},
        {"kind": None, "path": "results/fit.json", "values": {"nu": "nu"}},
    )
    assert [type(ev) for ev in parsed] == [ResultsEvidence] * 2
    assert [ev.kind for ev in parsed] == ["result"] * 2
    # Lines are a line or a range of them, and a file has no kind to name
    for bad in [
        {"path": "a.txt", "lines": "12-8"},
        {"path": "a.txt", "lines": 0},
        {"path": "a.txt", "lines": "eight"},
        {"path": "a.txt", "lines": True},
        {"path": "a.txt", "kind": "file"},
        {"path": "a.txt", "kind": "nope"},
    ]:
        with pytest.raises(ValidationError):
            evidence(bad)
    # The published schema can't use oneOf, which a bare path would match
    # several times over
    schema = Question.model_json_schema()
    items = schema["properties"]["evidence"]["anyOf"][0]["items"]
    assert "oneOf" not in items
    assert {"$ref": "#/$defs/FileEvidence"} in items["anyOf"]
    file_schema = schema["$defs"]["FileEvidence"]
    assert file_schema["required"] == ["path"]
    assert file_schema["properties"]["kind"]["type"] == "null"


def test_apps():
    info = ProjectInfo.model_validate(
        {
            "apps": {
                "naca0012": {
                    "kind": "static-html",
                    "path": "app/index.html",
                    "title": "NACA 0012 explorer",
                    "stage": "build-app",
                }
            },
            "showcase": [{"app": "naca0012"}, {"figure": "figures/clcd.json"}],
        }
    )
    app = info.apps["naca0012"]
    assert isinstance(app, StaticHtmlApp)
    # The path names the HTML file, and its parent is the serving root
    assert app.path == "app/index.html"
    assert app.serve_dir == "app"
    assert app.stage == "build-app"
    # An app at the repo root serves from there rather than blowing up
    assert StaticHtmlApp(path="index.html").serve_dir == "."
    # The path names the entrypoint file, so anything that isn't one leaves
    # nothing to serve and no root to serve it from
    for bad in [".", "", "app", "app/", "/tmp/x.html", "../x.html"]:
        with pytest.raises(ValidationError):
            StaticHtmlApp(path=bad)
    # Apps can be showcased by key, alongside the existing entry kinds
    assert info.showcase is not None
    assert isinstance(info.showcase[0], ShowcaseApp)
    assert info.showcase[0].app == "naca0012"
    assert isinstance(info.showcase[1], ShowcaseFigure)
    # Apps are served from the project, so there is no URL to point
    # elsewhere and nothing embeds an arbitrary one
    with pytest.raises(ValidationError):
        StaticHtmlApp.model_validate(
            {"path": "app/index.html", "url": "https://example.com"}
        )
    with pytest.raises(ValidationError):
        ProjectInfo.model_validate(
            {"apps": {"legacy": {"kind": "external", "url": "https://x.io"}}}
        )


def test_requirement_forms_match_what_the_runtime_accepts():
    # ``calkit.core`` normalizes several spellings; the model must accept
    # every one of them, or an editor flags a project that loads and runs.
    info = ProjectInfo.model_validate(
        {
            "requirements": [
                "git",
                "calkit>=0.38",
                {"name": "uv", "kind": "app"},
                # Mapping form, including one with no body at all
                {"docker": {"kind": "app"}},
                {"pixi": None},
                # A setup dep needs no name: one is synthesized from a hash
                # of check_command
                {
                    "kind": "setup",
                    "check_command": "gh auth status",
                    "setup_command": "gh auth login",
                },
            ]
        }
    )
    assert len(info.requirements) == 6
    setup_req = info.requirements[-1]
    assert isinstance(setup_req, SetupRequirement)
    assert setup_req.name is None
    # Name is the identity for the other kinds, so it stays required there
    for bad in [{"kind": "app"}, {"kind": "env-var"}]:
        with pytest.raises(ValidationError):
            ProjectInfo.model_validate({"requirements": [bad]})
    # Only an env-var-path has somewhere to search, in either form
    for search_paths in ("~/apps/*/app.exe", ["~/apps/*/app.exe", "/opt/app"]):
        ProjectInfo.model_validate(
            {
                "requirements": [
                    {
                        "kind": "env-var-path",
                        "name": "APP",
                        "search_paths": search_paths,
                    },
                    {
                        "APP2": {
                            "kind": "env-var-path",
                            "search_paths": search_paths,
                        }
                    },
                ]
            }
        )
    for bad in [
        {"kind": "env-var", "name": "APP", "search_paths": "*"},
        {"kind": "app", "name": "APP", "search_paths": "*"},
        {"kind": "env-var-path", "search_paths": "*"},
    ]:
        with pytest.raises(ValidationError):
            ProjectInfo.model_validate({"requirements": [bad]})
    # 'dependencies' is the old name for the same key and still validates
    old = ProjectInfo.model_validate({"dependencies": ["git"]})
    assert old.dependencies == ["git"]


def test_machine_property_requirements():
    from calkit.models.core import (
        SystemEnvironment,
        SystemNumberRequirement,
        SystemValueRequirement,
    )

    info = ProjectInfo.model_validate(
        {
            "requirements": [
                {"kind": "cpu-count", "min": 2},
                {"kind": "memory-gb", "min": 8, "max": 128},
                {"kind": "os", "equals": ["Linux", "Darwin"]},
                {"kind": "calkit-python-version", "version_spec": ">=3.11"},
            ]
        }
    )
    assert isinstance(info.requirements[0], SystemNumberRequirement)
    assert isinstance(info.requirements[2], SystemValueRequirement)
    # A typo'd constraint leaves the entry saying nothing, which is caught
    with pytest.raises(ValidationError):
        ProjectInfo.model_validate(
            {"requirements": [{"kind": "cpu-count", "minimum": 2}]}
        )
    # An entry that constrains nothing asserts nothing; locking is what
    # 'results depend on this' is written as
    for vacuous in [{"kind": "cpu-count"}, {"kind": "os"}]:
        with pytest.raises(ValidationError):
            ProjectInfo.model_validate({"requirements": [vacuous]})
    # Nor can it ask for something nothing satisfies
    with pytest.raises(ValidationError):
        ProjectInfo.model_validate(
            {"requirements": [{"kind": "cpu-count", "min": 8, "max": 4}]}
        )
    # Versions of installed tools are an app requirement, not a property
    with pytest.raises(ValidationError):
        ProjectInfo.model_validate(
            {"requirements": [{"kind": "julia-version", "equals": "1.10"}]}
        )
    # A system environment declares its own, alongside what it locks
    env = SystemEnvironment.model_validate(
        {
            "kind": "system",
            "host": "box",
            "requirements": [{"kind": "cpu-count", "min": 16}, "julia>=1.10"],
            "lock": ["cpu-count", "julia-version"],
        }
    )
    assert len(env.requirements) == 2
    assert env.lock == ["cpu-count", "julia-version"]
    # A version can be locked to a given precision, but only a known one
    lock = [
        "python-version-minor",
        "gcc-version-major",
        "gcc-version-patch",
        "gcc-version-full",
    ]
    env = SystemEnvironment.model_validate({"kind": "system", "lock": lock})
    assert env.lock == lock
    with pytest.raises(ValidationError):
        SystemEnvironment.model_validate(
            {"kind": "system", "lock": ["gcc-version-micro"]}
        )


def test_env_var_inputs():
    from calkit.models.core import SystemEnvironment
    from calkit.models.io import EnvVarInput, PathInput

    env = SystemEnvironment.model_validate(
        {"kind": "system", "inputs": [{"kind": "env-var", "name": "SITE"}]}
    )
    assert env.inputs == [EnvVarInput(kind="env-var", name="SITE")]
    # A misspelled key is refused rather than ignored
    with pytest.raises(ValidationError):
        SystemEnvironment.model_validate(
            {"kind": "system", "inputs": [{"kind": "env-var", "path": "X"}]}
        )
    with pytest.raises(ValidationError):
        EnvVarInput.model_validate(
            {"kind": "env-var", "name": "SITE", "default": "x"}
        )
    # Nor does a malformed env-var input fall through to being a path
    with pytest.raises(ValidationError, match="not a path"):
        PathInput.model_validate({"kind": "env-var", "path": "X"})
    assert (
        PathInput.model_validate({"path": "a", "storage": "git"}).path == "a"
    )


def test_switch_env_model():
    from calkit.models.core import (
        CondaEnvironment,
        EnvVarEqualsCondition,
        OsIsCondition,
        SlurmEnvironment,
        SwitchEnvironment,
    )

    def switch(*options: dict) -> dict:
        return {"kind": "switch", "switch": list(options)}

    env = SwitchEnvironment.model_validate(
        switch(
            {"when": [{"hostname_matches": "*.edu"}], "use": "a"},
            {
                "when": [
                    {"os_is": ["linux", "macos"]},
                    {"env_var_equals": "SITE=y"},
                ],
                "use": "b",
            },
            {"when": [{"app_exists": "sbatch"}], "use": "c"},
            {"use": "d"},
        )
    )
    assert [o.use for o in env.switch] == ["a", "b", "c", "d"]
    when = env.switch[1].when
    assert when is not None
    assert isinstance(when[0], OsIsCondition)
    assert isinstance(when[1], EnvVarEqualsCondition)
    # Written back the way it was read
    assert env.model_dump(exclude_defaults=True)["switch"][1]["when"] == [
        {"os_is": ["linux", "macos"]},
        {"env_var_equals": "SITE=y"},
    ]
    # Mistakes are caught when the project loads, naming what's wrong
    refused = [
        ([{"os_is": "Darwin"}], "'linux', 'macos' or 'windows'"),
        ([{"os_iz": "linux"}], "named one of: app_exists, env_var_set,"),
        ([{"os_is": "linux", "app_exists": "x"}], "one 'name: value' pair"),
        ([{"env_var_equals": "SITE"}], "pattern"),
        ([{"app_exists": {"name": "x"}}], "app_exists"),
        ({"os_is": "linux"}, "valid list"),
        ([], "at least 1"),
    ]
    for bad, problem in refused:
        with pytest.raises(ValidationError, match=problem):
            SwitchEnvironment.model_validate(switch({"when": bad, "use": "a"}))
    for options, problem in [
        ([], "at least 1"),
        ([{"use": "a"}, {"use": "b"}], "only the last option"),
        ([{"environment": "a"}], "use"),
    ]:
        with pytest.raises(ValidationError, match=problem):
            SwitchEnvironment.model_validate(switch(*options))
    with pytest.raises(ValidationError, match="switch"):
        SwitchEnvironment.model_validate(
            {"kind": "switch", "use": {"else": "a"}}
        )
    # An option can be defined in place, as any kind but a switch
    env = SwitchEnvironment.model_validate(
        switch(
            {
                "when": [{"app_exists": "sbatch"}],
                "use": {"kind": "slurm", "default_options": ["--gpus=1"]},
            },
            {"use": "d"},
        )
    )
    assert isinstance(env.switch[0].use, SlurmEnvironment)
    for inline, problem in [
        ({"kind": "switch", "switch": [{"use": "a"}]}, "slurm"),
        ({"kind": "uv-venv"}, "path"),
        (
            {"kind": "uv-venv", "path": "r.txt", "requirements": ["x"]},
            "describe a machine",
        ),
    ]:
        with pytest.raises(ValidationError, match=problem):
            SwitchEnvironment.model_validate(switch({"use": inline}))
    # Only environments that describe a machine have requirements
    reqs = ["sbatch", {"kind": "cpu-count", "min": 4}]
    slurm = SlurmEnvironment.model_validate(
        {"kind": "slurm", "requirements": reqs}
    )
    assert len(slurm.requirements) == 2
    with pytest.raises(ValidationError, match="describe a machine"):
        CondaEnvironment.model_validate(
            {"kind": "conda", "path": "env.yml", "requirements": reqs}
        )
    with pytest.raises(ValidationError, match="environments it picks from"):
        SwitchEnvironment.model_validate(
            switch({"use": "a"}) | {"requirements": reqs}
        )


def test_is_detected_document():
    from calkit.models.core import is_detected_document

    # In a usual folder of documents, at any depth, unless hidden
    assert is_detected_document("docs/guide.md")
    assert is_detected_document("notes/a/b.qmd")
    assert is_detected_document("documentation/x.markdown")
    assert not is_detected_document("docs/_build/guide.md")
    assert not is_detected_document("docs/paper.tex")
    assert not is_detected_document("docs")
    assert not is_detected_document("guide/guide.md")
    # Or a source a stage builds
    assert not is_detected_document("paper/paper.typ")
    assert is_detected_document("paper/paper.typ", staged=True)
    assert is_detected_document("paper/main.tex", staged=True)
    assert not is_detected_document("data/raw.csv", staged=True)
    assert not is_detected_document(".hidden/paper.typ", staged=True)
