"""Compute each size's reference answers from the project's own code.

Builds the make form three times per size, outside the repo: rerun after
the scoring fix, for the current results; with education added to the
target study's model, for the extension's; and with that change but only
the target study and the pool rerun, the other reading of the extension.
Which studies a shared file reaches comes from how the studies are built.

Usage: reference.py <out dir>
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import forms

build_project = forms.build_project


def read_results(project: Path, n: int) -> dict:
    out = {
        f"study{j}": json.loads(
            (project / f"results/study{j}/model.json").read_text()
        )
        for j in range(1, n + 1)
    }
    out["pooled"] = json.loads((project / "results/pooled.json").read_text())
    return out


def main() -> None:
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="understanding-reference-"))
    try:
        for n in forms.SIZES:
            target = build_project.get_target_study(n)
            results = {}
            for name, extra in [
                ("current", ["--current"]),
                ("extended", ["--extend-study", str(target)]),
            ]:
                dest = work / f"{name}-{n}"
                subprocess.run(
                    [
                        sys.executable,
                        str(forms.ROOT / "build/build_project.py"),
                        "make",
                        str(n),
                        str(dest),
                        *extra,
                    ],
                    check=True,
                    capture_output=True,
                )
                results[name] = read_results(dest, n)
            # Only the target study rerun, with education, and then the pool,
            # leaving the other studies as the scoring fix left them
            dest = work / f"target-only-{n}"
            subprocess.run(
                [
                    sys.executable,
                    str(forms.ROOT / "build/build_project.py"),
                    "make",
                    str(n),
                    str(dest),
                ],
                check=True,
                capture_output=True,
            )
            published = json.loads((dest / "results/pooled.json").read_text())
            (dest / f"studies/study{target}/fit.py").write_text(
                build_project.get_fit(build_project.get_study(target), True)
            )
            for script in ["prepare", "fit", "figure"]:
                subprocess.run(
                    [sys.executable, f"studies/study{target}/{script}.py"],
                    cwd=dest,
                    check=True,
                    capture_output=True,
                )
            subprocess.run(
                [sys.executable, "pooled/pooled.py"],
                cwd=dest,
                check=True,
                capture_output=True,
            )
            results["extended_target_only"] = read_results(dest, n)
            sets = build_project.get_truth_sets(n)
            studies = range(1, n + 1)
            code = ["lib/config.py", "pooled/pooled.py"]
            if sets["stale"]:
                code.append("lib/scoring.py")
            for j in studies:
                code += [f"studies/study{j}/prepare.py"]
                code += [f"studies/study{j}/fit.py"]
            reference = {
                "size": n,
                "study": target,
                "understand": {
                    "pooled_inputs": sorted(
                        f"data/raw/study{j}/{f}"
                        for j in studies
                        for f in ["participants.csv", "visits.csv"]
                    ),
                    "pooled_code": sorted(code),
                    "stale": sets["stale"] + ["pooled"],
                    "current_effect": results["current"][f"study{target}"][
                        "effect"
                    ],
                    "age_range_affects": sets["age_range_affects"],
                    "deviations": sets["deviations"],
                },
                "glance": {
                    "stale": sets["stale"],
                    "stale_cause": "lib/scoring.py",
                    "figure_inputs": [
                        f"data/raw/study{target}/participants.csv",
                        f"data/raw/study{target}/visits.csv",
                    ],
                    "pooled_reported": published["effect"],
                },
                "current": results["current"],
                "extended": results["extended"],
                "extended_target_only": results["extended_target_only"],
            }
            (out_dir / f"size-{n}.json").write_text(
                json.dumps(reference, indent=2) + "\n"
            )
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
