"""Run a batch of agent trials and archive each into runs/<batch>/<run>/.

Reads batches/<batch>.csv (form, size, task, rep, model), unpacks the
templates and snapshots Calkit at the given commit into a scratch folder
outside the repo, so agents can't read the reference answers, and runs each
trial there as its own headless Claude Code session in a fresh copy of its
template, the way the agent reliability benchmark does: only project
settings, auto permission mode, and, for the calkit form only, the agent
plugin from the snapshot. Every form but calkit gets a venv with the
packages that benchmark pins. Grading is separate (bench/grade.py).

Each run's archive has prompt.txt, meta.json, transcript.jsonl (stream-json),
agent-stderr.txt, agent-seconds.txt, and project.tgz, the project as the
agent left it, without environments or local caches.

Usage: python bench/run_trials.py <batch> --templates FILE --calkit-rev REV
    [--jobs N]
"""

import argparse
import csv
import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import forms

ROOT = forms.ROOT
FILES = [
    "prompt.txt",
    "env.sh",
    "meta.json",
    "transcript.jsonl",
    "agent-stderr.txt",
    "agent-seconds.txt",
]


def main() -> None:
    import new_run
    import run_batch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch")
    parser.add_argument("--templates", type=Path, required=True)
    parser.add_argument("--calkit-rev", required=True)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()

    def run_trial(row: dict) -> str:
        form, size, task = row["form"], int(row["size"]), row["task"]
        name = f"{form}-{size}__{task}__{row['rep']}"
        run = scratch / "runs" / name
        run.mkdir(parents=True)
        project = run / "project"
        template = scratch / "templates" / forms.get_template_name(form, size)
        shutil.copytree(template, project, symlinks=True)
        venv = run / "venv"
        if form != "calkit":
            new_run.create_venv(venv)
        study = forms.build_project.get_target_study(size)
        fields = {"project": project, "venv": venv, "study": study}
        preamble = (ROOT / "preambles" / f"{form}.txt").read_text().strip()
        prompt = (ROOT / "tasks" / f"{task}.txt").read_text().strip()
        (run / "prompt.txt").write_text(
            preamble.format(**fields) + "\n\n" + prompt.format(**fields) + "\n"
        )
        lines = ["unset VIRTUAL_ENV CONDA_PREFIX PYTHONPATH"]
        if form == "calkit":
            lines.append(f'export PATH="{Path(calkit).parent}:$PATH"')
        else:
            lines.append(f'export PATH="{venv}/bin:$PATH"')
        lines.append(f'export MPLCONFIGDIR="{run}/agent-state/mpl"')
        identity = forms.arms.get_git_identity_env(forms.arms.AGENT)
        for key, value in identity.items():
            lines.append(f'export {key}="{value}"')
        (run / "env.sh").write_text("\n".join(lines) + "\n")
        meta = {
            "batch": args.batch,
            "form": form,
            "size": size,
            "task": task,
            "rep": row["rep"],
            "model": row["model"],
            "study": study,
            "run_dir": str(run),
            "claude_version": claude_version,
            "calkit_rev": calkit_rev,
            "calkit_command": calkit if form == "calkit" else None,
            "template_manifest": forms.get_manifest(project),
        }
        (run / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
        plugin = []
        if form == "calkit":
            plugin = ["--plugin-dir", str(scratch / "calkit" / "plugin")]
        claude = [
            "claude",
            "-p",
            (run / "prompt.txt").read_text(),
            "--setting-sources",
            "project",
            "--permission-mode",
            "auto",
            "--model",
            row["model"],
            *plugin,
            "--output-format",
            "stream-json",
            "--verbose",
        ]
        start = time.time()
        with (
            open(run / "transcript.jsonl", "w") as stdout,
            open(run / "agent-stderr.txt", "w") as stderr,
        ):
            p = subprocess.run(
                ["bash", "-c", 'source ../env.sh && exec "$@"', "--", *claude],
                cwd=project,
                env=run_batch.get_trial_env(),
                stdout=stdout,
                stderr=stderr,
            )
        if p.returncode != 0:
            with open(run / "agent-stderr.txt", "a") as f:
                f.write(f"agent exited {p.returncode}\n")
        (run / "agent-seconds.txt").write_text(
            f"{round(time.time() - start)}\n"
        )
        dest = out / run.name
        dest.mkdir(parents=True)
        for filename in FILES:
            shutil.copy2(run / filename, dest / filename)
        forms.archive.pack(
            project, dest / "project.tgz", skip=forms.archive.skip_run_path
        )
        shutil.rmtree(run)
        return run.name

    manifest = ROOT / "batches" / f"{args.batch}.csv"
    with open(manifest) as f:
        rows = [r for r in csv.DictReader(f) if r.get("form")]
    out = ROOT / "runs" / args.batch
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    shutil.copy2(manifest, out / "manifest.csv")
    scratch = Path(
        tempfile.mkdtemp(
            prefix=f"{args.batch}-",
            dir=os.environ.get("AGENT_RELIABILITY_SCRATCH"),
        )
    ).resolve()
    # Agents mustn't be able to find the repo, which holds the answers
    if scratch.is_relative_to(forms.arms.CALKIT_REPO):
        raise SystemExit(f"{scratch} is inside the repo")
    try:
        forms.archive.unpack(args.templates.resolve(), scratch / "templates")
        calkit = forms.arms.snapshot_calkit(
            args.calkit_rev, scratch / "calkit"
        )
        calkit_rev = subprocess.run(
            ["git", "rev-parse", "--verify", f"{args.calkit_rev}^{{commit}}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        claude_version = subprocess.run(
            ["claude", "--version"], capture_output=True, text=True, check=True
        ).stdout.strip()
        with ThreadPoolExecutor(args.jobs) as pool:
            for name in pool.map(run_trial, rows):
                print(name)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
