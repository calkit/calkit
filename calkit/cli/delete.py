"""CLI for deleting objects."""

from __future__ import annotations

import os

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import AliasGroup, raise_error
from calkit.core import ryaml

delete_app = typer.Typer(cls=AliasGroup, no_args_is_help=True)


@delete_app.command(name="question")
def delete_question(
    index: int = typer.Argument(
        ...,
        help="1-based index of the question to remove (see `calkit list questions`).",
    ),
):
    """Remove a question by its 1-based index."""
    ck_info = calkit.load_calkit_info()
    questions = ck_info.get("questions", []) or []
    if index < 1 or index > len(questions):
        raise_error(
            f"Invalid question index {index}; "
            f"there are {len(questions)} question(s)."
        )
    removed = questions.pop(index - 1)
    ck_info["questions"] = questions
    with open("calkit.yaml", "w") as f:
        ryaml.dump(ck_info, f)
    typer.echo(f"Removed question: {removed}")


@delete_app.command(name="release")
def delete_release(
    name: Annotated[str, typer.Argument(help="Release name.")],
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit changes to Git repo."),
    ] = False,
) -> None:
    """Delete a draft release, from its archival service too."""
    import calkit.git
    import calkit.releases

    try:
        paths = calkit.releases.remove_draft(name)
    except Exception as e:
        raise_error(str(e))
    if not no_commit:
        repo = calkit.git.get_repo()
        # A deleted folder only matches if something in it was committed
        paths = [
            p for p in paths if os.path.exists(p) or repo.git.ls_files("--", p)
        ]
        repo.git.add(["-A", "--", *paths])
        if repo.git.diff(["--cached", "--name-only", "--", *paths]):
            repo.git.commit(["-m", f"Delete release {name}", "--", *paths])
    typer.echo(f"Deleted release '{name}'")


@delete_app.command(name="comment")
def delete_comment(
    path: Annotated[
        str | None,
        typer.Argument(help="File the thread is in, if not found by --id."),
    ] = None,
    id: Annotated[
        str | None,
        typer.Option(
            "--id",
            help="ID of the thread, which finds it in any of the project's documents.",
        ),
    ] = None,
    line: Annotated[
        int | None,
        typer.Option("--line", "-l", help="Number of any line in the thread."),
    ] = None,
) -> None:
    """Delete a review comment thread and its replies, or for a PDF, the
    numbered comment in its review file with this --id."""
    from calkit.cli.latex import edit_comment
    from calkit.cli.quarto import edit_comment as edit_quarto_comment
    from calkit.cli.quarto import find_comment_file

    if path is not None and path.lower().endswith(".pdf"):
        import os
        import pathlib

        import calkit.reviews

        review = calkit.reviews.review_path(path, calkit.load_calkit_info())
        if review is None or not os.path.isfile(review):
            raise_error(f"{path} has no review file")
        if id is None or not id.isdigit():
            raise_error("A PDF's comments are deleted by number, with --id")
        lines = pathlib.Path(review).read_text(encoding="utf-8").split("\n")
        try:
            lines = calkit.reviews.delete(lines, int(id))
        except ValueError as e:
            raise_error(str(e))
        calkit.write_text(review, "\n".join(lines))
        return
    qmd_path = find_comment_file(path, id)
    if qmd_path is not None:
        edit_quarto_comment(qmd_path, id, line, delete=True)
        return
    edit_comment(path, id, line, None)
