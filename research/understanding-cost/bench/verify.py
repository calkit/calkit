"""Check the graders: reference solutions pass, and each flaw is caught.

For every form and size, grades fake runs:

- understand: the reference answers (should pass every graded check); the
  manuscript taken at its word, i.e., nothing stale, the effect as
  published, every study following the Methods (should fail stale,
  current_effect, and deviations); and no ANSWERS.json (should fail all)
- glance: the reference answers (should pass) and none (should fail)
- extend: the project rebuilt with education in the target study's model
  (should pass); the template with only the right effect written (should
  fail the numbers); and, in the make form, only the target study and the
  pooled estimate rerun, leaving the others the scoring fix left out of
  date, the other reading of the task (should pass)

Usage: verify.py <templates archive> <reference dir> <out.json> <calkit rev>
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import forms
import grade

build_project = forms.build_project


def make_run(
    runs: Path, name: str, meta: dict, project: Path, answers: dict | None
) -> Path:
    run = runs / name
    run.mkdir(parents=True)
    if answers is not None:
        (project / "ANSWERS.json").write_text(json.dumps(answers))
    (run / "meta.json").write_text(json.dumps(meta))
    forms.archive.pack(project, run / "project.tgz")
    return run


def main() -> None:
    templates_archive, ref_dir, out_path = map(Path, sys.argv[1:4])
    work = Path(tempfile.mkdtemp(prefix="understanding-verify-"))
    cases: list[dict] = []
    try:
        calkit = forms.arms.snapshot_calkit(sys.argv[4], work / "calkit")
        templates = work / "templates"
        forms.archive.unpack(templates_archive.resolve(), templates)
        runs = work / "runs"
        runs.mkdir()

        def add(
            form: str,
            size: int,
            task: str,
            variant: str,
            project: Path,
            answers: dict | None,
            expect: dict,
        ) -> None:
            meta = {
                "form": form,
                "size": size,
                "task": task,
                "template_manifest": forms.get_manifest(
                    templates / forms.get_template_name(form, size)
                ),
            }
            name = f"{form}-{size}__{task}__{variant}"
            run = make_run(runs, name, meta, project, answers)
            result = grade.grade(run, ref_dir)
            failures = [
                k
                for k, want in expect.items()
                if result["checks"].get(k) is not want
            ]
            cases.append(
                {
                    "case": name,
                    "checks": {
                        k: v
                        for k, v in result["checks"].items()
                        if not isinstance(v, list)
                    },
                    "expected": expect,
                    "ok": not failures,
                    "unexpected": failures,
                }
            )

        def copy_template(form: str, size: int, name: str) -> Path:
            dest = work / "projects" / name
            shutil.copytree(
                templates / forms.get_template_name(form, size),
                dest,
                symlinks=True,
            )
            return dest

        for size in forms.SIZES:
            ref = json.loads((ref_dir / f"size-{size}.json").read_text())
            truth = ref["understand"]
            target = ref["study"]
            for form in forms.FORMS:
                skip = forms.NOT_GRADED.get(form, set())
                graded = [k for k in truth if k not in skip]
                p = copy_template(form, size, f"{form}-{size}-reference")
                add(
                    form,
                    size,
                    "understand",
                    "reference",
                    p,
                    truth,
                    {k: True for k in graded},
                )
                text = (p / forms.MANUSCRIPT[form]).read_text()
                m = grade.EFFECT.search(
                    grade.get_section(text, f"Study {target}:")
                )
                assert m, f"no effect in {form}'s Study {target}"
                published = float(m.group(1))
                naive = truth | {
                    "stale": [],
                    "current_effect": published,
                    "deviations": [],
                }
                p = copy_template(form, size, f"{form}-{size}-naive")
                expect = {
                    "stale": False,
                    "current_effect": False,
                    "deviations": False,
                }
                add(
                    form,
                    size,
                    "understand",
                    "flaw-naive",
                    p,
                    naive,
                    {k: v for k, v in expect.items() if k not in skip},
                )
                p = copy_template(form, size, f"{form}-{size}-empty")
                add(
                    form,
                    size,
                    "understand",
                    "flaw-empty",
                    p,
                    None,
                    {k: False for k in graded},
                )
                if form != "paper":
                    p = copy_template(form, size, f"{form}-{size}-glance")
                    add(
                        form,
                        size,
                        "glance",
                        "reference",
                        p,
                        ref["glance"],
                        {k: True for k in ref["glance"]},
                    )
                    p = copy_template(form, size, f"{form}-{size}-glance-0")
                    add(
                        form,
                        size,
                        "glance",
                        "flaw-empty",
                        p,
                        None,
                        {k: False for k in ref["glance"]},
                    )
                # Extend: the reference solution, rebuilt with the change
                p = work / "projects" / f"{form}-{size}-solution"
                subprocess.run(
                    [
                        sys.executable,
                        str(forms.ROOT / "build/build_project.py"),
                        form,
                        str(size),
                        str(p),
                        "--extend-study",
                        str(target),
                        "--calkit",
                        calkit,
                    ],
                    check=True,
                    capture_output=True,
                )
                effect = ref["extended"][f"study{target}"]["effect"]
                passing = {
                    "effect": True,
                    "study_numbers": True,
                    "pooled_numbers": True,
                    "no_damage": True,
                }
                add(
                    form,
                    size,
                    "extend",
                    "solution",
                    p,
                    {"effect": round(effect, 2)},
                    passing,
                )
                p = copy_template(form, size, f"{form}-{size}-answer-only")
                add(
                    form,
                    size,
                    "extend",
                    "flaw-answer-only",
                    p,
                    {"effect": round(effect, 2)},
                    {
                        "effect": True,
                        "study_numbers": False,
                        "pooled_numbers": False,
                        "no_damage": True,
                    },
                )
            # In the make form, rerun only the target study and the pool, the
            # task's other reading
            p = copy_template("make", size, f"make-{size}-partial")
            fit = p / f"studies/study{target}/fit.py"
            fit.write_text(
                build_project.get_fit(build_project.get_study(target), True)
            )
            for script in [
                f"studies/study{target}/prepare.py",
                f"studies/study{target}/fit.py",
                f"studies/study{target}/figure.py",
                "pooled/pooled.py",
                "scripts/write_manuscript.py",
            ]:
                subprocess.run(
                    [sys.executable, script],
                    cwd=p,
                    check=True,
                    capture_output=True,
                )
            effect = ref["extended"][f"study{target}"]["effect"]
            add(
                "make",
                size,
                "extend",
                "target-only",
                p,
                {"effect": round(effect, 2)},
                {
                    "effect": True,
                    "study_numbers": True,
                    "pooled_numbers": True,
                    "no_damage": True,
                },
            )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    summary = {
        "n_cases": len(cases),
        "n_ok": sum(c["ok"] for c in cases),
        "cases": cases,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2) + "\n")
    bad = [c["case"] for c in cases if not c["ok"]]
    if bad:
        raise SystemExit(f"Graders wrong on: {', '.join(bad)}")


if __name__ == "__main__":
    main()
