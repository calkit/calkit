"""Build every form of the project at every size, archived into one file.

Builds outside the repo, with Calkit snapshotted at the given commit, so no
Calkit or Git command sees the research project around it, then packs the
templates into one deterministic .tar.gz, since they hold nested Git repos,
and lists each one's files and Git head in a JSON manifest.

Usage: build_templates.py <calkit rev> <archive> <manifest>
"""

import json
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))

import forms  # noqa: E402


def main() -> None:
    rev, archive_path, manifest_path = sys.argv[1], *map(Path, sys.argv[2:4])
    work = Path(tempfile.mkdtemp(prefix="understanding-templates-"))
    try:
        calkit = forms.arms.snapshot_calkit(rev, work / "calkit")
        templates = work / "templates"
        templates.mkdir()

        def build(form: str, size: int) -> None:
            dest = templates / forms.get_template_name(form, size)
            subprocess.run(
                [
                    sys.executable,
                    str(forms.ROOT / "build/build_project.py"),
                    form,
                    str(size),
                    str(dest),
                    "--calkit",
                    calkit,
                ],
                check=True,
                capture_output=True,
            )
            # Environments are rebuilt in each trial
            shutil.rmtree(dest / ".venv", ignore_errors=True)

        with ThreadPoolExecutor(4) as pool:
            jobs = [
                pool.submit(build, form, size)
                for form in forms.FORMS
                for size in forms.SIZES
            ]
            for job in jobs:
                job.result()
        manifest = {}
        for form in forms.FORMS:
            for size in forms.SIZES:
                name = forms.get_template_name(form, size)
                project = templates / name
                head = None
                if (project / ".git").exists():
                    head = subprocess.run(
                        ["git", "rev-parse", "HEAD"],
                        cwd=project,
                        capture_output=True,
                        text=True,
                        check=True,
                    ).stdout.strip()
                manifest[name] = {
                    "git_head": head,
                    "files": forms.get_manifest(project),
                }
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        forms.archive.pack(templates, archive_path.resolve())
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
