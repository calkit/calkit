"""Core functionality for working with templates."""

from __future__ import annotations

import os
import re
import shutil
from typing import Literal

from pydantic import BaseModel, model_validator

from calkit.templates.latex import GITIGNORE as LATEX_GITIGNORE

# The hub a template lives on when it isn't shipped inside this package.
# A project template is a real project someone can open, fork, and read,
# which is a thing a hub has and a Python package doesn't.
CALKIT_HUB_URL = "https://calkit.io"
# Calkit's own repo, whose examples are templates too
CALKIT_REPO_URL = "https://github.com/calkit/calkit"


class Template(BaseModel):
    """Model for a template.

    Defines what kind of template it is, its name, and if/how we should allow
    for replacing strings in the template in the process of copying it to a
    project, e.g., if it's a LaTeX template and we want to automatically
    set the title.

    Attributes
    ----------
    kind : string
        What kind of template is this.
    name : string
        Kebab-case name of the template.
    loc : string
        Location of the template. If not provided, will be inferred from the
        kind and name.
    files: list of strings
        Files to copy. If not specified, will copy all in the directory.
    gitignore : string
        Content to put into the ``.gitignore`` file.
    title : string
        Human-readable name, for picking the template from a list.
    description : string
        What the template is for, a sentence at most.
    document_kinds : list of strings
        The kinds of document it starts, named as publications' and
        presentations' kinds are, e.g., ``slides``, or a publication of any
        kind if not given.
    """

    kind: str
    name: str
    loc: str | None = None  # Can be local (auto-detected by path) or URL
    files: list[str] | None = None  # Which filenames should be copied
    gitignore: str | None = None
    title: str | None = None
    description: str | None = None
    document_kinds: list[str] | None = None

    def get_document_kinds(self) -> list[str]:
        """The kinds of document it starts, which are publications' unless
        it says otherwise.
        """
        from typing import get_args

        from calkit.models.core import PublicationKind

        if self.document_kinds is not None:
            return list(self.document_kinds)
        return list(get_args(PublicationKind))

    @property
    def ref(self) -> str:
        """How a caller asks for this template by name.

        Namespaced, since names only have to be unique within a kind.
        """
        return f"{self.kind}/{self.name}"


class LatexTemplate(Template):
    """Model for a LaTeX template.

    Attributes
    ----------
    target : string
        The document to build, relative to the template's folder.
    packages : list of strings
        TeX Live packages its class needs that building it may not detect,
        e.g., ones the class loads by a name that isn't the package's.
    """

    kind: Literal["latex"] = "latex"
    target: str = "paper.tex"
    gitignore: str = LATEX_GITIGNORE
    packages: list[str] = []


class TypstTemplate(Template):
    """Model for a Typst template, usually a starter for one on Typst
    Universe, which Typst downloads when it compiles.

    Attributes
    ----------
    target : string
        The document to compile, relative to the template's folder.
    """

    kind: Literal["typst"] = "typst"
    target: str = "paper.typ"


class ProjectTemplate(Template):
    """A whole project to start from.

    Unlike a LaTeX template, which is a handful of files shipped in this
    package, a project template is a project on a hub: it has a pipeline
    that runs, outputs in storage, and a history. It is identified by where
    it lives, so a different hub can offer its own.
    """

    kind: Literal["project"] = "project"
    owner: str = "calkit"
    hub_url: str = CALKIT_HUB_URL
    # Where the repo itself is, so starting from a known template doesn't
    # need a hub to be reachable, or logged into, to find out.
    git_repo_url: str = ""
    # Its folder in the repo, for one kept among others, e.g., an example
    # in Calkit's own repo
    subdir: str | None = None

    @model_validator(mode="after")
    def set_locations(self) -> ProjectTemplate:
        if self.loc is None:
            self.loc = f"{self.hub_url}/{self.owner}/{self.name}"
        if not self.git_repo_url:
            self.git_repo_url = f"https://github.com/{self.owner}/{self.name}"
        return self

    @property
    def ref(self) -> str:
        """``owner/name``, which is how a hub names one of its projects."""
        return f"{self.owner}/{self.name}"


# A registry of available templates, keyed by their kind and subkeyed by their
# name
TEMPLATES: dict[str, dict[str, Template]] = {
    "latex": {
        "article": LatexTemplate(
            name="article",
            title="Article (generic)",
            description="A plain article, for a journal without its own class.",
        ),
        "ieee-conference": LatexTemplate(
            name="ieee-conference",
            title="IEEE conference paper",
            description="Two-column paper in the IEEEtran conference format.",
        ),
        "jfm": LatexTemplate(
            name="jfm",
            title="Journal of Fluid Mechanics",
            description="Article in the JFM class.",
        ),
        "pnas": LatexTemplate(
            name="pnas",
            title="PNAS",
            description="Article in the PNAS class.",
            packages=["babel-english", "helvetic", "ragged2e", "dvips"],
        ),
        "report": LatexTemplate(
            name="report",
            title="Report or thesis (chapters)",
            description="A longer document organized into chapters.",
        ),
        "beamer": LatexTemplate(
            name="beamer",
            title="Beamer slides",
            description="Slides in Beamer's default theme.",
            target="slides.tex",
            document_kinds=["slides"],
            packages=["beamer", "pgf", "translator"],
        ),
        "beamerposter": LatexTemplate(
            name="beamerposter",
            title="Beamer poster",
            description="A0 poster in two columns, with beamerposter.",
            target="poster.tex",
            document_kinds=["poster"],
            packages=[
                "beamer",
                "beamerposter",
                "pgf",
                "translator",
                "type1cm",
            ],
        ),
    },
    "typst": {
        "ieee": TypstTemplate(
            name="ieee",
            title="IEEE paper",
            description="Two-column IEEE paper, from charged-ieee.",
        ),
        "arxiv": TypstTemplate(
            name="arxiv",
            title="Preprint (arXiv style)",
            description="Single-column preprint, from arkheion.",
        ),
        "slides": TypstTemplate(
            name="slides",
            title="Slides",
            description="16:9 slides, a page for each top-level heading.",
            target="slides.typ",
            document_kinds=["slides"],
        ),
        "poster": TypstTemplate(
            name="poster",
            title="Poster",
            description="A0 poster in two columns.",
            target="poster.typ",
            document_kinds=["poster"],
        ),
    },
    # Project templates
    "project": {
        "example-basic": ProjectTemplate(
            name="example-basic",
            title="Basic example",
            description="uv environment, Python analysis, LaTeX paper.",
        ),
        "example-quarto": ProjectTemplate(
            name="example-quarto",
            title="Quarto example",
            description="Julia simulation, Python notebook, Quarto report.",
            git_repo_url=CALKIT_REPO_URL,
            subdir="examples/quarto",
        ),
        "example-myst": ProjectTemplate(
            name="example-myst",
            title="MyST example",
            description="Python analysis, MyST site with figure and values.",
            git_repo_url=CALKIT_REPO_URL,
            subdir="examples/myst",
        ),
        "example-markdown": ProjectTemplate(
            name="example-markdown",
            title="Runnable README example",
            description="Pipeline and environments in README code blocks.",
            git_repo_url=CALKIT_REPO_URL,
            subdir="examples/markdown",
        ),
        "example-analytics": ProjectTemplate(
            name="example-analytics",
            title="Analytics example",
            description="Notebook analysis, figures and tables.",
        ),
        "example-r": ProjectTemplate(
            name="example-r",
            title="R example",
            description="renv environment, R analysis, figures.",
        ),
        "example-julia": ProjectTemplate(
            name="example-julia",
            title="Julia example",
            description="Julia environment, script and notebook, LaTeX paper.",
        ),
        "example-matlab": ProjectTemplate(
            name="example-matlab",
            title="MATLAB example",
            description="MATLAB environment, scripts, LaTeX paper.",
        ),
    },
}


def get_template(name: str) -> Template:
    """Get a template by its ref, e.g. 'latex/article', 'calkit/example-r'.

    Refs are namespaced, but not all by kind: a project template is named
    by its owner on a hub. Matching the whole ref covers both.
    """
    template = find_template(name)
    if template is not None:
        return template
    template_type, _, template_name = name.partition("/")
    if template_type in TEMPLATES:
        raise ValueError(f"Unknown template name '{template_name}'")
    raise ValueError(f"Unknown template '{name}'")


def find_template(ref: str, kind: str | None = None) -> Template | None:
    """The known template *ref* names, or None if nothing is registered.

    Matched on ``ref`` rather than ``name``, so 'latex/article' and
    'calkit/example-r' each find the one they mean.
    """
    for template in get_templates(kind=kind):
        if template.ref == ref:
            return template
    return None


def find_project_template(ref: str) -> ProjectTemplate | None:
    """The known project template *ref* names, if there is one.

    Separate from ``find_template`` so callers get back something that
    actually has ``git_repo_url`` and ``hub_url``, rather than the base
    type and a cast.
    """
    template = find_template(ref, kind="project")
    return template if isinstance(template, ProjectTemplate) else None


def get_templates(kind: str | None = None) -> list[Template]:
    """Every known template, or only those of one kind.

    In the order they should be offered, since the registry is written in
    that order and nothing downstream knows better.
    """
    if kind is not None:
        if kind not in TEMPLATES:
            raise ValueError(f"Unknown template kind '{kind}'")
        kinds = [kind]
    else:
        kinds = list(TEMPLATES)
    return [template for k in kinds for template in TEMPLATES[k].values()]


def use_template(name: str, dest_dir: str, **kwargs):
    """Copy template files into ``dest_dir``.

    The destination directory must be empty if it exists.
    """
    template = get_template(name)
    if template.loc is None:
        loc = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            template.kind,
            template.name,
        )
    else:
        loc = template.loc
    if loc.startswith("http://") or loc.startswith("https://"):
        # A project template is a project on a hub, so starting from one is
        # the hub's job (it forks the repo and copies the outputs); there
        # are no files here to copy.
        raise NotImplementedError(
            f"Template '{name}' lives at {loc} and can't be copied from here"
        )
    files = template.files
    if files is None:
        files = os.listdir(loc)
    if (
        isinstance(template, (LatexTemplate, TypstTemplate))
        and template.target not in files
    ):
        files.append(template.target)
    if os.path.exists(dest_dir):
        if os.path.isfile(dest_dir):
            raise ValueError("Destination directory already exists as a file")
        if os.listdir(dest_dir):
            raise ValueError("Destination directory must be empty")
    else:
        os.makedirs(dest_dir)
    # Copy files into destination
    for fname in files:
        fpath = os.path.join(loc, fname)
        shutil.copy(src=fpath, dst=dest_dir)
    # Write gitignore if applicable
    if template.gitignore is not None:
        with open(
            os.path.join(dest_dir, ".gitignore"), "w", encoding="utf-8"
        ) as f:
            f.write(template.gitignore)
    # If there's a title in kwargs and we're using a LaTeX template,
    # replace that line
    if isinstance(template, LatexTemplate) and "title" in kwargs:
        with open(
            os.path.join(dest_dir, template.target), encoding="utf-8"
        ) as f:
            lines = f.readlines()
        txt = ""
        for line in lines:
            if line.strip().startswith(r"\title{"):
                line = r"\title{" + kwargs["title"] + "}\n"
            txt += line
        with open(
            os.path.join(dest_dir, template.target), "w", encoding="utf-8"
        ) as f:
            f.write(txt)
    # A Typst template's title is its first ``title:`` argument
    if isinstance(template, TypstTemplate) and "title" in kwargs:
        import json

        fpath = os.path.join(dest_dir, template.target)
        with open(fpath, encoding="utf-8") as f:
            txt = f.read()
        # A JSON string is a valid Typst string
        title = json.dumps(
            " ".join(kwargs["title"].split()), ensure_ascii=False
        )
        txt = re.sub(
            r"^(\s*title: ).*,$",
            lambda m: f"{m.group(1)}{title},",
            txt,
            count=1,
            flags=re.MULTILINE,
        )
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(txt)
