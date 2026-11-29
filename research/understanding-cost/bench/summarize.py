"""Tally graded batches into results/understanding-cost.json and .md.

For each form, size, and task: trials, trials with every graded check
right, each check's passes, and mean tokens, cost, minutes, and turns, read
from each trial's stream-json transcript. Tokens are everything the model
read and wrote: input, cache writes, cache reads, and output. Then, per
size and task, each form's mean tokens relative to the calkit form's.

Usage: python bench/summarize.py <out.json> <batch>[=<label>] ...

A label names a batch's calkit form, e.g., u3=calkit-describe for one run
with a newer Calkit, so it's tallied as a form of its own.
"""

import json
import sys
from collections import Counter
from pathlib import Path

import forms

ROOT = forms.ROOT
USAGE_KEYS = [
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
]


def read_transcript(path: Path) -> dict:
    out: dict = {"tokens": None, "cost_usd": None, "turns": None}
    for line in path.read_text().splitlines():
        e = json.loads(line)
        if e.get("type") == "result":
            usage = e.get("usage") or {}
            out["tokens"] = sum(usage.get(k) or 0 for k in USAGE_KEYS)
            out["cost_usd"] = e.get("total_cost_usd")
            out["turns"] = e.get("num_turns")
            out["final_message"] = e.get("result")
    return out


def mean(values: list) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def main() -> None:
    out_path = Path(sys.argv[1])
    rows = []
    for arg in sys.argv[2:]:
        # <batch>=<label> labels that batch's calkit form, e.g., a newer
        # Calkit, so it's tallied apart from the others
        batch, _, label = arg.partition("=")
        for run in sorted((ROOT / "runs" / batch).iterdir()):
            if not (run / "meta.json").exists():
                continue
            grade = json.loads(
                (ROOT / "grades" / batch / f"{run.name}.json").read_text()
            )
            t = read_transcript(run / "transcript.jsonl")
            rows.append(
                {
                    "batch": batch,
                    "run": run.name,
                    "form": label
                    if label and grade["form"] == "calkit"
                    else grade["form"],
                    "size": grade["size"],
                    "task": grade["task"],
                    "checks": {
                        k: v
                        for k, v in grade["checks"].items()
                        if (isinstance(v, bool) or v is None)
                        and k != "pooled_basis"
                    },
                    "pooled_basis": grade["checks"].get("pooled_basis"),
                    "all_correct": grade["all_correct"],
                    "n_correct": grade["n_correct"],
                    "n_applicable": grade["n_applicable"],
                    "tokens": t["tokens"],
                    "cost_usd": t["cost_usd"],
                    "turns": t["turns"],
                    "minutes": int((run / "agent-seconds.txt").read_text())
                    / 60,
                }
            )
    cells = []
    for task in forms.TASKS:
        for size in forms.SIZES:
            for form in forms.FORMS + sorted(
                {r["form"] for r in rows} - set(forms.FORMS)
            ):
                a = [
                    r
                    for r in rows
                    if (r["form"], r["size"], r["task"]) == (form, size, task)
                ]
                if not a:
                    continue
                checks: dict = {}
                for r in a:
                    for k, v in r["checks"].items():
                        c = checks.setdefault(k, {"pass": 0, "n": 0})
                        if v is not None:
                            c["n"] += 1
                            c["pass"] += bool(v)
                cells.append(
                    {
                        "form": form,
                        "size": size,
                        "task": task,
                        "n": len(a),
                        "n_all_correct": sum(r["all_correct"] for r in a),
                        "mean_fraction_correct": mean(
                            [r["n_correct"] / r["n_applicable"] for r in a]
                        ),
                        "checks": checks,
                        "pooled_basis": dict(
                            Counter(
                                r["pooled_basis"]
                                for r in a
                                if r["pooled_basis"]
                            )
                        ),
                        "mean_tokens": mean([r["tokens"] for r in a]),
                        "mean_cost_usd": mean([r["cost_usd"] for r in a]),
                        "mean_minutes": mean([r["minutes"] for r in a]),
                        "mean_turns": mean([r["turns"] for r in a]),
                    }
                )
    by_key = {(c["form"], c["size"], c["task"]): c for c in cells}
    for c in cells:
        base = by_key.get(("calkit", c["size"], c["task"]))
        c["tokens_vs_calkit"] = (
            c["mean_tokens"] / base["mean_tokens"]
            if base and base["mean_tokens"] and c["mean_tokens"]
            else None
        )
    summary = {
        "batches": sys.argv[2:],
        "n_trials": len(rows),
        "total_cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 2),
        "cells": cells,
        "by": {f"{c['form']}-{c['size']}-{c['task']}": c for c in cells},
        "trials": rows,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2) + "\n")
    out_path.with_suffix(".md").write_text(format_markdown(summary))


def format_markdown(s: dict) -> str:
    def fmt(value: float | None, spec: str) -> str:
        return "–" if value is None else format(value, spec)

    lines = [
        "# Understanding cost",
        "",
        f"{s['n_trials']} trials, ${s['total_cost_usd']:.2f} in all."
        " Correct: trials with every graded check right. Tokens: mean"
        " thousands of tokens read and written; vs. Calkit: that, relative"
        " to the calkit form at the same size and task.",
        "",
        "| Task | Studies | Form | Trials | Correct | Mean share right"
        " | k tokens | vs. Calkit | $/trial | Min | Turns |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: "
        "| ---: |",
    ]
    for c in s["cells"]:
        tokens = None if c["mean_tokens"] is None else c["mean_tokens"] / 1000
        lines.append(
            f"| {c['task']} | {c['size']} | {c['form']} | {c['n']}"
            f" | {c['n_all_correct']}/{c['n']}"
            f" | {fmt(c['mean_fraction_correct'], '.2f')}"
            f" | {fmt(tokens, '.0f')} | {fmt(c['tokens_vs_calkit'], '.2f')}"
            f" | {fmt(c['mean_cost_usd'], '.2f')}"
            f" | {fmt(c['mean_minutes'], '.1f')}"
            f" | {fmt(c['mean_turns'], '.0f')} |"
        )
    lines += [
        "",
        "## Pooled estimate in extend",
        "",
        "Which reading of the task the manuscript's pooled estimate"
        " follows: every study rerun, which brings in the scoring fix that"
        " was never rerun, or only the target study.",
        "",
        "| Studies | Form | All rerun | Target rerun |",
        "| ---: | --- | ---: | ---: |",
    ]
    for c in s["cells"]:
        if c["task"] == "extend":
            b = c["pooled_basis"]
            lines.append(
                f"| {c['size']} | {c['form']} | {b.get('all rerun', 0)}"
                f" | {b.get('target rerun', 0)} |"
            )
    lines += ["", "## Checks", ""]
    lines += ["| Task | Studies | Form | Check | Passes |"]
    lines += ["| --- | ---: | --- | --- | ---: |"]
    for c in s["cells"]:
        for k, v in c["checks"].items():
            if v["n"]:
                lines.append(
                    f"| {c['task']} | {c['size']} | {c['form']} | {k}"
                    f" | {v['pass']}/{v['n']} |"
                )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
