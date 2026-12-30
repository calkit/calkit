# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "plotly>=7.3.0",
# ]
# ///
"""Plot Calkit's adoption over time, as Plotly figures for its project page.

Each figure is drawn from tables other stages keep, never from the clock or
the network, so it only changes when they do: a month counts as in progress
when its table stops before the month does.

Writes figures/hub-usage.json, figures/github-engagement.json,
figures/dependents.json, and figures/pypi-downloads.json.
"""

# Plotly ships no type stubs
# mypy: disable-error-code="import-untyped,no-any-unimported"
import argparse
import calendar
import csv
import datetime
import os

import plotly.graph_objects as go
from plotly.subplots import make_subplots

parser = argparse.ArgumentParser()
# Owners whose repos aren't other people's, on top of the repos the table
# marks as mostly the maintainer's work or as examples and tests
parser.add_argument("--exclude-dependent-owner", action="append", default=[])
# Month of Calkit's first release, where the dependents figure starts; a repo
# created earlier got its calkit.yaml at some later time that isn't known
parser.add_argument("--first-release-month", required=True)
args = parser.parse_args()
# Text and lines are a gray that reads on a light or dark page, since the
# backgrounds are clear and a figure can't tell which it's shown on
INK = "#7f7f7f"
GRID = "rgba(127, 127, 127, 0.25)"
# Hues of which any pair among the first three, or among the last three,
# tells apart for color blind readers, on both kinds of page, so a panel
# draws from one of those sets
BLUE, ORANGE, AQUA, YELLOW, MAGENTA, VIOLET = (
    "#338ced",
    "#e76624",
    "#00a888",
    "#d28e05",
    "#e24d8b",
    "#9887ef",
)
IN_PROGRESS_OPACITY = 0.45


def get_rows(path: str) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def get_date_text(date: datetime.date) -> str:
    return f"{date:%b} {date.day}, {date.year}"


def get_month_end(month: str) -> datetime.date:
    year, month_number = map(int, month.split("-"))
    return datetime.date(
        year, month_number, calendar.monthrange(year, month_number)[1]
    )


def get_figure(
    title: str, subtitle: str, panel_titles: list[str]
) -> go.Figure:
    """Make a figure of panels stacked on one time axis, each titled above
    its top left corner, styled like the others.
    """
    fig = make_subplots(
        rows=len(panel_titles),
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.24,
    )
    fig.update_layout(
        template=go.layout.Template(),
        title={
            "text": title,
            "subtitle": {"text": subtitle},
            "x": 0,
            "xref": "paper",
        },
        font={
            "family": 'system-ui, -apple-system, "Segoe UI", sans-serif',
            "size": 13,
            "color": INK,
        },
        paper_bgcolor="rgba(0, 0, 0, 0)",
        plot_bgcolor="rgba(0, 0, 0, 0)",
        height=230 + 220 * len(panel_titles),
        margin={"t": 110, "r": 60, "b": 50, "l": 50},
        barmode="stack",
        bargap=0.35,
        barcornerradius=3,
        hovermode="x unified",
        # Its own colors, since it would otherwise take the clear background
        hoverlabel={
            "bgcolor": "#ffffff",
            "bordercolor": "#c2c2c2",
            "font": {"color": "#191919"},
        },
        showlegend=False,
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, ticks="")
    fig.update_yaxes(
        gridcolor=GRID,
        zerolinecolor=GRID,
        rangemode="tozero",
        tickformat=",d",
        ticks="",
    )
    # Level text, not a turned axis title, which two short panels run together
    for n, panel_title in enumerate(panel_titles, start=1):
        fig.add_annotation(
            text=panel_title,
            xref="paper",
            yref="paper",
            x=0,
            y=fig.get_subplot(n, 1).yaxis.domain[1],
            xanchor="left",
            yanchor="bottom",
            yshift=6,
            showarrow=False,
        )
    return fig


def add_legend(fig: go.Figure, row: int) -> None:
    """Put a legend just under a panel, for its traces only, where it wraps
    downward on a narrow page, not up into the title.
    """
    name = "legend" if row == 1 else f"legend{row}"
    bottom = fig.get_subplot(row, 1).yaxis.domain[0]
    # Under the last panel it goes below the date labels, with room to spare
    # for a page that draws the figure shorter
    n_pixels_below = 6
    if bottom == 0:
        n_pixels_below = 48
        fig.update_layout(margin_b=110, height=fig.layout.height + 60)
    plot_height = fig.layout.height - fig.layout.margin.t - fig.layout.margin.b
    fig.update_traces(legend=name, showlegend=True, row=row, col=1)
    fig.update_layout(
        {
            "showlegend": True,
            name: {
                "orientation": "h",
                "x": 0,
                "y": bottom - n_pixels_below / plot_height,
                "yanchor": "top",
                "traceorder": "normal",
            },
        }
    )


def add_end_label(fig: go.Figure, x: str, y: float, row: int) -> None:
    """Label a line's last point with its value."""
    fig.add_annotation(
        x=x,
        y=y,
        text=f"{y:,}",
        showarrow=False,
        xanchor="left",
        xshift=8,
        row=row,
        col=1,
    )


def get_month_traces(
    months: list[str],
    throughs: list[datetime.date],
    series: list[tuple[str, str, list[int]]],
    details: dict[str, list[str]] | None = None,
) -> list[go.Bar]:
    """Make a bar trace of monthly counts for each series, given as name,
    color, and values, with months in progress drawn faded and saying in
    their hover text how far they go, after any details given for a series
    by its name.
    """
    in_progress = [
        through < get_month_end(month)
        for month, through in zip(months, throughs)
    ]
    notes = [
        f" (through {get_date_text(through)})" if partial else ""
        for through, partial in zip(throughs, in_progress)
    ]
    return [
        go.Bar(
            name=name,
            showlegend=False,
            x=[f"{month}-01" for month in months],
            y=values,
            xperiod="M1",
            xperiodalignment="middle",
            marker={
                "color": color,
                "opacity": [
                    IN_PROGRESS_OPACITY if partial else 1
                    for partial in in_progress
                ],
            },
            customdata=[
                detail + note
                for detail, note in zip(
                    (details or {}).get(name, [""] * len(months)), notes
                )
            ],
            hovertemplate="%{y:,}%{customdata}",
        )
        for name, color, values in series
    ]


def set_month_axis(fig: go.Figure, months: list[str]) -> None:
    """Fit the time axis to the months given, labeling them under the middle
    of their bars as often as fits, and keep the bars thin when they're few.
    """
    fig.update_xaxes(
        range=[
            f"{months[0]}-01",
            (
                get_month_end(months[-1]) + datetime.timedelta(days=1)
            ).isoformat(),
        ],
        tick0="2000-01-15",
        dtick=next(
            f"M{step}"
            for step in (1, 3, 6, 12, 24, 60, 120)
            if len(months) <= 12 * step
        ),
        tickformat="%b %Y",
        hoverformat="%b %Y",
    )
    fig.update_layout(bargap=max(0.35, 1 - len(months) / 20))


def write_figure(fig: go.Figure, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # The same bytes on Windows, so the stage isn't stale there
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(fig.to_json() + "\n")


# Accounts, projects, and people active on the hub and CLI, a point a day
history = {
    day["date"]: day for day in get_rows("results/traction-history.csv")
}
first_date, last_date = (
    datetime.date.fromisoformat(date) for date in (min(history), max(history))
)
# Every day in the table's span, so one that wasn't recorded leaves a gap
dates = [
    (first_date + datetime.timedelta(days=n)).isoformat()
    for n in range((last_date - first_date).days + 1)
]
fig = get_figure(
    "Calkit Hub accounts, projects, and active people",
    f"A point for each day recorded, through {get_date_text(last_date)}",
    ["Total on calkit.io", "Active people, last 30 days"],
)
for row, column, name, color in [
    (1, "hub_users", "Accounts", BLUE),
    (1, "hub_projects", "Projects", ORANGE),
    (1, "hub_projects_worked_on", "Projects worked on", AQUA),
    (2, "hub_monthly_active_users", "All visitors", YELLOW),
    (2, "hub_monthly_active_signed_in_users", "Signed in", MAGENTA),
    (2, "cli_monthly_active_users", "CLI users sharing usage", VIOLET),
]:
    values = [
        int(history[date][column])
        if history.get(date, {}).get(column)
        else None
        for date in dates
    ]
    points = [(date, y) for date, y in zip(dates, values) if y is not None]
    # One with nothing recorded yet, e.g., CLI use, is left out
    if not points:
        continue
    fig.add_trace(
        go.Scatter(
            name=name,
            showlegend=False,
            x=dates,
            y=values,
            mode="lines+markers",
            line={"color": color, "width": 2},
            marker={"size": 5},
            hovertemplate="%{y:,}",
        ),
        row=row,
        col=1,
    )
    add_end_label(fig, *points[-1], row=row)
# One line of labels, since the subtitle has the year
fig.update_xaxes(tickformat="%b %-d", hoverformat="%b %-d, %Y")
add_legend(fig, row=1)
add_legend(fig, row=2)
write_figure(fig, "figures/hub-usage.json")
# What other people did on GitHub each month, and how many of them there were
engagement = get_rows("data/growth/github-engagement.csv")
months = [month["month"] for month in engagement]
throughs = [
    datetime.date.fromisoformat(month["through"]) for month in engagement
]
fig = get_figure(
    "Other people's engagement with Calkit on GitHub",
    "Excludes lead maintainer and bots; through"
    f" {get_date_text(throughs[-1])}",
    ["Events per month", "Active accounts per month"],
)


def get_counts(column: str) -> list[int]:
    return [int(month[column]) for month in engagement]


# Three kinds, which is as many hues as tell apart in any pairing, with what
# makes each up told on hover
traces = get_month_traces(
    months,
    throughs,
    [
        ("Comments", BLUE, get_counts("comments")),
        (
            "Issues and pull requests opened",
            ORANGE,
            [
                n_issues + n_pull_requests
                for n_issues, n_pull_requests in zip(
                    get_counts("issues_opened"),
                    get_counts("pull_requests_opened"),
                )
            ],
        ),
        (
            "Stars and forks",
            AQUA,
            [
                n_stars + n_forks
                for n_stars, n_forks in zip(
                    get_counts("stars"), get_counts("forks")
                )
            ],
        ),
        ("Active accounts", VIOLET, get_counts("active_accounts")),
    ],
    details={
        "Issues and pull requests opened": [
            f": {month['issues_opened']} issues,"
            f" {month['pull_requests_opened']} pull requests"
            for month in engagement
        ],
        "Stars and forks": [
            f": {month['stars']} stars, {month['forks']} forks"
            for month in engagement
        ],
    },
)
fig.add_traces(traces[:-1], rows=1, cols=1)
fig.add_trace(traces[-1], row=2, col=1)
set_month_axis(fig, months)
add_legend(fig, row=1)
write_figure(fig, "figures/github-engagement.json")
# Other people's public repos with a calkit.yaml, by the month each was made;
# the table already leaves out a fork of a repo it lists, and marks those
# the maintainer contributed most to, and examples and tests
projects = get_rows("data/calkit-projects/projects.csv")
excluded_owners = {owner.lower() for owner in args.exclude_dependent_owner}
created_dates = [
    project["created"]
    for project in projects
    if "github.com" in project["url"]
    and project["calkit_yaml_ref"]
    and project["owner"].lower() not in excluded_owners
    and project["is_pete"] != "True"
    and project["is_example_or_test"] != "True"
]
# The table doesn't say when it was made, but the latest push in it, to any
# of its repos, isn't long before
last_date = datetime.date.fromisoformat(
    max(project["last_pushed"] for project in projects)
)
months = []
year, month_number = map(int, args.first_release_month.split("-"))
while (year, month_number) <= (last_date.year, last_date.month):
    months.append(f"{year}-{month_number:02d}")
    year, month_number = year + month_number // 12, month_number % 12 + 1
throughs = [min(last_date, get_month_end(month)) for month in months]
n_new = [
    sum(created[:7] == month for created in created_dates) for month in months
]
n_before = sum(created[:7] < months[0] for created in created_dates)
n_total = [n_before + sum(n_new[: n + 1]) for n in range(len(months))]
fig = get_figure(
    "Other people's public repos with a calkit.yaml",
    f"By repo creation date, through {get_date_text(last_date)}",
    ["Total repos", "New repos per month"],
)
fig.add_trace(
    go.Scatter(
        name="Total repos",
        showlegend=False,
        x=[f"{month}-01" for month in months],
        y=n_total,
        xperiod="M1",
        xperiodalignment="middle",
        mode="lines+markers",
        line={"color": BLUE, "width": 2},
        marker={"size": 5},
        hovertemplate="%{y:,}",
    ),
    row=1,
    col=1,
)
add_end_label(fig, f"{months[-1]}-15", n_total[-1], row=1)
if n_before:
    fig.add_annotation(
        x=f"{months[0]}-15",
        y=n_before,
        text=f"{n_before} created before first release",
        showarrow=False,
        xanchor="left",
        yshift=-14,
        row=1,
        col=1,
    )
fig.add_trace(
    get_month_traces(months, throughs, [("New repos", BLUE, n_new)])[0],
    row=2,
    col=1,
)
# Whole numbers only, which a short axis would otherwise split
fig.update_yaxes(dtick=1 if max(n_new) <= 5 else None, row=2, col=1)
set_month_axis(fig, months)
write_figure(fig, "figures/dependents.json")
# Downloads from PyPI each month, a month being whole when the table of days
# starts on or before its first and ends on or after its last
days = get_rows("data/growth/pypi-downloads.csv")
first_date, last_date = (
    datetime.date.fromisoformat(days[n]["date"]) for n in (0, -1)
)
downloads: dict[str, int] = {}
for day in days:
    downloads[day["date"][:7]] = downloads.get(day["date"][:7], 0) + int(
        day["downloads"]
    )
# A first month that the table starts partway through is left out, since
# drawing it faded would say it's still in progress
months = [
    month
    for month in sorted(downloads)
    if datetime.date.fromisoformat(f"{month}-01") >= first_date
]
fig = get_figure(
    "calkit-python downloads from PyPI",
    "Includes automated installs, not mirrors; through"
    f" {get_date_text(last_date)}",
    ["Downloads per month"],
)
fig.add_traces(
    get_month_traces(
        months,
        [min(last_date, get_month_end(month)) for month in months],
        [("Downloads", BLUE, [downloads[month] for month in months])],
    )
)
set_month_axis(fig, months)
write_figure(fig, "figures/pypi-downloads.json")
