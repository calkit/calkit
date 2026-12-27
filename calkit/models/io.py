"""Models for inputs and outputs."""

import os
import posixpath
import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from calkit.models.base import Model


class InputsFromStageOutputs(Model):
    from_stage_outputs: str = Field(
        description=(
            "Name of a stage whose outputs are inputs to this one, "
            "including those listed in files. One item of an iterated stage "
            "can be named like 'stage@item', as for 'calkit run', and an "
            "iterated stage can name one by its values, like "
            "'stage@{case}', so each of its items takes its own."
        )
    )


class EnvVarInput(Model):
    """An environment variable whose value a stage's results depend on.

    The value is hashed, not stored, into a file the stage depends on, so
    changing it reruns the stage. A short or guessable value could be
    recovered from its hash, so this isn't a way to keep one secret.
    It is read where ``calkit run`` runs, from the project's ``env_vars``,
    the environment or ``.env``, even for a stage that runs on another
    machine.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["env-var"] = Field(description="Always 'env-var'.")
    name: str = Field(description="Name of the environment variable.")


def get_tzinfo(name: str) -> Any:
    """The time zone named, without needing tzdata for UTC, e.g., on Windows."""
    import datetime
    import zoneinfo

    if name.upper() == "UTC":
        return datetime.timezone.utc
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"unknown time zone '{name}'") from e


# Unit names a period can be written with, e.g., '1d', '2 hours', or 'daily'
_PERIOD_UNITS = {
    "minute": ["m", "min", "mins", "minute", "minutes"],
    "hour": ["h", "hr", "hrs", "hour", "hours", "hourly"],
    "day": ["d", "day", "days", "daily"],
    "week": ["w", "wk", "wks", "week", "weeks", "weekly"],
    "half-month": ["half-month", "half-months", "semimonthly"],
    "month": ["mo", "mon", "mos", "month", "months", "monthly"],
    "quarter": ["q", "qtr", "qtrs", "quarter", "quarters", "quarterly"],
    "year": ["y", "yr", "yrs", "year", "years", "yearly", "annually"],
}


def parse_period(value: str) -> tuple[int, str]:
    """Parse a period like '1 day', '1d', or 'daily' into a count and unit.

    As with pandas' timedeltas, 'm' is a minute, so a month is 'mo'.
    """
    import re

    m = re.fullmatch(r"\s*(\d+)?\s*([A-Za-z]+(?:-[A-Za-z]+)?)\s*", value)
    if m is not None:
        count = int(m.group(1) or 1)
        word = m.group(2).lower()
        adjective = word.endswith("ly")
        for unit, names in _PERIOD_UNITS.items():
            if word in names and count > 0 and not (adjective and m.group(1)):
                return count, unit
    raise ValueError(
        f"can't read period '{value}'; use, e.g., '1 day', '6h', or 'weekly'"
    )


# How many months each period counted in months spans
_MONTHS_PER_UNIT = {"month": 1, "quarter": 3, "year": 12}

# The day of the month a month's second half starts on, as in pandas
_HALF_MONTH_DAY = 15


def get_now(timezone: str) -> Any:
    """The time now in a time zone, or the time ``CALKIT_NOW`` names."""
    import datetime

    tz = get_tzinfo(timezone)
    override = os.environ.get("CALKIT_NOW")
    if not override:
        return datetime.datetime.now(tz)
    # Python 3.10 can't read a trailing 'Z' for UTC
    if override.endswith(("Z", "z")):
        override = override[:-1] + "+00:00"
    now = datetime.datetime.fromisoformat(override)
    now = now.replace(tzinfo=tz) if now.tzinfo is None else now
    return now.astimezone(tz)


def floor_period(when: Any, count: int, unit: str) -> Any:
    """The start of the period a time falls in, as a wall time without a
    time zone.

    Periods are counted in the time's own zone, so a day starts at midnight
    there, and multiples are counted from the start of 1970 (or for weeks,
    its first Monday), so every machine agrees where one starts.
    """
    import datetime

    wall = when.replace(tzinfo=None)
    if unit == "half-month":
        halves = (wall.year - 1970) * 24 + (wall.month - 1) * 2
        halves += wall.day >= _HALF_MONTH_DAY
        halves -= halves % count
        return datetime.datetime(
            1970 + halves // 24,
            halves % 24 // 2 + 1,
            _HALF_MONTH_DAY if halves % 2 else 1,
        )
    if unit in _MONTHS_PER_UNIT:
        months = (wall.year - 1970) * 12 + wall.month - 1
        months -= months % (count * _MONTHS_PER_UNIT[unit])
        return datetime.datetime(1970 + months // 12, months % 12 + 1, 1)
    step = _period_timedelta(count, unit)
    # The first Monday of 1970, so weeks start on Mondays
    epoch = datetime.datetime(1970, 1, 5 if unit == "week" else 1)
    return epoch + (wall - epoch) // step * step


def next_period(start: Any, count: int, unit: str) -> Any:
    """The start of the period after the one starting at ``start``."""
    import datetime

    if unit == "half-month":
        halves = start.year * 24 + (start.month - 1) * 2
        halves += start.day >= _HALF_MONTH_DAY
        halves += count
        return datetime.datetime(
            halves // 24,
            halves % 24 // 2 + 1,
            _HALF_MONTH_DAY if halves % 2 else 1,
        )
    if unit in _MONTHS_PER_UNIT:
        months = start.year * 12 + start.month - 1
        months += count * _MONTHS_PER_UNIT[unit]
        return datetime.datetime(months // 12, months % 12 + 1, 1)
    return start + _period_timedelta(count, unit)


def _period_timedelta(count: int, unit: str) -> Any:
    import datetime

    return (
        count
        * {
            "minute": datetime.timedelta(minutes=1),
            "hour": datetime.timedelta(hours=1),
            "day": datetime.timedelta(days=1),
            "week": datetime.timedelta(weeks=1),
        }[unit]
    )


def format_period(start: Any, unit: str) -> str:
    """Name a period by its start, e.g., '2026-10-20', '2026-W43', '2026-10',
    '2026Q4', or '2026'.
    """
    if unit == "year":
        return f"{start.year:04d}"
    if unit == "quarter":
        return f"{start.year:04d}Q{(start.month - 1) // 3 + 1}"
    if unit == "month":
        return f"{start.year:04d}-{start.month:02d}"
    formats = {
        "minute": "%Y-%m-%dT%H:%M",
        "hour": "%Y-%m-%dT%H:%M",
        "day": "%Y-%m-%d",
        "half-month": "%Y-%m-%d",
        "week": "%G-W%V",
    }
    return str(start.strftime(formats[unit]))


class ScheduleInput(Model):
    """A schedule a stage runs on, e.g., once a day.

    Every compile writes the current period, e.g., today's date, to a file
    the stage depends on, so the stage reruns once each period and is
    skipped until the next one starts. The stage can read the file to learn
    which period it's running for, e.g.,
    ``.calkit/local/current-periods/1-day-utc.txt`` holds ``2026-10-20`` on
    that day. A period of more than one unit, e.g., '3 days', is counted
    from the start of 1970 (or for weeks, its first Monday), so every machine
    agrees where one starts, and is written as its first unit, e.g., the day
    it starts. Set ``CALKIT_NOW`` to an ISO 8601 time to compile as if it
    were then, e.g., to redo a past day.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["schedule"] = Field(description="Always 'schedule'.")
    period: str = Field(
        description="How often the stage runs, i.e., once per this period, "
        "e.g., '1 day', '1d', '6 hours', '2w', or 'monthly'. Units are "
        "minutes, hours, days, weeks (starting on Monday), half-months "
        "(starting on the 1st and 15th), months, quarters, and years; 'm' "
        "is a minute and 'mo' a month."
    )
    timezone: str = Field(
        default="UTC",
        description="Time zone periods start in, e.g., 'America/New_York'.",
    )

    @field_validator("period")
    @classmethod
    def _readable_period(cls, value: str) -> str:
        parse_period(value)
        return value

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        get_tzinfo(value)
        return value

    @property
    def period_file_path(self) -> str:
        """Where the current period is written, relative to the project."""
        count, unit = parse_period(self.period)
        tz = self.timezone.replace("/", "_")
        name = f"{count}-{unit}-{tz}.txt".lower()
        return "/".join([".calkit", "local", "current-periods", name])

    def get_current_period(self) -> str:
        """The start of the current period, e.g., '2026-10-20' for a day."""
        count, unit = parse_period(self.period)
        now = get_now(self.timezone)
        return format_period(floor_period(now, count, unit), unit)

    def write_period_file(self, wdir: str | None = None) -> str:
        """Write the current period, if it changed, and return the path."""
        from calkit.core import ensure_local_dir, write_if_changed

        ensure_local_dir(wdir=wdir)
        fpath = os.path.join(wdir or ".", self.period_file_path)
        write_if_changed(fpath, self.get_current_period() + "\n")
        return self.period_file_path


class FilePartInput(Model):
    """Part of a file a stage depends on, rather than all of it.

    In a YAML, JSON, or TOML file, it's the value under a key, compared by
    what it means rather than as text, so comments, formatting, and changes
    elsewhere in the file don't rerun the stage. With no ``key``, it's all of
    the file, still ignoring comments and formatting, which works for a
    Python file too. In any text file, it can be a range of lines, compared
    as text. A Python function, class, or variable is a ``python-object``
    input instead, and lines marked in the file, which can move, are a
    ``fragment`` one.

    If another stage makes the file, this stage depends on all of it, since
    it has to run after that one.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["file-part"] = Field(description="Always 'file-part'.")
    path: str = Field(
        description="Path to the file: YAML, JSON, or TOML for a key or all "
        "of it, Python for all of it, or any text file for lines. An "
        "iterated stage can name one for each item, e.g., 'cases/{case}.yaml'."
    )
    key: str | list[str] | None = Field(
        default=None,
        description="What the stage uses from the file: a key, with nested "
        "ones joined by dots, e.g., 'turbine.tilt'. Can be a list, and can "
        "use an iterated stage's values. Defaults to all of the file.",
    )
    lines: int | str | list[int | str] | None = Field(
        default=None,
        description="Instead of a key, the lines the stage uses, counting "
        "from 1, e.g., '12-40', or a list of them. Lines added above them "
        "change the part, so update this when they move.",
    )

    @model_validator(mode="after")
    def _readable(self) -> "FilePartInput":
        from calkit.file_parts import (
            CALKIT_YAML,
            DATA_SUFFIXES,
            PYTHON_SUFFIX,
            WHOLE_FILE,
            get_lines_key,
        )

        name = self.path.lower()
        templated = name.endswith("}")
        if self.lines is not None:
            if self.key is not None:
                raise ValueError("a file part has a key or lines, not both")
            if posixpath.basename(name) == CALKIT_YAML:
                raise ValueError(f"name a key of {CALKIT_YAML}, not lines")
            ranges = (
                self.lines if isinstance(self.lines, list) else [self.lines]
            )
            if not ranges:
                raise ValueError("a file part's lines can't be empty")
            for r in ranges:
                get_lines_key(r)
            return self
        if name.endswith(PYTHON_SUFFIX) and self.key is not None:
            raise ValueError(
                "use a 'python-object' input, with 'name', for part of a "
                "Python file"
            )
        suffixes = (*DATA_SUFFIXES, PYTHON_SUFFIX)
        if not name.endswith(suffixes) and not templated:
            raise ValueError(
                f"can't take a key of {self.path}; only "
                f"{', '.join(DATA_SUFFIXES)} files have them, and any text "
                "file's lines can be used instead"
            )
        if not self.keys or not all(self.keys):
            raise ValueError("a file part's key can't be empty")
        # Those are for all of a file and lines
        if any(
            k.startswith(WHOLE_FILE) and k != WHOLE_FILE for k in self.keys
        ):
            raise ValueError(
                f"a file part's key can't start with '{WHOLE_FILE}'"
            )
        return self

    @property
    def keys(self) -> list[str]:
        """The sections of the file to depend on, as the parts name them."""
        from calkit.file_parts import WHOLE_FILE, get_lines_key

        if self.lines is not None:
            ranges = (
                self.lines if isinstance(self.lines, list) else [self.lines]
            )
            return [get_lines_key(r) for r in ranges]
        if self.key is None:
            return [WHOLE_FILE]
        return self.key if isinstance(self.key, list) else [self.key]


class PythonObjectInput(Model):
    """A function, class, or variable in a Python file that a stage depends
    on, rather than all of the file.

    It's compared by what it means rather than as text, so comments,
    docstrings, formatting, and the rest of the file can change without
    rerunning the stage. It includes whatever it uses from the same file, and
    everything that runs when the file is imported. Imports are compared as
    written, so a module of the project's own that it imports needs to be an
    input too.

    If another stage makes the file, this stage depends on all of it, since
    it has to run after that one.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["python-object"] = Field(
        description="Always 'python-object'."
    )
    path: str = Field(
        description="Path to the Python file. An iterated stage can name one "
        "for each item, e.g., 'models/{model}.py'."
    )
    name: str | list[str] = Field(
        description="The name of the function, class, or variable, e.g., "
        "'load_config'. Can be a list, and can use an iterated stage's "
        "values."
    )

    @model_validator(mode="after")
    def _readable(self) -> "PythonObjectInput":
        from calkit.file_parts import PYTHON_SUFFIX

        name = self.path.lower()
        if not name.endswith(PYTHON_SUFFIX) and not name.endswith("}"):
            raise ValueError(f"{self.path} isn't a Python file")
        if not self.keys:
            raise ValueError("a Python object's name can't be empty")
        for key in self.keys:
            # One filled in from an iterated stage's values is checked then
            if not re.sub(r"\{[\w.]+\}", "x", key).isidentifier():
                raise ValueError(f"'{key}' isn't a Python name")
        return self

    @property
    def keys(self) -> list[str]:
        """The sections of the file to depend on, as the parts name them."""
        return self.name if isinstance(self.name, list) else [self.name]


class FragmentInput(Model):
    """Lines marked as a fragment of a text file, which a stage depends on
    rather than all of the file.

    The markers are comments in the file's own language, each on a line of
    its own, e.g., ``# calkit fragment name=fit`` before the lines and
    ``# /calkit fragment`` after them, so the fragment follows the lines as
    the rest of the file changes. In LaTeX, a ``ckfragment`` environment can
    mark them instead. It's compared as text.

    If another stage makes the file, this stage depends on all of it, since
    it has to run after that one.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["fragment"] = Field(description="Always 'fragment'.")
    path: str = Field(
        description="Path to the text file. An iterated stage can name one "
        "for each item, e.g., 'models/{model}.m'."
    )
    name: str | list[str] = Field(
        description="The fragment's name, as marked in the file, e.g., "
        "'fit'. Can be a list, and can use an iterated stage's values."
    )

    @model_validator(mode="after")
    def _named(self) -> "FragmentInput":
        if not self.name or not all(self.keys):
            raise ValueError("a fragment's name can't be empty")
        return self

    @property
    def keys(self) -> list[str]:
        """The sections of the file to depend on, as the parts name them."""
        from calkit.file_parts import FRAGMENT

        names = self.name if isinstance(self.name, list) else [self.name]
        return [FRAGMENT + name if name else "" for name in names]


class MarkdownIncludeInput(Model):
    """What one Markdown file includes from another, which the stage that
    fills it in depends on: what a Markdown stage compiles to, rather than a
    kind to write.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["markdown-include"]
    path: str
    # As the include names it, e.g., 'section=install', or '*' for all
    part: str

    @property
    def keys(self) -> list[str]:
        """The sections of the file to depend on, as the parts name them."""
        from calkit.file_parts import get_include_section

        return [get_include_section(self.path, self.part)]


# Inputs that are parts of files
PART_INPUTS = (
    FilePartInput,
    PythonObjectInput,
    FragmentInput,
    MarkdownIncludeInput,
)


class PathInput(Model):
    """An input written as an object carrying a path.

    Prefer a plain path string. This exists so a stage keeps working when an
    output is copied verbatim into another stage's ``inputs``, which is how
    entries like ``{path: ..., storage: ...}`` show up in the wild. Only
    ``path`` is used: an input is a dependency wherever it happens to be
    stored, so the other keys are carried along and ignored.

    Extra keys are allowed deliberately, both to tolerate whatever came along
    with a copied output and to leave room for object inputs that aren't
    paths at all, e.g., a database table. They are kept rather than dropped,
    since a stage rewritten back to calkit.yaml (see
    ``Pipeline.convert_sbatch_stages``) would otherwise silently lose them.
    """

    model_config = ConfigDict(extra="allow")
    path: str = Field(description="Path to the input file or directory.")

    @model_validator(mode="before")
    @classmethod
    def _not_env_var(cls, data: Any) -> Any:
        # A malformed input of another kind would otherwise be read as a path
        if isinstance(data, dict) and data.get("kind") in (
            "env-var",
            "file-part",
            "python-object",
            "fragment",
            "markdown-include",
            "list-file",
        ):
            raise ValueError(f"a '{data['kind']}' input is not a path")
        return data


class ListFile(Model):
    """A file listing more of a stage's inputs or outputs, e.g., ones only
    the code knows.

    A JSON or YAML file holds a list, each entry written as it would be in
    the stage, and a ``.txt`` file holds a path per line. An iterated
    stage can name a file for each item, so its items can read and make
    different files.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["list-file"] = Field(description="Always 'list-file'.")
    path: str = Field(
        description="Path to the file, a JSON or YAML list, or a '.txt' file "
        "with a path per line. An iterated stage can name one for each item, "
        "e.g., 'analysis/{case}/inputs.json'."
    )


class Input(Model):
    kind: Literal["path", "database-table"]


class DatabaseTableInput(Input):
    kind: Literal["database-table"]
    database_uri: str
    database_name: str | None = None
    table_name: str


class PathOutput(Model):
    path: str = Field(description="Path to the output file or directory.")
    storage: Literal["git", "dvc", "dvc-zip"] | None = Field(
        default="dvc",
        description="Where to store this output. Use null to leave it "
        "untracked.",
    )
    delete_before_run: bool = Field(
        default=True,
        description="Delete this output before the stage runs.",
    )
    ignore: list[str] | None = Field(
        default=None,
        description="Files to leave out of this output directory (neither "
        "stored nor hashed), as .gitignore patterns relative to it.",
    )
    # Do not allow extra keys
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def check_ignore_storage(self) -> "PathOutput":
        if self.ignore and self.storage not in ("git", "dvc"):
            raise ValueError(
                "'ignore' only applies to outputs stored with Git or DVC"
            )
        return self

    def get_ignore_patterns(self, wdir: str | None = None) -> list[str]:
        """Get ``ignore`` as patterns for the .gitignore or .dvcignore in the
        directory that ``wdir``, the stage's, is relative to.

        An iterated stage's ``{arg}`` matches any one directory.
        """
        import re

        out_path = os.path.normpath(os.path.join(wdir or "", self.path))
        out_path = out_path.replace(os.sep, "/").strip("/")
        # Glob characters in the path match only themselves
        out_path = re.sub(r"([*?\[\\])", r"\\\1", out_path)
        out_path = re.sub(r"\{[^/]*?\}", "*", out_path)
        patterns = []
        for pattern in self.ignore or []:
            negate = pattern.startswith("!")
            pattern = pattern.removeprefix("!")
            if pattern.startswith("/") or "/" in pattern.rstrip("/"):
                # Relative to the output
                pattern = f"/{out_path}/{pattern.lstrip('/')}"
            else:
                # At any depth in it
                pattern = f"/{out_path}/**/{pattern}"
            patterns.append(("!" if negate else "") + pattern)
        return patterns


class SlideOutput(PathOutput):
    """A file exported from slides, and which ones it shows."""

    slide: int | list[int] | None = Field(
        default=None,
        description="The slide it shows, numbered from 1 and counting hidden "
        "ones, or a list for a PDF of several; every slide if not given, "
        "which only a PDF can show.",
    )


class GoogleSlideOutput(PathOutput):
    """A file exported from a Google Slides presentation, and which slide it
    shows, if only one.
    """

    # Named as Google names it, e.g., in a URL's '#slide=id.<ID>'
    slide: str | None = Field(
        default=None,
        description="ID of the slide it shows, cropped to what's drawn on "
        "it, which is the end of the slide's URL after 'slide=id.'; every "
        "slide if not given.",
    )


class DatabaseTableOutput(Model):
    kind: Literal["database-table"]
    uri: str
    database_name: str | None = None
    table_name: str
