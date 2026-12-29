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
# Owners whose repos aren't other people's use of Calkit
parser.add_argument("--exclude-dependent-owner", action="append", default=[])
# Month of Calkit's first release, where the dependents figure starts; a repo
# created earlier got its calkit.yaml at some later time that isn't known
parser.add_argument("--first-release-month", required=True)
args = parser.parse_args()
# Text and lines are a gray that reads on a light or dark page, since the
# backgrounds are clear and a figure can't tell which it's shown on
INK = "#7f7f7f"
GRID = "rgba(127, 127, 127, 0.25)"
# Hues that tell apart for color blind readers and on both kinds of page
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


def get_figure(title: str, subtitle: str, y_titles: list[str]) -> go.Figure:
    """Make a figure of panels stacked on one time axis, each with a title
    on its own y-axis, styled like the others.
    """
    fig = make_subplots(
        rows=len(y_titles), cols=1, shared_xaxes=True, vertical_spacing=0.14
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
        height=260 + 200 * len(y_titles),
        margin={"t": 110, "r": 60, "b": 50, "l": 70},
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
    for n, y_title in enumerate(y_titles, start=1):
        fig.update_yaxes(title_text=y_title, row=n, col=1)
    return fig


def add_legend(fig: go.Figure, row: int) -> None:
    """Put a legend just above a panel, for its traces only."""
    name = "legend" if row == 1 else f"legend{row}"
    fig.update_traces(legend=name, showlegend=True, row=row, col=1)
    fig.update_layout(
        {
            "showlegend": True,
            name: {
                "orientation": "h",
                "x": 0,
                "y": fig.get_subplot(row, 1).yaxis.domain[1],
                "yanchor": "bottom",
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
) -> list[go.Bar]:
    """Make a bar trace of monthly counts for each series, given as name,
    color, and values, with months in progress drawn lighter and saying
    in their hover text how far they go.
    """
    in_progress = [
        through < get_month_end(month)
        for month, through in zip(months, throughs)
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
                f" (through {get_date_text(through)})" if partial else ""
                for through, partial in zip(throughs, in_progress)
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
    with open(path, "w", encoding="utf-8") as f:
        f.write(fig.to_json() + "\n")


# Accounts, projects, and people active on the hub and CLI, a point a day
history = get_rows("results/traction-history.csv")
last_date = datetime.date.fromisoformat(history[-1]["date"])
fig = get_figure(
    "Calkit Hub accounts and projects, and people active",
    f"A point for each day recorded, through {get_date_text(last_date)}",
    ["Total on calkit.io", "People active in last 30 days"],
)
for row, column, name, color in [
    (1, "hub_users", "Accounts", BLUE),
    (1, "hub_projects", "Projects", ORANGE),
    (1, "hub_projects_worked_on", "Projects worked on", AQUA),
    (2, "hub_monthly_active_users", "On the hub, signed in or not", YELLOW),
    (
        2,
        "hub_monthly_active_signed_in_users",
        "On the hub, signed in",
        MAGENTA,
    ),
    (
        2,
        "cli_monthly_active_users",
        "Running the CLI and sharing usage",
        VIOLET,
    ),
]:
    points = [
        (day["date"], int(day[column])) for day in history if day.get(column)
    ]
    # One with nothing recorded yet, e.g., CLI use, is left out
    if not points:
        continue
    fig.add_trace(
        go.Scatter(
            name=name,
            showlegend=False,
            x=[day["date"] for day in history],
            # A day that wasn't recorded leaves a gap in the line
            y=[
                int(day[column]) if day.get(column) else None
                for day in history
            ],
            mode="lines+markers",
            line={"color": color, "width": 2},
            marker={"size": 5},
            hovertemplate="%{y:,}",
        ),
        row=row,
        col=1,
    )
    add_end_label(fig, *points[-1], row=row)
fig.update_xaxes(hoverformat="%b %-d, %Y")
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
    "Not counting maintainers or bots; lighter bar: month in progress,"
    f" through {get_date_text(throughs[-1])}",
    ["Events per month", "Accounts active per month"],
)
traces = get_month_traces(
    months,
    throughs,
    [
        (name, color, [int(month[column]) for month in engagement])
        for column, name, color in [
            ("stars", "Stars", BLUE),
            ("forks", "Forks", ORANGE),
            ("issues_opened", "Issues opened", AQUA),
            ("pull_requests_opened", "Pull requests opened", YELLOW),
            ("comments", "Comments", MAGENTA),
            ("active_accounts", "Accounts", VIOLET),
        ]
    ],
)
# Merged ones were opened earlier, so they're told on hover, not stacked
traces[3].customdata = [
    f", {month['pull_requests_merged']} merged{note}"
    for month, note in zip(engagement, traces[3].customdata)
]
fig.add_traces(traces[:-1], rows=1, cols=1)
fig.add_trace(traces[-1], row=2, col=1)
set_month_axis(fig, months)
add_legend(fig, row=1)
write_figure(fig, "figures/github-engagement.json")
# Other people's public repos with a calkit.yaml, by the month each was made;
# the table already leaves out a fork of a repo it lists
projects = get_rows("data/calkit-projects/projects.csv")
excluded_owners = {owner.lower() for owner in args.exclude_dependent_owner}
created_dates = [
    project["created"]
    for project in projects
    if "github.com" in project["url"]
    and project["calkit_yaml_ref"]
    and project["owner"].lower() not in excluded_owners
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
    "Other people's repos using Calkit",
    "By when each repo was created; lighter bar: month in progress,"
    f" through {get_date_text(last_date)}",
    ["Repos in all", "New repos per month"],
)
fig.add_trace(
    go.Scatter(
        name="Repos in all",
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
        text=f"{n_before} created before Calkit's first release",
        showarrow=False,
        xanchor="left",
        yshift=16,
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
# drawing it lighter would say it's still in progress
months = [
    month
    for month in sorted(downloads)
    if datetime.date.fromisoformat(f"{month}-01") >= first_date
]
fig = get_figure(
    "Calkit downloads from PyPI",
    "Not counting mirrors; lighter bar: month in progress,"
    f" through {get_date_text(last_date)}",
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
