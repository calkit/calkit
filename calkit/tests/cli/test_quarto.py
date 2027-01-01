"""Tests for ``calkit.cli.quarto``."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import calkit


@pytest.mark.skipif(sys.platform == "win32", reason="Uses a shell script")
def test_render(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def render(*args: str, cwd: str = ".") -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "calkit", "quarto", "render", *args],
            capture_output=True,
            text=True,
            cwd=cwd,
        )

    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"name": "test"}, f)
    (tmp_path / "results.json").write_text(json.dumps({"rms": 0.123456}))
    (tmp_path / "report.qmd").write_text(
        "RMS is {{< ckvalue results.json rms .3f >}}.\n"
    )
    # A stand-in for Quarto installed on this machine, which records how it
    # was called
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    quarto = bin_dir / "quarto"
    quarto.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/called.txt\n')
    quarto.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    # The environment has to be named
    res = render("report.qmd")
    assert res.returncode != 0
    assert "Name the environment" in res.stdout + res.stderr
    assert "_system" in res.stdout + res.stderr
    assert not (tmp_path / "called.txt").exists()
    # In '_system', the machine's is used
    res = render("-e", "_system", "report.qmd")
    assert res.returncode == 0, res.stdout + res.stderr
    (tmp_path / "called.txt").unlink()
    # Declared by the project, the document's values are checked, the
    # extension that shows them is written, and then it's rendered with
    # what's passed
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"name": "test", "requirements": ["quarto"]}, f)
    res = render(
        "-e", "_system", "report.qmd", "--to", "pdf", "--", "--execute"
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert (tmp_path / "called.txt").read_text().split() == [
        "render",
        "report.qmd",
        "--to",
        "pdf",
        "--execute",
    ]
    assert (tmp_path / "_extensions" / "calkit" / "calkit.lua").is_file()
    assert not (tmp_path / "_calkit").exists()
    # A mistake fails before rendering, naming where it is
    (tmp_path / "called.txt").unlink()
    (tmp_path / "report.qmd").write_text(
        "\nRMS is {{< ckvalue results.json nope >}}.\n"
    )
    res = render("-e", "_system", "report.qmd")
    assert res.returncode != 0
    assert "has no key 'nope'" in res.stdout + res.stderr
    assert "report.qmd:2" in res.stdout + res.stderr
    assert not (tmp_path / "called.txt").exists()
    # From a stage's working directory, the project is found above it and
    # values are checked from there, with the extension written in the
    # document's Quarto project
    (tmp_path / "pub").mkdir()
    (tmp_path / "pub" / "_quarto.yml").write_text(
        "project:\n  type: default\n"
    )
    (tmp_path / "pub" / "pages").mkdir()
    (tmp_path / "pub" / "pages" / "index.qmd").write_text(
        "{{< ckvalue results.json rms .1f >}}\n"
    )
    res = render("-e", "_system", "index.qmd", cwd="pub/pages")
    assert res.returncode == 0, res.stdout + res.stderr
    assert (tmp_path / "pub/_extensions/calkit/calkit.lua").is_file()
    # Written too where comments are all that needs the filter listed
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "a.qmd").write_text(
        "---\nfilters:\n  - at: pre-ast\n    path: calkit\n---\n\nHi.\n"
    )
    res = render("-e", "_system", "a.qmd", cwd="notes")
    assert res.returncode == 0, res.stdout + res.stderr
    assert (tmp_path / "notes/_extensions/calkit/calkit.lua").is_file()
    # And in an environment, which is defined relative to the project, with
    # Quarto from the environment
    (tmp_path / "called.txt").unlink()
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "name": "test",
                "environments": {
                    "py": {
                        "kind": "venv",
                        "path": "requirements.txt",
                        "prefix": ".venv",
                    }
                },
            },
            f,
        )
    (tmp_path / "requirements.txt").write_text("")
    subprocess.check_call([sys.executable, "-m", "venv", ".venv"])
    # The machine's isn't, unless allowed, e.g., by a stage requiring it
    res = render("-e", "py", "--no-check", "index.qmd", cwd="pub/pages")
    assert res.returncode != 0
    assert "'quarto' isn't in environment 'py'" in res.stdout + res.stderr
    assert not (tmp_path / "called.txt").exists()
    res = render(
        "-e",
        "py",
        "--no-check",
        "--allow-machine-quarto",
        "index.qmd",
        cwd="pub/pages",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    (tmp_path / "called.txt").unlink()
    env_quarto = tmp_path / ".venv" / "bin" / "quarto"
    env_quarto.write_text(quarto.read_text())
    env_quarto.chmod(0o755)
    res = render("-e", "py", "--no-check", "index.qmd", cwd="pub/pages")
    assert res.returncode == 0, res.stdout + res.stderr
    assert (tmp_path / "called.txt").read_text().split() == [
        "render",
        "index.qmd",
    ]


def test_render_from_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from calkit.cli.main.core import app

    monkeypatch.chdir(tmp_path)
    calkit.save_calkit_info(
        {
            "name": "test",
            "pipeline": {
                "stages": {
                    "pub": {
                        "kind": "quarto",
                        "environment": "_system",
                        "wdir": "pub",
                        "target_path": "index.qmd",
                        "to": "html",
                        "args": ["--execute"],
                        # So Quarto needn't be installed here
                        "requirements": ["quarto"],
                    },
                }
            },
        }
    )
    os.makedirs("pub")
    Path("pub/index.qmd").write_text("Hi\n")
    Path("other.qmd").write_text("Hi\n")
    calls: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        subprocess,
        "check_call",
        lambda cmd, **kwargs: calls.append((cmd[1:], os.getcwd())),
    )
    # Without -e or --to, renders as its stage from its working directory,
    # from wherever it's run
    for cwd, cmd_args in [
        (".", ["quarto", "render", "pub/index.qmd"]),
        ("pub", ["quarto", "render", "index.qmd", "--", "--no-cache"]),
    ]:
        monkeypatch.chdir(tmp_path / cwd)
        calls.clear()
        result = CliRunner().invoke(app, cmd_args)
        assert result.exit_code == 0, result.output
        cmd, ran_in = calls[0]
        assert cmd == ["render", "index.qmd", "--to", "html", "--execute"] + (
            ["--no-cache"] if "--no-cache" in cmd_args else []
        )
        assert os.path.samefile(ran_in, tmp_path / "pub")
        assert os.path.samefile(os.getcwd(), tmp_path / cwd)
    # Explicit -e overrides the stage, and documents without a stage still
    # require -e
    monkeypatch.chdir(tmp_path)
    calls.clear()
    result = CliRunner().invoke(
        app,
        [
            "quarto",
            "render",
            "pub/index.qmd",
            "-e",
            "_system",
            "--allow-machine-quarto",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls[0][0] == ["render", "pub/index.qmd"]
    for args, expected in [
        (["other.qmd"], "Name the environment"),
        ([str(tmp_path.parent / "x.qmd")], "isn't in a Calkit project"),
    ]:
        result = CliRunner().invoke(app, ["quarto", "render", *args])
        assert result.exit_code != 0, args
        assert expected in result.output, (args, result.output)


def test_comments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    def ck(*args: str) -> str:
        return subprocess.run(
            [sys.executable, "-m", "calkit", *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "name": "test",
                "pipeline": {
                    "stages": {
                        "doc": {
                            "kind": "quarto",
                            "target_path": "doc.qmd",
                            "environment": "_system",
                        }
                    }
                },
            },
            f,
        )
    Path("doc.qmd").write_text(
        "---\ntitle: T\n---\n\nThe wake recovers quickly,\nwithin 3D.\n\n"
        "{{< include part.qmd >}}\n"
    )
    Path("part.qmd").write_text("Included [>> old note] text.\n")
    # Started after its highlight
    added = json.loads(
        ck(
            "new",
            "comment",
            "doc.qmd",
            "-l",
            "5",
            "-m",
            "How quickly?",
            "--highlight",
            "recovers quickly",
            "--author",
            "A B",
            "--email",
            "a@b.org",
            "--json",
        )
    )
    id = added["id"]
    assert id.startswith("c-") and added["highlight"]["text"] == (
        "recovers quickly"
    )
    # With Calkit's filter listed, so Quarto 1 doesn't render it as text
    doc_lines = Path("doc.qmd").read_text().split("\n")
    assert doc_lines[:6] == [
        "---",
        "filters:",
        "  - at: pre-ast",
        "    path: calkit",
        "title: T",
        "---",
    ]
    assert doc_lines[7].startswith(
        f'The wake [!! recovers quickly][>> How quickly?]{{#{id} author="A B"'
    )
    assert added["line"] == 8
    # Found by ID alone among the project's documents
    assert (
        ck("update", "comment", "--id", id, "-r", "Fast.", "--author", "C")
        == id
    )
    assert ck("update", "comment", "doc.qmd", "--id", id, "--resolve") == id
    listed = json.loads(ck("list", "comments", "--json"))
    assert [
        (c["path"], c["resolved"], len(c["messages"])) for c in listed
    ] == [
        ("doc.qmd", True, 2),
        ("part.qmd", False, 1),
    ]
    assert json.loads(ck("list", "comments", "--unresolved", "--json"))[0][
        "path"
    ] == ("part.qmd")
    assert json.loads(ck("list", "comments", "doc.qmd", "--json"))[0][
        "messages"
    ][1] == {
        "author": "C",
        "email": None,
        "date": listed[0]["messages"][1]["date"],
        "text": "Fast.",
    }
    # A thread without an ID gets one when edited by its line, and deleting
    # keeps the text it highlighted
    new_id = ck("update", "comment", "part.qmd", "-l", "1", "--reopen")
    assert new_id.startswith("c-") and new_id in Path("part.qmd").read_text()
    ck("delete", "comment", "--id", id)
    ck("delete", "comment", "part.qmd", "--id", new_id)
    assert Path("doc.qmd").read_text().split("\n")[7] == (
        "The wake recovers quickly,"
    )
    assert Path("part.qmd").read_text() == "Included text.\n"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "calkit",
            "update",
            "comment",
            "doc.qmd",
            "-l",
            "1",
            "--resolve",
        ],
        capture_output=True,
        text=True,
    )
    assert (
        result.returncode != 0
        and "No comment thread" in result.stderr + result.stdout
    )
