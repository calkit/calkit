"""Tests for ``calkit.cli.latex.``"""

import base64
import gzip
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

import pytest
import typer

import calkit
import calkit.docx
import calkit.file_parts
import calkit.git
import calkit.pipeline
import calkit.resources

# Built with the machine's TeX, or else Calkit's default TeX Live
skipif_windows_default_tex = pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: not yet run in the default TeX Live on Windows",
)


def get_value(tex: str, key: str) -> str:
    """The value a generated .tex defines for a key.

    That is, what LaTeX would print for ``\\<command>[<key>]``. Shared by
    the tests that check what ``from-json`` generated.
    """
    match = re.search(
        r"\\pdfstrcmp\{#1\}\{"
        + re.escape(key)
        + r"\}=0%\s*\\def\\\w+@out\{%\s*(.*?)\}%",
        tex,
        flags=re.DOTALL,
    )
    assert match is not None, f"No definition found for '{key}'"
    return match.group(1).strip()


def test_from_json(tmp_dir):
    # Test setup
    data = {"sup": 5.555, "lol": 3, "cutoffFrequency": 1}
    with open("test.json", "w") as f:
        json.dump(data, f)
    with open("test2.json", "w") as f:
        json.dump({"hehe": 77}, f)
    fmt_dict = {
        "result1": "{sup / lol * 1e5 + 22:.1f}",
        "result2": "sup is {sup} and lol is {lol}",
        "result3": "{sup**3 * 1e12:.1e}",
        "lol": "{lol}",
    }
    # Note the output directory does not exist yet, so this also checks it
    # gets created
    subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "test.json",
            "test2.json",
            "-o",
            "paper/results.tex",
            "--output",
            "paper/results2.tex",
            "--command",
            "theresults",
            "--format-json",
            json.dumps(fmt_dict),
            "--format",
            "mult={3*2*3.14159/cutoffFrequency:.1f} s",
        ],
        check=True,
    )
    # Check the generated LaTeX defines the command and the correct values
    with open("paper/results.tex") as f:
        tex = f.read()
    assert r"\newcommand\theresults" in tex
    assert get_value(tex, "sup") == "5.555"
    assert get_value(tex, "hehe") == "77"
    assert get_value(tex, "result1") == "185188.7"
    assert get_value(tex, "result2") == "sup is 5.555 and lol is 3"
    assert get_value(tex, "result3") == "1.7e+14"
    assert get_value(tex, "lol") == "3"
    assert get_value(tex, "mult") == "18.8 s"
    # Both output files should have been written with the same content
    with open("paper/results2.tex") as f:
        assert f.read() == tex
    # Now test some input validation
    with open("bad.json", "w") as f:
        f.write("not valid json")
    out = subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "bad.json",
            "--output",
            "paper/results.tex",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert out.returncode != 0
    assert "not valid JSON" in out.stderr
    # Test that we can supply multiple input files
    with open("test2.json", "w") as f:
        json.dump({"result4": "hello"}, f)
    subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "test.json",
            "test2.json",
            "-o",
            "paper/results.tex",
            "--format-json",
            json.dumps(fmt_dict),
        ],
        check=True,
    )
    with open("paper/results.tex") as f:
        tex = f.read()
    # Without --command, the command name comes from the output file name
    assert r"\newcommand\results" in tex
    assert get_value(tex, "result4") == "hello"
    assert get_value(tex, "sup") == "5.555"
    # Formats can come one per arg too, as stages pass them
    subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "test2.json",
            "-o",
            "paper/results.tex",
            "--format",
            "greeting=say {result4}",
        ],
        check=True,
    )
    with open("paper/results.tex") as f:
        assert get_value(f.read(), "greeting") == "say hello"
    out = subprocess.run(
        ["calkit", "latex", "from-json", "test2.json", "-o", "r.tex"]
        + ["--format", "no-equals"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert out.returncode != 0
    assert "NAME=FORMAT" in out.stderr
    # Or base64-encoded, as stages pass one a shell would change
    encoded = base64.b64encode(b'"{result4}" costs $5').decode()
    subprocess.run(
        ["calkit", "latex", "from-json", "test2.json", "-o", "r.tex"]
        + ["--format-base64", f"price={encoded}"],
        check=True,
    )
    with open("r.tex") as f:
        assert get_value(f.read(), "price") == '"hello" costs \\$5'
    # Invalid base64 is refused, including text that isn't ASCII
    for encoded in ["not base64", "é"]:
        out = subprocess.run(
            ["calkit", "latex", "from-json", "test2.json", "-o", "r.tex"]
            + ["--format-base64", f"price={encoded}"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert out.returncode != 0
        assert "not valid base64" in out.stderr
    with open("null.json", "w") as f:
        json.dump({"value": None, "unused": None}, f)
    subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "null.json",
            "-o",
            "null.tex",
            "--format-json",
            json.dumps({"plain": "{value}", "padded": "{value!s:>8}"}),
        ],
        check=True,
    )
    with open("null.tex") as f:
        tex = f.read()
    assert get_value(tex, "plain") == "None"
    assert get_value(tex, "padded") == "None"
    out = subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "null.json",
            "-o",
            "null.tex",
            "--format",
            "numeric={value:.2f}",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert out.returncode != 0
    assert "Expression(s) '['value']' for formatting is None." in out.stderr
    assert "Check for a null value in the input json file." in out.stderr
    assert "Traceback" not in out.stderr
    assert "Error evaluating expression" not in out.stderr


def test_from_json_keys(tmp_dir):
    with open("nested.json", "w") as f:
        json.dump(
            {
                "top": 1.5,
                "cases": {"a": {"cp": 0.42}},
                "stations": [{"cf": 0.003}],
                "unused": 9.9,
            },
            f,
        )
    # Named keys reach into nested output, so a value can get to the paper
    # without exposing everything around it
    subprocess.check_call(
        [
            "calkit",
            "latex",
            "from-json",
            "nested.json",
            "-o",
            "out.tex",
            "--command",
            "result",
            "--key",
            "top",
            "--key",
            "cases.a.cp",
            "--key",
            "stations.0.cf",
        ]
    )
    with open("out.tex") as f:
        tex = f.read()
    assert get_value(tex, "top") == "1.5"
    assert get_value(tex, "cases.a.cp") == "0.42"
    assert get_value(tex, "stations.0.cf") == "0.003"
    # Only what was named, so a results file exported wholesale doesn't
    # drag its whole structure into the document
    assert "unused" not in tex
    # A key that isn't there is a typo, not something to leave out
    out = subprocess.run(
        [
            "calkit",
            "latex",
            "from-json",
            "nested.json",
            "-o",
            "x.tex",
            "--key",
            "cases.b.cp",
        ],
        text=True,
        capture_output=True,
    )
    assert out.returncode != 0
    assert "not in nested.json" in out.stderr


@skipif_windows_default_tex
def test_build(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("paper", exist_ok=True)
    with open("paper/main.tex", "w") as f:
        f.write(
            r"""\documentclass{article}
            \begin{document}
            Hello, world!
            \end{document}
            """
        )
    subprocess.check_call(["calkit", "latex", "build", "paper/main.tex"])
    assert os.path.isfile("paper/main.pdf")
    # The same source dated differently, e.g., after a squash merge, builds
    # the same bytes, with no date and an ID taken from the content
    for engine in ["-pdf", "-lualatex"]:
        built = []
        for epoch in ["1700000000", "1800000000"]:
            os.remove("paper/main.pdf")
            subprocess.check_call(
                [
                    "calkit",
                    "latex",
                    "build",
                    "--force",
                    f"--latexmk-arg={engine}",
                    "paper/main.tex",
                ],
                env=os.environ | {"SOURCE_DATE_EPOCH": epoch},
            )
            with open("paper/main.pdf", "rb") as f:
                built.append(f.read())
        assert built[0] == built[1], engine
        assert b"/CreationDate" not in built[0]
        assert built[0].count(b"/ID [<") == 1
    # A failure shows the errors LaTeX logged, which -silent hides, also
    # from a log a latexmkrc puts elsewhere, even beside the document's
    # directory, and not a log an earlier build wrote moments before
    for aux, command in [
        (None, r"\undefinedone"),
        ("aux", r"\undefinedtwo"),
        ("../build", r"\undefinedthree"),
    ]:
        with open("paper/main.tex", "w") as f:
            f.write(
                "\\documentclass{article}\n\\begin{document}\n"
                f"{command}\n\\end{{document}}\n"
            )
        rc_args = []
        if aux is not None:
            with open("paper/latexmkrc", "w") as f:
                f.write(f'$aux_dir = "{aux}";\n')
            rc_args = ["--latexmk-rc", "paper/latexmkrc"]
        out = subprocess.run(
            ["calkit", "latex", "build", *rc_args, "paper/main.tex"],
            capture_output=True,
            text=True,
        )
        assert out.returncode != 0
        assert "! Undefined control sequence." in out.stderr, aux
        assert command in out.stderr, aux
        assert "latexmk failed" in out.stderr
    assert os.path.isfile("paper/aux/main.log")
    assert os.path.isfile("build/main.log")


@skipif_windows_default_tex
def test_build_ck_components(tmp_dir):
    import struct
    import zlib

    import pypdfium2

    from calkit.cli import latex as cli_latex

    subprocess.check_call(["calkit", "init"])
    os.makedirs("results")
    with open("results/metrics.json", "w") as f:
        json.dump(
            {
                "rmse": 0.123456,
                "big": 1234567,
                "label": "run_a",
                "tiny": 1.234e-05,
                "half": 0.5,
                "neg": -0.141,
                "dip": -0.0004,
                "rate": 868.37,
                "share": 0.0123,
            },
            f,
        )
    with open("results/count.tex", "w") as f:
        f.write("Trials: 42.\n")
    with open("results/runs.csv", "w") as f:
        f.write("run,n\n" + "".join(f"r{i},{i}\n" for i in range(5)))
    # A value quoted from a reference, recorded in calkit.yaml
    with open("refs.bib", "w") as f:
        f.write("@article{liu2025, title={Orbits}, author={Liu, A.}}\n")
    ck_info = calkit.load_calkit_info()
    ck_info["references"] = [
        {
            "path": "refs.bib",
            "values": {
                "liu2025": {"noise-sigma": {"value": 0.1, "page": 4}},
                "smith:2020": {"n": {"value": 7}},
            },
        }
    ]
    calkit.save_calkit_info(ck_info)
    # The smallest PNG TeX will read: one white pixel
    raw = zlib.compress(b"\x00\xff\xff\xff")
    png = b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data))
        for tag, data in [
            (b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)),
            (b"IDAT", raw),
            (b"IEND", b""),
        ]
    )
    os.makedirs("figures")
    with open("figures/plot.png", "wb") as f:
        f.write(png)
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{calkit}\n"
            # Options of the document's own don't clash with calkit's
            "\\usepackage[final]{graphicx}\n"
            "\\usepackage{hyperref}\n"
            "\\begin{document}\n"
            "Error: \\ckvalue[.2f]{results/metrics.json}{rmse}.\n"
            "Figures: \\ckvalue[.3g]{results/metrics.json}{rmse}.\n"
            "Options: \\ckvalue[round-mode=places,round-precision=1]"
            "{results/metrics.json}{rmse}.\n"
            "Grouped: \\ckvalue[,d]{results/metrics.json}{big}.\n"
            "Ungrouped: \\ckvalue[.1f]{results/metrics.json}{big}.\n"
            "Half: \\ckvalue[.3g]{results/metrics.json}{half}.\n"
            "Large: \\ckvalue[.3g]{results/metrics.json}{big}.\n"
            "Label: \\ckvalue[.2f]{results/metrics.json}{label}.\n"
            "Tiny: \\ckvalue[.2f]{results/metrics.json}{tiny}.\n"
            "Quoted: \\ckrefval[.2f]{liu2025}{noise-sigma}.\n"
            "Unrecorded: \\ckrefval{liu2025}{nope}.\n"
            "Spaced: \\ckrefval[.1f]{ liu2025 }{ noise-sigma }.\n"
            "Colon: \\ckrefval{smith:2020}{n}.\n"
            "Rate: \\ckvalue[.2r]{results/metrics.json}{rate}.\n"
            "Share: \\ckvalue[.2r]{results/metrics.json}{share}.\n"
            "Padded: \\ckvalue[.3r]{results/metrics.json}{half}.\n"
            "Rounded: \\ckvalue[,.2r]{results/metrics.json}{big}.\n"
            "Math: \\ckvalue[.2m]{results/metrics.json}{rate}.\n"
            # % starts a comment in TeX, so a percentage is written \%
            "Percent: \\ckvalue[.1\\%]{results/metrics.json}{share}.\n"
            "Big percent: \\ckvalue[,.0\\%]{results/metrics.json}{rate}.\n"
            "Signed: \\ckvalue[+.2f]{results/metrics.json}{rmse}.\n"
            "Both: \\ckvalue[+.0\\%]{results/metrics.json}{half}.\n"
            "Signed math: \\ckvalue[+.2m]{results/metrics.json}{rate}.\n"
            "Negative: \\ckvalue[.2f]{results/metrics.json}{neg}.\n"
            "Neg percent: \\ckvalue[.1\\%]{results/metrics.json}{neg}.\n"
            "Neg signed percent: \\ckvalue[+.0\\%]{results/metrics.json}{neg}.\n"
            "Dip: \\ckvalue[+.2f]{results/metrics.json}{dip}.\n"
            "Dip percent: \\ckvalue[+.0\\%]{results/metrics.json}{dip}.\n"
            "Neg math: \\ckvalue[.1m]{results/metrics.json}{neg}.\n"
            "\\section{RMSE of \\ckvalue[.2f]{results/metrics.json}{rmse}}\n"
            "\\ckfigure[width=1cm]{figures/plot}\n"
            # Where a figure is exported from, which a URL's # and an
            # escaped % don't break, nor an escaped # in another command
            "\\ckfigure[width=1cm,google-slides={https://docs.google.com/"
            "presentation/d/abc/edit#slide=id.p}]{figures/plot}\n"
            "\\fbox{\\ckfigure[google-drawings=https://docs.google.com/"
            "drawings/d/abc/edit\\#x,slide=p,stage-name=x]{figures/plot}}\n"
            "\\ckfigure[google-docs=https://docs.google.com/document/d/abc/"
            "edit?x=\\%20]{figures/plot} % a comment\n"
            "\\ckfigure{figures/not-yet.png}\n"
            "\\ckinclude{results/count}\n"
            "\\cktable[rows=2]{results/runs.csv}\n"
            "\\resizebox{3cm}{!}{\\cktable[rows=1]{results/runs.csv}}\n"
            "\\cktable[rows=all]{results/runs.csv}\n"
            "\\end{document}\n"
        )
    # Components can be mapped in without building
    out = subprocess.run(
        ["calkit", "latex", "map-components", "paper/main.tex"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "Unknown format" not in out.stdout
    assert "figures/not-yet.png is not in the project yet" in out.stdout
    assert "calkit.yaml records no value 'nope' quoted from 'liu2025'" in (
        out.stdout
    )
    assert os.path.isfile("paper/_calkit/figures/plot.png")
    assert os.path.isfile("paper/calkit.sty")
    # Written whenever it's needed, so kept out of Git, even outside a run
    ignored = subprocess.run(["git", "check-ignore", "-q", "paper/calkit.sty"])
    assert ignored.returncode == 0
    out = subprocess.run(
        ["calkit", "latex", "build", "paper/main.tex"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "Unknown format" not in out.stdout
    assert os.path.isfile("paper/main.pdf")
    # Not brought in yet, so it prints as ?? rather than failing the build
    assert "figures/not-yet.png is not in the project yet" in out.stdout
    # Nothing says where the figure came from, which a build points out
    assert "Origin not defined for figures/plot.png" in out.stdout

    def gaps(stdout: str) -> list[str]:
        return [ln for ln in stdout.splitlines() if "Origin not defined" in ln]

    # Built from the document's folder, it's still the project that says
    # what's accounted for
    from_paper = subprocess.run(
        ["calkit", "latex", "build", "main.tex"],
        capture_output=True,
        text=True,
        cwd="paper",
    )
    assert from_paper.returncode == 0, from_paper.stderr
    assert gaps(from_paper.stdout) == gaps(out.stdout)
    with open("paper/main.log", errors="replace") as f:
        log = f.read()
    assert "figures/not-yet.png hasn't been brought in yet" in log
    assert "_calkit/figures/plot.png" in log

    def pdf_text() -> str:
        pdf = pypdfium2.PdfDocument("paper/main.pdf")
        try:
            return " ".join(pdf[0].get_textpage().get_text_range().split())
        finally:
            pdf.close()

    # calkit.sty formats numbers, from Python specs or siunitx options, and
    # leaves text alone
    text = pdf_text()
    assert "Error: 0.12." in text
    assert "Figures: 0.123." in text
    assert "Options: 0.1." in text
    assert "Grouped: 1,234,567." in text
    # As in Python, only grouped with a comma, and g neither pads nor
    # writes a large number in full
    assert "Ungrouped: 1234567.0." in text
    assert "Half: 0.5." in text
    assert "Large: 1.23 × 106" in text
    # r is significant figures without exponents, and with significant zeros
    assert "Rate: 870." in text
    assert "Share: 0.012." in text
    assert "Padded: 0.500." in text
    assert "Rounded: 1,200,000." in text
    # m is scientific notation, which is always math in LaTeX
    assert "Math: 8.68 × 102" in text
    # As Python formats them, i.e., times 100 to fixed places, and with a
    # sign for positive numbers
    assert "Percent: 1.2%." in text
    assert "Big percent: 86,837%." in text
    assert "Signed: +0.12." in text
    assert "Both: +50%." in text
    # The plus is only on the mantissa, and negative numbers use the LaTeX
    # minus sign (U+2212), not a hyphen, including when rounding to zero
    assert "Signed math: +8.68 × 102" in text
    assert "Negative: \u22120.14." in text
    assert "Neg percent: \u221214.1%." in text
    assert "Neg signed percent: \u221214%." in text
    assert "Dip: \u22120.00." in text
    assert "Dip percent: \u22120%." in text
    # A real times sign (U+00D7) and minus signs, on the exponent too
    assert "Neg math: \u22121.4 \u00d7 10\u22121" in text
    # An underscore comes back from the PDF as a space
    assert "Label: run a." in text
    # Fixed notation, though the value is written in exponent form
    assert "Tiny: 0.00." in text
    assert "Quoted: 0.10." in text
    assert "Unrecorded: ??." in text
    assert "Spaced: 0.1." in text
    assert "Colon: 7." in text
    assert "Trials: 42." in text
    # A table shows up to its rows, saying when it's cut short, even in a
    # box, or all of them
    pdf = pypdfium2.PdfDocument("paper/main.pdf")
    try:
        all_text = " ".join(
            " ".join(page.get_textpage().get_text_range().split())
            for page in pdf
        )
    finally:
        pdf.close()
    assert all_text.count("First 2 rows of results/runs.csv") == 1
    assert all_text.count("First row of results/runs.csv") == 1
    assert all_text.count("r4 4") == 1
    # A bookmark shows the value as it is, rather than the command
    pdf = pypdfium2.PdfDocument("paper/main.pdf")
    try:
        titles = [item.get_title() for item in pdf.get_toc()]
    finally:
        pdf.close()
    assert titles == ["RMSE of 0.123456"]
    # A changed format applies without the values changing
    with open("paper/_calkit/values.tex") as f:
        values = f.read()
    with open("paper/main.tex") as f:
        main = f.read()
    with open("paper/main.tex", "w") as f:
        f.write(
            main.replace(
                "[.2f]{results/metrics.json}{rmse}",
                "[.4f]{results/metrics.json}{rmse}",
            )
        )
    out = subprocess.run(
        ["calkit", "latex", "build", "paper/main.tex"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "Error: 0.1235." in pdf_text()
    with open("paper/_calkit/values.tex") as f:
        assert f.read() == values
    # A file found for one named without an extension, but not copied, e.g.,
    # stored with DVC and not pulled, prints as ?? too
    with open("paper/_calkit/values.tex", "a") as f:
        f.write("\\cksetfile{figures/gone}{figures/gone.png}\n")
    with open("paper/main.tex", "w") as f:
        f.write(
            main.replace(
                "\\end{document}", "\\ckfigure{figures/gone}\n\\end{document}"
            )
        )
    # Compiled without mapping again, with the machine's TeX or Calkit's
    from calkit.environments import texlive as env_texlive

    latexmk_cmd = ["latexmk", "-pdf", "-cd", "-interaction=nonstopmode"]
    latexmk_cmd += ["paper/main.tex"]
    latexmk_env = None
    default_tex = cli_latex._get_texlive_env(None)
    if default_tex is not None:
        latexmk_env = env_texlive.get_run_env_vars(
            env_texlive.check(*default_tex)
        )
        latexmk_cmd = env_texlive.get_run_cmd(latexmk_cmd, latexmk_env)
    out = subprocess.run(
        latexmk_cmd,
        env=latexmk_env,
        capture_output=True,
        text=True,
        errors="replace",
    )
    assert out.returncode == 0, out.stdout
    with open("paper/main.log", errors="replace") as f:
        assert "figures/gone hasn't been brought in yet" in f.read()

    def link_urls(pdf_path: str) -> list[str]:
        # hyperref's link targets, from wherever pdfTeX put them
        with open(pdf_path, "rb") as f:
            data = f.read()
        chunks = [data]
        for m in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
            try:
                chunks.append(zlib.decompress(m.group(1)))
            except zlib.error:
                pass
        return sorted(
            u.decode()
            for chunk in chunks
            for u in re.findall(rb"/URI\s*\((.*?)\)", chunk)
        )

    # Components link to the project on its hub only when asked, whether or
    # not the document loads hyperref itself
    with open("calkit.yaml", "a") as f:
        f.write("owner: someone\nname: test\n")
    with open("figures/other.png", "wb") as f:
        f.write(png)
    os.makedirs("tables")
    with open("tables/float.tex", "w") as f:
        f.write(
            "\\begin{table}\\caption{Generated}"
            "\\begin{tabular}{l}a\\end{tabular}\\end{table}\n"
        )
    # So do captions: one in a float with a figure, unless it has several,
    # and one in a generated table, but not one that's for neither
    body = (
        "\\begin{document}\n"
        "\\ckvalue[.2f]{results/metrics.json}{rmse}\n"
        "\\begin{figure}\\ckfigure[width=1cm]{figures/plot}"
        "\\caption{Plot}\\end{figure}\n"
        "\\begin{figure}\\ckfigure[width=1cm]{figures/plot}"
        "\\ckfigure{figures/other.png}\\caption{Both}\\end{figure}\n"
        "\\cktable{tables/float}\n"
        "\\begin{figure}\\rule{1cm}{1cm}\\caption{Other [sic]}\\end{figure}\n"
        "\\end{document}\n"
    )
    preambles = {
        "unasked": "\\usepackage{calkit}\n\\usepackage{hyperref}\n",
        "asked": "\\usepackage[links]{calkit}\n",
        "own": "\\usepackage[links]{calkit}\n\\usepackage[colorlinks]{hyperref}\n",
        "captions": "\\usepackage[links]{calkit}\n\\usepackage{caption}\n",
    }
    urls = {}
    for name, preamble in preambles.items():
        with open(f"paper/{name}.tex", "w") as f:
            f.write("\\documentclass{article}\n" + preamble + body)
        out = subprocess.run(
            ["calkit", "latex", "build", f"paper/{name}.tex"],
            capture_output=True,
            text=True,
        )
        assert out.returncode == 0, out.stderr
        urls[name] = link_urls(f"paper/{name}.pdf")
    base = "https://calkit.io/someone/test"
    assert urls["unasked"] == []
    assert urls["asked"] == [
        f"{base}/figures?path=figures/other.png",
        f"{base}/figures?path=figures/plot.png",
        f"{base}/figures?path=figures/plot.png",
        f"{base}/figures?path=figures/plot.png",
        f"{base}/results?path=results/metrics.json&key=rmse",
        f"{base}/tables?path=tables/float.tex",
    ]
    assert urls["own"] == urls["asked"]
    assert urls["captions"] == urls["asked"]
    # A caption with a bracket in it reads as written
    pdf = pypdfium2.PdfDocument("paper/asked.pdf")
    try:
        asked_text = " ".join(
            " ".join(page.get_textpage().get_text_range().split())
            for page in pdf
        )
    finally:
        pdf.close()
    assert "Figure 3: Other [sic]" in asked_text
    # Numbers are as wide as typed ones in the text around them, so in its
    # font, with math's minus, unless in math or asked to be math, and two
    # PDF figures with page groups on a page aren't warned about
    with open("paper/group.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\pdfpageattr{/Group <</S /Transparency /CS /DeviceRGB>>}\n"
            "\\begin{document}\\rule{1cm}{1cm}\\end{document}\n"
        )
    cases = {
        "grouped": (
            "\\texttt{\\ckvalue[,d]{results/metrics.json}{big}}",
            "\\texttt{1,234,567}",
        ),
        "bold": (
            "\\textbf{\\ckvalue[.2f]{results/metrics.json}{rmse}}",
            "\\textbf{0.12}",
        ),
        "italic": (
            "\\itshape\\ckvalue[.2f]{results/metrics.json}{rmse}",
            "\\itshape 0.12",
        ),
        "unformatted": (
            "\\texttt{\\ckvalue{results/metrics.json}{half}}",
            "\\texttt{0.5}",
        ),
        "unknown": (
            "\\texttt{\\ckvalue[.2q]{results/metrics.json}{half}}",
            "\\texttt{0.5}",
        ),
        "negative": (
            "\\texttt{\\ckvalue[.2f]{results/metrics.json}{neg}}",
            "\\texttt{$-$0.14}",
        ),
        "surround": (
            "\\mathsurround=4pt\\ckvalue[.1m]{results/metrics.json}{neg}",
            "\\ckvalue[.1m]{results/metrics.json}{neg}",
        ),
        "math": (
            "\\texttt{$\\ckvalue[.2f]{results/metrics.json}{neg}$}",
            "$-0.14$",
        ),
        "option": (
            "\\texttt{\\ckvalue[mode=math]{results/metrics.json}{half}}",
            "$0.5$",
        ),
    }
    with open("paper/fonts.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{calkit}\n"
            "\\begin{document}\n"
            + "".join(
                f"\\setbox0\\hbox{{{shown}}}\\setbox2\\hbox{{{typed}}}\n"
                f"\\typeout{{Width {name}: \\the\\wd0/\\the\\wd2}}\n"
                for name, (shown, typed) in cases.items()
            )
            + "\\ckfigure[width=1cm]{figures/a.pdf}\n"
            "\\ckfigure[width=1cm]{figures/b.pdf}\n"
            "\\end{document}\n"
        )
    # Some siunitx settings only work in math, and siunitx's version 2 lacks
    # the options to match text
    for name, preamble, shown in [
        (
            "mathfont",
            "\\usepackage{calkit}\n"
            "\\sisetup{exponent-product=\\mathbin{\\cdot}}\n",
            "$\\ckvalue[.1m]{results/metrics.json}{neg}$",
        ),
        (
            "siunitx2",
            "\\usepackage{siunitx}[=v2]\n\\usepackage{calkit}\n",
            "\\ckvalue{results/metrics.json}{neg}",
        ),
    ]:
        with open(f"paper/{name}.tex", "w") as f:
            f.write(
                f"\\documentclass{{article}}\n{preamble}"
                f"\\begin{{document}}\n\\setbox0\\hbox{{\\texttt{{{shown}}}}}\n"
                "\\setbox2\\hbox{$-1.4\\cdot10^{-1}$}\n"
                "\\typeout{Width all: \\the\\wd0/\\the\\wd2}\nText.\n"
                "\\end{document}\n"
            )
    for name in ["group", "fonts", "mathfont", "siunitx2"]:
        out = subprocess.run(
            ["calkit", "latex", "build", f"paper/{name}.tex"],
            capture_output=True,
            text=True,
        )
        assert out.returncode == 0, out.stderr
        if name == "group":
            shutil.copy("paper/group.pdf", "figures/a.pdf")
            shutil.copy("paper/group.pdf", "figures/b.pdf")
    with open("paper/fonts.log", errors="replace") as f:
        log = f.read()
    widths = {
        name: (shown, typed)
        for name, shown, typed in re.findall(
            r"Width (\w+): ([\d.]+pt)/([\d.]+pt)", log
        )
    }
    assert widths.keys() == cases.keys()
    for name, (shown, typed) in widths.items():
        assert shown == typed, name
    assert "_calkit/figures/b.pdf" in log
    # TeX wraps its log's lines
    assert "multiple pdfs with page group" not in log.replace("\n", "")
    with open("paper/mathfont.log", errors="replace") as f:
        m = re.search(r"Width all: (\S+)/(\S+)", f.read())
    assert m is not None and m.group(1) == m.group(2)
    # A Word copy has the same signs, as text, and its figure, though the
    # document leaves loading graphicx to calkit, and inputs a document of
    # its own
    soffice = calkit.docx.find_soffice()
    if soffice and calkit.docx.libreoffice_has_math(soffice):
        with open("paper/word.tex", "w") as f:
            f.write(
                "\\documentclass{article}\n\\usepackage{standalone}\n"
                "\\usepackage{calkit}\n\\begin{document}\n\\input{child}\n"
                "Signs: \\ckvalue[.1m]{results/metrics.json}{neg}.\n\n"
                "\\ckfigure[width=1cm]{figures/plot.png}\n"
                "\\end{document}\n"
            )
        with open("paper/child.tex", "w") as f:
            f.write(
                "\\documentclass{standalone}\n\\begin{document}\nChild.\n"
                "\\end{document}\n"
            )
        for args in [
            ["build", "paper/word.tex"],
            [
                "to-docx",
                "--engine=libreoffice",
                "--output=word.docx",
                "paper/word.tex",
            ],
        ]:
            out = subprocess.run(
                ["calkit", "latex", *args], capture_output=True, text=True
            )
            assert out.returncode == 0, out.stdout + out.stderr
        with zipfile.ZipFile("word.docx") as z:
            assert any(n.startswith("word/media/") for n in z.namelist())
            xml = z.read("word/document.xml").decode()
        shown = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", xml))
        assert "".join(shown.split()) == (
            "Child.Signs:\u22121.4\u00d710\u22121."
        )


@skipif_windows_default_tex
def test_build_ck_release(tmp_dir):
    import pypdfium2

    import calkit.releases

    def build() -> tuple[str, str]:
        out = subprocess.run(
            ["calkit", "latex", "build", "paper/main.tex"],
            capture_output=True,
            text=True,
        )
        assert out.returncode == 0, out.stderr
        pdf = pypdfium2.PdfDocument("paper/main.pdf")
        try:
            text = " ".join(pdf[0].get_textpage().get_text_range().split())
        finally:
            pdf.close()
        return out.stdout, text

    subprocess.check_call(["calkit", "init"])
    bib = "@article{liu2025, title={Orbits}, author={Liu, A.}, year={2025}}\n"
    with open("references.bib", "w") as f:
        f.write(bib)
    ck_info = calkit.load_calkit_info()
    ck_info["references"] = [{"path": "references.bib"}]
    calkit.save_calkit_info(ck_info)
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "Orbits decay \\cite{liu2025}.\n"
            "\\section{Data availability}\n"
            "\\ckrelease\nRaw data: on request.\n\n"
            "Archived: \\ckrelease* and [sic]. First: \\ckrelease*[v0.1].\n"
            "\\bibliographystyle{plain}\n"
            "\\bibliography{../references}\n"
            "\\end{document}\n"
        )
    # Before there's a release, it builds, saying what's missing
    stdout, text = build()
    assert "The project has no release with a DOI to cite" in stdout
    assert "Release 'v0.1' is not in calkit.yaml" in stdout
    assert "Orbits decay [1]." in text
    assert (
        "All the code and data to reproduce these results is available "
        "from ??. Raw data: on request. Archived: ?? and [sic]. First: ??."
    ) in text
    with open("paper/main.log", errors="replace") as f:
        log = " ".join(f.read().split())
    assert "The project's latest release hasn't been brought in yet" in log
    assert "Release v0.1 hasn't been brought in yet" in log
    # A draft release, as 'calkit new release --draft' records it, is cited
    # by its entry in the references, like any other
    for name, record_id in [("v0.1", 11), ("v0.2", 12)]:
        doi = f"10.0000/draft.{record_id}"
        bib = calkit.releases.add_bibtex_entry(
            bib,
            calkit.releases.create_bibtex(
                authors=[{"first_name": "Jane", "last_name": "Doe"}],
                release_date=f"2026-12-{record_id}",
                title=f"Test project {name} & more at 50%",
                doi=doi,
                record_id=record_id,
                service="caltechdata",
            ),
        )
        ck_info.setdefault("releases", {})[name] = {
            "kind": "project",
            "path": ".",
            "date": f"2026-12-{record_id}",
            "publisher": "caltechdata",
            "record_id": record_id,
            "doi": doi,
        }
    calkit.save_calkit_info(ck_info)
    with open("references.bib", "w") as f:
        f.write(bib)
    stdout, text = build()
    assert "print as ??" not in stdout
    with open("paper/_calkit/values.tex") as f:
        values = f.read()
    assert "\\cksetrelease{}{Doe2026_12}\n" in values
    assert "\\cksetrelease{v0.1}{Doe2026_11}\n" in values
    assert (
        "All the code and data to reproduce these results is available "
        "from [2]. Raw data: on request. Archived: [2] and [sic]. First: [1]."
    ) in text
    assert "Orbits decay [3]." in text
    assert "[2] Jane Doe. Test project v0.2 & more at 50%" in text


@skipif_windows_default_tex
def test_build_output_and_aux_dirs(tmp_dir):
    # --output-dir / --aux-dir are given relative to the current directory but
    # latexmk runs with -cd, so the build command must translate them to the
    # .tex file's frame. The PDF should land in <output-dir> and aux files in
    # <aux-dir>, both resolved from the project root.
    os.makedirs("paper", exist_ok=True)
    with open("paper/main.tex", "w") as f:
        f.write(
            r"""\documentclass{article}
            \begin{document}
            Hello, world!
            \end{document}
            """
        )
    subprocess.check_call(
        [
            "calkit",
            "latex",
            "build",
            "--output-dir",
            "paper/build",
            "--aux-dir",
            "paper/aux",
            "paper/main.tex",
        ]
    )
    assert os.path.isfile("paper/build/main.pdf")
    assert not os.path.isfile("paper/main.pdf")
    assert os.path.isfile("paper/aux/main.aux")
    # Wherever a latexmkrc, as a pipeline stage passes one, or a
    # pass-through -outdir puts the PDF, it gets an ID
    with open("paper/latexmkrc", "w") as f:
        f.write("$out_dir = 'rc-out';\n")
    for args, pdf in [
        (["--latexmk-rc", "paper/latexmkrc"], "paper/rc-out/main.pdf"),
        (["--latexmk-arg=-outdir=arg-out"], "paper/arg-out/main.pdf"),
    ]:
        subprocess.check_call(
            ["calkit", "latex", "build", *args, "paper/main.tex"]
        )
        with open(pdf, "rb") as f:
            assert f.read().count(b"/ID [<") == 1, pdf


@pytest.mark.xdist_group("texlive")
def test_build_texlive_env(tmp_dir, texlive_user_home, monkeypatch):
    monkeypatch.setenv("CALKIT_USER_HOME", texlive_user_home)
    subprocess.check_call(["git", "init", "-q"])
    calkit.save_calkit_info(
        {
            "name": "tex",
            "environments": {"tex": {"kind": "texlive"}},
            "pipeline": {
                "stages": {
                    "build-paper": {
                        "kind": "latex",
                        "target_path": "paper/main.tex",
                        "environment": "tex",
                    }
                }
            },
        }
    )
    os.makedirs("paper")
    # siunitx needs array.sty, from tools, which the document doesn't name,
    # so that's read from siunitx itself. A package named by a macro can't
    # be read from the source, so that's added after a failed compile.
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            # As a class testing for fonts does, which would otherwise
            # leave an error waiting for an answer
            "\\errorstopmode\\typeout{Mode \\the\\interactionmode}\n"
            "\\usepackage{amsmath}\n"
            "\\usepackage{siunitx} % \\usepackage{nonexistent}\n"
            "\\newcommand{\\tablepkg}{booktabs}\n"
            "\\usepackage{\\tablepkg}\n"
            "\\begin{document}\n\\SI{3}{\\meter}, $\\text{a}$\n"
            "\\end{document}\n"
        )
    subprocess.check_call(
        ["calkit", "latex", "build", "-e", "tex", "paper/main.tex"]
    )
    assert os.path.isfile("paper/main.pdf")
    # Still nonstop mode (1) after the document asks for error stop mode
    with open("paper/main.log", encoding="utf-8", errors="replace") as f:
        assert "Mode 1" in f.read()
    # What it was missing is recorded in the lock, and the spec stays as
    # written
    env = calkit.load_calkit_info()["environments"]["tex"]
    assert env == {"kind": "texlive"}
    with open(".calkit/env-locks/tex.json") as f:
        lock = json.load(f)
    assert {"amsmath", "booktabs", "siunitx", "tools"} <= set(lock["added"])
    assert set(lock["added"]) <= set(lock["packages"])
    # Relocking it explicitly keeps them
    subprocess.check_call(["calkit", "update", "env", "-n", "tex", "--lock"])
    with open(".calkit/env-locks/tex.json") as f:
        assert json.load(f)["added"] == lock["added"]
    # A stage builds in it, with the lock as a dependency, and nothing is
    # out of date afterwards
    os.remove("paper/main.pdf")
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("paper/main.pdf")
    with open("dvc.yaml") as f:
        assert ".calkit/env-locks/tex.json" in f.read()
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date" in out
    # The editor builds it the way the stage does, writing the same PDF from
    # the same sources, so the stage stays up to date, with SyncTeX pointing
    # at the source here, and building an edit there leaves the stage out
    # of date until it runs
    settings = calkit.resources.get_latex_workshop_settings(
        {}, [(".", calkit.load_calkit_info())]
    )
    tool = settings["latex-workshop.latex.tools"][0]
    doc_fpath = os.path.abspath("paper/main.tex")
    with open("paper/main.pdf", "rb") as f:
        pdf = f.read()
    editor_cmd = [tool["command"]] + [
        a.replace("%DOC_EXT%", doc_fpath) for a in tool["args"]
    ]
    editor_cwd = tool["cwd"].replace("%WORKSPACE_FOLDER%", os.getcwd())
    subprocess.check_call(editor_cmd, cwd=editor_cwd)
    with open("paper/main.pdf", "rb") as f:
        assert f.read() == pdf
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date" in out
    with open(doc_fpath, "a") as f:
        f.write("% An edit\n")
    subprocess.check_call(editor_cmd, cwd=editor_cwd)
    with gzip.open("paper/main.synctex.gz", "rt") as f:
        inputs = [
            line.split(":", 2)[2].strip()
            for line in f
            if line.startswith("Input:")
        ]
    assert os.path.samefile(inputs[0], doc_fpath)
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date" not in out
    subprocess.check_call(["calkit", "run"])
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date" in out
    # The store can be filled without a project, e.g., for an image
    out = subprocess.check_output(["calkit", "latex", "warm-cache"], text=True)
    assert "TeX Live is ready" in out
    # Converting it from the source gets TeX4ht without locking it, since
    # it isn't part of the pipeline
    soffice = calkit.docx.find_soffice()
    if soffice and calkit.docx.libreoffice_has_math(soffice):
        with open(".calkit/env-locks/tex.json") as f:
            lock = json.load(f)
        subprocess.check_call(
            [
                "calkit",
                "latex",
                "to-docx",
                "--engine",
                "libreoffice",
                "--output",
                "main.docx",
                "paper/main.pdf",
            ]
        )
        assert os.path.isfile("main.docx")
        with open(".calkit/env-locks/tex.json") as f:
            assert json.load(f) == lock
        out = subprocess.check_output(["calkit", "status"], text=True)
        assert "Pipeline is up to date" in out
        # Without Pandoc, inline math TeX4ht made Word math of is only
        # exported, rather than failing to be read back for a later merge
        from typer.testing import CliRunner

        from calkit.cli.main import app

        with open("paper/main.tex", "w") as f:
            f.write(
                "\\documentclass{article}\n\\begin{document}\n"
                "The speed is $u^2 + v$ here.\n\\end{document}\n"
            )
        monkeypatch.setattr(calkit.docx, "find_pandoc", lambda: None)
        res = CliRunner().invoke(
            app,
            [
                "latex",
                "to-docx",
                "--engine",
                "libreoffice",
                "--output",
                "no-pandoc.docx",
                "paper/main.pdf",
            ],
        )
        assert res.exit_code == 0, res.output
        assert os.path.isfile("no-pandoc.docx")


def test_get_texlive_env(tmp_dir, monkeypatch):
    from calkit.cli import latex as cli_latex

    # Removed afterward, since the project's variables are set in-process
    monkeypatch.setenv("CK_TEX_TEST", "")
    monkeypatch.delenv("CK_TEX_TEST")
    tex = {"kind": "texlive"}
    calkit.save_calkit_info(
        {
            "env_vars": {"CK_TEX_TEST": "1"},
            "environments": {
                "tex": tex,
                "old": {"kind": "texlive", "release": 2024},
                "auto": {
                    "kind": "switch",
                    "switch": [
                        {
                            "when": [{"env_var_set": "CK_TEX_TEST"}],
                            "use": "tex",
                        },
                        {"use": "old"},
                    ],
                },
            },
        }
    )
    # A switch picks by the project's variables, as in 'calkit xenv'
    assert cli_latex._get_texlive_env("auto") == ("tex", tex)
    assert os.environ["CK_TEX_TEST"] == "1"
    # Without an environment, the machine's TeX if it has one, else Calkit's
    # default TeX Live, locked in the store rather than the project
    from calkit.environments import texlive as env_texlive

    for installed, expected in [
        (True, None),
        (
            False,
            (env_texlive.DEFAULT_ENV_NAME, env_texlive.DEFAULT_ENVIRONMENT),
        ),
    ]:
        monkeypatch.setattr(calkit, "check_dep_exists", lambda d: installed)
        assert cli_latex._get_texlive_env(None) == expected
    assert env_texlive.get_lock_fpath(
        env_texlive.DEFAULT_ENV_NAME, env_texlive.DEFAULT_ENVIRONMENT
    ) == os.path.join(env_texlive.get_store_dir(), "default-lock.json")
    assert env_texlive.get_lock_fpath("tex", tex) == os.path.join(
        ".calkit", "env-locks", "tex.json"
    )


def test_build_localizes_synctex(tmp_dir, monkeypatch):
    import gzip

    from calkit.cli import latex as cli_latex

    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write("\\documentclass{article}\n")
    with open("paper/latexmkrc", "w") as f:
        f.write("$out_dir = 'build';\n")

    # Stands in for a container build whose rc sends output to paper/build
    def run_latexmk(*args, **kwargs):
        os.makedirs("paper/build", exist_ok=True)
        with gzip.open("paper/build/main.synctex.gz", "wt") as f:
            f.write("SyncTeX Version:1\nInput:1:/work/paper/main.tex\n")
        return 0

    monkeypatch.setattr(cli_latex, "_tex_cmd", lambda cmd, **kwargs: cmd)
    monkeypatch.setattr(cli_latex, "_get_texlive_env", lambda *a, **kw: None)
    monkeypatch.setattr(cli_latex, "_run_latexmk", run_latexmk)
    cli_latex.build("paper/main.tex", latexmk_rc_path="paper/latexmkrc")
    with gzip.open("paper/build/main.synctex.gz", "rt") as f:
        text = f.read()
    here = os.path.realpath("paper/main.tex").replace(os.sep, "/")
    assert f"Input:1:{here}" in text


def test_build_dirs_relative_to_tex_dir(
    tmp_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from calkit.cli import latex as cli_latex

    os.makedirs("pubs/paper")
    with open("pubs/paper/main.tex", "w") as f:
        f.write("\\documentclass{article}\n")
    with open("main.tex", "w") as f:
        f.write("\\documentclass{article}\n")
    cmds: list[list[str]] = []
    monkeypatch.setattr(cli_latex, "_tex_cmd", lambda cmd, **kwargs: cmd)
    monkeypatch.setattr(cli_latex, "_get_texlive_env", lambda *a, **kw: None)
    monkeypatch.setattr(
        cli_latex, "_run_latexmk", lambda cmd, **kwargs: cmds.append(cmd)
    )
    # Like Windows, which resolves 'aux' to a DOS device
    relpath = os.path.relpath

    def device_relpath(path: str, start: str = os.curdir) -> str:
        if os.path.basename(os.path.normpath(path)).lower() == "aux":
            raise ValueError("path is on mount '\\\\.\\aux', start on 'C:'")
        return relpath(path, start)

    monkeypatch.setattr(os.path, "relpath", device_relpath)
    for tex, output_dir, aux_dir, expected in [
        ("pubs/paper/main.tex", None, "aux", ["-auxdir=../../aux"]),
        (
            "pubs/paper/main.tex",
            "pubs/paper/build",
            "pubs/paper/aux",
            ["-outdir=build", "-auxdir=aux"],
        ),
        (
            "pubs/paper/main.tex",
            "pubs/paper",
            "pubs/other/aux",
            ["-outdir=.", "-auxdir=../other/aux"],
        ),
        ("main.tex", "build", "aux", ["-outdir=build", "-auxdir=aux"]),
        ("main.tex", None, "./AUX/", ["-auxdir=AUX"]),
    ]:
        cmds.clear()
        cli_latex.build(tex, output_dir=output_dir, aux_dir=aux_dir)
        dirs = [a for a in cmds[0] if a.startswith(("-outdir=", "-auxdir="))]
        assert dirs == expected, (tex, output_dir, aux_dir)


def test_build_as_stage(
    tmp_dir: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from calkit.cli import latex as cli_latex

    # Beside a folder that isn't in a project
    os.makedirs("project")
    os.makedirs("elsewhere")
    with open("elsewhere/a.tex", "w") as f:
        f.write("\\documentclass{article}\n")
    monkeypatch.chdir("project")
    root = os.getcwd()
    tex = {"kind": "texlive"}
    calkit.save_calkit_info(
        {
            "environments": {
                "tex": tex,
                "tex2": tex,
                "dock": {"kind": "docker", "image": "texlive/texlive"},
            },
            "pipeline": {
                "stages": {
                    "paper": {
                        "kind": "latex",
                        "environment": "tex",
                        "target_path": "paper/main.tex",
                        "output_dir": "build",
                        "verbose": True,
                        "latexmk_args": ["-lualatex"],
                    },
                    "thesis": {
                        "kind": "latex",
                        "environment": "tex2",
                        "wdir": "thesis",
                        "target_path": "main.tex",
                    },
                    "slides": {
                        "kind": "latex",
                        "environment": "dock",
                        "target_path": "slides/main.tex",
                    },
                    "paper-arxiv": {
                        "kind": "latex",
                        "environment": "tex2",
                        "target_path": "paper/main.tex",
                    },
                }
            },
        }
    )
    for doc in [
        "paper/main.tex",
        "thesis/main.tex",
        "slides/main.tex",
        "x.tex",
    ]:
        os.makedirs(os.path.dirname(doc) or ".", exist_ok=True)
        with open(doc, "w") as f:
            f.write("\\documentclass{article}\n")
    runs: list[tuple[list[str], str | None, str]] = []
    monkeypatch.setattr(cli_latex, "_tex_cmd", lambda cmd, **kwargs: cmd)
    monkeypatch.setattr(cli_latex, "_get_texlive_env", lambda *a, **kw: None)
    monkeypatch.setattr(
        cli_latex,
        "_run_latexmk",
        lambda cmd, **kwargs: runs.append(
            (cmd, kwargs["environment"], os.getcwd())
        ),
    )
    # Each document builds as its own stage does, from wherever, with what
    # the editor adds after the stage's options, including a Docker stage's,
    # which builds in its container rather than natively, with or without
    # --as-stage
    for (doc, env, cwd, latexmk_args), as_stage in itertools.product(
        [
            ("paper/main.tex", "tex", root, ["-lualatex", "-file-line-error"]),
            ("thesis/main.tex", "tex2", "thesis", ["-file-line-error"]),
            ("slides/main.tex", "dock", root, ["-file-line-error"]),
        ],
        [True, False],
    ):
        monkeypatch.chdir(root)
        runs.clear()
        cli_latex.build(
            os.path.join(root, doc),
            as_stage=as_stage,
            verbose=True,
            latexmk_args=["-file-line-error"],
        )
        assert os.path.samefile(os.getcwd(), root), doc
        cmd, ran_env, ran_cwd = runs[0]
        assert ran_env == env, doc
        assert os.path.samefile(ran_cwd, os.path.join(root, cwd)), doc
        assert os.path.normpath(cmd[-1]) == os.path.relpath(doc, cwd), doc
        assert cmd[-1 - len(latexmk_args) : -1] == latexmk_args, doc
        assert "-silent" not in cmd
        assert ("-outdir=../build" in cmd) == (doc == "paper/main.tex")
        # Of two stages building it, the first is used, saying so
        out = capsys.readouterr().out
        assert ("Stages 'paper' and 'paper-arxiv' all build" in out) == (
            doc == "paper/main.tex"
        )
    # Naming the environment builds as told, where it's run from
    monkeypatch.chdir(os.path.join(root, "paper"))
    runs.clear()
    cli_latex.build("main.tex", environment="tex2")
    assert runs[0][1] == "tex2"
    assert runs[0][0][-1] == "main.tex"
    assert "-lualatex" not in runs[0][0]
    assert os.path.samefile(runs[0][2], os.path.join(root, "paper"))
    # A document no stage builds gets the default TeX, since there's more
    # than one TeX Live environment, or else the only one, or without
    # --as-stage, the default TeX, as outside a project
    for doc, as_stage in [
        ("../x.tex", True),
        ("../x.tex", False),
        ("../../elsewhere/a.tex", False),
    ]:
        runs.clear()
        cli_latex.build(doc, as_stage=as_stage)
        assert runs[0][1] is None, doc
        assert os.path.basename(runs[0][0][-1]) == os.path.basename(doc), doc
        if as_stage:
            assert os.path.samefile(runs[0][2], root)
        monkeypatch.chdir(os.path.join(root, "paper"))
    info = calkit.load_calkit_info(wdir=root)
    del info["environments"]["tex2"]
    calkit.save_calkit_info(info, wdir=root)
    runs.clear()
    cli_latex.build(os.path.join(root, "x.tex"), as_stage=True)
    assert runs[0][1] == "tex"
    # Or a switch picking it, or one picking TeX Live defined in place
    for switch_to, env in [("tex", "tex"), ({"kind": "texlive"}, "pick")]:
        info["environments"]["pick"] = {
            "kind": "switch",
            "switch": [{"use": switch_to}],
        }
        if env == "pick":
            del info["environments"]["tex"]
        calkit.save_calkit_info(info, wdir=root)
        runs.clear()
        cli_latex.build(os.path.join(root, "x.tex"), as_stage=True)
        assert runs[0][1] == env
    # The stage says where it builds and in what
    with pytest.raises(typer.Exit):
        cli_latex.build("x.tex", as_stage=True, environment="tex")
    with pytest.raises(typer.Exit):
        cli_latex.build("../elsewhere/a.tex", as_stage=True)


def test_to_docx(tmp_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from calkit.cli.main.core import app

    root = os.getcwd()
    calkit.save_calkit_info(
        {
            "name": "test",
            "pipeline": {
                "stages": {
                    "paper": {
                        "kind": "latex",
                        "environment": "tex",
                        "target_path": "paper/main.tex",
                        "output_dir": "build",
                    },
                    "thesis": {
                        "kind": "latex",
                        "environment": "tex",
                        "wdir": "thesis",
                        "target_path": "main.tex",
                    },
                }
            },
        }
    )
    for tex_path in ["paper.tex", "paper/main.tex", "thesis/main.tex"]:
        os.makedirs(os.path.dirname(tex_path) or ".", exist_ok=True)
        with open(tex_path, "w") as f:
            f.write("\\documentclass{article}\n")
    # A PDF a stage builds, under its output_dir or wdir, is made current
    # by running the stage from the project, from anywhere, and otherwise
    # has to exist. Nothing builds the PDFs here, so it stops before
    # exporting.
    runs: list[tuple[str, str]] = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: runs.append((cmd[-1], kwargs.get("cwd") or ".")),
    )
    for cwd, pdf_path, stage, expected in [
        (".", "build/main.pdf", "paper", "build/main.pdf"),
        ("paper", "../build/main.pdf", "paper", "build/main.pdf"),
        (".", "thesis/main.pdf", "thesis", "thesis/"),
        (".", "paper.pdf", None, "paper.pdf does not"),
    ]:
        monkeypatch.chdir(os.path.join(root, cwd))
        runs.clear()
        result = CliRunner().invoke(app, ["latex", "to-docx", pdf_path])
        assert result.exit_code != 0, pdf_path
        assert expected in result.output, (pdf_path, result.output)
        assert [r[0] for r in runs] == ([stage] if stage else []), pdf_path
        for _, ran_in in runs:
            assert os.path.samefile(ran_in, root), pdf_path


def _commit(message: str) -> None:
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "commit",
            "-qm",
            message,
        ]
    )


def test_latex_diff_setup(tmp_dir, monkeypatch):
    # Everything up to running latexdiff itself, which needs TeX Live and
    # so can't run in CI: which revision gets compared, and that the
    # worktree it checks out is always cleaned up
    from calkit.cli import latex as cli_latex
    from calkit.cli.latex import DIFF_TMP_DIR
    from calkit.latex import default_base_ref, get_diff_path

    tex_cmds: list[list[str]] = []
    builds: list[dict] = []
    build_diff = cli_latex._build_diff

    def stop_at_tex_cmd(cmd: list[str], **kwargs: object) -> list[str]:
        tex_cmds.append(cmd)
        raise RuntimeError("stop before running latexdiff")

    def record_build(**kwargs: object) -> None:
        builds.append(kwargs)
        build_diff(**kwargs)  # type: ignore[arg-type]

    subprocess.check_call(["git", "init", "-q", "-b", "main", "."])
    os.makedirs("paper", exist_ok=True)
    with open("paper/main.tex", "w") as f:
        f.write("\\documentclass{article}\n\\begin{document}\nHi\n\\end{doc")
        f.write("ument}\n")
    _commit("first")
    base_sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.check_call(["git", "checkout", "-qb", "change"])
    with open("paper/main.tex", "a") as f:
        f.write("% edited\n")
    _commit("second")
    # The merge base, not the tip: work that lands on the default branch
    # after a branch starts isn't part of that branch's change
    repo = calkit.git.get_repo()
    assert default_base_ref(repo) == base_sha
    subprocess.check_call(["git", "checkout", "-q", "main"])
    with open("other.txt", "w") as f:
        f.write("landed later\n")
    _commit("third")
    subprocess.check_call(["git", "checkout", "-q", "change"])
    assert default_base_ref(repo) == base_sha
    # Diffs live with the project's other derived files, following
    # executed notebooks, so saving the project tracks them with DVC. A
    # directory per pair, with the document's own path inside it, so two
    # documents both called main.tex don't collide
    assert (
        get_diff_path("paper/main.tex", "v1", "v2")
        == ".calkit/latex-diffs/v1..v2/paper/main.pdf"
    )
    assert (
        get_diff_path("pubs/paper-2/main.tex", "v1", "v2")
        == ".calkit/latex-diffs/v1..v2/pubs/paper-2/main.pdf"
    )
    # A comparison against the working tree can't be reproduced from two
    # commits, so it stays out of the tracked tree
    assert (
        get_diff_path("main.tex", "main")
        == ".calkit/local/latex-diffs/main..working/main.pdf"
    )
    # A ref name is one path component here, whatever it carries
    assert (
        get_diff_path("paper/main.tex", "release/1.0", "release/2.0")
        == ".calkit/latex-diffs/release-1.0..release-2.0/paper/main.pdf"
    )
    # A document that doesn't exist at the base revision is an error, and
    # the checked-out copy is removed either way
    subprocess.check_call(["git", "checkout", "-qb", "new-doc"])
    os.makedirs("paper2", exist_ok=True)
    with open("paper2/new.tex", "w") as f:
        f.write("\\documentclass{article}\n")
    _commit("new document")
    result = subprocess.run(
        ["calkit", "latex", "diff", "paper2/new.tex", "--from", base_sha],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "does not exist at" in result.stderr
    assert not os.listdir(DIFF_TMP_DIR)
    assert DIFF_TMP_DIR not in subprocess.check_output(
        ["git", "worktree", "list"], text=True
    )
    # An unknown revision fails before touching anything
    result = subprocess.run(
        ["calkit", "latex", "diff", "paper2/new.tex", "--from", "nope"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "was not found" in result.stderr
    result = subprocess.run(
        ["calkit", "latex", "diff", "paper2/missing.tex"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "does not exist" in result.stderr
    # latexdiff gets POSIX paths, since it may run in a Linux container,
    # whose shell would drop a Windows path's backslashes
    monkeypatch.setattr(cli_latex, "_tex_cmd", stop_at_tex_cmd)
    monkeypatch.setattr(cli_latex, "_get_texlive_env", lambda *a, **kw: None)
    monkeypatch.setattr(cli_latex, "_build_diff", record_build)
    # However the document is spelled, e.g., as tab completion writes it
    for tex_file in ["paper/main.tex", os.path.join(".", "paper", "main.tex")]:
        tex_cmds.clear()
        builds.clear()
        with pytest.raises(RuntimeError):
            cli_latex.diff(tex_file, from_ref=base_sha)
        sides = tex_cmds[0][-2:]
        assert sides[0].endswith("/base/paper/main.tex"), sides
        assert sides[1].endswith("/working/paper/main.tex"), sides
        assert not any("\\" in side for side in sides), sides
        # Each side's root is what's left of it without the document, so
        # its sources are found and hashed
        assert builds[0]["tex_file_fpath"] == "paper/main.tex"
        assert not os.listdir(DIFF_TMP_DIR)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Stands in for TeX with shell scripts"
)
def test_latex_diff_dvc_inputs(tmp_dir, tmp_path_factory):
    # Stand-ins for latexdiff and latexmk record what they were given and
    # build a "PDF" from the figures the marked-up document names, so this
    # runs without TeX Live
    import shutil

    from calkit.cli.latex import DIFF_TMP_DIR
    from calkit.latex import get_diff_path

    stubs = tmp_path_factory.mktemp("stubs")
    with open(stubs / "latexdiff", "w") as f:
        f.write(
            "#!/usr/bin/env bash\n"
            '[ "$1" = --version ] && exit 0\n'
            'echo "$@" > "$RECORD_DIR/latexdiff-args.txt"\n'
            'for a in "$@"; do case "$a" in -*) ;; *) cat "$a";; esac; done\n'
        )
    with open(stubs / "latexmk", "w") as f:
        f.write(
            "#!/usr/bin/env bash\n"
            '[ "$1" = --version ] && exit 0\n'
            'echo "$@" > "$RECORD_DIR/latexmk-args.txt"\n'
            'for a in "$@"; do tex="$a"; case "$a" in '
            '-outdir=*) out="${a#-outdir=}";; esac; done\n'
            'cd "$(dirname "$tex")"\n'
            '[ -n "$SLOW" ] && sleep 1\n'
            '[ -f setup.tex ] && echo present > "$RECORD_DIR/setup.txt"\n'
            'stem=$(basename "$tex" .tex)\n'
            'if [ -n "$FAIL" ]; then\n'
            '  printf "junk\\n! Undefined control sequence.\\nl.3 \\\\oops\\n"'
            ' > "$out/$stem.log"\n'
            '  [ -n "$PARTIAL" ] && : > "$out/$stem.pdf"\n'
            "  exit 12\n"
            "fi\n"
            ': > "$out/$stem.pdf"\n'
            "for fig in $(sed -n 's/.*includegraphics{\\([^}]*\\)}.*/\\1/p'"
            ' "$stem.tex"); do cat "$fig"* >> "$out/$stem.pdf"; done\n'
        )
    for name in ["latexdiff", "latexmk"]:
        os.chmod(stubs / name, 0o755)
    env = os.environ | {
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "RECORD_DIR": str(stubs),
    }
    # A figure tracked with DVC that changes between two revisions
    subprocess.check_call(["git", "init", "-q", "-b", "main", "."])
    subprocess.check_call(["calkit", "dvc", "init", "-q"])
    os.makedirs("paper/figs")
    with open("paper/main.tex", "w", encoding="utf-8") as f:
        f.write("\\documentclass{article}\n")
        f.write("\\newcommand{\\wc}[1]{\\verbatiminput{#1.wcsum}}\n")
        f.write("\\newcommand{\\singlecol}[1]{\\onecolumn{#1}\\twocolumn}\n")
        f.write("\\begin{document}\nGreen\u2019s function\n")
        f.write("\\includegraphics{figs/plot}\n")
        # What latexdiff's figure markup leaves in a table it marked up
        f.write("\\DIFaddendFL \\hline \\DIFaddbeginFL \\label{x}\n")
        f.write("\\singlecol{\n\\input{setup}\n}\n\\end{document}\n")
    with open("paper/.latexmkrc", "w") as f:
        f.write("$aux_dir = 'aux';\n")
    with open("paper/figs/plot.png", "w") as f:
        f.write("old\n")
    subprocess.check_call(["calkit", "dvc", "add", "-q", "paper/figs"])
    # A copy another stage makes, which DVC records but doesn't store
    os.makedirs("shared")
    with open("shared/setup.tex", "w") as f:
        f.write("% setup\n")
    with open("dvc.yaml", "w") as f:
        f.write(
            "stages:\n"
            "  copy-setup:\n"
            "    cmd: cp shared/setup.tex paper/setup.tex\n"
            "    deps: [shared/setup.tex]\n"
            "    outs:\n"
            "      - paper/setup.tex:\n"
            "          cache: false\n"
        )
    with open(".gitignore", "a") as f:
        f.write("/paper/setup.tex\n")
    subprocess.check_call(["calkit", "dvc", "repro", "-q"])
    _commit("first")
    subprocess.check_call(["git", "tag", "v1"])
    with open("paper/figs/plot.png", "w") as f:
        f.write("new\n")
    subprocess.check_call(["calkit", "dvc", "add", "-q", "paper/figs"])
    _commit("second")
    # Neither side can come from the working tree
    shutil.rmtree("paper/figs")
    diff = [
        "calkit",
        "latex",
        "diff",
        "paper/main.tex",
        "--from",
        "v1",
        "-r",
        "paper/.latexmkrc",
    ]
    cmd = diff + [
        "--to",
        "HEAD",
        "--latexdiff-arg",
        "--graphics-markup=new-only",
        "--input",
        "paper/figs/",
        "--input",
        "paper/setup.tex",
        "--keep-tex",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    # Each side shows its own revision's figure: the older side's is
    # repointed at its checkout, since it changed, and the newer side's is
    # fetched into the checkout the document is built in. Relative, so it
    # resolves inside a container too.
    output = get_diff_path("paper/main.tex", "v1", "HEAD")
    with open(output) as f:
        assert f.read() == "old\nnew\n"
    # --keep-tex keeps what latexdiff saw beside the diff PDF, so a
    # --flatten or macro expansion failure can be inspected
    kept_stem = output.removesuffix(".pdf")
    assert not os.path.exists("paper/main-diff.tex")
    with open(f"{kept_stem}-diff.tex", encoding="utf-8") as f:
        marked_up = f.read()
    # A verbatim input named by a macro parameter is broken onto its own
    # line in each checkout rather than by latexdiff's --filter-script,
    # which mangles non-ASCII text
    assert "\\verbatiminput%\n{#1.wcsum}" in marked_up
    assert "Green\u2019s function" in marked_up
    # A figure marker can't come before anything starting a table row
    assert "\\DIFaddendFL \\hline" not in marked_up
    assert "\\hline \\DIFaddbeginFL \\label{x}" in marked_up
    with open(stubs / "latexdiff-args.txt") as f:
        latexdiff_args = f.read()
    assert "--filter-script" not in latexdiff_args
    # A macro wrapping a block is expanded, so latexdiff compares what it
    # wraps rather than one token or a table marked up as text
    assert "--append-textcmd" not in latexdiff_args
    assert (
        "\\onecolumn\\begingroup \n\\input{setup}\n\\endgroup \\twocolumn"
        in (marked_up)
    )
    assert "\\includegraphics{../../base/paper/figs/plot.png}" in marked_up
    assert "\\includegraphics{figs/plot}" in marked_up
    assert not os.path.exists("paper/figs")
    with open(f"{kept_stem}-old.tex", encoding="utf-8") as f:
        old_tex = f.read()
    with open(f"{kept_stem}-new.tex", encoding="utf-8") as f:
        new_tex = f.read()
    assert "\\verbatiminput%\n{#1.wcsum}" in old_tex
    assert "\\verbatiminput%\n{#1.wcsum}" in new_tex
    assert "../../base/paper/figs/plot.png" in old_tex
    assert "../../base/paper/figs/plot.png" not in new_tex
    # The diff is built with the document's rc file, read before the
    # directories Calkit sets so those win, and latexdiff gets its options
    with open(stubs / "latexmk-args.txt") as f:
        latexmk_args = f.read().split()
    rc = latexmk_args[latexmk_args.index("-r") + 1]
    assert rc.endswith("/head/paper/.latexmkrc")
    auxdir = next(a for a in latexmk_args if a.startswith("-auxdir="))
    assert latexmk_args.index("-r") < latexmk_args.index(auxdir)
    # Inside the directory the document is built in, since TeX refuses to
    # write anywhere else and makeindex runs from inside it for glossaries
    assert auxdir == "-auxdir=calkit-latex-diff-aux"
    # An explicit --graphics-markup replaces Calkit's default
    with open(stubs / "latexdiff-args.txt") as f:
        latexdiff_args = f.read().split()
    assert "--graphics-markup=new-only" in latexdiff_args
    assert "--graphics-markup=both" not in latexdiff_args
    # An output DVC doesn't store is copied from the working tree, since no
    # checkout can have it
    with open(stubs / "setup.txt") as f:
        assert f.read() == "present\n"
    assert DIFF_TMP_DIR not in subprocess.check_output(
        ["git", "worktree", "list"], text=True
    )
    # Fetched without --input too, since a directory DVC tracks as a whole
    # beside the document is included
    result = subprocess.run(
        diff + ["--to", "HEAD", "--force"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    with open(output) as f:
        assert f.read() == "old\nnew\n"
    # Changed figures are shown old and new by default, since each side has
    # its own revision's figures
    with open(stubs / "latexdiff-args.txt") as f:
        assert "--graphics-markup=both" in f.read().split()
    # Changing how a comparison between fixed revisions is built rebuilds
    # it, since the pipeline only runs it when something has changed
    head_sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip()
    for markup in ["CFONT", "UNDERLINE"]:
        result = subprocess.run(
            diff + ["--to", head_sha, "--latexdiff-arg", f"--type={markup}"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        with open(stubs / "latexdiff-args.txt") as f:
            assert f"--type={markup}" in f.read()
    # Against the working tree, a changed figure or rc file rebuilds the
    # diff even though the marked-up source is the same
    working_output = get_diff_path("paper/main.tex", "v1")
    os.makedirs("paper/figs")
    # A file of the user's with the marked-up document's name is left alone
    with open("paper/main-diff.tex", "w") as f:
        f.write("mine\n")
    for content in ["newer\n", "newest\n"]:
        with open("paper/figs/plot.png", "w") as f:
            f.write(content)
        result = subprocess.run(diff, capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        with open(working_output) as f:
            assert f.read() == "old\n" + content
    # Building beside the working tree's document leaves nothing behind
    assert not [p for p in os.listdir("paper") if "calkit-latex-diff" in p]
    with open("paper/main-diff.tex") as f:
        assert f.read() == "mine\n"
    # A run that was killed leaves its checkout behind, which the next
    # one clears away
    dead_run = os.path.join(DIFF_TMP_DIR, "999999999")
    os.makedirs(os.path.join(dead_run, "base"))
    # Two at once, e.g., from the editor while the pipeline runs, don't
    # build over each other
    procs = [
        subprocess.Popen(
            diff + ["--force", "-o", f"at-once-{n}.pdf"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env | {"SLOW": "1"},
        )
        for n in range(2)
    ]
    for n, proc in enumerate(procs):
        _, stderr = proc.communicate()
        assert proc.returncode == 0, stderr
        with open(f"at-once-{n}.pdf") as f:
            assert f.read() == "old\nnewest\n"
    assert not os.path.exists(dead_run)
    os.remove(stubs / "latexmk-args.txt")
    os.remove(stubs / "latexdiff-args.txt")
    result = subprocess.run(diff, capture_output=True, text=True, env=env)
    assert "is up to date" in result.stdout
    assert not os.path.exists(stubs / "latexmk-args.txt")
    # Known from what it's made of, so latexdiff doesn't run either
    assert not os.path.exists(stubs / "latexdiff-args.txt")
    # Unless the marked-up document is to be kept, which only latexdiff
    # makes, though the build it would make is still known
    result = subprocess.run(
        diff + ["--keep-tex"], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stderr
    assert os.path.exists(stubs / "latexdiff-args.txt")
    assert not os.path.exists(stubs / "latexmk-args.txt")
    assert os.path.isfile(working_output.removesuffix(".pdf") + "-diff.tex")
    with open("paper/.latexmkrc", "a") as f:
        f.write("$max_repeat = 5;\n")
    result = subprocess.run(diff, capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert os.path.exists(stubs / "latexmk-args.txt")
    # A filter rewrites the marked-up document before it's built, and the
    # working tree's sources are prepared like a checkout's, in a copy
    with open("filter.py", "w") as f:
        f.write(
            "import sys\n"
            "text = sys.stdin.read()\n"
            "sys.stdout.write(text.replace(sys.argv[1], sys.argv[2]))\n"
        )
    filter_args = ["--filter-script", "filter.py"]
    filter_args += ["--filter-arg", "Green", "--filter-arg", "Blue"]
    result = subprocess.run(
        diff + filter_args + ["--keep-tex"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    working_stem = working_output.removesuffix(".pdf")
    with open(f"{working_stem}-diff.tex", encoding="utf-8") as f:
        assert "Green" not in f.read()
    with open(f"{working_stem}-new.tex", encoding="utf-8") as f:
        assert "\\onecolumn\\begingroup" in f.read()
    with open("paper/main.tex", encoding="utf-8") as f:
        assert "\\singlecol{" in f.read()
    # -silent hides why latexmk failed, so the errors LaTeX logged are shown
    result = subprocess.run(
        cmd + ["--force"],
        capture_output=True,
        text=True,
        env=env | {"FAIL": "1"},
    )
    assert result.returncode != 0
    assert "! Undefined control sequence." in result.stderr
    assert "l.3 \\oops" in result.stderr
    assert "exit code 12" in result.stderr
    # A PDF latexmk built despite errors is kept, with a warning, since a
    # diff that's mostly right is more use than none
    result = subprocess.run(
        cmd + ["--force"],
        capture_output=True,
        text=True,
        env=env | {"FAIL": "1", "PARTIAL": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert "! Undefined control sequence." in result.stderr
    assert "built despite the LaTeX errors" in result.stderr
    with open(stubs / "latexmk-args.txt") as f:
        assert "-f" in f.read().split()
    # A failed build beside the working tree's document leaves nothing
    # there, and what a killed one left is cleared away, but not a file of
    # the user's named like it
    os.makedirs("paper/calkit-latex-diff-aux-999999999")
    for name in [
        "main-diff-999999999.tex",
        "main-diff-999999998.tex",
        "other.tex",
        "other-diff-999999999.tex",
    ]:
        with open(f"paper/{name}", "w") as f:
            f.write("left\n")
    result = subprocess.run(
        diff + ["--force"],
        capture_output=True,
        text=True,
        env=env | {"FAIL": "1"},
    )
    assert result.returncode != 0
    assert sorted(p for p in os.listdir("paper") if "-diff" in p) == [
        "main-diff-999999998.tex",
        "main-diff.tex",
    ]
    # With --keep-tex, the log the errors came from is kept too, since the
    # aux directory isn't
    result = subprocess.run(
        diff + ["--force", "--keep-tex"],
        capture_output=True,
        text=True,
        env=env | {"FAIL": "1"},
    )
    assert result.returncode != 0
    kept_log_path = working_output.removesuffix(".pdf") + "-diff.log"
    assert f"From {kept_log_path}:" in result.stderr
    with open(kept_log_path) as f:
        assert "! Undefined control sequence." in f.read()
    for name in ["main-diff-999999998.tex", "other.tex"]:
        os.remove(f"paper/{name}")
    # Detection can't find another stage's uncached output at a revision
    os.remove(stubs / "setup.txt")
    bare = ["calkit", "latex", "diff", "paper/main.tex", "--from", "v1"]
    bare += ["--to", "HEAD", "--force"]
    result = subprocess.run(bare, capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert not os.path.exists(stubs / "setup.txt")
    # But a document the pipeline builds is diffed the way its stage builds
    # it, fetching what the compiled stage depends on
    with open("calkit.yaml", "w") as f:
        f.write(
            "pipeline:\n"
            "  stages:\n"
            "    paper:\n"
            "      kind: latex\n"
            "      target_path: paper/main.tex\n"
            "      latexmkrc_path: paper/.latexmkrc\n"
            "      latexdiff_args: [--type=CFONT]\n"
        )
    with open("dvc.yaml", "a") as f:
        f.write(
            "  paper:\n"
            "    cmd: calkit latex build paper/main.tex\n"
            "    deps: [paper/main.tex, paper/.latexmkrc, paper/setup.tex]\n"
        )
    result = subprocess.run(bare, capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    with open(stubs / "setup.txt") as f:
        assert f.read() == "present\n"
    with open(stubs / "latexdiff-args.txt") as f:
        assert "--type=CFONT" in f.read().split()
    with open(stubs / "latexmk-args.txt") as f:
        latexmk_args = f.read().split()
    assert latexmk_args[latexmk_args.index("-r") + 1].endswith(
        "paper/.latexmkrc"
    )
    # A revision's data comes from a remote through the project's cache, so
    # the next comparison against it needn't download anything
    import hashlib

    remote = tmp_path_factory.mktemp("remote") / "store"
    subprocess.check_call(
        ["calkit", "dvc", "remote", "add", "-d", "r", remote]
    )
    # A local remote is laid out like the cache, and DVC won't push data for
    # a revision from before the remote existed
    shutil.move(".dvc/cache", remote)
    result = subprocess.run(bare, capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    old_md5 = hashlib.md5(b"old\n").hexdigest()
    assert os.path.isfile(f".dvc/cache/files/md5/{old_md5[:2]}/{old_md5[2:]}")
    # What each revision's calkit.sty commands include is fetched as it was
    # then, even with no stage depending on it, at the paths TeX would try
    os.makedirs("results", exist_ok=True)
    os.makedirs("notes")
    with open("notes/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{calkit}\n"
            "\\begin{document}\nX: \\ckvalue{results/m.json}{x}.\n"
            "\\cktable{tables/t}\n\\end{document}\n"
        )
    os.makedirs("tables", exist_ok=True)
    for x in [1, 2]:
        with open("results/m.json", "w") as f:
            json.dump({"x": x}, f)
        with open("tables/t.tex", "w") as f:
            f.write(f"Table {x}\n")
        subprocess.check_call(
            ["calkit", "dvc", "add", "-q", "results/m.json", "tables/t.tex"]
        )
        _commit(f"notes {x}")
        if x == 1:
            subprocess.check_call(["git", "tag", "notes-v1"])
    os.remove("results/m.json")
    os.remove("tables/t.tex")
    result = subprocess.run(
        ["calkit", "latex", "diff", "notes/main.tex", "--from", "notes-v1"]
        + ["--to", "HEAD", "--keep-tex", "--force"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    kept_stem = get_diff_path(
        "notes/main.tex", "notes-v1", "HEAD"
    ).removesuffix(".pdf")
    with open(f"{kept_stem}-old.tex", encoding="utf-8") as f:
        old_tex = f.read()
    with open(f"{kept_stem}-new.tex", encoding="utf-8") as f:
        new_tex = f.read()
    assert "X: \\cknum[]{1}." in old_tex
    assert "Table 1" in old_tex
    assert "X: \\cknum[]{2}." in new_tex
    assert "Table 2" in new_tex


def test_marked_up_digest_ignores_the_header():
    # latexdiff writes both inputs' paths and modification times into a
    # header comment, and the older side is a fresh checkout every time,
    # so hashing the file as-is would report a change on every run
    from calkit.cli.latex import _marked_up_digest

    first = (
        b"\\documentclass{article}\n"
        b"%DIF LATEXDIFF DIFFERENCE FILE\n"
        b"%DIF DEL .calkit/local/latex-diff/base/main.tex   Sun Aug 9 06:56:44 2026\n"
        b"%DIF ADD main.tex                                 Sun Aug 9 06:56:30 2026\n"
        b"\\begin{document}Hi\\end{document}\n"
    )
    second = first.replace(b"06:56:44 2026", b"07:10:02 2026").replace(
        b"06:56:30 2026", b"07:10:01 2026"
    )
    assert _marked_up_digest(first) == _marked_up_digest(second)
    # A real change to the document still registers
    changed = first.replace(b"Hi", b"Hello")
    assert _marked_up_digest(changed) != _marked_up_digest(first)


@skipif_windows_default_tex
def test_latex_diff_of_one_revision_against_itself(tmp_dir):
    # Two revisions that resolve to the same commit is what a pull request
    # diff looks like from the default branch. The pipeline resolves both
    # ends to commits, so this has to be a result rather than an error, or
    # a stage would fail depending on which branch it ran from.
    subprocess.check_call(["git", "init", "-q", "-b", "main", "."])
    os.makedirs("paper", exist_ok=True)
    with open("paper/main.tex", "w") as f:
        f.write("\\documentclass{article}\n\\begin{document}\nHi\n")
        f.write("\\end{document}\n")
    _commit("first")
    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip()
    result = subprocess.run(
        [
            "calkit",
            "latex",
            "diff",
            "paper/main.tex",
            "--from",
            sha,
            "--to",
            sha,
        ],
        capture_output=True,
        text=True,
    )
    assert "Nothing to compare" not in result.stderr
    # A verbatim input that's a macro parameter used to make latexdiff try
    # to open, e.g., '#1.wcsum' and fail
    with open("paper/main.tex", "w") as f:
        f.write("\\documentclass{article}\n\\usepackage{verbatim}\n")
        f.write("\\newcommand{\\wc}[1]{\\verbatiminput{#1.wcsum}}\n")
        f.write("\\begin{document}\nHi\n\\end{document}\n")
    _commit("macro")
    result = subprocess.run(
        ["calkit", "latex", "diff", "paper/main.tex", "--from", sha],
        capture_output=True,
        text=True,
    )
    assert "Couldn't open" not in result.stderr
    assert result.returncode == 0, result.stderr


def test_get_source_date_epoch(tmp_dir, monkeypatch):
    from calkit.core import OUTPUT_SOURCE_DATE_EPOCH
    from calkit.latex import get_source_date_epoch

    # Outside a repo there's nothing to read a date from
    os.makedirs("paper")
    with open(os.path.join("paper", "main.tex"), "w") as f:
        f.write("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
    assert get_source_date_epoch("paper/main.tex") is None
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["git", "add", "paper/main.tex"])
    subprocess.check_call(["git", "commit", "-q", "-m", "Add the paper"])
    committed = subprocess.check_output(
        ["git", "log", "-1", "--format=%ct"], text=True
    ).strip()
    assert get_source_date_epoch("paper/main.tex") == committed
    # One set on purpose wins, but not a pipeline's date for Python's outputs
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1000")
    assert get_source_date_epoch("paper/main.tex") == "1000"
    monkeypatch.setenv("SOURCE_DATE_EPOCH", OUTPUT_SOURCE_DATE_EPOCH)
    assert get_source_date_epoch("paper/main.tex") == committed
    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    # A commit elsewhere doesn't restamp a document it didn't touch
    with open("notes.txt", "w") as f:
        f.write("sup\n")
    subprocess.check_call(["git", "add", "notes.txt"])
    subprocess.check_call(
        ["git", "commit", "-q", "-m", "Add notes", "--date", "2030-01-01"]
    )
    assert get_source_date_epoch("paper/main.tex") == committed
    # Build artifacts are untracked, and say nothing about the source
    with open(os.path.join("paper", "main.log"), "w") as f:
        f.write("log\n")
    assert get_source_date_epoch("paper/main.tex") == committed
    # An edit in the working tree can only have been made now
    with open(os.path.join("paper", "main.tex"), "a") as f:
        f.write("% edit\n")
    assert get_source_date_epoch("paper/main.tex") is None


def test_fetch_missing_packages(tmp_dir, monkeypatch):
    from calkit.cli import latex as cli_latex
    from calkit.latex import find_missing_tex_files

    # What LaTeX says, for a style file, a font it has no metrics or
    # outlines for, and a Lua module
    log = (
        "! LaTeX Error: File `xurl.sty' not found.\n"
        "! Font OT1/pcr/m/n/10=pcrr7t at 10.0pt not loadable: Metric (TFM) "
        "file not found.\n"
        "! LaTeX Error: File `xurl.sty' not found.\n"
        "[\\directlua]:1: module 'pdftexcmds' not found:\n"
        "!pdfTeX error: pdflatex (file ecrm1000): Font ecrm1000 at 600 not "
        "found\n"
        "! Font TU/texgyretermes-regular.otf(0)/m/n/10=[texgyretermes-regular"
        ".otf]/OT at\n 10.0pt not loadable: Metric (TFM) file or installed "
        "font not found.\n"
    )
    assert find_missing_tex_files(log) == [
        "xurl.sty",
        "pcrr7t.tfm",
        "pdftexcmds.lua",
        "ecrm1000.pfb",
        "texgyretermes-regular.otf",
    ]
    # And for a language babel has no file for, and the encoding and
    # outlines a font map names, even where TeX wrapped the line at 79
    # characters
    head = "/pdflatex (file 8r.e"
    log = (
        "! Package babel Error: Unknown option 'english'.\n"
        "(babel)                Suggested actions:\n"
        "!pdfTeX error: pdflatex (file utmr8a.pfb): cannot open Type 1 font "
        "file for reading\n"
        + "!pdfTeX error: /".ljust(79 - len(head), "x")
        + head
        + "\nnc): cannot open encoding file for reading\n"
    )
    assert find_missing_tex_files(log) == [
        "utmr8a.pfb",
        "8r.enc",
        "english.ldf",
    ]
    # pdfTeX counts bytes, so a line with a non-ASCII character in it wraps
    # a character early
    head = "/Jos\u00e9/pdflatex (file 8r.e"
    log = (
        "!pdfTeX error: /".ljust(78 - len(head), "x")
        + head
        + "\nnc): cannot open encoding file for reading\n"
    )
    assert len(log.split("\n")[0]) == 78
    assert find_missing_tex_files(log) == ["8r.enc"]
    # A font that can't be expanded is the EC font the build read, where
    # it recorded what it read, and nothing where it read none
    log = (
        "! pdfTeX error (font expansion): auto expansion is only possible "
        "with scalable \nfonts.\n"
    )
    fls = (
        "INPUT /tl/texmf-dist/fonts/tfm/public/cm/cmr10.tfm\n"
        "INPUT /tl/texmf-dist/fonts/tfm/jknappen/ec/ecss1000.tfm\n"
        "INPUT /tl/texmf-dist/fonts/tfm/jknappen/ec/ecrm1000.tfm\n"
    )
    assert find_missing_tex_files(log, fls) == ["ecss1000.pfb"]
    assert find_missing_tex_files(log) == ["ecrm1000.pfb"]
    assert find_missing_tex_files(log, "INPUT /tl/bbm10.tfm\n") == []
    assert find_missing_tex_files("Output written", fls) == []
    assert find_missing_tex_files("Output written on main.pdf") == []
    os.makedirs("paper")
    log_path = os.path.join("paper", "main.log")
    fdb_path = os.path.join("paper", "main.fdb_latexmk")
    calls: list[list[str]] = []
    # Each build writes the log LaTeX would, missing what isn't installed
    state = {"installed": set(), "unfetchable": set()}

    def latexmk(cmd):
        missing = {"xurl.sty"} - state["installed"]
        missing |= state["unfetchable"]
        with open(log_path, "w") as f:
            for name in missing:
                f.write(f"! LaTeX Error: File `{name}' not found.\n")
        with open(fdb_path, "w") as f:
            f.write("fdb")
        if missing:
            raise subprocess.CalledProcessError(12, cmd)
        return subprocess.CompletedProcess(cmd, 0)

    def run(cmd, **kwargs):
        calls.append(cmd)
        if "printenv" in cmd:
            out = "/work/.calkit/local/texmf\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=out)
        if "latexmk" in cmd:
            captured.append(
                (kwargs.get("capture_output"), kwargs.get("stdin"))
            )
            return latexmk(cmd)
        if "search" in cmd:
            name = cmd[-1].lstrip("/")
            out = f"{name.split('.')[0]}:\n\ttexmf-dist/tex/latex/x/{name}\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=out)
        assert "install" in cmd
        state["installed"] |= {"xurl.sty"}
        # As a font's install does, failing on the map after the files land
        return subprocess.CompletedProcess(cmd, 1, stdout="")

    captured: list[tuple] = []
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(calkit, "check_dep_exists", lambda dep: False)
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "environments": {
                    "tex": {
                        "kind": "docker",
                        "image": calkit.latex.DEFAULT_LATEX_IMAGE,
                    }
                }
            },
            f,
        )

    def build(quiet: bool = False, environment: str | None = "tex"):
        return cli_latex._run_latexmk(
            ["latexmk", "paper/main.tex"],
            env_vars={},
            log_path=log_path,
            fdb_path=fdb_path,
            environment=environment,
            texlive_env=None,
            no_check=False,
            verbose=False,
            quiet=quiet,
        )

    # Fetched into the project and built on the retry, the install's error
    # notwithstanding, with latexmk made to try again
    assert build() == 0
    installs = [c for c in calls if "install" in c]
    assert len(installs) == 1 and installs[0][-1] == "xurl"
    assert os.path.isdir(os.path.join(".calkit", "local", "texmf"))
    # Something fetching doesn't fix fails rather than looping
    state["installed"].clear()
    state["unfetchable"] = {"nope.sty"}
    calls.clear()
    assert build() == 12
    assert len([c for c in calls if "latexmk" in c]) == 2
    # A system TeX is the user's, so nothing is fetched into it
    monkeypatch.setattr(calkit, "check_dep_exists", lambda dep: True)
    calls.clear()
    assert build(environment=None) == 12
    assert not [c for c in calls if "tlmgr" in c]
    # Quiet keeps latexmk's output out of the way, for a caller that reports
    # what went wrong from the log, and with no stdin, anything asking for
    # input fails rather than waiting
    captured.clear()
    build(quiet=True, environment=None)
    assert captured == [(True, subprocess.DEVNULL)]
    # A TeX Live environment gets the engine latexmk will compile with,
    # which a log can't name, since it fails to start
    from calkit.environments import texlive as env_texlive

    added: list[list[str]] = []
    monkeypatch.setattr(
        env_texlive,
        "add_packages",
        lambda name, env, packages: added.append(packages) or packages,
    )
    monkeypatch.setattr(env_texlive, "check", lambda *a, **kw: "view")
    monkeypatch.setattr(
        env_texlive, "get_run_env_vars", lambda view: {"PATH": view}
    )
    state["unfetchable"] = set()
    state["installed"] = {"xurl.sty"}
    for args, expected in [(["-xelatex"], [["xetex"]]), ([], [])]:
        added.clear()
        assert (
            cli_latex._run_latexmk(
                ["latexmk", "-pdf", *args, "paper/main.tex"],
                env_vars={},
                log_path=log_path,
                fdb_path=fdb_path,
                environment="tex",
                texlive_env=("tex", {"kind": "texlive"}),
                no_check=False,
                verbose=False,
            )
            == 0
        )
        assert added == expected
    # A package another build added to the lock since this one's
    # environment was assembled, e.g., in the default one every build here
    # shares, is built with rather than taken as not what's wrong
    locked: dict[str, dict] = {}

    def check(*args, **kwargs):
        if "x" in locked:
            state["installed"] |= {"xurl.sty"}
        return "view"

    def add_by_other_build(name, env, packages):
        locked.update({p: {} for p in packages})
        return []

    monkeypatch.setattr(env_texlive, "check", check)
    monkeypatch.setattr(env_texlive, "add_packages", add_by_other_build)
    monkeypatch.setattr(
        env_texlive, "get_lock_fpath", lambda *args, **kwargs: "lock.json"
    )
    monkeypatch.setattr(
        env_texlive, "read_lock", lambda path: {"packages": dict(locked)}
    )
    monkeypatch.setattr(
        env_texlive,
        "find_packages_for_files",
        lambda lock, files: {f: "x" for f in files},
    )

    def build_texlive():
        return cli_latex._run_latexmk(
            ["latexmk", "-pdf", "paper/main.tex"],
            env_vars={},
            log_path=log_path,
            fdb_path=fdb_path,
            environment=None,
            texlive_env=("texlive", {"kind": "texlive"}),
            no_check=False,
            verbose=False,
        )

    state["installed"] = set()
    calls.clear()
    assert build_texlive() == 0
    assert len([c for c in calls if "latexmk" in c]) == 2
    # But one the build already had isn't
    state["unfetchable"] = {"nope.sty"}
    calls.clear()
    assert build_texlive() == 12
    assert len([c for c in calls if "latexmk" in c]) == 1


def test_from_questions(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("results.json", "w") as f:
        json.dump({"gain": 0.25}, f)
    ck_info = calkit.load_calkit_info()
    ck_info["questions"] = [
        {
            "name": "staging",
            "question": "Does staging help?",
            "answer": "Yes, by {gain:+.2f} on 50% & more_problems.",
            "evidence": [
                {
                    "kind": "value",
                    "path": "results.json",
                    "key": "gain",
                    "name": "gain",
                }
            ],
        }
    ]
    ck_info["pipeline"] = {
        "stages": {
            "qa": {
                "kind": "questions-to-latex",
                "outputs": ["paper/qa.tex"],
                "command_name": "qa",
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # The compiled stage reads its part of calkit.yaml and the evidence
    stage = calkit.pipeline.to_dvc()["qa"]
    assert stage["cmd"] == (
        "calkit latex from-questions --output paper/qa.tex --command qa"
    )
    part = ".calkit/local/file-parts/calkit.yaml/questions/staging.json"
    assert set(stage["deps"]) >= {part, "results.json"}
    assert "calkit.yaml" not in stage["deps"]
    subprocess.check_call(["calkit", "run"])
    with open("paper/qa.tex") as f:
        tex = f.read()
    # Rendered, then escaped for LaTeX
    assert "\\newcommand\\qa" in tex
    assert "Yes, by +0.25 on 50\\% \\& more\\_problems." in tex
    assert "{staging.answer}" in tex and "{1.question}" in tex
    # A change to the evidence reruns the stage
    with open("results.json", "w") as f:
        json.dump({"gain": -0.1}, f)
    subprocess.check_call(["calkit", "run"])
    with open("paper/qa.tex") as f:
        # json2latex braces a hyphen so it can't form a ligature
        assert "Yes, by {-}0.10" in f.read()
    # Editing another part of calkit.yaml leaves it up to date, but editing
    # a question doesn't, which shows as calkit.yaml, since that's what was
    # edited
    ck_info["description"] = "Edited"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    status = calkit.pipeline.get_status(check_environments=False)
    assert "qa" not in status.stale_stages
    ck_info["questions"][0]["notes"] = "Checked twice."
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    status = calkit.pipeline.get_status(check_environments=False)
    modified = status.stale_stages["qa"].modified_inputs
    assert modified == [part]
    assert calkit.file_parts.describe(modified) == [
        "calkit.yaml (questions: staging)"
    ]
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "calkit.yaml (questions: staging)" in out
    subprocess.check_call(["calkit", "run"])
    # A template that can't render fails rather than writing a placeholder
    ck_info["questions"][0]["answer"] = "Up {missing}."
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = subprocess.run(
        ["calkit", "latex", "from-questions", "-o", "x.tex"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and not os.path.exists("x.tex")
    # A bad output path fails before any other output is written
    ck_info["questions"][0]["answer"] = "Yes."
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = subprocess.run(
        ["calkit", "latex", "from-questions", "-o", "a.tex", "-o", "b.txt"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and not os.path.exists("a.tex")
    # The stage reads from the project root, so it can't set a wdir
    ck_info["pipeline"]["stages"]["qa"]["wdir"] = "paper"
    with pytest.raises(Exception, match="wdir"):
        calkit.pipeline.to_dvc(ck_info=ck_info)


def test_comments(tmp_dir):
    def ck(*args: str) -> str:
        return subprocess.run(
            ["calkit", "latex", "comments", *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\begin{document}\n"
            "\\input{intro}\n"
            "\n"
            "First paragraph,\n"
            "over two lines.\n"
            "\n"
            "Second paragraph.\n"
            "\\begin{equation}\n"
            "  E = \\alpha m c^2\n"
            "\\end{equation}\n"
            "\\end{document}\n"
        )
    with open("paper/intro.tex", "w") as f:
        f.write(
            "% COMMENT\n"
            "%   T. Author:\n"
            "%     A thread without an ID.\n"
            "Intro text.\n"
        )
    # Listing follows inputs, and anchors each thread to the paragraph
    # below it
    listed = json.loads(ck("list", "paper/main.tex", "--json"))
    assert len(listed) == 1 and listed[0]["path"] == "paper/intro.tex"
    assert listed[0]["id"] is None and listed[0]["line"] == 1
    assert listed[0]["anchor"]["text"] == "Intro text."
    # Adding at any line in a paragraph puts the thread above it, with an
    # ID and the author from Git
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Ann Author"], check=True)
    subprocess.run(["git", "config", "user.email", "ann@x.org"], check=True)
    added = json.loads(
        ck(
            "add",
            "paper/main.tex",
            "--line",
            "5",
            "-m",
            "Clarify.",
            "--highlight",
            "two lines",
            "--json",
        )
    )
    id_ = added["id"]
    assert re.fullmatch(r"[0-9a-f]{8}", id_)
    assert added["anchor"]["line"] == added["line"] + added["nlines"]
    assert added["anchor"]["text"] == "First paragraph, over two lines."
    assert added["messages"][0]["author"] == "Ann Author"
    assert added["messages"][0]["email"] == "ann@x.org"
    with open("paper/main.tex") as f:
        lines = f.read().split("\n")
    assert lines[3] == (f'% COMMENT id={id_} highlight={{text: "two lines"}}')
    assert lines[4].startswith("%   Ann Author <ann@x.org> (")
    # A second thread on the same paragraph goes below the first
    id2 = ck("add", "paper/main.tex", "-l", "8", "-m", "Also.")
    listed = json.loads(ck("list", "paper/main.tex", "--json"))
    assert [c["id"] for c in listed[1:]] == [id_, id2]
    assert listed[1]["anchor"] == listed[2]["anchor"]
    assert listed[0]["path"] == "paper/intro.tex"
    # Replying and resolving by ID
    ck("reply", "paper/main.tex", "--id", id_, "-m", "Done.", "--author", "B")
    ck("resolve", "paper/main.tex", "--id", id_)
    listed = json.loads(ck("list", "paper/main.tex", "--json"))
    thread = next(c for c in listed if c["id"] == id_)
    assert thread["resolved"]
    assert [m["text"] for m in thread["messages"]] == ["Clarify.", "Done."]
    assert thread["highlight"] == {"text": "two lines", "occ": 0}
    unresolved = json.loads(ck("list", "paper/main.tex", "-u", "--json"))
    assert id_ not in [c["id"] for c in unresolved]
    ck("reopen", "paper/main.tex", "--id", id_)
    listed = json.loads(ck("list", "paper/main.tex", "--json"))
    assert not next(c for c in listed if c["id"] == id_)["resolved"]
    # A thread without an ID gets one when it's first edited by line
    new_id = ck("resolve", "paper/intro.tex", "--line", "2")
    with open("paper/intro.tex") as f:
        assert f.read().startswith(f"% COMMENT id={new_id} resolved=true\n")
    # Deleting removes the whole thread and nothing else
    ck("delete", "paper/main.tex", "--id", id2)
    listed = json.loads(ck("list", "paper/main.tex", "--json"))
    assert id2 not in [c["id"] for c in listed]
    with open("paper/main.tex") as f:
        assert "Also." not in f.read()
    # A paragraph is found from rendered text, e.g., a line of the PDF, or
    # from a line in its source
    found = json.loads(
        ck(
            "locate",
            "paper/main.tex",
            "--text",
            "First paragraph, over two",
            "--json",
        )
    )
    assert found["path"] == "paper/main.tex"
    assert found["text"] == "First paragraph, over two lines."
    assert (found["end_line"] - found["line"]) == 1
    found = json.loads(
        ck(
            "locate",
            "paper/main.tex",
            "--path",
            "paper/intro.tex",
            "--line",
            "1",
            "--json",
        )
    )
    assert found["text"] == "Intro text."
    assert ck("locate", "paper/main.tex", "--text", "Intro text").startswith(
        "paper/intro.tex:"
    )
    # An equation has few words or none, so it's found by its symbols, as
    # typeset, with its number
    found = json.loads(
        ck("locate", "paper/main.tex", "--text", "E = \u03b1mc2 (1)", "--json")
    )
    assert found["text"] == "E = \u03b1 m c 2"
    with open("paper/main.tex") as f:
        assert f.read().split("\n")[found["line"] - 1] == "\\begin{equation}"
    # Bad references fail
    for args in [
        ["resolve", "paper/main.tex", "--id", "nope"],
        ["resolve", "paper/main.tex"],
        ["add", "paper/main.tex", "-l", "99", "-m", "x"],
        ["locate", "paper/main.tex", "--text", "Nothing like this anywhere"],
    ]:
        res = subprocess.run(
            ["calkit", "latex", "comments", *args], capture_output=True
        )
        assert res.returncode != 0
    # In Markdown, threads are HTML comments, which Pandoc leaves out
    with open("main.md", "w") as f:
        f.write(
            "# _A_ title\n"
            "\n"
            "<!-- calkit values path=r.json -->\n"
            "\n"
            "Some **bold** text with a [link](https://x.org),\n"
            "it's <!-- calkit value key=a -->2<!-- /calkit value -->x."
            " <!-- /calkit values -->\n"
            "\n"
            "<!-- calkit stage name=s -->\n"
            "```python\n"
            "print('a')\n"
            "\n"
            "print('b')\n"
            "```\n"
        )

    md_id = ck(
        "add",
        "main.md",
        "-l",
        "6",
        "-m",
        "Is --> this right?",
        "--author",
        "A",
    )
    # On code, it goes above the directive, which must stay just above it
    code_id = ck("add", "main.md", "-l", "16", "-m", "Code.", "--author", "B")
    with open("main.md") as f:
        md = f.read().split("\n")
    assert md[4:9] == [
        f"<!-- COMMENT id={md_id}",
        md[5],
        "    Is -- > this right?",
        "-->",
        "Some **bold** text with a [link](https://x.org),",
    ]
    assert md[5].startswith("  A (")
    assert md[11] == f"<!-- COMMENT id={code_id}"
    assert md[15] == "<!-- calkit stage name=s -->"
    listed = json.loads(ck("list", "main.md", "--json"))
    assert [c["id"] for c in listed] == [md_id, code_id]
    assert listed[0]["anchor"]["text"] == (
        "Some bold text with a link, it's 2x."
    )
    ck("reply", "main.md", "--id", md_id, "-m", "Yes.", "--author", "C")
    ck("resolve", "main.md", "--line", "5")
    thread = json.loads(ck("list", "main.md", "--json"))[0]
    assert thread["resolved"]
    assert [m["text"] for m in thread["messages"]] == [
        "Is -- > this right?",
        "Yes.",
    ]
    found = json.loads(ck("locate", "main.md", "--text", "A title", "--json"))
    assert found["line"] == 1
    ck("delete", "main.md", "--id", code_id)
    with open("main.md") as f:
        assert "Code." not in f.read()
    # Hand-written threads can close on a message's last line
    with open("main.md", "a", encoding="utf-8") as f:
        f.write("<!-- COMMENT\n  D:\n    Short. -->\nEnd.\n")
    listed = json.loads(ck("list", "main.md", "--json"))
    assert listed[-1]["messages"][0]["text"] == "Short."
    assert listed[-1]["anchor"]["text"] == "End."
    # A thread shown in a fence, e.g., as an example, is code, not a thread
    example = "````md\n<!-- COMMENT\n  E:\n    Example.\n-->\n```\n````\n"
    with open("main.md", "a", encoding="utf-8") as f:
        f.write("\n" + example)
    assert len(json.loads(ck("list", "main.md", "--json"))) == len(listed)
    with open("main.md") as f:
        n = f.read().split("\n").index("    Example.") + 1
    res = subprocess.run(
        ["calkit", "latex", "comments", "delete", "main.md", "-l", str(n)],
        capture_output=True,
    )
    assert res.returncode != 0
    with open("main.md") as f:
        assert f.read().endswith(example)


def test_from_markdown(tmp_dir):
    import calkit.docx

    if calkit.docx.find_pandoc() is None:
        pytest.skip("Pandoc isn't available")
    os.makedirs("results")
    with open("results/r.json", "w") as f:
        json.dump({"gain": 2.0, "other": 3}, f)
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "owner": "someone",
                "name": "proj",
                "questions": [
                    {
                        "question": "Other?",
                        "answer": "{o}",
                        "evidence": [
                            {
                                "kind": "value",
                                "path": "results/r.json",
                                "key": "other",
                                "name": "o",
                            }
                        ],
                    },
                    {
                        "question": "Faster?",
                        "answer": "{g}",
                        "evidence": [
                            {
                                "kind": "value",
                                "path": "results/r.json",
                                "key": "gain",
                                "name": "g",
                            }
                        ],
                    },
                ],
            },
            f,
        )
    with open("main.md", "w") as f:
        f.write(
            "<!-- calkit values path=results/r.json -->\n"
            "It's <!-- calkit value key=gain -->1.0<!-- /calkit value -->x"
            " faster.\n"
            "<!-- /calkit values -->\n"
        )
    with open("template.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\begin{document}\n"
            "$body$\nBuilt by $calkit-version$ from $project$.\n"
        )
    os.makedirs("img")
    with open("img/p.png", "wb") as f:
        f.write(b"")
    with open("main.md", "a", encoding="utf-8") as f:
        f.write("\n![A plot \U0001f389](img/p.png)\n")
    # A section of another file is included, with its images pointed at
    # from this one, and read as blocks of its own even right after a
    # paragraph
    os.makedirs("docs")
    with open("docs/part.md", "w") as f:
        f.write(
            "# Part\n\n"
            "## The details\n\n"
            "| a | b |\n|---|---|\n| 1 | 2 |\n\n![B](b.png)\n"
        )
    with open("main.md", "a") as f:
        f.write(
            "Before.\n"
            "<!-- calkit include path=docs/part.md section=the-details "
            "with-heading=true -->\n"
            "<!-- /calkit include -->\n"
        )
    # Both LaTeX, with images pointed at from where it's written, and a
    # second copy of it
    subprocess.check_call(
        [
            "calkit",
            "latex",
            "from-markdown",
            os.path.abspath("main.md"),
            "-o",
            "build/main.tex",
            "-o",
            "other/main.tex",
            "--template",
            "template.tex",
        ]
    )
    assert "{../img/p.png}" in open("other/main.tex", encoding="utf-8").read()
    with open("build/main.tex", encoding="utf-8") as f:
        tex = f.read()
    # An emoji pdfLaTeX would stop at has something to draw it
    assert r"\texttwemoji{1f389}" in tex.split(r"\begin{document}")[0]
    # The value is current and links to the question citing it, not just
    # the first to cite its file
    assert r"\href{https://calkit.io/someone/proj/questions/2}{2.0}" in tex
    assert "from calkit.io/someone/proj." in tex
    # Without what changes from one development commit to the next
    version = re.sub(r"\.dev\d+$", ".dev", calkit.__version__.split("+")[0])
    assert f"Built by {version} from" in tex
    # The Markdown itself is kept current too
    md = open("main.md", encoding="utf-8").read()
    assert "-->2.0<!--" in md
    assert "![B](docs/b.png)" in md
    assert r"\subsection{The details}" in tex
    assert r"\begin{longtable}" in tex
    assert "{../docs/b.png}" in open("other/main.tex").read()
    # Only PDFs and LaTeX can be written
    result = subprocess.run(
        ["calkit", "latex", "from-markdown", "main.md", "-o", "main.html"],
        capture_output=True,
    )
    assert result.returncode != 0
    # Nor from outside the project
    result = subprocess.run(
        ["calkit", "latex", "from-markdown", "../x.md", "-o", "x.pdf"],
        capture_output=True,
        text=True,
    )
    assert "isn't in this project" in result.stderr + result.stdout


def test_no_env_check_alias():
    from calkit.cli.latex import latex_app

    # Accepted wherever --no-check is, since it only skips the environment's
    group = typer.main.get_command(latex_app)
    assert isinstance(group, typer.core.TyperGroup)
    for name in ["build", "from-markdown", "diff"]:
        opts = {o for p in group.commands[name].params for o in p.opts}
        assert {"--no-check", "--no-env-check"} <= opts
