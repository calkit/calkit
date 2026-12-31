"""Tests for ``calkit.markdown``."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import calkit.pipeline
from calkit.markdown import (
    MarkdownParseError,
    get_shown_values,
    parse_attrs,
    parse_markdown,
)


def test_parse_attrs():
    assert parse_attrs("name=example environment=main") == {
        "name": "example",
        "environment": "main",
    }
    # Values are YAML flow scalars, so structure works without a bespoke
    # grammar, spaces and all
    assert parse_attrs("outputs=[{path: sup.png, storage: git}]") == {
        "outputs": [{"path": "sup.png", "storage": "git"}]
    }
    assert parse_attrs("inputs=[a.csv, b.csv] name=x") == {
        "inputs": ["a.csv", "b.csv"],
        "name": "x",
    }
    # A bare key is a flag
    assert parse_attrs("name=x always_run") == {
        "name": "x",
        "always_run": True,
    }
    assert parse_attrs('description="a thing with spaces"') == {
        "description": "a thing with spaces"
    }
    assert parse_attrs("") == {}
    with pytest.raises(ValueError, match="Duplicate"):
        parse_attrs("name=a name=b")
    with pytest.raises(ValueError, match="no value"):
        parse_attrs("name= environment=main")
    with pytest.raises(ValueError, match="Unbalanced"):
        parse_attrs("outputs=[a.png")


def test_unannotated_fences_are_inert():
    text = """
# Title

```sh
uv add something
```

```python
print("just an example")
```
"""
    assert parse_markdown(text) == []


def test_parse_stage_fence():
    text = """
Some prose.

```python calkit stage name=example environment=main outputs=[fig.png]
print("hi")
```
"""
    (block,) = parse_markdown(text)
    assert block.kind == "stage"
    assert block.language == "python"
    assert block.name == "example"
    assert block.attrs["outputs"] == ["fig.png"]
    assert block.content == 'print("hi")'
    assert block.source == "fence"


def test_blocks_split_by_name():
    text = """
```python calkit stage name=ex environment=main
import os
```

Prose in between.

```python
print("not part of it")
```

```python calkit stage name=ex
print(os.getcwd())
```
"""
    blocks = parse_markdown(text)
    assert [b.name for b in blocks] == ["ex", "ex"]
    assert blocks[0].content == "import os"
    assert blocks[1].content == "print(os.getcwd())"


def test_comment_directive_over_list():
    text = """
The `main` environment needs:

<!-- calkit environment name=main python=3.13 -->
- numpy
- matplotlib
- pandas

More prose.
"""
    (block,) = parse_markdown(text)
    assert block.kind == "environment"
    assert block.attrs == {"name": "main", "python": 3.13}
    assert block.content == "numpy\nmatplotlib\npandas"
    assert block.source == "list"


def test_comment_directive_over_fence():
    text = """
<!-- calkit environment name=main kind=uv-venv -->
```
numpy==1.0
-e .
```
"""
    (block,) = parse_markdown(text)
    assert block.kind == "environment"
    assert block.attrs == {"name": "main", "kind": "uv-venv"}
    assert block.content == "numpy==1.0\n-e ."


def test_comment_directive_merges_with_fence():
    text = """
<!-- calkit stage
     inputs=[data/one.csv, data/two.csv, data/three.csv] -->
```python calkit stage name=ex environment=main
pass
```
"""
    (block,) = parse_markdown(text)
    assert block.name == "ex"
    assert block.attrs["environment"] == "main"
    assert block.attrs["inputs"] == [
        "data/one.csv",
        "data/two.csv",
        "data/three.csv",
    ]


def test_comment_directive_conflict_is_an_error():
    text = """
<!-- calkit stage name=a -->
```python calkit stage name=b
pass
```
"""
    with pytest.raises(MarkdownParseError, match="set in both"):
        parse_markdown(text)


def test_longer_fence_contains_shorter_ones():
    # This is how a Markdown file documents the feature without declaring
    # the examples it shows
    text = """
Annotate a block like this:

````md
```python calkit stage name=not-real environment=main
print("documentation, not a stage")
```
````
"""
    assert parse_markdown(text) == []


def test_annotated_outer_fence_keeps_inner_content():
    text = """
````python calkit stage name=ex environment=main
```
````
"""
    (block,) = parse_markdown(text)
    assert block.content == "```"


def test_ordinary_html_comments_are_ignored():
    text = """
<!-- just a note -->
Some prose.

<!-- a
multiline
note -->
"""
    assert parse_markdown(text) == []


def test_unknown_directive_is_an_error():
    text = """
```python calkit stagg name=x
pass
```
"""
    with pytest.raises(MarkdownParseError, match="must name a directive"):
        parse_markdown(text)


def test_dangling_directive_is_an_error():
    text = """
<!-- calkit environment name=main -->

Just prose, no block.
"""
    with pytest.raises(MarkdownParseError, match="must be followed by"):
        parse_markdown(text)


def test_error_reports_path_and_line():
    text = "\n\n\n```python calkit stage name=a name=b\npass\n```\n"
    with pytest.raises(MarkdownParseError) as exc:
        parse_markdown(text, path="README.md")
    assert "README.md:4" in str(exc.value)


def test_extract_stages_concatenates_by_name():
    from calkit.markdown import extract_stages

    text = """
```python calkit stage name=ex environment=main
import os
```

Prose.

```python calkit stage name=ex outputs=[fig.png]
print(os.getcwd())
```

```python calkit stage name=other environment=main
pass
```
"""
    specs = extract_stages(parse_markdown(text), "README.md")
    assert sorted(specs) == ["ex", "other"]
    ex = specs["ex"]
    assert ex.content == "import os\n\nprint(os.getcwd())"
    # Attributes union across the stage's blocks
    assert ex.attrs == {"environment": "main", "outputs": ["fig.png"]}
    assert ex.script_path == ".calkit/markdown/README.md/ex.py"
    assert ex.stage_kind == "python-script"


def test_extract_stages_nested_markdown_path():
    from calkit.markdown import extract_stages

    text = "```python calkit stage name=ex environment=main\npass\n```\n"
    specs = extract_stages(parse_markdown(text), "docs/guide.md")
    assert specs["ex"].script_path == ".calkit/markdown/docs/guide.md/ex.py"


def test_extract_stages_rejects_mixed_languages():
    from calkit.markdown import extract_stages

    text = """
```python calkit stage name=ex environment=main
pass
```
```sh calkit stage name=ex
echo hi
```
"""
    with pytest.raises(MarkdownParseError, match="mixes languages"):
        extract_stages(parse_markdown(text), "README.md")


def test_extract_stages_rejects_conflicting_attrs():
    from calkit.markdown import extract_stages

    text = """
```python calkit stage name=ex environment=main
pass
```
```python calkit stage name=ex environment=other
pass
```
"""
    with pytest.raises(MarkdownParseError, match="conflicting"):
        extract_stages(parse_markdown(text), "README.md")


def test_extract_stages_requires_a_name():
    from calkit.markdown import extract_stages

    text = "```python calkit stage environment=main\npass\n```\n"
    with pytest.raises(MarkdownParseError, match="must declare a name"):
        extract_stages(parse_markdown(text), "README.md")


def test_extract_stages_rejects_unrunnable_language():
    from calkit.markdown import extract_stages

    text = "```yaml calkit stage name=ex environment=main\na: 1\n```\n"
    with pytest.raises(MarkdownParseError, match="can't run"):
        extract_stages(parse_markdown(text), "README.md")


def test_write_stage_scripts_only_rewrites_on_change(tmp_path):
    from calkit.markdown import extract_stages, write_stage_scripts

    text = "```python calkit stage name=ex environment=main\nprint(1)\n```\n"
    specs = extract_stages(parse_markdown(text), "README.md")
    assert write_stage_scripts(specs, wdir=str(tmp_path)) == [
        ".calkit/markdown/README.md/ex.py"
    ]
    fpath = tmp_path / ".calkit" / "markdown" / "README.md" / "ex.py"
    assert fpath.read_text() == "print(1)\n"
    # A stage script is a dependency, so an unchanged one must not be
    # touched or the stage would rerun for nothing
    mtime = fpath.stat().st_mtime_ns
    assert write_stage_scripts(specs, wdir=str(tmp_path)) == []
    assert fpath.stat().st_mtime_ns == mtime


def test_extract_and_resolve_environments():
    from calkit.markdown import (
        extract_environments,
        extract_stages,
        resolve_environments,
    )

    text = """
The `main` environment needs:

<!-- calkit environment name=main python=3.13 -->
- numpy
- matplotlib

And a second one, with pins the list form would make awkward:

<!-- calkit environment name=pinned kind=uv-venv -->
```
pandas==2.0.0
-e .
```

```python calkit stage name=demo environment=main
pass
```
"""
    blocks = parse_markdown(text)
    envs = resolve_environments(
        extract_environments(blocks, "README.md"),
        extract_stages(blocks, "README.md"),
        "README.md",
    )
    # Python defaults to uv, whose lock is nicer than uv-venv's
    assert envs["main"]["kind"] == "uv"
    assert envs["main"]["path"] == ".calkit/envs/main/pyproject.toml"
    # A uv environment has no 'python' field; the version goes into the
    # pyproject.toml the spec is rendered into
    assert "python" not in envs["main"]
    assert "3.13" in envs["main"]["_spec_content"]
    assert "numpy" in envs["main"]["_spec_content"]
    assert "matplotlib" in envs["main"]["_spec_content"]
    # A fence is written verbatim, so a requirements-style list has to say
    # which kind it is
    assert envs["pinned"]["kind"] == "uv-venv"
    # A fence is kept verbatim, since it's the escape hatch for whatever
    # the list form can't say
    assert envs["pinned"]["_spec_content"] == "pandas==2.0.0\n-e ."


def test_resolve_environments_infers_kind_from_language():
    # An R or Julia README needn't spell out its environment's kind.
    from calkit.markdown import (
        extract_environments,
        extract_stages,
        resolve_environments,
    )

    for language, kind, filename, extra in [
        ("r", "renv", "DESCRIPTION", ""),
        # Calkit requires a version for Julia environments
        ("julia", "julia", "Project.toml", " julia=1.12"),
        ("python", "uv", "pyproject.toml", ""),
    ]:
        text = (
            f"<!-- calkit environment name=main{extra} -->\n"
            "- somepkg\n\n"
            f"```{language} calkit stage name=demo\n"
            "x\n```\n"
        )
        blocks = parse_markdown(text)
        envs = resolve_environments(
            extract_environments(blocks, "README.md"),
            extract_stages(blocks, "README.md"),
            "README.md",
            default_env="main",
        )
        assert envs["main"]["kind"] == kind
        assert envs["main"]["path"] == f".calkit/envs/main/{filename}"
        # The package list is rendered the way that toolchain spells it
        assert "somepkg" in envs["main"]["_spec_content"]


def test_resolve_environments_mixed_languages_needs_explicit_kind():
    from calkit.markdown import (
        extract_environments,
        extract_stages,
        resolve_environments,
    )

    text = (
        "<!-- calkit environment name=main -->\n- pkg\n\n"
        "```python calkit stage name=a environment=main\npass\n```\n\n"
        "```r calkit stage name=b environment=main\nx\n```\n"
    )
    blocks = parse_markdown(text)
    with pytest.raises(MarkdownParseError, match="more than one language"):
        resolve_environments(
            extract_environments(blocks, "README.md"),
            extract_stages(blocks, "README.md"),
            "README.md",
        )


def test_extract_environments_errors():
    from calkit.markdown import extract_environments

    with pytest.raises(MarkdownParseError, match="must declare a name"):
        extract_environments(
            parse_markdown("<!-- calkit environment -->\n- numpy\n"),
            "README.md",
        )
    with pytest.raises(MarkdownParseError, match="more than once"):
        extract_environments(
            parse_markdown(
                "<!-- calkit environment name=a -->\n- numpy\n\n"
                "<!-- calkit environment name=a -->\n- scipy\n"
            ),
            "README.md",
        )
    with pytest.raises(MarkdownParseError, match="must be one of"):
        extract_environments(
            parse_markdown(
                "<!-- calkit environment name=a kind=docker -->\n- numpy\n"
            ),
            "README.md",
        )
    with pytest.raises(MarkdownParseError, match="unrecognized attribute"):
        extract_environments(
            parse_markdown(
                "<!-- calkit environment name=a nope=1 -->\n- numpy\n"
            ),
            "README.md",
        )


def test_expand_ck_info(tmp_path, monkeypatch):
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "<!-- calkit environment name=main python=3.12 -->\n"
        "- numpy\n\n"
        "```python calkit stage name=demo outputs=[out.txt]\n"
        "pass\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    result = expand_ck_info(ck_info)
    # The input is untouched, so a caller that writes calkit.yaml back can't
    # persist derived entries by accident
    assert ck_info == {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    stages = result.ck_info["pipeline"]["stages"]
    assert list(stages) == ["README.md/demo"]
    stage = stages["README.md/demo"]
    assert stage["kind"] == "python-script"
    assert stage["script_path"] == ".calkit/markdown/README.md/demo.py"
    assert stage["outputs"] == ["out.txt"]
    # A file declaring exactly one environment doesn't have to name it on
    # every block
    assert stage["environment"] == "main"
    assert result.ck_info["environments"]["main"]["kind"] == "uv"
    assert result.environment_sources["main"] == "README.md"
    spec = (tmp_path / ".calkit/envs/main/pyproject.toml").read_text()
    assert "numpy" in spec and "3.12" in spec
    # A block's stage can detect its inputs, as one in calkit.yaml can
    (tmp_path / "README.md").write_text(
        "<!-- calkit environment name=main python=3.12 -->\n"
        "- numpy\n\n"
        "```python calkit stage name=demo detect_inputs=true\n"
        "pass\n```\n"
    )
    stages = calkit.pipeline.expand_found_paths(
        expand_ck_info(ck_info).ck_info
    )["pipeline"]["stages"]
    assert list(stages) == ["README.md/demo/detect-inputs", "README.md/demo"]
    assert stages["README.md/demo"]["inputs"] == [
        ".calkit/detected-inputs/README.md/demo.json"
    ]


def test_markdown_pdf(tmp_path, monkeypatch):
    from calkit.markdown import (
        expand_ck_info,
        image_prefix_filter,
        prepare_for_pdf,
    )
    from calkit.models.pipeline import Pipeline
    from calkit.pipeline import translate_run_targets

    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs/doc").mkdir(parents=True)
    (tmp_path / "results").mkdir()
    (tmp_path / "results/r.json").write_text('{"gain": 2.0}')
    text = (
        "# Title\n\n"
        "![A figure](../img/p.png)\n\n"
        "<!-- calkit values path=results/r.json -->\n"
        "It's <!-- calkit value key=gain -->1.0<!-- /calkit value -->x"
        " faster, see ![remote](https://example.org/a.png), ![plot][p],"
        " ![Q] and `![inline](code.png)`.\n"
        "<!-- /calkit values -->\n\n"
        "```md\n"
        "<!-- calkit value key=gain -->1.0<!-- /calkit value -->\n"
        "![example](missing.png)\n"
        "```\n\n"
        "[p]: plots/p.png\n"
        '[q]: <../img/q.png> "Q"\n'
    )
    (tmp_path / "docs/doc/main.md").write_text(text)
    pdf = {
        "environment": "tex",
        "template_path": "docs/doc/template.tex",
        "filters": ["docs/doc/f.lua"],
        "args": ["--shift-heading-level-by=-1"],
    }
    ck_info = {
        "pipeline": {
            "stages": {
                "doc": {
                    "kind": "markdown",
                    "target_path": "docs/doc/main.md",
                    "pdf": pdf,
                }
            }
        }
    }
    # A file that only builds a PDF needs no code blocks, and becomes one
    # stage depending on what it shows, which isn't what's in code
    stages = expand_ck_info(ck_info).ck_info["pipeline"]["stages"]
    assert list(stages) == ["doc/pdf"]
    assert translate_run_targets(["doc"], ck_info=ck_info)[0] == ["doc/pdf"]
    stage = stages["doc/pdf"]
    assert stage["kind"] == "markdown-pdf"
    assert stage["environment"] == "tex"
    assert stage["pdf_path"] == "docs/doc/main.pdf"
    assert stage["inputs"] == [
        "results/r.json",
        "docs/img/p.png",
        "docs/doc/plots/p.png",
        "docs/img/q.png",
    ]
    pipeline = Pipeline.model_validate({"stages": stages})
    compiled = pipeline.stages["doc/pdf"]
    # Rather than all of calkit.yaml, it depends on the parts it reads:
    # whose project it is, for links to it, and the questions citing what
    # its values show, which they link to, so editing, e.g., the
    # description doesn't make it stale, but a question citing a value does
    info = {
        "owner": "o",
        "name": "p",
        "description": "A project",
        "questions": [
            "Unrelated?",
            {
                "name": "speed",
                "question": "Faster?",
                "evidence": [{"path": "results/r.json", "key": "gain"}],
            },
        ],
    }
    parts = ".calkit/local/file-parts/calkit.yaml"
    assert pipeline.set_file_parts(info, project_dir=str(tmp_path)) == [
        f"{parts}/owner.json",
        f"{parts}/name.json",
        f"{parts}/hub.json",
        f"{parts}/questions/speed.json",
    ]
    assert f"{parts}/questions/speed.json" in compiled.dvc_deps
    assert "calkit.yaml" not in compiled.dvc_deps
    # Whose project it is only matters for a link to it, from a value to a
    # question citing it or through a template, since pandoc's own doesn't
    # use it
    from calkit.markdown import get_pdf_file_parts

    no_links = {"owner": "o", "name": "p", "questions": ["Unrelated?"]}
    md_path = str(tmp_path / "docs/doc/main.md")
    assert get_pdf_file_parts(md_path, "docs/doc/main.md", no_links) == []
    assert get_pdf_file_parts(
        md_path, "docs/doc/main.md", no_links, uses_template=True
    ) == [f"{parts}/owner.json", f"{parts}/name.json", f"{parts}/hub.json"]
    # An unchanged file isn't read again when the pipeline is compiled: one
    # edited without changing its size or time keeps what was found
    md = tmp_path / "docs/doc/main.md"
    stat = md.stat()
    md.write_text(text.replace("results/r.json", "results/x.json"))
    os.utime(md, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert f"{parts}/questions/speed.json" in compiled.get_file_parts(
        info, project_dir=str(tmp_path)
    )
    # While one whose time changed is
    os.utime(md, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    assert f"{parts}/questions/speed.json" not in compiled.get_file_parts(
        info, project_dir=str(tmp_path)
    )
    md.write_text(text)
    assert compiled.dvc_cmd.startswith(
        "calkit latex from-markdown docs/doc/main.md -o docs/doc/main.pdf"
        " -e tex --no-check --template docs/doc/template.tex"
        " --filter docs/doc/f.lua"
    )
    assert "docs/doc/template.tex" in compiled.dvc_deps
    assert compiled.dvc_outs == [{"docs/doc/main.pdf": {"cache": True}}]
    # Without one, a file declaring no stages is still a mistake
    del ck_info["pipeline"]["stages"]["doc"]["pdf"]
    with pytest.raises(ValueError, match="declares no stages"):
        expand_ck_info(ck_info)
    # Markers become their values, linked where there's somewhere to link
    # to, but not in code
    prepared = prepare_for_pdf(
        text, "docs/doc/main.md", link=lambda v: f"https://hub/{v.key}"
    )
    assert "It's [1.0](https://hub/gain)x faster" in prepared
    assert "```md\n<!-- calkit value key=gain -->1.0" in prepared
    assert "It's 1.0x" in prepare_for_pdf(text, "docs/doc/main.md")
    # Images are pointed at from where the LaTeX is by a filter, which
    # leaves URLs and absolute paths alone
    lua = image_prefix_filter("../../docs/doc")
    assert 'local prefix = "../../docs/doc"' in lua
    assert 'el.src = prefix .. "/" .. el.src' in lua


def test_declare_unicode():
    from calkit.markdown import declare_unicode

    def get_tex(text: str) -> str:
        return (
            "\\documentclass{article}\n\\begin{document}\n"
            f"{text}\n\\end{{document}}\n"
        )

    # What pdfLaTeX already has, or nothing does, is left alone
    for text in ["Plain", "Caf\u00e9 \u201cquoted\u201d \u00b0", "\u4e2d"]:
        assert declare_unicode(get_tex(text)) == get_tex(text)
    assert declare_unicode("No document \U0001f389") == (
        "No document \U0001f389"
    )
    # An emoji with a skin tone, math, and a line of a folder tree
    text = "\U0001f389 \U0001f44d\U0001f3fd \u2264 5 m\u207b\u00b9 \u2514\u2500\u2500"
    tex = declare_unicode(get_tex(text))
    head, body = tex.split("\n\\begin{document}")
    assert body == get_tex(text).split("\n\\begin{document}")[1]
    for package in ["amssymb", "pmboxdraw", "twemojis"]:
        assert f"\\usepackage{{{package}}}" in head
    assert r"\texttwemoji{1f389}" in head
    assert r"\DeclareUnicodeCharacter{1F3FD}{}" in head
    assert r"\ensuremath{\leq}" in head
    # On nothing, since two in a row would otherwise be an error
    assert r"\ensuremath{{}^-}" in head
    assert "\u00b9" not in head
    # Only what's there needs to be found
    assert "twemojis" not in declare_unicode(get_tex("\u2264"))


def test_expand_ck_info_env_conflict(tmp_path, monkeypatch):
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "<!-- calkit environment name=main -->\n- numpy\n\n"
        "```python calkit stage name=demo\npass\n```\n"
    )
    ck_info = {
        "environments": {"main": {"kind": "conda", "path": "environment.yml"}},
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        },
    }
    with pytest.raises(ValueError, match="only be defined in one place"):
        expand_ck_info(ck_info)
    # An identical entry is this definition written back on an earlier
    # compile, not a competing one
    ck_info["environments"]["main"] = {
        "kind": "uv",
        "path": ".calkit/envs/main/pyproject.toml",
        "description": (
            "Generated from README.md. Changes made here will be overwritten."
        ),
    }
    assert expand_ck_info(ck_info).environments["main"]["kind"] == "uv"


def test_detect_environments_merges_by_language():
    # One environment per language, not one per code block.
    #
    # A README's examples are variations on the same setup, so a virtualenv
    # per block would be churn for nothing.
    from calkit.markdown import detect_environments, extract_stages

    text = (
        "```python calkit stage name=a\nimport numpy as np\nimport pandas\n```\n\n"
        "```python calkit stage name=b\nimport matplotlib\nimport numpy\n```\n\n"
        "```r calkit stage name=c\nlibrary(dplyr)\n```\n\n"
        "```sh calkit stage name=d\necho hi\n```\n"
    )
    specs = extract_stages(parse_markdown(text), "README.md")
    envs, assignments = detect_environments(specs, "README.md")
    # Both Python stages share one environment, with dependencies merged
    # and de-duplicated
    assert assignments == {"a": "readme-py", "b": "readme-py", "c": "readme-r"}
    assert envs["readme-py"]["kind"] == "uv"
    for dep in ["numpy", "pandas", "matplotlib"]:
        assert dep in envs["readme-py"]["_spec_content"]
    assert envs["readme-r"]["kind"] == "renv"
    assert "dplyr" in envs["readme-r"]["_spec_content"]
    # Shell has no imports to read, so it keeps whatever it was given
    assert "d" not in assignments


def test_detect_environments_single_language_is_unsuffixed():
    from calkit.markdown import detect_environments, extract_stages

    text = "```python calkit stage name=a\nimport numpy\n```\n"
    specs = extract_stages(parse_markdown(text), "docs/guide.md")
    envs, assignments = detect_environments(specs, "docs/guide.md")
    assert list(envs) == ["guide"]
    assert assignments == {"a": "guide"}


def test_detect_environments_skips_declared_and_avoids_collisions():
    from calkit.markdown import detect_environments, extract_stages

    text = (
        "```python calkit stage name=a environment=mine\nimport numpy\n```\n\n"
        "```python calkit stage name=b\nimport scipy\n```\n"
    )
    specs = extract_stages(parse_markdown(text), "README.md")
    envs, assignments = detect_environments(
        specs, "README.md", existing_env_names=["readme"]
    )
    # The stage that named an environment is left alone
    assert assignments == {"b": "readme-2"}
    assert list(envs) == ["readme-2"]
    # A file whose stages all name an environment needs nothing detected
    envs, assignments = detect_environments(
        specs, "README.md", default_env="main"
    )
    assert envs == {} and assignments == {}


def test_output_blocks_are_never_extracted():
    # An output block must not become part of its stage's script.
    #
    # If it did, injecting output would change the script, which would make
    # the stage stale, which would rerun it, which would inject again.
    from calkit.markdown import extract_stages

    text = (
        "```python calkit stage name=a\nprint('hi')\n```\n\n"
        "```text calkit output stage=a\nhi\n```\n"
    )
    specs = extract_stages(parse_markdown(text), "README.md")
    assert list(specs) == ["a"]
    assert specs["a"].content == "print('hi')"


def test_set_output_blocks():
    from calkit.markdown import set_output_blocks

    text = (
        "# Demo\n\n"
        "```python calkit stage name=a\nprint('x')\n```\n\n"
        "```text calkit output stage=a\nstale\n```\n\n"
        "```text\nan ordinary block\n```\n"
    )
    out, changed = set_output_blocks(text, {"a": "x\ny"})
    assert changed
    assert "```text calkit output stage=a\nx\ny\n```" in out
    # Blocks that aren't outputs are untouched
    assert "```text\nan ordinary block\n```" in out
    # Writing the same output again changes nothing
    assert set_output_blocks(out, {"a": "x\ny"}) == (out, False)
    # A stage that ran but printed nothing empties its block rather than
    # leaving a stale value behind
    emptied, changed = set_output_blocks(out, {"a": ""})
    assert changed
    assert "```text calkit output stage=a\n```" in emptied
    # A stage with no output block is simply not shown
    assert set_output_blocks(text, {"nonexistent": "z"}) == (text, False)


def test_set_output_blocks_ignores_nested_fences():
    from calkit.markdown import set_output_blocks

    text = (
        "````md\n```text calkit output stage=a\nnot a real block\n```\n````\n"
    )
    assert set_output_blocks(text, {"a": "new"}) == (text, False)


def test_extract_outputs():
    from calkit.markdown import extract_outputs

    text = (
        "```python calkit stage name=a\nprint('x')\n```\n\n"
        "```text calkit output stage=a\nx\n```\n"
    )
    assert extract_outputs(parse_markdown(text), "README.md") == {"a": "x"}
    with pytest.raises(MarkdownParseError, match="must name the stage"):
        extract_outputs(
            parse_markdown("```text calkit output\nx\n```\n"), "README.md"
        )
    with pytest.raises(MarkdownParseError, match="more than one output"):
        extract_outputs(
            parse_markdown(
                "```text calkit output stage=a\nx\n```\n\n"
                "```text calkit output stage=a\ny\n```\n"
            ),
            "README.md",
        )


def test_expand_ck_info_output_cache_is_an_input(tmp_path, monkeypatch):
    # A stage depends on its output block, so editing it makes it stale.
    #
    # The cache can't be an output: injection happens after the pipeline
    # runs, so nothing the stage command itself does would satisfy one.
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "```python calkit stage name=a environment=main\nprint('x')\n```\n\n"
        "```text calkit output stage=a\nx\n```\n\n"
        "```python calkit stage name=b environment=main\npass\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    result = expand_ck_info(ck_info)
    cache = ".calkit/markdown/outputs/README.md/a.txt"
    stages = result.ck_info["pipeline"]["stages"]
    assert stages["README.md/a"]["inputs"] == [cache]
    assert result.output_cache_paths == {"README.md/a": cache}
    # The cache holds exactly what the block says
    assert (tmp_path / cache).read_text() == "x\n"
    # A stage with no output block gets no such input
    assert stages["README.md/b"].get("inputs", []) == []


def test_expand_ck_info_rejects_output_for_unknown_stage(
    tmp_path, monkeypatch
):
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "```python calkit stage name=a environment=main\npass\n```\n\n"
        "```text calkit output stage=typo\nx\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    with pytest.raises(ValueError, match="does not declare"):
        expand_ck_info(ck_info)


def test_expand_ck_info_prunes_orphaned_derived_files(tmp_path, monkeypatch):
    # Renaming a stage must not leave its old script and cache behind.
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    md = tmp_path / "README.md"
    md.write_text(
        "```python calkit stage name=old environment=main\nprint('x')\n```\n\n"
        "```text calkit output stage=old\nx\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    expand_ck_info(ck_info)
    assert (tmp_path / ".calkit/markdown/README.md/old.py").is_file()
    assert (tmp_path / ".calkit/markdown/outputs/README.md/old.txt").is_file()
    md.write_text(
        "```python calkit stage name=new environment=main\nprint('x')\n```\n\n"
        "```text calkit output stage=new\nx\n```\n"
    )
    result = expand_ck_info(ck_info)
    assert not (tmp_path / ".calkit/markdown/README.md/old.py").exists()
    assert not (
        tmp_path / ".calkit/markdown/outputs/README.md/old.txt"
    ).exists()
    assert (tmp_path / ".calkit/markdown/README.md/new.py").is_file()
    assert sorted(result.removed_paths) == [
        ".calkit/markdown/README.md/old.py",
        ".calkit/markdown/outputs/README.md/old.txt",
    ]


def test_expand_ck_info_env_description_says_it_is_generated(
    tmp_path, monkeypatch
):
    # The notice lives in the environment, not a YAML comment.
    #
    # A comment is easy to delete without it ever coming back; a
    # description is data, and is rewritten on every compile.
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "<!-- calkit environment name=main -->\n- numpy\n\n"
        "```python calkit stage name=a\npass\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    env = expand_ck_info(ck_info).environments["main"]
    assert env["description"] == (
        "Generated from README.md. Changes made here will be overwritten."
    )
    # An author's own description wins
    (tmp_path / "README.md").write_text(
        '<!-- calkit environment name=main description="Mine" -->\n'
        "- numpy\n\n"
        "```python calkit stage name=a\npass\n```\n"
    )
    assert expand_ck_info(ck_info).environments["main"]["description"] == (
        "Mine"
    )


def test_expand_ck_info_description_alone_is_not_a_conflict(
    tmp_path, monkeypatch
):
    # A differing description must not read as a competing definition.
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "<!-- calkit environment name=main -->\n- numpy\n\n"
        "```python calkit stage name=a\npass\n```\n"
    )
    ck_info = {
        "environments": {
            "main": {
                "kind": "uv",
                "path": ".calkit/envs/main/pyproject.toml",
                "description": "something a user typed",
            }
        },
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        },
    }
    assert expand_ck_info(ck_info).environments["main"]["kind"] == "uv"


def test_parse_markdown_file_cache_sees_edits(tmp_path):
    # The parse cache must never hide a change to the file.
    #
    # Project info is expanded several times over one status, so the cache
    # matters---but a stale one would silently run the previous version of
    # the code.
    import time

    from calkit.markdown import parse_markdown_file

    md = tmp_path / "README.md"
    md.write_text("```python calkit stage name=first\nprint(1)\n```\n")
    blocks = parse_markdown_file(str(md))
    assert [b.name for b in blocks] == ["first"]
    # Reading again is served from the cache, so it must be equivalent
    assert [b.name for b in parse_markdown_file(str(md))] == ["first"]
    # An edit is picked up. Sleep past the filesystem's timestamp
    # granularity so this tests the invalidation rather than the clock.
    time.sleep(0.01)
    md.write_text("```python calkit stage name=second\nprint(2)\n```\n")
    assert [b.name for b in parse_markdown_file(str(md))] == ["second"]
    # Including an edit that keeps the file exactly the same size
    time.sleep(0.01)
    md.write_text("```python calkit stage name=SECOND\nprint(2)\n```\n")
    assert [b.name for b in parse_markdown_file(str(md))] == ["SECOND"]


def test_parse_install_block_reads_shell_installers():
    from calkit.markdown import parse_install_block

    spec = parse_install_block("pip install numpy pandas", "sh")
    assert spec is not None
    assert spec.kind == "uv-venv"
    assert spec.packages == ["numpy", "pandas"]
    assert not spec.dev
    # The installer, not the language, says which kind of environment
    assert parse_install_block("uv add matplotlib", "bash").kind == "uv"
    assert parse_install_block("conda install -c conda-forge numpy", "sh") == (
        parse_install_block("conda install numpy", "sh")
    )
    # A channel is not a package
    assert parse_install_block(
        "conda install -c conda-forge numpy", "sh"
    ).packages == ["numpy"]
    # A spec file the command names is carried through
    assert (
        parse_install_block("pip install -r requirements.txt", "sh").spec_path
        == "requirements.txt"
    )
    # Installing the working directory is a dev install
    assert parse_install_block("pip install -e .", "sh").dev
    assert parse_install_block("uv sync", "sh").dev
    # Anything that isn't an install leaves the block alone
    assert parse_install_block("git clone https://example.com/x", "sh") is None
    assert parse_install_block("pip install numpy\nmake all", "sh") is None


def test_parse_install_block_reads_julia_and_r():
    from calkit.markdown import parse_install_block

    spec = parse_install_block('using Pkg\nPkg.add("Plots")', "julia")
    assert spec.kind == "julia"
    assert spec.packages == ["Plots"]
    assert parse_install_block(
        'using Pkg; Pkg.add(["DataFrames", "CSV"])', "julia"
    ).packages == ["DataFrames", "CSV"]
    assert parse_install_block('Pkg.develop(path=".")', "julia").dev
    # Package-mode and prompted transcripts read the same as plain calls
    assert parse_install_block("] add Plots", "julia").packages == ["Plots"]
    assert parse_install_block(
        'julia> using Pkg\n\njulia> Pkg.add("Oceananigans")', "julia"
    ).packages == ["Oceananigans"]
    # A block that also does work is code, not a declaration
    assert parse_install_block('Pkg.add("Plots")\nplot(1:10)', "julia") is None
    spec = parse_install_block('install.packages(c("ggplot2", "dplyr"))', "r")
    assert spec.kind == "renv"
    assert spec.packages == ["ggplot2", "dplyr"]
    # A remote is named owner/repo; the package is the repo
    assert parse_install_block(
        'remotes::install_github("tidyverse/dplyr")', "r"
    ).packages == ["dplyr"]
    assert parse_install_block("renv::restore()", "r").dev
    assert parse_install_block("library(ggplot2)\nggplot()", "r") is None


def test_annotate_code_blocks():
    from calkit.markdown import annotate_code_blocks

    text = (
        "# Demo\n\n"
        "Install it:\n\n"
        "```sh\npip install numpy\n```\n\n"
        "Then run it:\n\n"
        "```python\nimport numpy as np\n\nprint(np.pi)\n```\n\n"
        "Check it worked:\n\n"
        "```sh\ncalkit run README.md\n```\n"
    )
    new, annotated = annotate_code_blocks(text, "README.md")
    assert annotated.stages == {"py": "python"}
    assert annotated.environments == {"readme": "python"}
    assert "```sh calkit environment name=readme python=" in new
    assert "```python calkit stage name=py environment=readme\n" in new
    # A shell block that installs nothing is an instruction for a reader,
    # not a stage
    assert "```sh\ncalkit run README.md\n```" in new
    # Only info strings change
    assert [
        line for line in new.splitlines() if not line.startswith("```")
    ] == [line for line in text.splitlines() if not line.startswith("```")]


def test_annotate_code_blocks_joins_blocks_and_skips_transcripts():
    from calkit.markdown import annotate_code_blocks

    text = (
        "```python\nx = 1\n```\n\n"
        "```python\nprint(x)\n```\n\n"
        "```python\n>>> print(x)\n1\n```\n"
    )
    new, annotated = annotate_code_blocks(text, "README.md")
    # Blocks of a language join into one stage, in document order
    assert annotated.stages == {"py": "python"}
    assert new.count("```python calkit stage name=py\n") == 2
    # A transcript can't be run as it stands, so it is left alone
    assert "```python\n>>> print(x)" in new


def test_annotate_code_blocks_is_a_no_op_without_runnable_code():
    from calkit.markdown import annotate_code_blocks

    text = "# Docs\n\n```sh\nmake all\n```\n\n```text\nhello\n```\n"
    new, annotated = annotate_code_blocks(text, "README.md")
    assert not annotated
    assert new == text


def test_resolve_environments_dev_install_uses_the_project_spec(
    tmp_path, monkeypatch
):
    from calkit.markdown import (
        extract_environments,
        extract_stages,
        resolve_environments,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    text = (
        "```sh calkit environment name=dev\npip install -e .\n```\n\n"
        "```python calkit stage name=py environment=dev\nprint(1)\n```\n"
    )
    blocks = parse_markdown(text, path="README.md")
    envs = resolve_environments(
        extract_environments(blocks, "README.md"),
        extract_stages(blocks, "README.md"),
        "README.md",
    )
    # pip was named, but the project describes itself with a pyproject, so
    # that is the environment---and there is nothing to generate
    assert envs["dev"]["kind"] == "uv"
    assert envs["dev"]["path"] == "pyproject.toml"
    assert envs["dev"]["_spec_content"] is None
    assert "will be overwritten" not in envs["dev"]["description"]


def test_extract_environments_merges_install_blocks():
    from calkit.markdown import extract_environments

    text = (
        "```sh calkit environment name=py\nuv add numpy\n```\n\n"
        "```sh calkit environment name=py\nuv add pandas\n```\n\n"
        # The same package fetched two ways is one dependency
        "```sh calkit environment name=py\nuv add numpy\n```\n"
    )
    envs = extract_environments(parse_markdown(text), "README.md")
    assert envs["py"]["_install"].packages == ["numpy", "pandas"]


def test_extract_environments_still_rejects_duplicate_lists():
    from calkit.markdown import extract_environments

    with pytest.raises(MarkdownParseError, match="more than once"):
        extract_environments(
            parse_markdown(
                "<!-- calkit environment name=a -->\n- numpy\n\n"
                "<!-- calkit environment name=a -->\n- scipy\n"
            ),
            "README.md",
        )


def test_installing_the_projects_own_package_is_a_dev_install(
    tmp_path, monkeypatch
):
    from calkit.markdown import (
        extract_environments,
        extract_stages,
        installs_local_package,
        local_package_source_paths,
        parse_install_block,
        resolve_environments,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "wave-tools"\nversion = "0.1.0"\n'
    )
    (tmp_path / "src" / "wave_tools").mkdir(parents=True)
    (tmp_path / "src" / "wave_tools" / "__init__.py").write_text("")
    # A README tells a reader to install the package from wherever it is
    # published; inside its own repo that is the working tree
    assert installs_local_package(
        parse_install_block("uv add wave-tools", "sh")
    )
    assert installs_local_package(
        parse_install_block(
            "uv add git+ssh://git@github.com/me/wave-tools.git", "sh"
        )
    )
    assert not installs_local_package(
        parse_install_block("uv add numpy", "sh")
    )
    # The source is a dependency in its own right, because an editable
    # install is a pointer to the working tree
    assert local_package_source_paths("python") == ["src/wave_tools"]
    # A src layout whose package isn't named for the distribution, as a
    # template's often isn't, still has its source depended on, but not
    # build residue beside it
    (tmp_path / "src" / "wave_tools").rename(tmp_path / "src" / "analysis")
    (tmp_path / "src" / "wave_tools.egg-info").mkdir()
    (tmp_path / "src" / "wave_tools.egg-info" / "PKG-INFO").write_text("")
    assert local_package_source_paths("python") == ["src/analysis"]
    (tmp_path / "src" / "analysis").rename(tmp_path / "src" / "wave_tools")
    text = (
        "```sh calkit environment name=py\nuv add wave-tools\n```\n\n"
        "```python calkit stage name=py environment=py\nprint(1)\n```\n"
    )
    blocks = parse_markdown(text, path="README.md")
    envs = resolve_environments(
        extract_environments(blocks, "README.md"),
        extract_stages(blocks, "README.md"),
        "README.md",
    )
    assert envs["py"]["path"] == "pyproject.toml"
    assert envs["py"]["_spec_content"] is None
    # Naming the project's package alongside other packages generates an
    # environment for the others, with the project's own coming from the
    # working tree rather than a registry
    from calkit.markdown import env_local_source_language

    text = (
        "```sh calkit environment name=py python=3.13\n"
        "uv add wave-tools numpy\n```\n\n"
        "```python calkit stage name=py environment=py\nprint(1)\n```\n"
    )
    blocks = parse_markdown(text, path="README.md")
    envs = resolve_environments(
        extract_environments(blocks, "README.md"),
        extract_stages(blocks, "README.md"),
        "README.md",
    )
    env = envs["py"]
    assert env["kind"] == "uv"
    assert env["path"] == ".calkit/envs/py/pyproject.toml"
    spec = env["_spec_content"]
    assert '"numpy"' in spec and '"wave-tools"' in spec
    assert (
        "[tool.uv.sources]\n"
        'wave-tools = { path = "../../..", editable = true }'
    ) in spec
    assert env["_python"] == "3.13"
    # An env whose spec names the project root as a path dependency
    # installs the local package, just as one pointing at the project's
    # own spec file does
    (tmp_path / ".calkit" / "envs" / "py").mkdir(parents=True)
    (tmp_path / env["path"]).write_text(spec)
    assert (
        env_local_source_language({"kind": "uv", "path": env["path"]})
        == "python"
    )
    assert (
        env_local_source_language({"kind": "uv", "path": "pyproject.toml"})
        == "python"
    )
    assert (
        env_local_source_language({"kind": "uv-venv", "path": "reqs.txt"})
        is None
    )
    # Same for Julia, where the path dependency is a [sources] entry and
    # the package is named by the UUID its own Project.toml declares
    from calkit.markdown import local_package_uuid

    (tmp_path / "Project.toml").write_text(
        'name = "WaveTools"\nuuid = "d9262b48-0000-0000-0000-8f5f0e1d6a54"\n'
    )
    assert local_package_uuid() == "d9262b48-0000-0000-0000-8f5f0e1d6a54"
    text = (
        "```julia calkit environment name=jl julia=1.12\n"
        "using Pkg\n"
        'Pkg.add(["WaveTools", "CSV"])\n```\n\n'
        "```julia calkit stage name=jl environment=jl\nprintln(1)\n```\n"
    )
    blocks = parse_markdown(text, path="README.md")
    envs = resolve_environments(
        extract_environments(blocks, "README.md"),
        extract_stages(blocks, "README.md"),
        "README.md",
    )
    env = envs["jl"]
    assert env["kind"] == "julia"
    assert env["path"] == ".calkit/envs/jl/Project.toml"
    spec = env["_spec_content"]
    assert 'WaveTools = "d9262b48-0000-0000-0000-8f5f0e1d6a54"' in spec
    assert '[sources]\nWaveTools = {path = "../../.."}' in spec
    assert "CSV" in spec
    # Without Julia, UUIDs the spec already has are kept rather than
    # written as names in a comment, and aren't looked up again
    import calkit.environments.core

    looked_up: list[list[str]] = []
    monkeypatch.setattr(
        calkit.environments.core,
        "_resolve_julia_package_uuids",
        lambda names: looked_up.append(names) or {},
    )
    csv_uuid = "336ed68f-0bac-5ca0-87d4-7b16caf5d00b"
    spec_path = tmp_path / ".calkit" / "envs" / "jl" / "Project.toml"
    spec_path.parent.mkdir(parents=True)
    spec_path.write_text(f'name = "jl"\n\n[deps]\nCSV = "{csv_uuid}"\n')
    envs = resolve_environments(
        extract_environments(blocks, "README.md"),
        extract_stages(blocks, "README.md"),
        "README.md",
    )
    spec = envs["jl"]["_spec_content"]
    assert f'CSV = "{csv_uuid}"' in spec
    assert "Pkg.add" not in spec
    assert looked_up == []


def test_parse_markdown_skips_commented_out_content():
    from calkit.markdown import MarkdownParseError, parse_markdown

    # Whatever an ordinary comment contains is commented out, fences
    # included, so a block inside one is not a stage
    text = (
        "<!--\n"
        "```python calkit stage name=hidden\nprint(1)\n```\n"
        "-->\n"
        "<!-- one line ```python calkit stage name=hidden2 -->\n"
        "```python calkit stage name=real\nprint(2)\n```\n"
    )
    assert [b.name for b in parse_markdown(text)] == ["real"]
    # A directive comment still attaches to the block below it
    text = (
        "<!-- not ours -->\n\n"
        "<!-- calkit stage name=a -->\n\n```python\npass\n```\n"
    )
    assert [b.name for b in parse_markdown(text)] == ["a"]
    # An unterminated comment is just Markdown with a typo
    text = "<!-- oops\n\n```python calkit stage name=a\npass\n```\n"
    assert [b.name for b in parse_markdown(text)] == ["a"]
    # Names become path components, so they have to be a single safe
    # segment rather than something that escapes the project
    for bad in ["../../tmp/payload", "a/b", ".hidden", "a b", "-x"]:
        with pytest.raises(MarkdownParseError, match="is not valid"):
            parse_and_extract = parse_markdown(
                f'```python calkit stage name="{bad}"\npass\n```\n'
            )
            from calkit.markdown import extract_stages

            extract_stages(parse_and_extract, "README.md")
        with pytest.raises(MarkdownParseError, match="is not valid"):
            from calkit.markdown import extract_environments

            extract_environments(
                parse_markdown(
                    f'<!-- calkit environment name="{bad}" -->\n- numpy\n'
                ),
                "README.md",
            )


def test_set_stage_attrs_directive_comment():
    from calkit.markdown import extract_stages, parse_markdown, set_stage_attrs

    # A stage declared in a comment gets the attribute written into the
    # comment, since there is no annotation on the fence to carry it
    text = "<!-- calkit stage name=a -->\n\n```python\npass\n```\n"
    new, changed = set_stage_attrs(text, "a", {"environment": "py"})
    assert changed
    assert new == (
        "<!-- calkit stage name=a environment=py -->\n\n```python\npass\n```\n"
    )
    specs = extract_stages(parse_markdown(new), "README.md")
    assert specs["a"].attrs == {"environment": "py"}
    # A multi-line comment is closed on its last line
    text = (
        "<!-- calkit stage name=a\n     inputs=[x.csv] -->\n\n"
        "```python\npass\n```\n"
    )
    new, changed = set_stage_attrs(text, "a", {"environment": "py"})
    assert changed
    assert new.splitlines()[1] == "     inputs=[x.csv] environment=py -->"
    # The author's word beats the detected one
    assert set_stage_attrs(new, "a", {"environment": "other"}) == (new, False)
    # A stage the file doesn't declare can't be written to
    assert set_stage_attrs(text, "nope", {"environment": "py"}) == (
        text,
        False,
    )


def test_set_output_blocks_lengthens_fence_for_output_containing_one():
    from calkit.markdown import (
        extract_outputs,
        parse_markdown,
        set_output_blocks,
    )

    # Output can contain a line that would close the block, which would
    # otherwise leave the rest of it rendering as Markdown
    text = "```text calkit output stage=a\nold\n```\n\nAfter.\n"
    new, changed = set_output_blocks(text, {"a": "line\n```\nmore"})
    assert changed
    assert new == (
        "````text calkit output stage=a\nline\n```\nmore\n````\n\nAfter.\n"
    )
    assert extract_outputs(parse_markdown(new), "README.md") == {
        "a": "line\n```\nmore"
    }
    # ...however long the run gets, and a fence that is already long
    # enough is left alone
    new2, _ = set_output_blocks(new, {"a": "````"})
    assert new2.startswith("`````text calkit output stage=a\n````\n`````\n")
    new3, _ = set_output_blocks(new2, {"a": "x"})
    assert new3.startswith("`````text calkit output stage=a\nx\n`````\n")
    # A run of the other fence character is just content
    new4, _ = set_output_blocks(text, {"a": "~~~"})
    assert new4.startswith("```text calkit output stage=a\n~~~\n```\n")


def test_expand_ck_info_file_level_fields(tmp_path, monkeypatch):
    from copy import deepcopy

    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text(
        "```python calkit stage name=a inputs=[b.csv]\npass\n```\n\n"
        "```text calkit output stage=a\nhi\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "guide": {
                    "kind": "markdown",
                    "target_path": "docs/guide.md",
                    "environment": "main",
                    "inputs": ["data.csv"],
                    "always_run": True,
                    "frozen": True,
                }
            }
        }
    }
    result = expand_ck_info(ck_info)
    assert result.markdown_paths == ["docs/guide.md"]
    stage = result.ck_info["pipeline"]["stages"]["guide/a"]
    # What the file declares for itself applies to every stage in it,
    # alongside what each block declares for itself
    assert stage["inputs"] == [
        "data.csv",
        "b.csv",
        ".calkit/markdown/outputs/docs/guide.md/a.txt",
    ]
    assert stage["always_run"] is True
    assert stage["frozen"] is True
    assert stage["environment"] == "main"
    # Outputs, iteration and a working directory belong to the blocks,
    # not the file, so setting them on the file is an error rather than
    # something quietly dropped
    for key, value in [
        ("outputs", ["x.txt"]),
        ("iterate_over", [{"arg_name": "n", "values": [1]}]),
        ("wdir", "docs"),
    ]:
        bad = deepcopy(ck_info)
        bad["pipeline"]["stages"]["guide"][key] = value
        with pytest.raises(ValueError, match="not defined properly"):
            expand_ck_info(bad)
    # The path is required, and must be a Markdown file
    for cfg in [
        {"kind": "markdown"},
        {"kind": "markdown", "target_path": "script.py"},
    ]:
        with pytest.raises(ValueError, match="not defined properly"):
            expand_ck_info({"pipeline": {"stages": {"x": cfg}}})


def test_expand_ck_info_env_declared_in_two_files(tmp_path, monkeypatch):
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "<!-- calkit environment name=main -->\n- numpy\n\n"
        "```python calkit stage name=a\npass\n```\n"
    )
    (tmp_path / "OTHER.md").write_text(
        "<!-- calkit environment name=main -->\n- pandas\n\n"
        "```python calkit stage name=b\npass\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"},
                "OTHER.md": {"kind": "markdown", "target_path": "OTHER.md"},
            }
        }
    }
    # The entries look identical---the package lists live in the spec
    # files---so this has to be caught by ownership, not by comparison
    with pytest.raises(ValueError, match="declared in both"):
        expand_ck_info(ck_info)


def test_read_markdown_and_get_environments(tmp_path, monkeypatch):
    from calkit.markdown import get_environments, read_markdown

    monkeypatch.chdir(tmp_path)
    text = (
        "```sh calkit environment name=declared python=3.13\n"
        "pip install numpy\n```\n\n"
        "```python calkit stage name=a environment=declared\n"
        "import numpy\n```\n\n"
        "```python calkit stage name=b\nimport pandas\n```\n\n"
        "```text calkit output stage=b\nold\n```\n"
    )
    doc = read_markdown(text, "README.md")
    assert doc.path == "README.md"
    assert list(doc.stages) == ["a", "b"]
    assert doc.outputs == {"b": "old"}
    envs = get_environments(doc, existing_env_names=["readme"])
    assert list(envs.declared) == ["declared"]
    # Only the stage naming no environment gets one detected, named to
    # avoid both the project's environments and the file's own
    assert envs.assignments == {"b": "readme-2"}
    assert envs.detected["readme-2"]["kind"] == "uv"
    assert "pandas" in envs.detected["readme-2"]["_spec_content"]
    assert envs.detected_public == {
        "readme-2": {
            "kind": "uv",
            "path": ".calkit/envs/readme-2/pyproject.toml",
        }
    }
    # A default environment means nothing needs detecting
    envs = get_environments(doc, default_env="declared")
    assert envs.assignments == {} and envs.detected == {}


def test_values(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        extract_values,
        format_value,
        parse_markdown,
        set_values,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "results.json").write_text(
        '{"rms": 0.29330001, "n": 401, "fit": {"coeffs": [1.974, 0.1]}, '
        '"ok": true, "label": "damped"}'
    )
    (tmp_path / "other.json").write_text('{"n": 7}')
    text = (
        "# Title\n\n"
        "<!-- calkit values path=results.json -->\n\n"
        'The RMS is <!-- calkit value key=rms format="{:.4f}" -->?'
        "<!-- /calkit value --> over <!-- calkit value key=n -->"
        "<!-- /calkit value --> samples.\n\n"
        "| quantity | value |\n| --- | --- |\n"
        "| leading coefficient | <!-- calkit value key=fit.coeffs.0 -->"
        "stale<!-- /calkit value --> |\n\n"
        "Elsewhere: <!-- calkit value key=n path=other.json -->"
        "<!-- /calkit value -->, <!-- calkit value key=ok --><!-- /calkit value -->"
        ", <!-- calkit value key=label --><!-- /calkit value -->.\n\n"
        "<!-- /calkit values -->\n\n"
        "````md\n"
        "<!-- calkit value key=rms -->example<!-- /calkit value -->\n"
        "````\n\n"
        "```python calkit stage name=a\npass\n```\n"
    )
    values = extract_values(text, "README.md")
    # Markers inside fenced code are examples, not values
    assert [(v.key, v.path, v.text, v.format, v.line) for v in values] == [
        ("rms", "results.json", "?", "{:.4f}", 5),
        ("n", "results.json", "", None, 5),
        ("fit.coeffs.0", "results.json", "stale", None, 9),
        ("n", "other.json", "", None, 11),
        ("ok", "results.json", "", None, 11),
        ("label", "results.json", "", None, 11),
    ]
    # The markers are invisible to the block parser
    assert [b.name for b in parse_markdown(text)] == ["a"]
    new, changed = set_values(text, "README.md")
    assert changed
    assert (
        'The RMS is <!-- calkit value key=rms format="{:.4f}" -->0.2933'
        "<!-- /calkit value --> over <!-- calkit value key=n -->401"
        "<!-- /calkit value --> samples."
    ) in new
    assert (
        "| leading coefficient | <!-- calkit value key=fit.coeffs.0 -->1.974"
        "<!-- /calkit value --> |"
    ) in new
    assert (
        "Elsewhere: <!-- calkit value key=n path=other.json -->7"
        "<!-- /calkit value -->, <!-- calkit value key=ok -->true"
        "<!-- /calkit value -->, <!-- calkit value key=label -->damped"
        "<!-- /calkit value -->."
    ) in new
    assert "<!-- calkit value key=rms -->example<!-- /calkit value -->" in new
    # Idempotent once in line with the results
    assert set_values(new, "README.md") == (new, False)
    # Without a format, numbers read exactly as the results file has them
    assert format_value(0.29330001) == "0.29330001"
    assert format_value(3) == "3"
    assert format_value(None) == "null"
    assert format_value(1234.5, "{value:,.1f}") == "1,234.5"
    # Significant figures without exponents, as calkit.sty writes them
    assert format_value(868.37, "{value:.2r} kg/h") == "870 kg/h"
    # Scientific notation as inline math
    assert format_value(-0.000123456, "{value:.2m} m/s") == (
        r"$-1.23 \times 10^{-4}$ m/s"
    )
    # Errors name the line
    marker = "<!-- calkit value {} -->x<!-- /calkit value -->"
    for bad, match in [
        (marker.format(""), "must name a key"),
        (marker.format("key=rms"), "names no results file"),
        (marker.format("key=nope path=results.json"), "has no key 'nope'"),
        (marker.format("key=rms path=missing.json"), "does not exist"),
        (marker.format("key=rms path=results.json nope=1"), "unrecognized"),
        (
            marker.format('key=label path=results.json format="{:.2f}"'),
            "Could not format",
        ),
        ("<!-- calkit values path=results.json format=x -->", "only a 'path'"),
    ]:
        with pytest.raises(MarkdownParseError, match=match):
            set_values("Intro.\n\n" + bad + "\n", "README.md")
    # A value annotation on a fence is a mistake, not a block
    with pytest.raises(MarkdownParseError, match="inline marker"):
        parse_markdown("```python calkit value key=rms\npass\n```\n")
    # YAML and TOML results files are read by extension, as calkit.sty does
    (tmp_path / "r.yaml").write_text("fit:\n  rms: 0.5\n")
    (tmp_path / "r.toml").write_text("[fit]\nn = 12\n")
    (tmp_path / "r.out").write_text('{"n": 3, "rates": {"25.0": 0.03}}')
    new, _ = set_values(
        "<!-- ckvalue r.yaml fit.rms .2f -->?<!-- /ckvalue -->, "
        "<!-- ckvalue r.toml fit.n -->?<!-- /ckvalue -->, "
        "<!-- ckvalue r.out n -->?<!-- /ckvalue -->, "
        "<!-- ckvalue r.out rates.25.0 -->?<!-- /ckvalue -->\n",
        "README.md",
    )
    # A key can have dots in it, e.g., a dict keyed by floats
    assert new == (
        "<!-- ckvalue r.yaml fit.rms .2f -->0.50<!-- /ckvalue -->, "
        "<!-- ckvalue r.toml fit.n -->12<!-- /ckvalue -->, "
        "<!-- ckvalue r.out n -->3<!-- /ckvalue -->, "
        "<!-- ckvalue r.out rates.25.0 -->0.03<!-- /ckvalue -->\n"
    )
    (tmp_path / "bad.toml").write_text("not = [toml\n")
    with pytest.raises(MarkdownParseError, match="not valid TOML"):
        set_values("<!-- ckvalue bad.toml n -->?<!-- /ckvalue -->\n", "x.md")


def test_value_blocks_and_brackets(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        extract_values,
        heal_markers,
        pdf_inputs,
        set_values,
    )

    monkeypatch.chdir(tmp_path)
    results = {"metrics": "results.json"}
    # In a block, a marker naming no source takes the block's: a long one
    # without 'path=', or a compact one giving only its key, by name or as
    # its one positional argument. One naming its own keeps it.
    text = (
        "<!-- calkit values path=r.json -->\n\n"
        "<!-- calkit value key=a -->1<!-- /calkit value -->, "
        "<!-- ckvalue key=b -->2<!-- /ckvalue -->, "
        "<!-- ckvalue c -->3<!-- /ckvalue -->, "
        "<!-- ckvalue d format=.1f -->4<!-- /ckvalue -->, "
        "<!-- ckvalue other.json e -->5<!-- /ckvalue -->, "
        "<!-- ckvalue metrics f -->6<!-- /ckvalue -->\n\n"
        "<!-- /calkit values -->\n\n"
        "<!-- ckvalue other.json g -->7<!-- /ckvalue -->\n"
    )
    assert [
        (v.key, v.path, v.format)
        for v in extract_values(text, "x.md", results=results)
    ] == [
        ("a", "r.json", None),
        ("b", "r.json", None),
        ("c", "r.json", None),
        ("d", "r.json", "{:.1f}"),
        ("e", "other.json", None),
        ("f", "results.json", None),
        ("g", "other.json", None),
    ]
    # A block must be ended, and an end must end something, with a hint
    for bad, match, line in [
        (
            "<!-- calkit values path=r.json -->\n\n"
            "<!-- calkit value key=a -->1<!-- /calkit value -->\n",
            "add '<!-- /calkit values -->' after the last value",
            1,
        ),
        ("Text.\n\n<!-- /calkit values -->\n", "ends no", 3),
        # Outside a block, a compact marker still names its own source
        ("<!-- ckvalue key=b -->2<!-- /ckvalue -->\n", "names no results", 1),
    ]:
        with pytest.raises(MarkdownParseError, match=match) as e:
            extract_values(bad, "x.md")
        assert e.value.line == line
    # A bracketed format, as LaTeX's \\ckvalue takes one, can't be read
    # as written, which is said with what to write instead...
    bracketed = "<!-- ckvalue[.4f] metrics rms -->0<!-- /ckvalue -->\n"
    with pytest.raises(
        MarkdownParseError, match="ckvalue results.json rms .4f"
    ):
        extract_values(bracketed, "x.md", results=results)
    # ...and updating values moves it after the key, as named if the
    # arguments before it are, and quoted if it would read as more than one
    for written, healed in [
        (bracketed, "<!-- ckvalue metrics rms .4f -->0<!-- /ckvalue -->\n"),
        (
            "<!-- ckvalue[.4f] name=metrics key=rms -->0<!-- /ckvalue -->\n",
            "<!-- ckvalue name=metrics key=rms format=.4f -->0"
            "<!-- /ckvalue -->\n",
        ),
        (
            "<!-- ckvalue[n={value}] metrics rms -->0<!-- /ckvalue -->\n",
            '<!-- ckvalue metrics rms "n={value}" -->0<!-- /ckvalue -->\n',
        ),
    ]:
        assert heal_markers(written) == (healed, 1)
        assert extract_values(healed, "x.md", results=results)
    # Markers in code are examples, inline or fenced, but backticks inside
    # a marker don't make it code
    in_code = (
        "`<!-- ckvalue[.4f] metrics rms -->0<!-- /ckvalue -->`\n\n"
        "```md\n<!-- ckvalue[.4f] metrics rms -->0<!-- /ckvalue -->\n```\n"
    )
    assert heal_markers(in_code) == (in_code, 0)
    assert heal_markers(
        "<!-- ckvalue[`{value}`] metrics rms -->0<!-- /ckvalue -->\n"
    ) == ("<!-- ckvalue metrics rms `{value}` -->0<!-- /ckvalue -->\n", 1)
    # Updating values does it, and so does finding a PDF's inputs
    (tmp_path / "results.json").write_text('{"rms": 0.29331}')
    assert set_values(bracketed, "x.md", results=results) == (
        "<!-- ckvalue metrics rms .4f -->0.2933<!-- /ckvalue -->\n",
        True,
    )
    assert pdf_inputs(bracketed, "x.md", results=results) == ["results.json"]


def test_compact_value_markers(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        extract_values,
        results_by_name,
        set_values,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "results.json").write_text(
        '{"rms": 0.29330001, "n": 401, "fit": {"coeffs": [1.974, 0.1]}}'
    )
    (tmp_path / "other.json").write_text('{"n": 7}')
    declared = {"metrics": "results.json"}
    text = (
        "# Title\n\n"
        "The RMS is <!-- ckvalue results.json rms .4f -->?"
        "<!-- /ckvalue --> over <!-- ckvalue metrics n -->?"
        "<!-- /ckvalue --> samples.\n\n"
        "Nested: <!-- ckvalue metrics fit.coeffs.0 -->stale"
        "<!-- /ckvalue -->.\n\n"
        "````md\n"
        "<!-- ckvalue results.json rms -->example<!-- /ckvalue -->\n"
        "````\n"
    )
    values = extract_values(text, "README.md", results=declared)
    # A name resolves to the declared path; a fenced marker is an example
    assert [(v.key, v.path, v.source, v.format, v.line) for v in values] == [
        ("rms", "results.json", "results.json", "{:.4f}", 3),
        ("n", "results.json", "metrics", None, 3),
        ("fit.coeffs.0", "results.json", "metrics", None, 5),
    ]
    new, changed = set_values(text, "README.md", results=declared)
    assert changed
    assert (
        "The RMS is <!-- ckvalue results.json rms .4f -->0.2933"
        "<!-- /ckvalue --> over <!-- ckvalue metrics n -->401"
        "<!-- /ckvalue --> samples."
    ) in new
    assert "Nested: <!-- ckvalue metrics fit.coeffs.0 -->1.974" in new
    assert "<!-- ckvalue results.json rms -->example<!-- /ckvalue -->" in new
    assert set_values(new, "README.md", results=declared) == (new, False)
    # A notebook stands for the values its cells save
    values_path = tmp_path / ".calkit/notebooks/outputs/fit.ipynb/values.json"
    values_path.parent.mkdir(parents=True)
    values_path.write_text('{"k_25": 0.030912}')
    nb_text = "k is <!-- ckvalue fit.ipynb k_25 .3f -->?<!-- /ckvalue -->\n"
    assert extract_values(nb_text, "README.md")[0].path == (
        ".calkit/notebooks/outputs/fit.ipynb/values.json"
    )
    assert "-->0.031<!--" in set_values(nb_text, "README.md")[0]

    # Source, key and format read like a Python call: positional in that
    # order, or by name, or positional then keyword
    def one(marker, **kw):
        got = extract_values(marker + "\n", "README.md", **kw)
        assert len(got) == 1, got
        return got[0]

    for marker in (
        "<!-- ckvalue metrics rms .4f -->?<!-- /ckvalue -->",
        "<!-- ckvalue name=metrics key=rms format=.4f -->?<!-- /ckvalue -->",
        "<!-- ckvalue metrics rms format=.4f -->?<!-- /ckvalue -->",
        "<!-- ckvalue metrics key=rms format=.4f -->?<!-- /ckvalue -->",
    ):
        v = one(marker, results=declared)
        assert (v.path, v.key, v.format) == (
            "results.json",
            "rms",
            "{:.4f}",
        ), marker
    # A whole replacement field works as well as a bare format spec, and a
    # quoted one may hold spaces
    assert (
        one(
            '<!-- ckvalue metrics rms "{value:,.1f}" -->?<!-- /ckvalue -->',
            results=declared,
        ).format
        == "{value:,.1f}"
    )
    # `path=` says the source is a path, so it is not looked up as a name
    assert (
        one(
            "<!-- ckvalue path=metrics key=n -->?<!-- /ckvalue -->",
            results=declared,
        ).path
        == "metrics"
    )

    for bad, match in [
        ("<!-- ckvalue -->x<!-- /ckvalue -->", "names no results file"),
        ("<!-- ckvalue metrics -->x<!-- /ckvalue -->", "names no key"),
        ("<!-- ckvalue a b c d -->x<!-- /ckvalue -->", "at most 3 arguments"),
        (
            "<!-- ckvalue key=rms metrics -->x<!-- /ckvalue -->",
            "positional argument after a keyword",
        ),
        (
            "<!-- ckvalue metrics name=o key=k -->x<!-- /ckvalue -->",
            "multiple values for source",
        ),
        (
            "<!-- ckvalue name=a path=b key=k -->x<!-- /ckvalue -->",
            "multiple values for source",
        ),
        (
            "<!-- ckvalue metrics rms nope=1 -->x<!-- /ckvalue -->",
            "unexpected argument 'nope'",
        ),
        (
            "<!-- ckvalue name=nope key=k -->x<!-- /ckvalue -->",
            "no result is named",
        ),
        ("<!-- ckvalue nope k -->x<!-- /ckvalue -->", "not a declared result"),
        ("<!-- ckvalue results.json no -->x<!-- /ckvalue -->", "has no key"),
        (
            "<!-- ckvalue missing.json n -->x<!-- /ckvalue -->",
            "does not exist",
        ),
    ]:
        with pytest.raises(MarkdownParseError, match=match):
            set_values(
                "Intro.\n\n" + bad + "\n", "README.md", results=declared
            )

    # Both forms on one line stay paired with their own sources, which two
    # patterns walked separately would not
    mixed = (
        "<!-- calkit values path=other.json -->\n"
        "L <!-- calkit value key=n -->?<!-- /calkit value --> "
        "C <!-- ckvalue results.json n -->?<!-- /ckvalue -->\n"
        "<!-- /calkit values -->\n"
    )
    out, _ = set_values(mixed, "README.md")
    assert "L <!-- calkit value key=n -->7<!-- /calkit value -->" in out
    assert "C <!-- ckvalue results.json n -->401<!-- /ckvalue -->" in out
    # The long form's default never applies to a compact marker
    assert extract_values(mixed, "README.md")[1].path == "results.json"

    # Results without a name are skipped rather than keyed on None
    assert results_by_name(
        {"results": [{"path": "a.json"}, {"name": "b", "path": "b.json"}]}
    ) == {"b": "b.json"}
    assert results_by_name({}) == {}
    # As are results in a shape calkit.yaml doesn't allow, written by hand
    for results in [5, "a.json", [{"name": ["x"], "path": "a.json"}]]:
        assert results_by_name({"results": results}) == {}
    # One name for two files would make which is quoted depend on order
    with pytest.raises(ValueError, match="Two results are named"):
        results_by_name(
            {
                "results": [
                    {"name": "x", "path": "a.json"},
                    {"name": "x", "path": "b.json"},
                ]
            }
        )


def test_expand_ck_info_one_stage_per_file(tmp_path, monkeypatch):
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(
        "```python calkit stage name=a\npass\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"},
                "again": {"kind": "markdown", "target_path": "README.md"},
            }
        }
    }
    # Two stages reading one file would fight over its derived files
    with pytest.raises(ValueError, match="another markdown stage already"):
        expand_ck_info(ck_info)


def test_refval_markers(tmp_path):
    import json

    import calkit.markdown

    # A value quoted from a reference is filled in from the file Calkit
    # writes its reference's values to, alongside ckvalue markers on the
    # same line
    import calkit.references.values

    calkit.references.values.write_values_file(
        {
            "references": [
                {
                    "path": "r.bib",
                    "values": {"liu.2025": {"noise-sigma": {"value": 0.1}}},
                }
            ]
        },
        wdir=str(tmp_path),
    )
    (tmp_path / "r.json").write_text(json.dumps({"rms": 0.25}))
    text = (
        "Noise <!-- ckrefval liu.2025 noise-sigma .2f -->x<!-- /ckrefval -->"
        " [@liu.2025] and <!-- ckvalue r.json rms -->y<!-- /ckvalue -->.\n"
    )
    out, changed = calkit.markdown.set_values(
        text, "doc.md", wdir=str(tmp_path)
    )
    assert changed
    assert out == (
        "Noise <!-- ckrefval liu.2025 noise-sigma .2f -->0.10"
        "<!-- /ckrefval --> [@liu.2025] and "
        "<!-- ckvalue r.json rms -->0.25<!-- /ckvalue -->.\n"
    )
    (value, _) = calkit.markdown.extract_values(out, "doc.md")
    assert value.ref == ("liu.2025", "noise-sigma")
    assert value.path == calkit.references.values.get_values_path("liu.2025")
    # A marker closes with its own command
    assert not calkit.markdown.extract_values(
        "<!-- ckrefval a b -->x<!-- /ckvalue -->", "doc.md"
    )
    with pytest.raises(
        calkit.markdown.MarkdownParseError,
        match="calkit.yaml records no value 'other' quoted from 'liu.2025'",
    ):
        calkit.markdown.set_values(
            "<!-- ckrefval liu.2025 other -->x<!-- /ckrefval -->",
            "doc.md",
            wdir=str(tmp_path),
        )


def test_image_sources(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        expand_ck_info,
        get_image_source_stages,
        get_stage_names,
        parse_markdown,
    )
    from calkit.models.pipeline import Pipeline

    monkeypatch.chdir(tmp_path)
    url = "https://docs.google.com/drawings/d/abc123/edit"
    deck = "https://docs.google.com/presentation/d/deck1/edit"
    (tmp_path / "docs").mkdir()
    # The URL may be given by name or first without it, as in Python, and
    # a blank line, as Prettier adds, may come before the image
    (tmp_path / "docs" / "guide.md").write_text(
        f"<!-- calkit google-drawings-export {url} -->\n\n"
        "![Setup](img/setup.png)\n\n"
        "The same drawing, as a linked SVG kept with DVC:\n\n"
        f"<!-- calkit google-drawings-export {url} storage=dvc -->\n"
        f'[![Setup](img/setup.svg "Setup")]({url})\n\n'
        "<!-- calkit google-sheets-export "
        "url=https://docs.google.com/spreadsheets/d/s1/edit name=table -->\n"
        '<img src="../data/table.pdf" width="50%">\n\n'
        # A presentation's URL open at a slide exports that slide
        f"<!-- calkit google-slides-export '{deck}#slide=id.g2c_0_12' -->\n"
        "![Rig](<img/rig.png>)\n\n"
        f"<!-- calkit google-slides-export {deck}?slide=id.p#slide=id.p -->\n"
        "![Title](img/title.pdf)\n\n"
        # Or with its ID, as Google names it, with or without a URL's 'id.'
        f"<!-- calkit google-slides-export {deck} slide=id.g9 -->\n"
        "![Notes](img/notes.png)\n\n"
        f"<!-- calkit google-drawings-export {url} storage=none -->\n"
        "![Setup](img/setup.jpg)\n\n"
        # A link's path is read as renderers read it
        f"<!-- calkit google-drawings-export {url} storage=none -->\n"
        "![Setup](img/my%20setup.jpeg)\n\n"
        # Examples in code blocks aren't declarations
        "```markdown\n"
        "<!-- calkit google-drawings-export url=https://docs.google.com/drawings/d/x/edit -->\n"
        "![Example](example.png)\n"
        "```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "docs": {"kind": "markdown", "target_path": "docs/guide.md"}
            }
        }
    }
    # Each Google file is exported by one stage, named for its first image
    stages = expand_ck_info(ck_info).ck_info["pipeline"]["stages"]
    assert stages == {
        "docs/setup": {
            "kind": "google-drawings-export",
            "url": url,
            "outputs": [
                {"path": "docs/img/setup.png", "storage": "git"},
                {"path": "docs/img/setup.svg", "storage": "dvc"},
                {"path": "docs/img/setup.jpg", "storage": None},
                {"path": "docs/img/my setup.jpeg", "storage": None},
            ],
        },
        "docs/table": {
            "kind": "google-sheets-export",
            "url": "https://docs.google.com/spreadsheets/d/s1/edit",
            "outputs": [{"path": "data/table.pdf", "storage": "git"}],
        },
        "docs/rig": {
            "kind": "google-slides-export",
            "url": deck,
            "outputs": [
                {
                    "path": "docs/img/rig.png",
                    "storage": "git",
                    "slide": "g2c_0_12",
                },
                {"path": "docs/img/title.pdf", "storage": "git", "slide": "p"},
                {
                    "path": "docs/img/notes.png",
                    "storage": "git",
                    "slide": "g9",
                },
            ],
        },
    }
    assert get_image_source_stages(ck_info) == stages
    # Exporting only slides, its stage leaves what the deck shows to one
    # exporting it whole, so both can be in the pipeline
    whole = {"kind": "google-slides-export", "url": deck, "outputs": ["d.pdf"]}
    both = expand_ck_info(
        {
            "pipeline": {
                "stages": ck_info["pipeline"]["stages"] | {"deck": whole}
            }
        }
    ).ck_info["pipeline"]["stages"]
    out_paths = [
        o if isinstance(o, str) else next(iter(o))
        for s in Pipeline.model_validate({"stages": both}).stages.values()
        for o in s.dvc_outs
    ]
    assert ".calkit/google/deck1-components.json" in out_paths
    assert len(out_paths) == len(set(out_paths))
    # Freezing the file freezes its exports, but its inputs and scheduler
    # are for its code
    md_cfg = ck_info["pipeline"]["stages"]["docs"] | {
        "frozen": True,
        "always_run": False,
        "inputs": ["data/raw.csv"],
        "scheduler": {"kind": "slurm"},
    }
    frozen = expand_ck_info({"pipeline": {"stages": {"docs": md_cfg}}})
    for name in ["docs/setup", "docs/table", "docs/rig"]:
        stage = frozen.ck_info["pipeline"]["stages"][name]
        assert stage == stages[name] | {"frozen": True, "always_run": False}
    assert get_stage_names("docs/guide.md", "docs") == [
        "docs/setup",
        "docs/table",
        "docs/rig",
    ]
    # Editing the drawing puts its stage out of date
    stage = Pipeline.model_validate({"stages": stages}).stages["docs/setup"]
    assert stage.dvc_deps == [".calkit/google/abc123.json"]
    assert stage.dvc_cmd == (
        f"calkit export google-drawings {url} -o docs/img/setup.png "
        "-o docs/img/setup.svg -o docs/img/setup.jpg "
        '-o "docs/img/my setup.jpeg"'
    )
    stage = Pipeline.model_validate({"stages": stages}).stages["docs/rig"]
    assert stage.dvc_cmd.startswith(
        f"calkit export google-slides {deck} --slide docs/img/rig.png=g2c_0_12 "
        "--slide docs/img/title.pdf=p"
    )
    # Mistakes are reported where they're written
    for text, match in [
        (
            f"<!-- calkit google-drawings-export url={url} -->\nSome text\n",
            "followed by",
        ),
        (f"<!-- calkit google-drawings-export url={url} -->\n", "followed by"),
        (
            f"<!-- calkit google-drawings-export url={url} -->\n```python\npass\n```\n",
            "not a code block",
        ),
    ]:
        with pytest.raises(MarkdownParseError, match=match):
            parse_markdown(text, path="doc.md")
    for image, attrs, match in [
        ("a.png", "", "needs the URL"),
        ("a.png", "url=https://example.com/a.png", "Not a Google"),
        (
            "a.png",
            "url=https://example.com/drawings/d/abc123/edit",
            "Not a Google",
        ),
        (
            "a.png",
            "url=https://docs.google.com/drawings/d/e/2PACX-1vT/pub",
            "published copy",
        ),
        ("a.docx", f"url={url}", "can't export"),
        ("../../a.png", f"url={url}", "a file in the project"),
        ("a.png", f"url={url} storage=s3", "'git', 'dvc', or 'none'"),
        ("a.png", f"url={url} slide=g1", "Only a presentation"),
        ("a.png", f"url={url} width=3", "doesn't take width"),
        ("a.png", f"{url} width=3", "doesn't take width"),
        ("a.png", f"{url} url={url}", "given twice"),
        ("a.png", "storage=dvc", "needs the URL"),
        # A whole presentation can't be an image, only a slide of it
        ("a.png", f"url={deck}", "can't export"),
        ("a.svg", f"url={deck}#slide=id.p", "must be .pdf or .png"),
    ]:
        word = (
            "google-slides-export"
            if "presentation" in attrs
            else "google-drawings-export"
        )
        (tmp_path / "docs" / "guide.md").write_text(
            f"<!-- calkit {word} {attrs} -->\n![A]({image})\n"
        )
        with pytest.raises(MarkdownParseError, match=match):
            expand_ck_info(ck_info)
    # The directive names the kind of file, which its URL must be
    (tmp_path / "docs" / "guide.md").write_text(
        f"<!-- calkit google-drawings-export {deck}#slide=id.p -->\n![A](a.png)\n"
    )
    with pytest.raises(
        MarkdownParseError,
        match="so its images come from 'calkit google-slides",
    ):
        expand_ck_info(ck_info)
    (tmp_path / "docs" / "guide.md").write_text(
        f"<!-- calkit google-drawings-export {url} kind=x -->\n![A](a.png)\n"
    )
    with pytest.raises(MarkdownParseError, match="doesn't take kind"):
        expand_ck_info(ck_info)
    # Two files can't export to stages of the same name
    (tmp_path / "docs" / "guide.md").write_text(
        f"<!-- calkit google-drawings-export url={url} -->\n![A](a.png)\n\n"
        "<!-- calkit google-drawings-export url=https://docs.google.com/drawings/d/b/edit"
        " -->\n![A](other/a.png)\n"
    )
    with pytest.raises(MarkdownParseError, match="both named 'a'"):
        expand_ck_info(ck_info)
    # Nor can one image come from two places
    (tmp_path / "docs" / "guide.md").write_text(
        f"<!-- calkit google-slides-export url={deck}#slide=id.p -->\n![A](a.png)\n\n"
        f"<!-- calkit google-slides-export url={deck}#slide=id.q -->\n![A](a.png)\n"
    )
    with pytest.raises(MarkdownParseError, match="two different sources"):
        expand_ck_info(ck_info)


def test_includes(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        parse_markdown,
        rewrite_links,
        set_includes,
        set_values,
        shift_headings,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "notes/a").mkdir(parents=True)
    (tmp_path / "results.json").write_text('{"rms": 0.29331, "n": 401}')
    summary = (
        "## Results\n\n"
        "The RMS is <!-- ckvalue results.json rms .2f -->0.29"
        "<!-- /ckvalue -->.\n"
        '![Plot](figures/plot.png) from [the data](data/raw.csv#L2 "Data"),'
        " [docs](https://example.org/docs), [above](#project),"
        " [root](/abs.md) and `[code](not/rewritten.md)`.\n\n"
        "[ref]: figures/other.png\n"
        "[^1]: A footnote.\n"
        '<img src="figures/logo.svg">\n\n'
        "```md\n# Not a heading\n![x](in/code.png)\n```\n"
    )
    readme = (
        "# Project\n\n"
        "<!-- calkit fragment name=summary -->\n"
        + summary
        + "<!-- /calkit fragment -->\n\n"
        "```python calkit stage name=analysis\npass\n```\n\n"
        "<!-- calkit values path=results.json -->\n"
        "<!-- calkit fragment name=table -->\n"
        "| n |\n| --- |\n| <!-- ckvalue n -->?<!-- /ckvalue --> |\n"
        "<!-- /calkit fragment -->\n"
        "<!-- /calkit values -->\n"
    )
    (tmp_path / "README.md").write_text(readme)
    # A fragment's text is copied with its links pointed at the same files
    # from the including file and its headings shifted, but not in code. A
    # fragment in a values block is copied into one for the same file, so
    # its markers still name it.
    paper = (
        "# Paper\n\n"
        "<!-- calkit include path=README.md fragment=summary "
        "shift-headings=1 -->\n"
        "stale\n"
        "<!-- /calkit include -->\n\n"
        "<!-- calkit include path=README.md fragment=table -->\n"
        "<!-- /calkit include -->\n\n"
        "```md\n<!-- calkit include path=missing.md -->\n```\n"
    )
    # Set apart by blank lines, so pandoc reads it as blocks of its own
    included_summary = (
        "\n### Results\n\n"
        "The RMS is <!-- ckvalue results.json rms .2f -->0.29"
        "<!-- /ckvalue -->.\n"
        '![Plot](../figures/plot.png) from [the data](../data/raw.csv#L2 "Data"),'
        " [docs](https://example.org/docs), [above](#project),"
        " [root](/abs.md) and `[code](not/rewritten.md)`.\n\n"
        "[ref]: ../figures/other.png\n"
        "[^1]: A footnote.\n"
        '<img src="../figures/logo.svg">\n\n'
        "```md\n# Not a heading\n![x](in/code.png)\n```\n\n"
    )
    new, changed = set_includes(paper, "docs/paper.md")
    assert changed
    assert new == (
        "# Paper\n\n"
        "<!-- calkit include path=README.md fragment=summary "
        "shift-headings=1 -->\n"
        + included_summary
        + "<!-- /calkit include -->\n\n"
        "<!-- calkit include path=README.md fragment=table -->\n\n"
        "<!-- calkit values path=results.json -->\n"
        "| n |\n| --- |\n| <!-- ckvalue n -->?<!-- /ckvalue --> |\n"
        "<!-- /calkit values -->\n\n"
        "<!-- /calkit include -->\n\n"
        "```md\n<!-- calkit include path=missing.md -->\n```\n"
    )
    assert set_includes(new, "docs/paper.md") == (new, False)
    # Values are then filled in the including file, from the same results,
    # and filling both again changes nothing
    filled, _ = set_values(new, "docs/paper.md")
    assert "<!-- ckvalue n -->401<!-- /ckvalue -->" in filled
    again, _ = set_values(set_includes(filled, "docs/paper.md")[0], "x.md")
    assert again == filled
    # What's included declares nothing in the including file
    assert parse_markdown(readme)[0].name == "analysis"
    whole = (
        "<!-- calkit include path=README.md -->\n<!-- /calkit include -->\n"
    )
    whole_new, _ = set_includes(whole, "docs/all.md")
    assert parse_markdown(whole_new) == []
    # The whole file is included without its fragment markers
    assert "calkit fragment" not in whole_new
    assert "# Project\n" in whole_new
    assert "](../figures/plot.png)" in whole_new
    assert "<!-- calkit values path=results.json -->" in whole_new
    # Includes nest, and each copy is relative to the file it's in, with
    # headings shifted by each
    (tmp_path / "notes/a/methods.md").write_text(
        "<!-- calkit fragment name=setup -->\n"
        "<!-- calkit include path=README.md fragment=summary "
        "shift-headings=1 -->\n"
        "<!-- /calkit include -->\n"
        "<!-- /calkit fragment -->\n"
    )
    nested, _ = set_includes(
        "<!-- calkit include path=notes/a/methods.md fragment=setup "
        "shift-headings=-3 -->\n"
        "<!-- /calkit include -->\n",
        "docs/paper.md",
    )
    assert nested == (
        "<!-- calkit include path=notes/a/methods.md fragment=setup "
        "shift-headings=-3 -->\n"
        + included_summary.replace("### Results", "# Results")
        + "<!-- /calkit include -->\n"
    )
    # Two files can each include a fragment of the other
    (tmp_path / "docs/other.md").write_text(
        "<!-- calkit fragment name=note -->\nA note.\n"
        "<!-- /calkit fragment -->\n\n"
        "<!-- calkit include path=README.md fragment=table -->\n"
        "<!-- /calkit include -->\n"
    )
    mutual = (
        "<!-- calkit fragment name=table -->\nTable.\n"
        "<!-- /calkit fragment -->\n"
        "<!-- calkit include path=docs/other.md fragment=note -->\n"
        "<!-- /calkit include -->\n"
    )
    assert "A note.\n" in set_includes(mutual, "README.md")[0]
    # But not a fragment that includes itself, however indirectly
    (tmp_path / "x.md").write_text(
        "<!-- calkit fragment name=a -->\n"
        "<!-- calkit include path=y.md -->\n<!-- /calkit include -->\n"
        "<!-- /calkit fragment -->\n"
    )
    (tmp_path / "y.md").write_text(
        "<!-- calkit include path=x.md fragment=a -->\n"
        "<!-- /calkit include -->\n"
    )
    with pytest.raises(
        MarkdownParseError, match="cycle: z.md -> x.md#a -> y.md -> x.md#a"
    ):
        set_includes(
            "<!-- calkit include path=x.md fragment=a -->\n"
            "<!-- /calkit include -->\n",
            "z.md",
        )
    with pytest.raises(MarkdownParseError, match="cycle: z.md -> z.md"):
        set_includes(
            "<!-- calkit include path=z.md -->\n<!-- /calkit include -->\n",
            "z.md",
        )
    # Errors name the file and line
    include = "<!-- calkit include {} -->\n<!-- /calkit include -->\n"
    for bad, match, path, line in [
        (
            include.format("path=nope.md"),
            "'nope.md' does not exist",
            "z.md",
            2,
        ),
        (
            include.format("path=README.md fragment=nope"),
            r"no fragment named 'nope' \(fragments: summary, table\)",
            "z.md",
            2,
        ),
        (include.format("fragment=table"), "names no file", "z.md", 2),
        (include.format("path=../out.md"), "not in the project", "z.md", 2),
        (include.format("path=/etc/x.md"), "not in the project", "z.md", 2),
        (include.format("path=README.md level=1"), "unrecognized", "z.md", 2),
        (
            include.format("path=README.md shift-headings=x"),
            "whole number",
            "z.md",
            2,
        ),
        ("<!-- calkit include path=README.md -->\n", "not ended", "z.md", 2),
        ("Text\n<!-- /calkit include -->\n", "ends no", "z.md", 3),
        (
            "<!-- calkit fragment name=a -->\n<!-- /calkit fragment -->\n"
            "<!-- calkit fragment name=a -->\n<!-- /calkit fragment -->\n",
            "already marked on line 2",
            "z.md",
            4,
        ),
        ("\n<!-- calkit fragment name=a -->\n", "not ended", "z.md", 3),
        ("<!-- /calkit fragment -->\n", "ends no", "z.md", 2),
        ("<!-- calkit fragment -->\n", "must be named", "z.md", 2),
        ("<!-- calkit fragment name=../a -->\n", "not valid", "z.md", 2),
        (
            "<!-- calkit fragment name=a x=1 -->\n",
            "unrecognized",
            "z.md",
            2,
        ),
        (
            "Text <!-- calkit include path=README.md -->\n",
            "line of its own",
            "z.md",
            2,
        ),
        (
            "<!-- calkit values path=r.json -->\n"
            "<!-- calkit fragment name=a -->\n<!-- /calkit values -->\n"
            "<!-- /calkit fragment -->\n",
            "starts before fragment 'a' and ends in it",
            "z.md",
            4,
        ),
        (
            "<!-- calkit fragment name=a -->\n"
            "<!-- calkit values path=r.json -->\n<!-- /calkit fragment -->\n"
            "<!-- /calkit values -->\n",
            "starts in fragment 'a' and ends after it",
            "z.md",
            4,
        ),
    ]:
        with pytest.raises(MarkdownParseError, match=match) as e:
            set_includes("\n" + bad, "z.md")
        assert (e.value.path, e.value.line) == (path, line), bad
    # An error in an included file names that file and its line
    (tmp_path / "bad.md").write_text(
        "<!-- calkit fragment name=a -->\n\n"
        "<!-- calkit include path=gone.md -->\n<!-- /calkit include -->\n"
        "<!-- /calkit fragment -->\n"
    )
    with pytest.raises(MarkdownParseError, match="gone.md") as e:
        set_includes(include.format("path=bad.md fragment=a"), "z.md")
    assert (e.value.path, e.value.line) == ("bad.md", 3)
    # Markers in code spans are examples
    assert (
        set_includes("`<!-- calkit include path=x -->`\n", "z.md")[1] is False
    )
    # An include on a fence is a mistake, not a block
    with pytest.raises(MarkdownParseError, match="not a code block"):
        parse_markdown("```python calkit include path=a.md\npass\n```\n")
    with pytest.raises(MarkdownParseError, match="not ended"):
        parse_markdown("<!-- calkit include path=README.md -->\nText.\n")
    # Links and headings on their own
    assert rewrite_links("[a](b/c.md)\n", "x", "x/y") == "[a](../b/c.md)\n"
    assert rewrite_links("[a](../c.md)\n", "x", "") == "[a](c.md)\n"
    assert rewrite_links("[a](<b c.md>)\n", "", "d") == "[a](<../b c.md>)\n"
    assert rewrite_links("[a](b/)\n", "", "d") == "[a](../b/)\n"
    assert rewrite_links("[a](mailto:x@y.z)\n", "", "d") == (
        "[a](mailto:x@y.z)\n"
    )
    assert shift_headings("# A\n###### B\n#C\n", 2) == "### A\n###### B\n#C\n"
    assert shift_headings("## A\n", -5) == "# A\n"


def test_markdown_pdf_depends_on_includes(tmp_path, monkeypatch):
    from calkit.markdown import expand_ck_info

    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "notes").mkdir()
    (tmp_path / "README.md").write_text(
        "<!-- calkit fragment name=results -->\n"
        "RMS: <!-- ckvalue results.json rms .2f -->?<!-- /ckvalue -->\n\n"
        "![Plot](figures/plot.png)\n\n"
        "<!-- calkit include path=notes/methods.md -->\n"
        "<!-- /calkit include -->\n"
        "<!-- /calkit fragment -->\n"
    )
    (tmp_path / "notes/methods.md").write_text("![Rig](rig.png)\n")
    # What it includes is filled in when the pipeline is compiled, so its
    # values and images are inputs too, as is a file a stage will write
    (tmp_path / "docs/paper.md").write_text(
        "<!-- calkit include path=README.md fragment=results -->\n"
        "<!-- /calkit include -->\n\n"
        "<!-- calkit include path=generated/table.md -->\n"
        "<!-- /calkit include -->\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "paper": {
                    "kind": "markdown",
                    "target_path": "docs/paper.md",
                    "pdf": {"environment": "tex"},
                },
                "readme": {"kind": "markdown", "target_path": "README.md"},
            }
        }
    }
    # Filling in a file's includes is its stage's own work, unless building
    # its PDF does that too
    stages = expand_ck_info(ck_info).ck_info["pipeline"]["stages"]
    assert list(stages) == ["paper/pdf", "readme"]
    assert stages["readme"]["kind"] == "markdown-includes"
    assert stages["paper/pdf"]["inputs"] == [
        "results.json",
        "figures/plot.png",
        "notes/rig.png",
        "README.md",
        "notes/methods.md",
        "generated/table.md",
    ]


def test_markdown_includes_stage(tmp_path, monkeypatch):
    from calkit.markdown import get_included_text
    from calkit.pipeline import translate_run_targets

    def compile_stage(name: str = "readme") -> dict:
        return calkit.pipeline.to_dvc(ck_info=ck_info, write=True)[name]

    def read_part(section: str) -> str:
        path = f".calkit/local/file-parts/a.md/{section}.json"
        return (tmp_path / path).read_text()

    monkeypatch.chdir(tmp_path)
    subprocess.check_call(["git", "init", "-q"])
    value = "<!-- ckvalue r.json v -->{}<!-- /ckvalue -->"
    source = f"# A\n\nTop.\n\n## One\n\nIs {value}.\n\n## Two\n\nTwo.\n"
    (tmp_path / "a.md").write_text(source.format(0))
    readme = (
        "<!-- calkit include path=a.md section=one -->\n"
        "<!-- /calkit include -->\n"
        "<!-- calkit include path=made/b.md -->\n<!-- /calkit include -->\n"
    )
    (tmp_path / "README.md").write_text(
        readme + "```sh calkit stage name=make outputs=[made]\necho\n```\n"
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "readme": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    # The markdown stage itself fills in includes, along with what its
    # blocks declare, so naming it runs both
    assert translate_run_targets(["readme"], ck_info=ck_info)[0] == [
        "readme/make",
        "readme",
    ]
    stage = compile_stage()
    assert stage["cmd"] == "calkit update markdown README.md --allow-missing"
    assert not stage.get("outs")
    # It depends on only the part it includes, or the whole of a file another
    # stage writes, so it runs after that
    part = ".calkit/local/file-parts/a.md/section%3Done.json"
    assert stage["deps"] == [part, "made/b.md"]
    before = read_part("section%3Done")
    assert "## One" in before
    assert "Two" not in before
    # Neither another section nor a value's text changes that part
    (tmp_path / "a.md").write_text(source.format(1).replace("Two.", "Three."))
    compile_stage()
    assert read_part("section%3Done") == before
    (tmp_path / "a.md").write_text(source.format(1).replace("Is", "Was"))
    compile_stage()
    assert "Was" in read_part("section%3Done")
    # One that isn't there is for filling it in to say
    (tmp_path / "a.md").write_text("# A\n")
    compile_stage()
    assert read_part("section%3Done") == "null\n"
    assert get_included_text("a.md", "all") == "\n# A\n\n"
    assert get_included_text("missing.md", "fragment=x") is None


def test_section_includes(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        get_heading_slug,
        set_includes,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "guide.md").write_text(
        "# Guide\n\n"
        "## How the mean is computed\n\n"
        "Text with ![f](img/a.png).\n\n"
        "### Detail\n\n"
        "Detail.\n\n"
        "```sh\n# not a heading\n```\n\n"
        "## How the mean is computed\n\n"
        "Second.\n\n"
        "## Custom {#custom-id}\n\n"
        "Custom.\n\n"
        "<!-- calkit values path=results.json -->\n\n"
        "## In values\n\n"
        "N is <!-- ckvalue n -->?<!-- /ckvalue -->.\n\n"
        "## Also in values\n\n"
        "<!-- /calkit values -->\n\n"
        "## Top\n\n"
        "<!-- calkit include path=part.md -->\n"
        "## Part\n"
        "<!-- /calkit include -->\n\n"
        "After.\n\n"
        "## Last *one*? ##\n"
        "Last.\n"
    )
    (tmp_path / "part.md").write_text("## Part\n")

    def include(attrs: str) -> str:
        text = f"<!-- calkit include {attrs} -->\n<!-- /calkit include -->\n"
        new, _ = set_includes(text, "docs/paper.md")
        assert new.startswith(f"<!-- calkit include {attrs} -->\n")
        assert new.endswith("<!-- /calkit include -->\n")
        return new.split("\n", 1)[1].rsplit("<!-- /calkit include -->", 1)[0]

    # A section runs to the next heading at its level or above, not one in
    # code or included from another file, and is found by its anchor as
    # GitHub makes it, with a suffix for one used before
    assert include("path=guide.md section=how-the-mean-is-computed") == (
        "\nText with ![f](../img/a.png).\n\n### Detail\n\nDetail.\n\n"
        "```sh\n# not a heading\n```\n\n"
    )
    assert include("path=guide.md section=how-the-mean-is-computed-1") == (
        "\nSecond.\n\n"
    )
    assert include("path=guide.md section=top") == (
        "\n\n## Part\n\n\nAfter.\n\n"
    )
    assert include("path=guide.md section=last-one") == "\nLast.\n\n"
    # Or by an id given with pandoc's attributes, or by its heading's
    # text, with the heading itself if asked for
    custom = include("path=guide.md section=custom-id")
    assert custom.startswith("\nCustom.\n\n")
    assert include("path=guide.md section=custom-custom-id") == custom
    assert include(
        "path=guide.md heading=Custom with-heading=true shift-headings=1"
    ) == ("\n### Custom {#custom-id}\n" + custom)
    # A section in a values block is copied into one for the same file, and
    # a block it starts or ends is ended or started where it does
    assert custom == (
        "\nCustom.\n\n<!-- calkit values path=results.json -->\n\n"
        "<!-- /calkit values -->\n\n"
    )
    assert include("path=guide.md section=in-values") == (
        "\n<!-- calkit values path=results.json -->\n\n"
        "N is <!-- ckvalue n -->?<!-- /ckvalue -->.\n\n"
        "<!-- /calkit values -->\n\n"
    )
    assert include("path=guide.md section=also-in-values") == (
        "\n<!-- calkit values path=results.json -->\n\n"
        "<!-- /calkit values -->\n\n"
    )
    for attrs, match in [
        ("section=nope", r"no section 'nope' \(sections: guide, how-the"),
        ('heading="How the mean is computed"', "lines 3, 15"),
        ("heading=Nope", "no section headed 'Nope'"),
        ("fragment=a section=b", "fragment and section"),
        ("with-heading=true", "for including a section"),
        ("section=top with-heading=yes", "true or false"),
    ]:
        with pytest.raises(MarkdownParseError, match=match):
            include("path=guide.md " + attrs)
    assert get_heading_slug("How *it* works?") == "how-it-works"
    assert get_heading_slug("snake_case `code` <!-- x -->") == (
        "snake_case-code"
    )
    assert get_heading_slug("Café & [Co.](x.md)") == "café--co"


def test_get_shown_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # The cache's directory keeps itself out of Git, in the working
    # directory or another project's, even if it was there already
    monkeypatch.chdir(tmp_path)
    fpath = tmp_path / "README.md"
    fpath.write_text("# Hi\n")
    for project_dir in [None, str(tmp_path / "sub")]:
        local_dir = Path(project_dir or ".") / ".calkit" / "local"
        for exists in [False, True]:
            if exists:
                (local_dir / ".gitignore").unlink()
                (local_dir / "markdown-values.json").unlink()
            assert (
                get_shown_values(str(fpath), "README.md", {}, project_dir)
                == []
            )
            assert (local_dir / "markdown-values.json").is_file()
            assert (local_dir / ".gitignore").read_text() == "*\n"


def test_includes_from_site(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        convert_admonitions,
        link_to_site,
        set_includes,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs/guide").mkdir(parents=True)
    (tmp_path / "docs/guide/start.md").write_text(
        "# Start\n\n"
        "[Same](other.md#part), [up](../index.md), [index](sub/index.md),\n"
        "[root](/api.md), [out](../../src/a.py), [here](#start),\n"
        "[url](https://example.org/a.md), `[code](a.md)`,\n"
        "![Plot](../img/plot.png) <img src='/img/logo.png'>\n\n"
        "```md\n# [Code](a.md)\n\n!!! note\n    Code.\n```\n\n"
        "<!-- prettier-ignore -->\n"
        '!!! warning "Careful"\n    One.\n\n    - Two\n\n'
        "!!! abstract\n    Unknown.\n"
    )
    marker = (
        "<!-- calkit include path=docs/guide/start.md section=start "
        "site-url=https://example.org/docs/ site-dir=docs -->\n"
    )
    new, _ = set_includes(marker + "<!-- /calkit include -->\n", "README.md")
    assert new == (
        marker + "\n"
        "[Same](https://example.org/docs/guide/other#part), "
        "[up](https://example.org/docs), "
        "[index](https://example.org/docs/guide/sub),\n"
        "[root](https://example.org/docs/api), [out](src/a.py), "
        "[here](#start),\n"
        "[url](https://example.org/a.md), `[code](a.md)`,\n"
        "![Plot](https://example.org/docs/img/plot.png) "
        "<img src='https://example.org/docs/img/logo.png'>\n\n"
        "```md\n# [Code](a.md)\n\n!!! note\n    Code.\n```\n\n"
        "<!-- prettier-ignore -->\n"
        "> [!WARNING]\n> **Careful**\n>\n> One.\n>\n> - Two\n\n"
        "!!! abstract\n    Unknown.\n\n"
        "<!-- /calkit include -->\n"
    )
    assert set_includes(new, "README.md") == (new, False)
    # Prettier keeps an alert as it is only with a comment before it
    assert convert_admonitions("Text.\n\n!!! tip\n    A.\n\nB.\n") == (
        "Text.\n\n<!-- prettier-ignore -->\n> [!TIP]\n> A.\n\nB.\n"
    )
    # The site's folder is the file's own by default, or can be the project
    assert link_to_site("[a](b.md) [c](../d.md)", "docs", "docs", "u") == (
        "[a](u/b) [c](../d.md)"
    )
    assert link_to_site("[a](b.md) [c](../d.md)", "docs", ".", "u") == (
        "[a](u/docs/b) [c](u/d)"
    )
    for attrs, match in [
        ("site-url=example.org", "must start with"),
        ("site-dir=docs", "with 'site-url='"),
        ("site-url=https://example.org site-dir=src", "not in 'site-dir'"),
        ("site-url", "needs a value"),
    ]:
        with pytest.raises(MarkdownParseError, match=match):
            set_includes(
                f"<!-- calkit include path=docs/guide/start.md {attrs} -->\n"
                "<!-- /calkit include -->\n",
                "README.md",
            )


def test_fill_keeps_edited_includes(tmp_path, monkeypatch):
    from calkit.markdown import (
        MarkdownParseError,
        fill,
        write_filled,
    )

    def update() -> str:
        text = readme.read_text()
        new_text = fill(text, "README.md")
        if new_text != text:
            write_filled(new_text, "README.md")
        return new_text

    def git(*args: str) -> None:
        subprocess.check_call(["git", *args])

    monkeypatch.chdir(tmp_path)
    readme = tmp_path / "README.md"
    source = tmp_path / "a.md"
    (tmp_path / "r.json").write_text('{"v": 7}')
    value = "<!-- ckvalue r.json v -->{}<!-- /ckvalue -->"
    source.write_text(f"One {value.format(0)}.\n")
    start = "<!-- calkit include path=a.md -->\n"
    end = "<!-- /calkit include -->\n"
    # Text marked as an include for the first time is replaced
    readme.write_text(start + "Old copy.\n" + end)
    assert f"One {value.format(7)}." in update()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "Start")
    # A copy that's as committed, or as last filled in, is only out of date,
    # including on another machine, which has no record of filling it
    source.write_text("Two.\n")
    assert "Two." in update()
    source.write_text("Three.\n")
    assert "Three." in update()
    git("checkout", "-q", "README.md")
    (tmp_path / ".calkit/local/markdown-includes.json").unlink()
    assert "Three." in update()
    # One a formatter wrapped, or whose value changed, isn't edited
    source.write_text(f"A long line of text {value.format(0)}.\n")
    update()
    text = readme.read_text()
    readme.write_text(text.replace("line of", "line\nof").replace("7", "8"))
    source.write_text("Four.\n")
    assert "Four." in update()
    source.write_text("Five.\n\n```sh\nif x\n  y\n```\n")
    # One someone edited is left alone, saying where to edit instead
    text = readme.read_text().replace("Four", "Mine")
    readme.write_text(text)
    with pytest.raises(MarkdownParseError, match="README.md:1.*'a.md' was"):
        update()
    assert readme.read_text() == text
    # Making the same edit there resolves it, as does deleting the text
    source.write_text("Mine.\n")
    assert update() == text
    # Spacing matters in code
    source.write_text("```sh\nif x\n  y\n```\n")
    update()
    text = readme.read_text()
    readme.write_text(text.replace("  y", "y"))
    source.write_text("Six.\n")
    with pytest.raises(MarkdownParseError, match="edited here"):
        update()
    readme.write_text(start + end)
    assert "Six." in update()
    # What a merge left is resolved by filling it
    readme.write_text(text.replace("if x", "<<<<<<< ours"))
    (tmp_path / ".git/MERGE_HEAD").write_text("0" * 40 + "\n")
    assert "Six." in update()


def test_freeze(tmp_path, monkeypatch):
    from calkit.google_docs import get_images, parse
    from calkit.markdown import (
        FrozenFigure,
        MarkdownParseError,
        extract_values,
        freeze,
        get_frozen_figures,
        get_shown_values,
        pdf_inputs,
        set_figures,
        set_values,
        unfreeze,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "r.json").write_text('{"a": 9, "b": 8.25, "c": "new"}')
    then = {
        "r.json": b'{"a": 1, "b": 2.25, "c": "old"}',
        "figures/x.png": b"x then",
        "other/x.png": b"other x then",
        "figures/my plot.png": b"plot then",
    }
    text = (
        "<!-- calkit values path=r.json -->\n\n"
        "Got <!-- calkit value key=a -->1<!-- /calkit value -->, "
        "<!-- ckvalue b format=.1f -->0<!-- /ckvalue -->, and "
        "<!-- ckvalue path=r.json key=c -->old<!-- /ckvalue -->.\n\n"
        "<!-- /calkit values -->\n\n"
        "By <!-- ckrefval liu n -->5<!-- /ckrefval -->.\n\n"
        "![X](../figures/x.png)\n\n"
        "- ![X](../other/x.png) and ![by hand](sketch.png)\n\n"
        "> 1. ![X](../figures/x.png)\n\n"
        "See ![X](../figures/x.png)\n\n"
        '[![X](../figures/x.png "A title")](x.html)\n\n'
        "![X](../figures/x.png)  \n*Figure 1. X.*\n\n"
        "Below:  \n![X](../figures/x.png)\n\n"
        "| ![X](../figures/x.png) | X |\n|---|---|\n\n"
        '  <img src="../figures/my plot.png" width="40">\n\n'
        "`![X](../figures/x.png)`\n\n"
        "```md\n<!-- ckvalue r.json a -->?<!-- /ckvalue -->\n"
        "![X](../figures/x.png)\n```\n"
    )
    ck_info = {
        "references": [
            {
                "path": "r.bib",
                "values": {"liu": {"n": 5}},
            }
        ]
    }
    monkeypatch.setattr(
        "calkit.references.values.get_values_by_key",
        lambda info: {"liu": {"n": 5}} if info else {},
    )
    options = dict(
        rev="967e051",
        read=then.__getitem__,
        is_made=lambda p: p in then,
        ck_info=ck_info,
    )
    frozen = freeze(text, "docs/x.md", **options)
    assert (frozen.n_values, frozen.n_changed_values) == (4, 1)
    assert frozen.n_figures == 9
    # What each was is still there, and what's in code or was made by hand
    # is as it was
    assert frozen.text == (
        "<!-- calkit values path=r.json -->\n\n"
        'Got <!-- calkit value key=a rev="967e051" -->1<!-- /calkit value -->, '
        "<!-- ckvalue b format=.1f rev=967e051 -->2.2<!-- /ckvalue -->, and "
        "<!-- ckvalue path=r.json key=c rev=967e051 -->old<!-- /ckvalue -->.\n\n"
        "<!-- /calkit values -->\n\n"
        "By <!-- ckrefval liu n rev=967e051 -->5<!-- /ckrefval -->.\n\n"
        "<!-- ckfigure figures/x.png rev=967e051 -->\n\n"
        "![X](../.calkit/frozen/967e051/figures/x.png)\n\n"
        "<!-- /ckfigure -->\n\n"
        "- <!-- ckfigure other/x.png rev=967e051 -->\n"
        "  ![X](../.calkit/frozen/967e051/other/x.png)<!-- /ckfigure --> and "
        "![by hand](sketch.png)\n\n"
        "> 1. <!-- ckfigure figures/x.png rev=967e051 -->\n"
        ">    ![X](../.calkit/frozen/967e051/figures/x.png)\n"
        ">    <!-- /ckfigure -->\n\n"
        "See <!-- ckfigure figures/x.png rev=967e051 -->"
        "![X](../.calkit/frozen/967e051/figures/x.png)<!-- /ckfigure -->\n\n"
        "[<!-- ckfigure figures/x.png rev=967e051 -->"
        '![X](../.calkit/frozen/967e051/figures/x.png "A title")<!-- /ckfigure -->]'
        "(x.html)\n\n"
        "<!-- ckfigure figures/x.png rev=967e051 -->\n\n"
        "![X](../.calkit/frozen/967e051/figures/x.png)<!-- /ckfigure -->  \n"
        "*Figure 1. X.*\n\n"
        "Below:<!-- ckfigure figures/x.png rev=967e051 -->  \n"
        "![X](../.calkit/frozen/967e051/figures/x.png)<!-- /ckfigure -->\n\n"
        "| <!-- ckfigure figures/x.png rev=967e051 -->"
        "![X](../.calkit/frozen/967e051/figures/x.png)<!-- /ckfigure --> | X |\n"
        "|---|---|\n\n"
        '  <!-- ckfigure "figures/my plot.png" rev=967e051 -->\n\n'
        '  <img src="../.calkit/frozen/967e051/figures/my plot.png" width="40">\n\n'
        "  <!-- /ckfigure -->\n\n"
        "`![X](../figures/x.png)`\n\n"
        "```md\n<!-- ckvalue r.json a -->?<!-- /ckvalue -->\n"
        "![X](../figures/x.png)\n```\n"
    )
    # The document is otherwise what it was, as Markdown reads it
    folder = "../.calkit/frozen/967e051"
    x = f"{folder}/figures/x.png"
    assert get_images(frozen.text) == [
        x,
        f"{folder}/other/x.png",
        "sketch.png",
        *[x] * 6,
        f"{folder}/figures/my plot.png",
    ]
    assert [(u.kind, len(u.cells)) for u in parse(frozen.text).units] == [
        (u.kind, len(u.cells)) for u in parse(text).units
    ]
    assert get_frozen_figures(frozen.text, "docs/x.md") == {
        f".calkit/frozen/967e051/{path}": FrozenFigure(path, "967e051")
        for path in ["figures/x.png", "other/x.png", "figures/my plot.png"]
    }
    # They no longer follow their files, so nothing updates them, and the
    # document doesn't depend on them
    assert set_values(frozen.text, "docs/x.md") == (frozen.text, False)
    assert [v.rev for v in extract_values(frozen.text, "docs/x.md")] == (
        ["967e051"] * 4
    )
    assert "r.json" not in pdf_inputs(frozen.text, "docs/x.md")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x.md").write_text(frozen.text)
    assert get_shown_values("docs/x.md", "docs/x.md", {}) == []
    # Freezing again, even at another version, changes nothing
    again = freeze(frozen.text, "docs/x.md", **{**options, "rev": "abc1234"})
    assert (again.text, again.n_values, again.n_figures) == (frozen.text, 0, 0)
    # The path of a figure's copy is Calkit's to write, so it follows an edit
    # to where the figure's from or its commit
    assert set_figures(frozen.text, "docs/x.md") == (frozen.text, False)
    edited = frozen.text.replace(
        '"figures/my plot.png" rev=967e051', '"other/a b.png" rev=abc1234'
    )
    edited, changed = set_figures(edited, "docs/x.md")
    assert changed
    assert (
        '<img src="../.calkit/frozen/abc1234/other/a b.png" width="40">'
        in edited
    )
    # Unfreezing puts it all back, other than the value that had changed
    undone, n_values, n_figures = unfreeze(frozen.text, "docs/x.md")
    assert (n_values, n_figures) == (4, 9)
    assert undone == text.replace(".1f -->0<", ".1f -->2.2<")
    assert unfreeze(undone, "docs/x.md") == (undone, 0, 0)
    # A commit that YAML would read as a number has to be quoted
    bad = frozen.text.replace('rev="967e051"', "rev=967e051")
    with pytest.raises(MarkdownParseError, match="needs quotes"):
        extract_values(bad, "docs/x.md")
    # A ref can move, so it isn't a rev
    for rev in ["v1.0", "main"]:
        with pytest.raises(MarkdownParseError, match=f"--ref {rev}'"):
            extract_values(
                f"<!-- ckvalue r.json a rev={rev} -->1<!-- /ckvalue -->",
                "docs/x.md",
            )
        with pytest.raises(MarkdownParseError, match=f"--ref {rev}'"):
            get_frozen_figures(
                f"<!-- ckfigure x.png rev={rev} -->![](y.png)"
                "<!-- /ckfigure -->",
                "docs/x.md",
            )
    # Nor is there a copy to write for one that isn't what it should be
    ckfigure = "Text.\n\n<!-- ckfigure {} -->\n\n{}\n\n<!-- /ckfigure -->\n"
    for args, image, message in [
        (
            "x.png",
            "![](x.png)",
            "x.md:3: .* takes a figure's path and the rev",
        ),
        ("../x.png rev=abc1234", "![](x.png)", "not a path from the project"),
        ("/x.png rev=abc1234", "![](x.png)", "not a path from the project"),
        ("x.png rev=abc1234", "Gone", "needs one image .* not 0"),
        ("x.png rev=abc1234", "![](a.png) ![](b.png)", "not 2"),
        ("x.png rev=abc1234 -->![](a.png)<!-- ckfigure b", "", "not ended"),
    ]:
        with pytest.raises(MarkdownParseError, match=message):
            set_figures(ckfigure.format(args, image), "docs/x.md")
    for lone, message in [
        ("<!-- ckfigure x.png rev=abc1234 -->\n![](x.png)", "not ended"),
        ("![](x.png)<!-- /ckfigure -->", "no 'ckfigure' before it"),
    ]:
        with pytest.raises(MarkdownParseError, match=message):
            set_figures(lone, "docs/x.md")
    # What wasn't there then can't be frozen
    options["is_made"] = lambda p: p.startswith("figures/")
    del then["figures/x.png"]
    with pytest.raises(MarkdownParseError, match="Can't read 'figures/x.png'"):
        freeze(text, "docs/x.md", **options)
