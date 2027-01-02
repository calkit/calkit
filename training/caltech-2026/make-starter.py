# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "ipykernel>=6.29",
#     "matplotlib>=3.10",
#     "nbclient>=0.10",
#     "nbformat>=5.10",
#     "numpy>=2.2",
#     "pandas>=2.2",
#     "python-pptx>=1.0.2",
#     "scipy>=1.15",
# ]
# ///
"""Make the dye-fading starters for the Caltech workshop and the Overleaf
paper tutorial.

``starter-analysis.zip`` has an analysis folder put together the usual way,
with its measurements in it, and the spectrophotometer's folder next to it,
with the temperature log only one notebook reads from there, and a fifth
run, taken after the paper was started, that isn't in the analysis yet.
``starter-paper.zip`` is the Overleaf project, with figures uploaded by hand
and numbers typed in. Mistakes are there on purpose for learners to find.
The activation energy was updated in the abstract but is stale in the
results, which connecting both to the notebook's value fixes, and its
sentence says the fit used each run's setpoint temperature, which the
notebook no longer does, and nothing fixes but reading the code. The
introduction cites one reference that doesn't exist, with a DOI that isn't
registered, and one that's in no bibliography, both of which
``calkit check references`` reports. The data is synthetic, with a fixed
seed.

Needs LibreOffice's ``soffice`` on ``PATH`` to export the setup diagram.
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

import nbformat
import numpy as np
from nbclient import NotebookClient
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.util import Inches, Pt

out_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(__file__)
root = os.path.join(tempfile.mkdtemp(), "dye-fading-starter")
# Dates written into files, fixed so the same inputs give the same bytes
ZIP_DATE = (1980, 1, 1, 0, 0, 0)
analysis = os.path.join(root, "dye-fading")
export = os.path.join(root, "spectrophotometer")
paper = os.path.join(root, "starter-paper")
for d in (analysis, export, paper):
    os.makedirs(d)
os.makedirs(os.path.join(analysis, "figures"))
os.makedirs(os.path.join(analysis, "data"))
os.makedirs(os.path.join(paper, "figures"))

# Measurements: first-order fading at each temperature, with noise
rng = np.random.default_rng(7)
ea = 52_000.0
k25 = 0.031
# The bath runs cooler than its setpoint as it gets warmer, so which
# temperature the Arrhenius fit uses changes the activation energy
runs = [(1, 15, 15.2), (2, 25, 24.9), (3, 35, 34.5), (4, 45, 43.8)]
# Taken a week later, to be copied into the analysis during the tutorial, so
# it's last, which leaves the random numbers of the runs before it as they are
new_run = (5, 55, 53.0)
wavelengths = np.arange(400, 701, 5)
times = np.arange(0, 61, 2)
log_rows = ["run,setpoint_C,mean_temp_C,start_time"]
for run, setpoint, measured in [*runs, new_run]:
    t_k = measured + 273.15
    k = k25 * np.exp(-ea / 8.314 * (1 / t_k - 1 / 298.15))
    peak = 0.92 * np.exp(-0.5 * ((wavelengths - 620) / 38) ** 2) + 0.03
    rows = []
    for t in times:
        a = peak * np.exp(-k * t) + rng.normal(0, 0.004, wavelengths.size)
        rows.append([t, *a])
    day = 19 if run == new_run[0] else 12
    name = f"2026-03-{day}_run{run:02d}_{setpoint}C.csv"
    run_dir = export if run == new_run[0] else os.path.join(analysis, "data")
    with open(os.path.join(run_dir, name), "w") as f:
        f.write("time_min," + ",".join(f"A{w}" for w in wavelengths) + "\n")
        for r in rows:
            f.write(
                f"{r[0]:.0f}," + ",".join(f"{x:.4f}" for x in r[1:]) + "\n"
            )
    log_rows.append(
        f"{run},{setpoint},{measured},2026-03-{day}T{8 + run % 5:02d}:00"
    )
with open(os.path.join(export, "temperature_log.csv"), "w") as f:
    f.write("\n".join(log_rows) + "\n")


def cell(src):
    return nbformat.v4.new_code_cell(src.strip("\n"))


def md(src):
    return nbformat.v4.new_markdown_cell(src.strip("\n"))


def run_notebook(name, cells):
    nb = nbformat.v4.new_notebook()
    nb.cells = cells
    # Random by default, so fixed from the notebook's name and position
    for i, c in enumerate(nb.cells):
        c.id = hashlib.md5(f"{name}-{i}".encode()).hexdigest()[:8]
    nb.metadata["kernelspec"] = {
        "name": "python3",
        "display_name": "Python 3",
        "language": "python",
    }
    NotebookClient(
        nb,
        timeout=120,
        record_timing=False,
        resources={"metadata": {"path": analysis}},
    ).execute()
    nbformat.write(nb, os.path.join(analysis, name))
    return nb


# The fits, which print the rate constants someone then copies into the
# paper, and save them for the Arrhenius fit
fit = run_notebook(
    "fit_rates.ipynb",
    [
        md("# Fading rate at each temperature"),
        cell("""
import glob
import os

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.optimize import curve_fit
"""),
        cell("""
files = sorted(glob.glob("data/*_run*.csv"))
files
"""),
        cell("""
def decay(t, a0, k):
    return a0 * np.exp(-k * t)

rates = {}
fig, ax = plt.subplots(figsize=(5, 3.5))
for f in files:
    df = pd.read_csv(f)
    temp = int(f.split("_")[-1].replace("C.csv", ""))
    (a0, k), _ = curve_fit(decay, df.time_min, df.A620, p0=[1, 0.03])
    rates[temp] = k
    line, = ax.plot(df.time_min, df.A620, "o", ms=3, label=f"{temp} °C")
    ax.plot(df.time_min, decay(df.time_min, a0, k), color=line.get_color())
ax.set_xlabel("Time (min)")
ax.set_ylabel("Absorbance at 620 nm")
ax.legend()
fig.tight_layout()
fig.savefig("figures/decay.png", dpi=200)
"""),
        cell("""
for temp, k in rates.items():
    print(f"{temp} C: k = {k:.4f} 1/min")
"""),
        cell("""
os.makedirs("results", exist_ok=True)
rates_df = pd.DataFrame(
    sorted(rates.items()), columns=["temp_C", "k_per_min"]
)
rates_df.to_csv("results/rates.csv", index=False)
"""),
    ],
)
printed = fit.cells[-2].outputs[0]["text"]
rates = {
    int(t): float(k) for t, k in re.findall(r"(\d+) C: k = ([\d.]+)", printed)
}

# The Arrhenius fit, of the rate constants the other notebook saved, so it
# has to run after it, which nothing in the folder says
arr = run_notebook(
    "arrhenius.ipynb",
    [
        md("# Activation energy"),
        cell("""
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
"""),
        md("Rate constants from fit_rates.ipynb (1/min)"),
        cell("""
rates_df = pd.read_csv("results/rates.csv")
rates = dict(zip(rates_df.temp_C, rates_df.k_per_min))
rates
"""),
        cell("""
log = pd.read_csv("../spectrophotometer/temperature_log.csv")
temps = log.set_index("setpoint_C").loc[list(rates), "mean_temp_C"] + 273.15
temps
"""),
        cell("""
inv_t = 1 / temps.values
ln_k = np.log(list(rates.values()))
slope, intercept = np.polyfit(inv_t, ln_k, 1)
ea = -slope * 8.314 / 1000
print(f"Ea = {ea:.1f} kJ/mol")
"""),
        cell("""
fig, ax = plt.subplots(figsize=(4, 3))
ax.plot(1000 * inv_t, ln_k, "o")
ax.plot(1000 * inv_t, slope * inv_t + intercept)
ax.set_xlabel("1000 / T (1/K)")
ax.set_ylabel("ln k")
fig.tight_layout()
fig.savefig("figures/arrhenius.png", dpi=200)
"""),
    ],
)
ea_printed = float(
    re.search(
        r"Ea = ([\d.]+)",
        "".join(
            o.get("text", "")
            for c in arr.cells
            if c.cell_type == "code"
            for o in c.outputs
        ),
    ).group(1)
)
# The paper's activation energy is stale: it's from before the notebook read
# the temperature log, when the fit used each run's setpoint, as the paper
# still says it does
ea_stale = (
    -np.polyfit(
        1 / (np.array(list(rates)) + 273.15), np.log(list(rates.values())), 1
    )[0]
    * 8.314
    / 1000
)

# The spectra, from a script, which also saves the peak wavelength, so the
# tutorial has a results file to add a value to
with open(os.path.join(analysis, "plot_spectra.py"), "w") as f:
    f.write("""import glob
import json
import os

import matplotlib.pyplot as plt
import pandas as pd

fig, ax = plt.subplots(figsize=(5, 3.5))
total = 0
for f in sorted(glob.glob("data/*_run*.csv")):
    df = pd.read_csv(f)
    temp = f.split("_")[-1].replace(".csv", "")
    first = df.iloc[0, 1:]
    wavelengths = [int(c[1:]) for c in first.index]
    ax.plot(wavelengths, first.values, label=temp)
    total = total + first.values
ax.set_xlabel("Wavelength (nm)")
ax.set_ylabel("Absorbance")
ax.legend()
fig.tight_layout()
fig.savefig("figures/spectra.png", dpi=200)

peak_wavelength = wavelengths[total.argmax()]
os.makedirs("results", exist_ok=True)
with open("results/spectra.json", "w") as out:
    json.dump({"peak_wavelength_nm": peak_wavelength}, out, indent=2)
""")
subprocess.run([sys.executable, "plot_spectra.py"], cwd=analysis, check=True)

# The setup diagram, drawn in PowerPoint on a slide its size, and exported
# to PDF by hand for the paper
deck = Presentation()
deck.slide_width = Inches(6)
deck.slide_height = Inches(2.4)
slide = deck.slides.add_slide(deck.slide_layouts[6])


def box(x, y, w, h, fill, text, top=False):
    shape = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h)
    )
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(fill)
    shape.line.color.rgb = RGBColor(0, 0, 0)
    shape.shadow.inherit = False
    frame = shape.text_frame
    frame.vertical_anchor = 1 if top else 3
    if text:
        frame.text = text
        frame.paragraphs[0].alignment = 2
        run = frame.paragraphs[0].runs[0]
        run.font.size = Pt(12)
        run.font.color.rgb = RGBColor(0, 0, 0)
    return shape


box(0.2, 0.85, 1.0, 0.7, "FFE9A8", "Lamp")
box(2.1, 0.2, 1.8, 2.0, "CFE8FF", "Water bath", top=True)
box(2.75, 0.8, 0.5, 0.8, "3B6FD1", "")
label = slide.shapes.add_textbox(
    Inches(2.4), Inches(1.65), Inches(1.2), Inches(0.3)
)
label.text_frame.text = "Cuvette"
label.text_frame.paragraphs[0].alignment = 2
label.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
box(4.8, 0.85, 1.0, 0.7, "DDDDDD", "Detector")
for x0, x1 in ((1.2, 2.75), (3.25, 4.8)):
    arrow = slide.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT,
        Inches(x0),
        Inches(1.2),
        Inches(x1),
        Inches(1.2),
    )
    arrow.line.color.rgb = RGBColor(0xC0, 0x39, 0x2B)
    arrow.line.width = Pt(2.5)
    end = arrow.line._get_or_add_ln()
    end.append(
        end.makeelement(
            "{http://schemas.openxmlformats.org/drawingml/2006/main}tailEnd",
            {"type": "triangle"},
        )
    )
pptx_path = os.path.join(analysis, "figures", "setup-diagram.pptx")
deck.core_properties.created = datetime.datetime(2026, 3, 12)
deck.core_properties.modified = datetime.datetime(2026, 3, 12)
deck.save(pptx_path)
# The deck is a zip, dated when it's written, so redate its entries
with zipfile.ZipFile(pptx_path) as z:
    entries = [(info.filename, z.read(info)) for info in z.infolist()]
with zipfile.ZipFile(pptx_path, "w", zipfile.ZIP_DEFLATED) as z:
    for filename, data in entries:
        z.writestr(zipfile.ZipInfo(filename, date_time=ZIP_DATE), data)
subprocess.run(
    [
        "soffice",
        f"-env:UserInstallation=file://{os.path.dirname(root)}/soffice",
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        os.path.join(paper, "figures"),
        pptx_path,
    ],
    check=True,
    capture_output=True,
)
# LibreOffice dates the PDF and gives it a random ID, so blank those, keeping
# their lengths so the file's offsets still hold
diagram_pdf = os.path.join(paper, "figures", "setup-diagram.pdf")
with open(diagram_pdf, "rb") as f:
    data = f.read()
data = re.sub(
    rb"/(?:CreationDate|ModDate)\s*\([^)]*\)", lambda m: b" " * len(m[0]), data
)
data = re.sub(
    rb"(?<=Date>)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d)?",
    lambda m: b"1970-01-01T00:00:00" + b"+00:00"[: len(m[0]) - 19],
    data,
)
data = re.sub(
    rb"/ID\s*\[[^\]]*\]",
    lambda m: re.sub(rb"[0-9A-Fa-f](?=[0-9A-Fa-f]*>)", b"0", m[0]),
    data,
)
data = re.sub(
    rb"(?<=/DocChecksum/)[0-9A-Fa-f]+|(?<=/DocChecksum /)[0-9A-Fa-f]+",
    lambda m: b"0" * len(m[0]),
    data,
)
with open(diagram_pdf, "wb") as f:
    f.write(data)

# The paper: figures copied in by hand, numbers typed
for name in ("decay.png", "spectra.png", "arrhenius.png"):
    shutil.copy(
        os.path.join(analysis, "figures", name),
        os.path.join(paper, "figures", name),
    )
table = "\n".join(f"        {t} & {k:.4f} \\\\" for t, k in rates.items())
tex = r"""\documentclass{article}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage[margin=1in]{geometry}

\title{How fast does a dye fade? Temperature dependence of bleaching in solution}
\author{A. Researcher}
\date{}

\begin{document}

\maketitle

\begin{abstract}
We measured how fast a blue dye fades in solution at four temperatures.
Fading sped up with temperature, with an activation energy of
EAABSTRACT~kJ/mol.
\end{abstract}

\section{Introduction}

Dyes in solution fade over time~\cite{okafor2021}, and faster when it's
warm~\cite{hartwell2019}.
We measured how fast a blue dye fades at four temperatures and estimated
the activation energy of the process.

\section{Methods}

Dye solution in a cuvette was held in a water bath at each temperature
while a spectrophotometer measured its absorbance spectrum every
2 minutes for an hour (Figure~\ref{fig:setup}).

\begin{figure}[h]
    \centering
    \includegraphics[width=0.8\textwidth]{figures/setup-diagram.pdf}
    \caption{The experimental setup.}
    \label{fig:setup}
\end{figure}

\section{Results}

The spectra at the start of each run were nearly identical, with a peak
at 620~nm (Figure~\ref{fig:spectra}).

\begin{figure}[h]
    \centering
    \includegraphics[width=0.6\textwidth]{figures/spectra.png}
    \caption{Absorbance spectra at the start of each run.}
    \label{fig:spectra}
\end{figure}

Absorbance at 620~nm decayed exponentially at every temperature
(Figure~\ref{fig:decay}).
At 25~$^\circ$C, the rate constant was RATE25~min$^{-1}$.
Table~\ref{tab:rates} lists the rate constants at each temperature.

\begin{figure}[h]
    \centering
    \includegraphics[width=0.6\textwidth]{figures/decay.png}
    \caption{Absorbance at 620~nm over time, with exponential fits.}
    \label{fig:decay}
\end{figure}

\begin{table}[h]
    \centering
    \begin{tabular}{cc}
        \toprule
        Temperature ($^\circ$C) & $k$ (min$^{-1}$) \\
        \midrule
TABLE
        \bottomrule
    \end{tabular}
    \caption{Fading rate constant at each temperature.}
    \label{tab:rates}
\end{table}

An Arrhenius fit~\cite{arrhenius1889} of the rate constants against each
run's setpoint temperature (Figure~\ref{fig:arrhenius}) gives an activation
energy of EA~kJ/mol.

\begin{figure}[h]
    \centering
    \includegraphics[width=0.5\textwidth]{figures/arrhenius.png}
    \caption{Arrhenius plot of the rate constants.}
    \label{fig:arrhenius}
\end{figure}

\section{Data availability}

Data are available from the authors upon reasonable request.

\bibliographystyle{plain}
\bibliography{references}

\end{document}
"""
tex = (
    tex.replace("RATE25", f"{rates[25]:.3f}")
    .replace("TABLE", table)
    # Updated in the abstract when the notebook changed, but not below
    .replace("EAABSTRACT", f"{ea_printed:.1f}")
    # With a decimal, as the notebook prints it, since whole numbers in a
    # paper aren't marked as typed
    .replace("EA", f"{ea_stale:.1f}")
)
with open(os.path.join(paper, "main.tex"), "w") as f:
    f.write(tex)
# Its one real reference, so a release made in the workshop has a
# bibliography to be cited from, and one that's made up, under the DOI
# prefix kept for examples; the other key cited is in no bibliography
bib = r"""@article{arrhenius1889,
  author = {Arrhenius, Svante},
  title = {{{\"U}ber die Reaktionsgeschwindigkeit bei der Inversion von
    Rohrzucker durch S{\"a}uren}},
  journal = {Zeitschrift f{\"u}r Physikalische Chemie},
  volume = {4U},
  number = {1},
  pages = {226--248},
  year = {1889},
  doi = {10.1515/zpch-1889-0416}
}

@article{hartwell2019,
  author = {Hartwell, J. M. and Osei, K. and Lindqvist, T.},
  title = {Thermal bleaching kinetics of triarylmethane dyes in buffered
    aqueous solution},
  journal = {Journal of Applied Dye Chemistry},
  volume = {12},
  number = {3},
  pages = {201--214},
  year = {2019},
  doi = {10.5555/jadc.2019.00412}
}
"""
with open(os.path.join(paper, "references.bib"), "w") as f:
    f.write(bib)


def write_zip(zip_path, src_dir, prefix=""):
    """Zip a folder with fixed dates and order, so the same files give the
    same zip."""
    paths = []
    for dirpath, dirnames, names in os.walk(src_dir):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        paths += [os.path.join(dirpath, n) for n in names]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for full in sorted(paths):
            rel = os.path.relpath(full, src_dir).replace(os.sep, "/")
            info = zipfile.ZipInfo(prefix + rel, date_time=ZIP_DATE)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(full, "rb") as f:
                z.writestr(info, f.read())


# The paper is uploaded to Overleaf as is, and the analysis unzips to one
# folder with both of its folders in it
write_zip(os.path.join(out_dir, "starter-paper.zip"), paper)
shutil.rmtree(paper)
write_zip(
    os.path.join(out_dir, "starter-analysis.zip"),
    root,
    prefix="dye-fading-starter/",
)
shutil.rmtree(os.path.dirname(root))
print(json.dumps({"rates": rates, "ea": ea_printed, "ea_in_paper": ea_stale}))
