"""Tests for the ``calkit.detect`` module."""

import json
import os

import pytest

from calkit.detect import (
    create_julia_project_file,
    create_python_requirements_file,
    create_r_description_file,
    detect_dependencies_from_notebook,
    detect_io,
    detect_julia_dependencies,
    detect_julia_script_io,
    detect_jupyter_notebook_io,
    detect_latex_io,
    detect_python_dependencies,
    detect_python_script_io,
    detect_r_dependencies,
    detect_r_script_io,
    detect_shell_command_io,
    detect_shell_script_io,
    generate_stage_name,
)


@pytest.fixture
def tmp_dir(tmp_path, monkeypatch):
    """Fixture to change to a temporary directory."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_detect_python_script_io(tmp_dir):
    """Test detection of inputs and outputs from Python scripts."""
    # Create a Python script with various file operations
    script_content = """
import numpy as np
import pandas as pd
from mymodule import helper

# Read operations
with open('input.txt', 'r') as f:
    data = f.read()

df = pd.read_csv('data.csv')
arr = np.load('array.npy')

# Write operations
with open('output.txt', 'w') as f:
    f.write(data)

df.to_csv('result.csv')
np.save('output.npy', arr)

import matplotlib.pyplot as plt
plt.savefig('plot.png')
"""
    with open("script.py", "w") as f:
        f.write(script_content)
    # Create a local module to test import detection
    with open("mymodule.py", "w") as f:
        f.write("def helper(): pass")
    result = detect_python_script_io("script.py")
    # Check detected inputs
    assert "input.txt" in result["inputs"]
    assert "data.csv" in result["inputs"]
    assert "array.npy" in result["inputs"]
    assert "mymodule.py" in result["inputs"]
    # Check detected outputs
    assert "output.txt" in result["outputs"]
    assert "result.csv" in result["outputs"]
    assert "output.npy" in result["outputs"]
    assert "plot.png" in result["outputs"]
    # Reads from outside the project, e.g., a synced Box folder on someone's
    # laptop, are reported apart rather than taken for project paths, and a
    # glob reads the folder it matches in
    os.makedirs("scripts")
    with open("scripts/wake.py", "w") as f:
        f.write(
            "import glob, os\n"
            "import numpy as np\n"
            "from pathlib import Path\n"
            'folder = "/Users/me/Box-Box/Lab Data/tow tank/runs/"\n'
            'files = glob.glob(folder + "Run*.csv")\n'
            'cal = np.loadtxt(f"{folder}../calibration.txt")\n'
            'win = open(r"C:\\Users\\me\\Box\\cal.csv")\n'
            'x = open(Path.home() / "Dropbox" / "data.csv")\n'
            'y = open(os.path.expanduser("~/Desktop/t.csv"))\n'
            'up = open("../shared/thing.csv")\n'
            'null = open("/dev/null")\n'
            'runs = [p for p in Path("data/runs").glob("Run*.csv")]\n'
            'raw = os.listdir("data/raw")\n'
            'here = glob.glob("*.csv")\n'
            'np.savetxt("out_" + "1.csv", cal)\n'
            'np.savetxt("../elsewhere.csv", cal)\n'
            # Resolved paths stay relative to where it runs
            'loc = open(Path("data/local.csv").resolve())\n'
            'np.savetxt(Path("results/r.csv").absolute(), cal)\n'
            # Relative Windows paths leave the project the same way
            'w = open(r"..\\shared\\win.csv")\n'
            'w2 = open(r"data\\..\\..\\up.csv")\n'
            'np.savetxt(r"..\\win_out.csv", cal)\n'
            # A glob relative to its root_dir, and one at any depth
            'box = glob.glob("Run*.csv", root_dir="/Users/me/Box/runs")\n'
            'deep = list(Path("data/deep").rglob("Run.csv"))\n'
        )
    result = detect_python_script_io("scripts/wake.py")
    assert sorted(result["inputs"]) == [
        "data/deep",
        "data/local.csv",
        "data/raw",
        "data/runs",
    ]
    assert sorted(result["outputs"]) == ["out_1.csv", "results/r.csv"]
    assert result["external_outputs"] == ["../elsewhere.csv", "../win_out.csv"]
    assert sorted(result["external_inputs"]) == sorted(
        [
            "/Users/me/Box-Box/Lab Data/tow tank/runs",
            "/Users/me/Box-Box/Lab Data/tow tank/calibration.txt",
            "C:\\Users\\me\\Box\\cal.csv",
            "~/Dropbox/data.csv",
            "~/Desktop/t.csv",
            "../shared/thing.csv",
            "../shared/win.csv",
            "../up.csv",
            "/Users/me/Box/runs",
        ]
    )


def test_detect_python_script_io_with_modes(tmp_dir):
    """Test Python script detection with different file modes."""
    script_content = """
# Append mode
with open('log.txt', 'a') as f:
    f.write('log')

# Read mode (default)
with open('config.txt') as f:
    config = f.read()

# Explicit read mode
with open('data.txt', mode='r') as f:
    data = f.read()
"""
    with open("script.py", "w") as f:
        f.write(script_content)
    result = detect_python_script_io("script.py")
    assert "log.txt" in result["outputs"]  # append is an output
    assert "config.txt" in result["inputs"]
    assert "data.txt" in result["inputs"]


def test_detect_python_script_io_in_subdir_uses_cwd(tmp_dir):
    """Ensure script I/O is resolved relative to the working directory."""
    os.makedirs("scripts", exist_ok=True)
    script_content = """
with open('output.txt', 'w') as f:
    f.write('done')
"""
    with open("scripts/run.py", "w") as f:
        f.write(script_content)
    result = detect_python_script_io("scripts/run.py")
    assert "output.txt" in result["outputs"]
    assert "scripts/output.txt" not in result["outputs"]


def test_detect_julia_script_io(tmp_dir):
    """Test detection of inputs and outputs from Julia scripts."""
    script_content = """
include("utils.jl")

using CSV
using DataFrames

# Read operations
data = CSV.read("input.csv", DataFrame)
arr = readdlm("matrix.txt")
f = open("config.txt", "r")

# Write operations
CSV.write("output.csv", df)
writedlm("result.txt", matrix)
open("log.txt", "w") do f
    write(f, "log")
end
"""
    with open("script.jl", "w") as f:
        f.write(script_content)
    # Create the included file
    with open("utils.jl", "w") as f:
        f.write("# utilities")
    result = detect_julia_script_io("script.jl")
    # Check detected inputs
    assert "utils.jl" in result["inputs"]
    assert "input.csv" in result["inputs"]
    assert "matrix.txt" in result["inputs"]
    assert "config.txt" in result["inputs"]
    # Check detected outputs
    assert "output.csv" in result["outputs"]
    assert "result.txt" in result["outputs"]
    assert "log.txt" in result["outputs"]


def test_detect_julia_script_io_with_const_paths(tmp_dir):
    """Test detection when Julia scripts use const path variables."""
    script_content = """
using CSV
using DataFrames

const INPUT_PATH = "data/raw.csv"
const OUTPUT_PATH = "data/processed.csv"

df = CSV.read(INPUT_PATH, DataFrame)
CSV.write(OUTPUT_PATH, df)
"""
    with open("script.jl", "w") as f:
        f.write(script_content)
    result = detect_julia_script_io("script.jl")
    assert "data/raw.csv" in result["inputs"]
    assert "data/processed.csv" in result["outputs"]


def test_detect_r_script_io(tmp_dir):
    """Test detection of inputs and outputs from R scripts."""
    script_content = """
source("utils.R")

library(readr)
library(ggplot2)

# Read operations
data <- read.csv("input.csv")
rds_data <- readRDS("data.rds")
load("workspace.RData")
excel_data <- read_excel("data.xlsx")

# Write operations
write.csv(result, "output.csv")
saveRDS(model, "model.rds")
save(data, result, file="output.RData")
ggsave("plot.png")
write_csv(data, "clean_data.csv")
pdf("figure.pdf")
"""
    with open("script.R", "w") as f:
        f.write(script_content)
    # Create the sourced file
    with open("utils.R", "w") as f:
        f.write("# utilities")
    result = detect_r_script_io("script.R")
    # Check detected inputs
    assert "utils.R" in result["inputs"]
    assert "input.csv" in result["inputs"]
    assert "data.rds" in result["inputs"]
    assert "workspace.RData" in result["inputs"]
    assert "data.xlsx" in result["inputs"]
    # Check detected outputs
    assert "output.csv" in result["outputs"]
    assert "model.rds" in result["outputs"]
    assert "output.RData" in result["outputs"]
    assert "plot.png" in result["outputs"]
    assert "clean_data.csv" in result["outputs"]
    assert "figure.pdf" in result["outputs"]
    # An orchestrator script that sources other scripts via here::here()
    # should recursively attribute their I/O to the stage
    os.makedirs("code", exist_ok=True)
    master_content = """
here::i_am("code/master.R")
log_file <- here::here("output", "run.log")
sink(log_file, split = TRUE)
source(here::here("code", "clean.R"))
source(here::here("code", "model.R"))
sink()
"""
    clean_content = """
raw <- read_excel("data/raw.xlsx", sheet = "Master")
saveRDS(raw, file = "data/clean.rds")
"""
    model_content = """
df <- readRDS("data/clean.rds")
write.csv(df, file = "output/tables/summary.csv")
ggsave("output/figures/plot.pdf", p)
sink("output/tables/model.tex")
"""
    with open("code/master.R", "w") as f:
        f.write(master_content)
    with open("code/clean.R", "w") as f:
        f.write(clean_content)
    with open("code/model.R", "w") as f:
        f.write(model_content)
    master = detect_r_script_io("code/master.R")
    # Sourced scripts are detected as inputs even when wrapped in here::here()
    assert "code/clean.R" in master["inputs"]
    assert "code/model.R" in master["inputs"]
    # I/O from sourced scripts is attributed to the orchestrator
    assert "data/raw.xlsx" in master["inputs"]
    # Named file=/filename= write arguments are detected
    assert "data/clean.rds" in master["outputs"]
    assert "output/tables/summary.csv" in master["outputs"]
    # sink(), here::here()-assigned variables, and ggsave() literals
    assert "output/run.log" in master["outputs"]
    assert "output/tables/model.tex" in master["outputs"]
    assert "output/figures/plot.pdf" in master["outputs"]
    # An intermediate produced and consumed within the stage is not an input
    assert "data/clean.rds" not in master["inputs"]


def test_detect_shell_script_io(tmp_dir):
    """Test detection of inputs and outputs from shell scripts."""
    script_content = """#!/bin/bash
# Read operations
cat input.txt
head -n 10 data.csv
grep "pattern" config.txt

# Write operations
echo "hello" > output.txt
cat file1.txt file2.txt >> combined.txt
cp source.txt dest.txt
"""
    with open("script.sh", "w") as f:
        f.write(script_content)
    result = detect_shell_script_io("script.sh")
    # Check detected inputs
    assert "input.txt" in result["inputs"]
    assert "data.csv" in result["inputs"]
    assert "config.txt" in result["inputs"]
    # Check detected outputs
    assert "output.txt" in result["outputs"]
    assert "combined.txt" in result["outputs"]
    assert "dest.txt" in result["outputs"]


def test_detect_jupyter_notebook_io_python(tmp_dir):
    """Test detection of inputs and outputs from Python Jupyter notebooks.

    Covers:
    - Basic file I/O operations (open, pandas read/write)
    - Chained method calls like ax.get_figure().savefig()
    - Relative path resolution with directory changes
    - Matplotlib savefig detection (both plt.savefig and fig.savefig)
    - Jupyter %cd magic command for changing directories
    """
    # Test 1: Basic I/O with subdirectory and chained methods
    os.makedirs("notebooks", exist_ok=True)
    notebook_basic = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    "import pandas as pd\n",
                    "from helper import process\n",
                    "import matplotlib.pyplot as plt\n",
                    "import seaborn as sns\n",
                    "import os\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "df = pd.read_csv('data.csv')\n",
                    "with open('input.txt', 'r') as f:\n",
                    "    text = f.read()\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "df.to_csv('output.csv')\n",
                    "with open('result.txt', 'w') as f:\n",
                    "    f.write(text)\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "sns.set_theme()\n",
                    "ax = df.plot()\n",
                    "ax.get_figure().savefig('../figures/plot.png')\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "x = [1, 2, 3]\n",
                    "y = [1, 4, 9]\n",
                    "plt.plot(x, y)\n",
                    "plt.savefig('basic_plot.png')\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "fig, ax = plt.subplots()\n",
                    "ax.plot(x, y)\n",
                    "fig.savefig('figure_plot.pdf')\n",
                ],
            },
        ],
        "metadata": {
            "kernelspec": {
                "language": "python",
                "name": "python3",
            }
        },
    }
    with open("notebooks/notebook.ipynb", "w") as f:
        json.dump(notebook_basic, f)
    with open("notebooks/helper.py", "w") as f:
        f.write("def process(): pass")
    result = detect_jupyter_notebook_io("notebooks/notebook.ipynb")
    # Basic file I/O
    assert "notebooks/data.csv" in result["inputs"]
    assert "notebooks/input.txt" in result["inputs"]
    assert "notebooks/helper.py" in result["inputs"]
    assert "notebooks/output.csv" in result["outputs"]
    assert "notebooks/result.txt" in result["outputs"]
    # Chained method calls and relative paths
    assert "figures/plot.png" in result["outputs"]
    # Matplotlib savefig
    assert "notebooks/basic_plot.png" in result["outputs"]
    assert "notebooks/figure_plot.pdf" in result["outputs"]
    # Test 2: %cd magic command for changing directories
    os.makedirs("data", exist_ok=True)
    os.makedirs("output", exist_ok=True)
    notebook_cd = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    "import pandas as pd\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "%cd data\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "df = pd.read_csv('input.csv')\n",
                    "df.to_csv('../output/result.csv')\n",
                ],
            },
        ],
        "metadata": {
            "kernelspec": {
                "language": "python",
                "name": "python3",
            }
        },
    }
    with open("notebook_cd.ipynb", "w") as f:
        json.dump(notebook_cd, f)
    result_cd = detect_jupyter_notebook_io("notebook_cd.ipynb")
    # File read after %cd data should be detected as data/input.csv
    assert "data/input.csv" in result_cd["inputs"]
    # File written after %cd data with ../ path should be detected as
    # output/result.csv
    assert "output/result.csv" in result_cd["outputs"]


def test_detect_jupyter_notebook_io_with_variables(tmp_dir):
    """Test detection of I/O when file paths are stored in variables."""
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    "import os\n",
                    "import pandas as pd\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "log_path_template = '../.calkit/scheduler/logs/amip-{case}.out'\n",
                    "data_file = 'input_data.csv'\n",
                    "output_dir = 'results'\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "# Reading from variable\n",
                    "with open(log_path_template.format(case='baseline')) as f:\n",
                    "    log_data = f.read()\n",
                    "# Reading with direct variable\n",
                    "df = pd.read_csv(data_file)\n",
                    "# Writing with variable\n",
                    "df.to_csv(output_dir + '/results.csv')\n",
                ],
            },
        ],
        "metadata": {
            "kernelspec": {
                "language": "python",
                "name": "python3",
            }
        },
    }
    with open("notebook_vars.ipynb", "w") as f:
        json.dump(notebook, f)
    result = detect_jupyter_notebook_io("notebook_vars.ipynb")
    # Variable references should be resolved
    assert "input_data.csv" in result["inputs"]
    # Template string from format should be detected, and is outside the
    # project, since the notebook is at its root
    assert result["external_inputs"] == [
        "../.calkit/scheduler/logs/amip-baseline.out"
    ]


def test_detect_jupyter_notebook_io_julia(tmp_dir):
    """Test detection of inputs and outputs from Julia Jupyter notebooks."""
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    'include("utils.jl")\n',
                    "using CSV\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    'data = CSV.read("input.csv", DataFrame)\n',
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    'CSV.write("output.csv", processed)\n',
                ],
            },
        ],
        "metadata": {
            "kernelspec": {
                "language": "julia",
                "name": "julia-1.9",
            }
        },
    }
    with open("notebook.ipynb", "w") as f:
        json.dump(notebook, f)
    # Create the included file
    with open("utils.jl", "w") as f:
        f.write("# utilities")
    result = detect_jupyter_notebook_io("notebook.ipynb")
    # Check detected inputs
    assert "utils.jl" in result["inputs"]
    assert "input.csv" in result["inputs"]
    # Check detected outputs
    assert "output.csv" in result["outputs"]


def test_detect_latex_io_fallback(tmp_dir):
    """Test detection of inputs from LaTeX files (fallback mode)."""
    latex_content = r"""
\documentclass{article}
\input{preamble}
\include{introduction}

\begin{document}
\includegraphics{figure.png}
\includegraphics[width=0.5\textwidth]{plot.pdf}
\bibliography{refs}
\end{document}
"""
    with open("paper.tex", "w") as f:
        f.write(latex_content)
    # Test without environment (will use fallback)
    result = detect_latex_io("paper.tex")
    # Check detected inputs
    assert "preamble.tex" in result["inputs"]
    assert "introduction.tex" in result["inputs"]
    assert "figure.png" in result["inputs"]
    assert "plot.pdf" in result["inputs"]
    assert "refs.bib" in result["inputs"]
    # Check that outputs are empty (handled by LatexStage)
    assert result["outputs"] == []


def test_detect_latex_io_in_subfolder(tmp_dir):
    """Test detection of LaTeX inputs when document is in a subfolder."""
    # Create a subfolder structure
    os.makedirs("paper", exist_ok=True)
    # Create LaTeX document in subfolder
    latex_content = r"""
\documentclass{article}
\input{preamble}
\input{chapters/intro}
\includegraphics{figures/diagram.png}
\bibliography{refs}
\end{document}
"""
    with open("paper/main.tex", "w") as f:
        f.write(latex_content)
    # Create the referenced files
    with open("paper/preamble.tex", "w") as f:
        f.write(r"\usepackage{graphicx}" + "\n")
    os.makedirs("paper/chapters", exist_ok=True)
    with open("paper/chapters/intro.tex", "w") as f:
        f.write(r"\section{Introduction}" + "\n")
    os.makedirs("paper/figures", exist_ok=True)
    with open("paper/figures/diagram.png", "w") as f:
        f.write("PNG content")
    with open("paper/refs.bib", "w") as f:
        f.write("@article{test, title={Test}}\n")
    # Test detection - paths should be relative to project root
    result = detect_latex_io("paper/main.tex")
    # Check detected inputs
    assert "paper/preamble.tex" in result["inputs"]
    assert "paper/chapters/intro.tex" in result["inputs"]
    assert "paper/figures/diagram.png" in result["inputs"]
    assert "paper/refs.bib" in result["inputs"]
    # Check that outputs are empty (handled by LatexStage)
    assert result["outputs"] == []


def test_detect_shell_command_io(tmp_dir):
    """Test detection of inputs and outputs from shell commands."""
    # Test input redirection
    result = detect_shell_command_io("sort < input.txt")
    assert "input.txt" in result["inputs"]
    # Test output redirection
    result = detect_shell_command_io("echo hello > output.txt")
    assert "output.txt" in result["outputs"]
    # Test append redirection
    result = detect_shell_command_io("echo world >> log.txt")
    assert "log.txt" in result["outputs"]
    # Test cat command
    result = detect_shell_command_io("cat data.csv")
    assert "data.csv" in result["inputs"]
    # Test complex command
    result = detect_shell_command_io("grep pattern input.txt > matches.txt")
    assert "input.txt" in result["inputs"]
    assert "matches.txt" in result["outputs"]


def test_detect_python_script_io_relative_imports(tmp_dir):
    """Test detection of relative imports in Python scripts."""
    # Create a package structure
    os.makedirs("mypackage")
    with open("mypackage/__init__.py", "w") as f:
        f.write("")
    with open("mypackage/submodule.py", "w") as f:
        f.write("def func(): pass")
    # Create a script with relative imports
    script_content = """
from . import submodule
from .submodule import func
"""
    with open("mypackage/main.py", "w") as f:
        f.write(script_content)
    result = detect_python_script_io("mypackage/main.py")
    # Note: relative imports detection depends on the directory context
    # The function may return __init__.py or submodule.py
    # Just verify no errors occur
    assert isinstance(result["inputs"], list)
    assert isinstance(result["outputs"], list)


def test_detect_python_script_nonexistent_file(tmp_dir):
    """Test that detect functions handle nonexistent files gracefully."""
    result = detect_python_script_io("nonexistent.py")
    assert result["inputs"] == []
    assert result["outputs"] == []


def test_detect_julia_script_nonexistent_file(tmp_dir):
    """Test that Julia detection handles nonexistent files gracefully."""
    result = detect_julia_script_io("nonexistent.jl")
    assert result["inputs"] == []
    assert result["outputs"] == []


def test_detect_notebook_nonexistent_file(tmp_dir):
    """Test that notebook detection handles nonexistent files gracefully."""
    result = detect_jupyter_notebook_io("nonexistent.ipynb")
    assert result["inputs"] == []
    assert result["outputs"] == []


def test_generate_stage_name():
    """Test stage name generation from commands."""
    # Test Python script without args
    name = generate_stage_name(["process.py"])
    assert name == "process"
    # Test Python script with args - args are no longer included
    name = generate_stage_name(["process.py", "--verbose", "input.txt"])
    assert name == "process"
    # Test python interpreter with script
    name = generate_stage_name(["python", "process.py"])
    assert name == "process"
    # Test python interpreter with script and args
    name = generate_stage_name(
        ["python", "scripts/process_data.py", "--verbose"]
    )
    assert name == "process-data"
    # Test Julia script
    name = generate_stage_name(["analyze.jl"])
    assert name == "analyze"
    # Test julia interpreter with script
    name = generate_stage_name(["julia", "analyze.jl"])
    assert name == "analyze"
    # Test MATLAB script
    name = generate_stage_name(["run_simulation.m"])
    assert name == "run-simulation"
    # Test matlab interpreter with script
    name = generate_stage_name(["matlab", "run_simulation.m"])
    assert name == "run-simulation"
    # Test notebook
    name = generate_stage_name(["notebooks/analysis.ipynb"])
    assert name == "analysis-notebook"
    # Test shell script - args are no longer included
    name = generate_stage_name(["build.sh", "production"])
    assert name == "build"
    # Test LaTeX document
    name = generate_stage_name(["paper.tex"])
    assert name == "paper"
    # Test with path (should use basename)
    name = generate_stage_name(["scripts/process_data.py"])
    assert name == "process-data"
    # Test underscore to dash conversion
    name = generate_stage_name(["my_script.py"])
    assert name == "my-script"
    # Test shell command (returns command name with args)
    name = generate_stage_name(["echo", "Hello", "World"])
    assert name == "echo-hello-world"
    # Test matlab command with parentheses (should be removed) and -batch
    # (should be removed)
    name = generate_stage_name(["matlab", "-batch", "disp('test')"])
    assert name == "matlab-disptest"
    # Test matlab command with -batch and other flags
    name = generate_stage_name(["matlab", "-batch", "run_script"])
    assert name == "matlab-run-script"
    # Test empty command
    name = generate_stage_name([])
    assert name == "stage"
    # Test script with options - args are no longer included
    name = generate_stage_name(["script.py", "--flag1", "--flag2"])
    assert name == "script"
    # Test with dots in filename (should be converted to dashes)
    name = generate_stage_name(["data.process.py"])
    assert name == "data-process"
    # Test with dots and underscores
    name = generate_stage_name(["my_data.processor.py"])
    assert name == "my-data-processor"


def test_detect_io(tmp_dir):
    """Test the detect_io function with different stage types."""
    # Test Python script stage
    python_script = """
with open('input.txt', 'r') as f:
    data = f.read()
with open('output.txt', 'w') as f:
    f.write(data)
"""
    with open("process.py", "w") as f:
        f.write(python_script)
    stage = {
        "kind": "python-script",
        "script_path": "process.py",
        "environment": "py",
    }
    result = detect_io(stage)
    assert "input.txt" in result["inputs"]
    assert "output.txt" in result["outputs"]
    # Test shell command stage
    stage = {
        "kind": "shell-command",
        "command": "cat input.dat > output.dat",
        "environment": "_system",
    }
    result = detect_io(stage)
    assert "input.dat" in result["inputs"]
    assert "output.dat" in result["outputs"]
    stage = {
        "kind": "shell-command",
        "command": "cp myfile otherfile",
        "environment": "_system",
    }
    result = detect_io(stage)
    assert result["inputs"] == ["myfile"]
    assert result["outputs"] == ["otherfile"]
    # Test LaTeX stage
    latex_content = r"""
\documentclass{article}
\input{preamble}
\includegraphics{figure.png}
\end{document}
"""
    with open("paper.tex", "w") as f:
        f.write(latex_content)
    stage = {
        "kind": "latex",
        "target_path": "paper.tex",
        "environment": "latex",
    }
    result = detect_io(stage)
    assert "preamble.tex" in result["inputs"]
    assert "figure.png" in result["inputs"]
    # Test Julia script stage
    julia_script = """
data = readdlm("data.csv")
writedlm("result.csv", data)
"""
    with open("analyze.jl", "w") as f:
        f.write(julia_script)
    stage = {
        "kind": "julia-script",
        "script_path": "analyze.jl",
        "environment": "julia",
    }
    result = detect_io(stage)
    assert "data.csv" in result["inputs"]
    assert "result.csv" in result["outputs"]
    # Test unsupported stage kind (should return empty)
    stage = {
        "kind": "unknown-stage-type",
        "environment": "test",
    }
    result = detect_io(stage)
    assert result["inputs"] == []
    assert result["outputs"] == []
    # Test notebook stage
    notebook_content = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    "import pandas as pd\n",
                    "df = pd.read_csv('data.csv')\n",
                    "df.to_csv('output.csv')",
                ],
            }
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 4,
    }
    with open("analysis.ipynb", "w") as f:
        json.dump(notebook_content, f)
    stage = {
        "kind": "jupyter-notebook",
        "notebook_path": "analysis.ipynb",
        "environment": "py",
    }
    result = detect_io(stage)
    assert "data.csv" in result["inputs"]
    assert "output.csv" in result["outputs"]


def test_detect_io_follows_command_scripts(tmp_dir):
    def detect(command: str) -> dict[str, list[str]]:
        return detect_io({"kind": "shell-command", "command": command})

    os.makedirs("scripts")
    for path, text in [
        ("scripts/run.sh", "source scripts/lib.sh\nsource scripts/no.sh\n"),
        ("scripts/lib.sh", "cat lib.txt\n"),
        ("fit.py", "import helper\nopen('fit.csv')\n"),
        ("helper.py", ""),
        ("plot.R", "read.csv('plot.csv')\nsource('gone.R')\n"),
    ]:
        with open(path, "w") as f:
            f.write(text)
    # Scripts it runs are inputs, as is what they read
    for command, inputs in [
        (
            "bash scripts/run.sh",
            ["lib.txt", "scripts/lib.sh", "scripts/run.sh"],
        ),
        ("./scripts/lib.sh > out.txt", ["lib.txt", "scripts/lib.sh"]),
        (
            "cd . && uv run python fit.py; echo",
            ["fit.csv", "fit.py", "helper.py"],
        ),
        ("Rscript plot.R", ["gone.R", "plot.R", "plot.csv"]),
        ("echo hi > made.py", []),
        ("echo fit", []),
    ]:
        assert sorted(detect(command)["inputs"]) == inputs, command
    # Those that aren't there are said apart
    assert detect("bash scripts/run.sh && python new.py")[
        "missing_inputs"
    ] == ["scripts/no.sh", "new.py"]
    # A script includes others from its own folder, there or not
    with open("scripts/plot.R", "w") as f:
        f.write("source('gone.R')\n")
    with open("scripts/fit.jl", "w") as f:
        f.write('include("gone.jl")\n')
    for kind, path, missing in [
        ("r-script", "scripts/plot.R", "scripts/gone.R"),
        ("julia-script", "scripts/fit.jl", "scripts/gone.jl"),
    ]:
        io = detect_io({"kind": kind, "script_path": path})
        assert io["inputs"] == [missing]


def test_detect_io_follows_imports(tmp_path, monkeypatch):
    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def detect(kind: str, path: str) -> list[str]:
        stage = {"kind": kind, "script_path": path, "environment": "_system"}
        if kind == "jupyter-notebook":
            stage = {"kind": kind, "notebook_path": path}
        # Order doesn't matter, since stage inputs are sorted
        return sorted(
            detect_io(stage, project_dir=str(tmp_path / "proj"))["inputs"]
        )

    # A module just outside the project isn't followed
    write(str(tmp_path / "outside" / "far.py"), "open('far.csv')\n")
    os.makedirs(tmp_path / "proj")
    monkeypatch.chdir(tmp_path / "proj")
    # A chain of modules, a cycle back to the script, a third-party
    # import, and a data file a module reads
    write(
        "run.py",
        "import sys\nimport numpy as np\nimport helper\n\n"
        "sys.path.append('../outside')\nimport far\n",
    )
    write("helper.py", "import os\nimport deep\n")
    write("deep.py", "import run\nimport pandas as pd\n\n")
    with open("deep.py", "a") as f:
        f.write("df = pd.read_csv('data/raw.csv')\n")
    write("data/raw.csv", "x\n1\n")
    assert detect("python-script", "run.py") == [
        "data/raw.csv",
        "deep.py",
        "helper.py",
    ]
    # A package's submodule, relative imports within it, and a cycle
    # between its modules
    write("pkg/__init__.py", "")
    write("pkg/mod.py", "from . import sib\nfrom .sub.leaf import f\n")
    write("pkg/sib.py", "from .mod import g\n")
    write("pkg/sub/__init__.py", "")
    write("pkg/sub/leaf.py", "from .. import top\n")
    write("pkg/top.py", "open('top.txt')\n")
    write("top.txt", "")
    write("use_pkg.py", "from pkg import mod\n")
    assert detect("python-script", "use_pkg.py") == [
        "pkg/__init__.py",
        "pkg/mod.py",
        "pkg/sib.py",
        "pkg/sub/__init__.py",
        "pkg/sub/leaf.py",
        "pkg/top.py",
        "top.txt",
    ]
    # Folders added to sys.path, relative to where the script runs or to
    # the script itself, and a script in a folder importing beside it
    write("src/lib_a.py", "import lib_b\n")
    write("scripts/lib/lib_b.py", "")
    write("scripts/near.py", "")
    write(
        "scripts/main.py",
        "import os\nimport sys\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, 'src')\n"
        "sys.path.insert(0, str(Path(__file__).parent / 'lib'))\n"
        "import lib_a\nimport near\n",
    )
    assert detect("python-script", "scripts/main.py") == [
        "scripts/lib/lib_b.py",
        "scripts/near.py",
        "src/lib_a.py",
    ]
    write(
        "scripts/main.py",
        "import os\nimport sys\n\nsys.path.insert(\n"
        "    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "
        "'lib')\n)\nimport lib_b\n",
    )
    assert detect("python-script", "scripts/main.py") == [
        "scripts/lib/lib_b.py"
    ]
    # A notebook's imports, found from its folder, where it runs
    write("nb/nb_helper.py", "import deep\nopen('nb.csv')\n")
    write("nb/deep.py", "")
    write("nb/nb.csv", "")
    nb = {
        "cells": [
            {"cell_type": "code", "source": ["%matplotlib inline\n"]},
            {"cell_type": "code", "source": "import nb_helper\n"},
        ],
        "metadata": {"kernelspec": {"language": "python"}},
    }
    write("nb/analysis.ipynb", json.dumps(nb))
    assert detect("jupyter-notebook", "nb/analysis.ipynb") == [
        "nb/deep.py",
        "nb/nb.csv",
        "nb/nb_helper.py",
    ]
    # Julia includes, relative to the including file, with a cycle
    write("jl/main.jl", 'include("sub/a.jl")\n')
    write("jl/sub/a.jl", 'include("b.jl")\n')
    write("jl/sub/b.jl", 'include("a.jl")\ndata = readdlm("in.csv")\n')
    write("in.csv", "")
    assert detect("julia-script", "jl/main.jl") == [
        "in.csv",
        "jl/sub/a.jl",
        "jl/sub/b.jl",
    ]
    # Shell scripts sourced, relative to where the script runs, with a
    # cycle, and one named by a variable skipped
    write("sh/main.sh", "source sh/lib.sh\nsource $HOME/x.sh\n")
    write("sh/lib.sh", ". ./sh/lib2.sh  # comment\ncat in.csv\n")
    write("sh/lib2.sh", "source sh/lib.sh\n")
    assert detect("shell-script", "sh/main.sh") == [
        "in.csv",
        "sh/lib.sh",
        "sh/lib2.sh",
    ]


# Dependency detection tests


def test_detect_python_dependencies_from_script(tmp_dir):
    """Test detection of Python dependencies from a script."""
    script_content = """
import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split
import matplotlib.pyplot as plt
import os  # stdlib
import sys  # stdlib

data = pd.read_csv("data.csv")
"""
    with open("script.py", "w") as f:
        f.write(script_content)
    deps = detect_python_dependencies(script_path="script.py")
    assert "numpy" in deps
    assert "pandas" in deps
    assert "scikit-learn" in deps
    assert "matplotlib" in deps
    # stdlib modules should not be included
    assert "os" not in deps
    assert "sys" not in deps


def test_detect_python_dependencies_local_modules(tmp_dir):
    os.makedirs("scripts/pkg")
    os.makedirs("scripts/lib")
    os.makedirs("scripts/wandb")
    os.makedirs("src")
    for path in [
        "scripts/utils.py",
        "scripts/pkg/__init__.py",
        "scripts/lib/tools.py",
        "src/shared.py",
        "requests.py",
    ]:
        with open(path, "w") as f:
            f.write("")
    script_content = """
import sys

sys.path.append("src")

import numpy
import pkg.missing
import requests
import shared
import utils
import wandb
from lib import tools
from lib.tools import load
from utils import plot
"""
    with open("scripts/plot.py", "w") as f:
        f.write(script_content)
    # The root's requests.py isn't on the script's path, and a folder with no
    # modules in it, e.g., wandb's output, doesn't hide the package
    deps = detect_python_dependencies(script_path="scripts/plot.py")
    assert deps == ["numpy", "requests", "wandb"]
    # A notebook finds modules in its own folder too
    notebook = {
        "cells": [
            {"cell_type": "code", "source": "import utils\nimport numpy"}
        ]
    }
    with open("scripts/nb.ipynb", "w") as f:
        json.dump(notebook, f)
    deps = detect_dependencies_from_notebook("scripts/nb.ipynb", "python")
    assert deps == ["numpy"]


def test_detect_python_dependencies_namespace_dirs(tmp_dir):
    os.makedirs("scripts/lib/sub")
    os.makedirs("scripts/lib2")
    os.makedirs("scripts/wandb")
    for path in ["scripts/lib/sub/m.py", "scripts/lib2/m.py"]:
        with open(path, "w") as f:
            f.write("")
    # A folder with modules in it is a package without an __init__.py, but
    # an empty one doesn't hide an installed package, however it's imported
    script_content = """
import lib2
from lib.sub import *
from lib2 import *
from numpy import *
from wandb import *
"""
    with open("scripts/plot.py", "w") as f:
        f.write(script_content)
    deps = detect_python_dependencies(script_path="scripts/plot.py")
    assert deps == ["numpy", "wandb"]


def test_detect_dependencies_from_notebook_sys_path(tmp_dir):
    os.makedirs("nb/lib")
    with open("nb/lib/helpers.py", "w") as f:
        f.write("")
    # Relative sys.path entries are relative to the notebook's folder
    source = "import sys\nsys.path.append('lib')\nimport helpers\nimport numpy"
    notebook = {"cells": [{"cell_type": "code", "source": source}]}
    with open("nb/nb.ipynb", "w") as f:
        json.dump(notebook, f)
    deps = detect_dependencies_from_notebook("nb/nb.ipynb", "python")
    assert deps == ["numpy"]


def test_detect_python_dependencies_from_code():
    """Test detection of Python dependencies from code string."""
    code = """
import requests
from flask import Flask
import json  # stdlib
"""
    deps = detect_python_dependencies(code=code)
    assert "requests" in deps
    assert "flask" in deps
    assert "json" not in deps


def test_detect_python_dependencies_distribution_mapping():
    """Test mapping of Python import names to distribution names."""
    code = """
import sklearn
import cv2
"""
    deps = detect_python_dependencies(code=code)
    assert "scikit-learn" in deps
    assert "opencv-python" in deps
    assert "sklearn" not in deps
    assert "cv2" not in deps


def test_detect_r_dependencies_from_script(tmp_dir):
    """Test detection of R dependencies from a script."""
    script_content = """
library(ggplot2)
require(dplyr)
library("tidyr")

# This should not be detected (base package)
library(base)

data <- read.csv("data.csv")
"""
    with open("script.R", "w") as f:
        f.write(script_content)

    deps = detect_r_dependencies(script_path="script.R")

    assert "ggplot2" in deps
    assert "dplyr" in deps
    assert "tidyr" in deps
    # Base packages should not be included
    assert "base" not in deps
    # Qualified calls (pkg::fn), requireNamespace/loadNamespace, and
    # pacman::p_load with a character vector should all be detected
    pacman_content = """
if (!requireNamespace("here", quietly = TRUE)) install.packages("here")
here::i_am("code/master.R")
loadNamespace("withr")
pkgs <- c(
  "haven", "readxl",
  "dplyr", "ggplot2"
)
pacman::p_load(char = pkgs, install = TRUE, character.only = TRUE)
pacman::p_load(stringr, tidyr)
pacman::p_load("forcats", c("janitor", "lubridate"))
"""
    deps = detect_r_dependencies(code=pacman_content)
    # Qualified call and the requireNamespace/loadNamespace guards
    assert "here" in deps
    assert "pacman" in deps
    assert "withr" in deps
    # Vector resolved via char =
    assert "haven" in deps
    assert "readxl" in deps
    assert "ggplot2" in deps
    # Bare non-standard-evaluation names
    assert "stringr" in deps
    assert "tidyr" in deps
    # Quoted names and inline c() vectors
    assert "forcats" in deps
    assert "janitor" in deps
    assert "lubridate" in deps
    # The vector constructor and keyword-argument values are not packages
    assert "c" not in deps
    assert "TRUE" not in deps
    assert "install" not in deps
    assert "character.only" not in deps


def test_detect_r_dependencies_from_code():
    """Test detection of R dependencies from code string."""
    code = """
library(readr)
require(data.table)
"""
    deps = detect_r_dependencies(code=code)

    assert "readr" in deps
    assert "data.table" in deps


def test_detect_julia_dependencies_from_script(tmp_dir):
    """Test detection of Julia dependencies from a script."""
    script_content = """
using DataFrames
using CSV
using Plots

import ClimaCalibrate
import EnsembleKalmanProcesses as EKP

# Read data
data = CSV.read("data.csv", DataFrame)
"""
    with open("script.jl", "w") as f:
        f.write(script_content)

    deps = detect_julia_dependencies(script_path="script.jl")

    assert "DataFrames" in deps
    assert "CSV" in deps
    assert "Plots" in deps
    assert "ClimaCalibrate" in deps
    assert "EnsembleKalmanProcesses" in deps
    assert "EKP" not in deps


def test_detect_julia_dependencies_from_code():
    code = """
using LinearAlgebra
using Statistics
using DataFrames, CSV
using Interpolations: linear_interpolation
import Plots as plt
using Distributions.Normal
using .LocalModule
import ..ParentModule
import Base: show
x = 1; using Random
@everywhere using Distributed
@eval import SparseArrays
# using Commented
"""
    deps = detect_julia_dependencies(code=code)

    assert "LinearAlgebra" in deps
    assert "Statistics" in deps
    # Comma-separated names all count
    assert "DataFrames" in deps
    assert "CSV" in deps
    # Only what precedes a colon is a package
    assert "Interpolations" in deps
    assert "linear_interpolation" not in deps
    # An alias isn't a package
    assert "Plots" in deps
    assert "plt" not in deps
    # A submodule comes from its top-level package
    assert "Distributions" in deps
    assert "Normal" not in deps
    # Relative modules are local, and Base isn't a dependency
    assert "LocalModule" not in deps
    assert "ParentModule" not in deps
    assert "Base" not in deps
    # A statement can follow a semicolon, but not a comment
    assert "Random" in deps
    assert "Commented" not in deps
    # A macro can prefix the statement
    assert "Distributed" in deps
    assert "SparseArrays" in deps


def test_detect_julia_dependencies_follows_includes(tmp_dir):
    os.makedirs("src")
    os.makedirs("scripts")
    with open("scripts/run.jl", "w") as f:
        f.write(
            "using DataFrames\n"
            'include("../src/helpers.jl")\n'
            'include(joinpath(pkgdir(Foo), "experiments", "utils.jl"))\n'
            'include("/elsewhere/outside.jl")\n'
            'include("src/missing.jl")\n'
        )
    # Included files resolve their own includes relative to themselves, and a
    # cycle back to the entry script must not hang
    with open("src/helpers.jl", "w") as f:
        f.write(
            'import JLD2\ninclude("nested.jl")\ninclude("../scripts/run.jl")\n'
        )
    with open("src/nested.jl", "w") as f:
        f.write("using CairoMakie\n")
    # Outside the project, so its dependencies belong to its own project
    os.makedirs("../outside_project", exist_ok=True)
    with open("../outside_project/escaped.jl", "w") as f:
        f.write("using ShouldNotAppear\n")
    with open("src/reaches_out.jl", "w") as f:
        f.write('include("../../outside_project/escaped.jl")\n')

    deps = detect_julia_dependencies(script_path="scripts/run.jl")

    assert deps == ["CairoMakie", "DataFrames", "JLD2"]
    # A dynamic or absolute include path isn't followed, and neither is one
    # escaping the project
    escaped = detect_julia_dependencies(script_path="src/reaches_out.jl")
    assert escaped == []


def test_detect_dependencies_from_python_notebook(tmp_dir):
    """Test detection of dependencies from a Python Jupyter notebook.

    Tests both basic imports and IPython magic commands (line and cell magics).
    """
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    "import numpy as np\n",
                    "import pandas as pd\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "from sklearn.linear_model import LinearRegression\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "import matplotlib.pyplot as plt\n",
                    "\n",
                    "%matplotlib inline\n",
                    "\n",
                    "class Constants():\n",
                    "    def __init__(self):\n",
                    "        self.msun = 1.989e33\n",
                    "        self.rsun = 6.955e10\n",
                    "        self.G  = 6.674e-8\n",
                    "        self.yr = 3.1536e7\n",
                    "        self.h  = 6.6260755e-27\n",
                    "        self.kB = 1.380658e-16\n",
                    "        self.mp = 1.6726219e-24\n",
                    "        self.me = 9.10938356e-28\n",
                    "        self.c  = 2.99792458e10\n",
                    "        self.pc = 3.085677581e18\n",
                    "        self.au = 1.496e13\n",
                    "        self.q = 4.8032068e-10\n",
                    "        self.eV = 1.6021772e-12\n",
                    "        self.sigmaSB = 5.67051e-5\n",
                    "        self.sigmaT = 6.6524e-25\n",
                    "        self.Rg = 8.3145e7\n",
                    "        self.a0 = 5.29177e-9\n",
                    "        self.arad = 7.5646e-15\n",
                    "        \n",
                    '        print( "Constants defined...")\n',
                    "        return None\n",
                    "    \n",
                    "    \n",
                    "c = Constants()\n",
                ],
            },
            {
                "cell_type": "code",
                "source": [
                    "import requests\n",
                    "\n",
                    "%%timeit\n",
                    "for i in range(100):\n",
                    "    x = i * 2\n",
                    "\n",
                    "%load_ext autoreload\n",
                    "%autoreload 2\n",
                ],
            },
        ],
        "metadata": {
            "kernelspec": {
                "language": "python",
                "name": "python3",
            }
        },
    }
    with open("notebook.ipynb", "w") as f:
        json.dump(notebook, f)
    deps = detect_dependencies_from_notebook("notebook.ipynb")
    assert "numpy" in deps
    assert "pandas" in deps
    assert "scikit-learn" in deps
    assert "matplotlib" in deps
    assert "requests" in deps


def test_detect_dependencies_from_r_notebook(tmp_dir):
    """Test detection of dependencies from an R Jupyter notebook."""
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "source": [
                    "library(ggplot2)\n",
                    "library(dplyr)\n",
                ],
            },
        ],
        "metadata": {
            "kernelspec": {
                "language": "r",
                "name": "ir",
            }
        },
    }
    with open("notebook.ipynb", "w") as f:
        json.dump(notebook, f)
    deps = detect_dependencies_from_notebook("notebook.ipynb")
    assert "ggplot2" in deps
    assert "dplyr" in deps


def test_create_python_requirements_file(tmp_dir):
    """Test creation of requirements.txt file."""
    deps = ["numpy", "pandas", "scikit-learn"]
    output_path = "requirements.txt"
    create_python_requirements_file(deps, output_path)
    assert os.path.exists(output_path)
    with open(output_path, "r") as f:
        content = f.read()
    assert "numpy" in content
    assert "pandas" in content
    assert "scikit-learn" in content


def test_create_julia_project_file(tmp_dir):
    """Test creation of Julia Project.toml file."""
    deps = ["DataFrames", "CSV", "Plots"]
    output_path = "Project.toml"
    create_julia_project_file(deps, output_path)
    assert os.path.exists(output_path)
    with open(output_path, "r") as f:
        content = f.read()
    assert "DataFrames" in content
    assert "CSV" in content
    assert "Plots" in content
    assert "[deps]" in content


def test_create_r_description_file(tmp_dir):
    """Test creation of R DESCRIPTION file."""
    deps = ["ggplot2", "dplyr", "tidyr"]
    output_path = "DESCRIPTION"

    create_r_description_file(deps, output_path)

    assert os.path.exists(output_path)

    with open(output_path, "r") as f:
        content = f.read()

    assert "ggplot2" in content
    assert "dplyr" in content
    assert "tidyr" in content
    assert "Imports:" in content
    # The Package field reflects the project name (sanitized to a valid R
    # package name), not a hard-coded placeholder
    from calkit.environments import create_r_description_content

    content = create_r_description_content(deps, project_name="AI-Games")
    assert "Package: AI.Games" in content
    assert "CalkitProject" not in content
    # Names that don't start with a letter get a valid prefix
    content = create_r_description_content(deps, project_name="2023-study")
    package_line = [
        ln for ln in content.splitlines() if ln.startswith("Package:")
    ][0]
    package_name = package_line.split(":", 1)[1].strip()
    assert package_name[0].isalpha()


def test_create_files_in_subdirectory(tmp_dir):
    """Test that spec files can be created in subdirectories."""
    deps = ["numpy"]
    output_path = ".calkit/envs/test-env/requirements.txt"

    create_python_requirements_file(deps, output_path)

    assert os.path.exists(output_path)
    assert os.path.exists(".calkit/envs/test-env")


def test_is_figure_path():
    """Figures must live in a figure-named directory."""
    from calkit.detect import is_figure_path

    # Detected: image-like extension under a figure directory, at any depth.
    assert is_figure_path("figures/result.png")
    assert is_figure_path("paper/figs/plot.pdf")
    assert is_figure_path("Plots/Fig1.SVG")
    # Plotly JSON under a figure-only directory counts as a figure.
    assert is_figure_path("figures/interactive.json")
    # Not detected: right extension, wrong (or no) directory.
    assert not is_figure_path("result.png")
    assert not is_figure_path("results/result.png")
    assert not is_figure_path("output/plot.pdf")
    assert not is_figure_path("img/logo.png")
    # JSON under a data directory is not a figure.
    assert not is_figure_path("data/records.json")
    # Non-figure extension under a figure directory.
    assert not is_figure_path("figures/notes.txt")


def test_is_dataset_path():
    """Datasets must live in a data-named directory."""
    from calkit.detect import is_dataset_path

    assert is_dataset_path("data/raw.csv")
    assert is_dataset_path("datasets/measurements.parquet")
    assert is_dataset_path("project/Data/records.json")
    # Wrong directory.
    assert not is_dataset_path("results/raw.csv")
    assert not is_dataset_path("raw.csv")
    # A .json under a figure-only dir is a figure, not a dataset.
    assert not is_dataset_path("figures/plot.json")
    # Non-dataset extension under a data directory.
    assert not is_dataset_path("data/readme.md")


def test_detect_figures():
    """detect_figures filters hidden and reserved paths."""
    from calkit.detect import detect_figures

    candidates = [
        "figures/a.png",
        "figs/b.pdf",
        "result.png",
        ".cache/figures/c.png",
        "figures/reserved.png",
    ]
    out = detect_figures(candidates, reserved_paths=["figures/reserved.png"])
    assert out == ["figs/b.pdf", "figures/a.png"]
    # Files inside a reserved directory are excluded too.
    out = detect_figures(
        ["figures/sub/x.png", "figures/y.png"], reserved_paths=["figures/sub"]
    )
    assert out == ["figures/y.png"]


def test_detect_datasets():
    """detect_datasets excludes figures and collapses folders."""
    from calkit.detect import detect_datasets

    candidates = [
        "data/a.csv",
        "data/sub/b.csv",
        "data/sub/c.csv",
        "figures/plot.json",
        ".venv/data/d.csv",
    ]
    out = detect_datasets(candidates, figure_paths=["figures/plot.json"])
    # data/sub holds two files, so it collapses to the folder; data/a.csv has
    # only one file in its folder, so it stays a file.
    assert out == ["data/a.csv", "data/sub"]


def test_is_result_path():
    """Results are data-like files under a results-named directory."""
    from calkit.detect import is_result_path

    assert is_result_path("results/metrics.json")
    assert is_result_path("results/summary.csv")
    assert is_result_path("project/result/table.html")
    # Wrong directory.
    assert not is_result_path("metrics.json")
    assert not is_result_path("data/raw.csv")
    # A figure under results is not a result.
    assert not is_result_path("results/plot.png")


def test_is_presentation_path():
    """Presentations are slide decks by directory or by name."""
    from calkit.detect import is_presentation_path

    assert is_presentation_path("slides/deck.pdf")
    assert is_presentation_path("presentations/kickoff.pptx")
    # Presentation-like name anywhere.
    assert is_presentation_path("slides.pdf")
    assert is_presentation_path("docs/presentation.pdf")
    # A PDF that isn't a slide deck and isn't in a presentation dir.
    assert not is_presentation_path("paper/manuscript.pdf")
    # A figure PDF is not a presentation.
    assert not is_presentation_path("figures/plot.pdf")


def test_is_publication_path():
    # Publications are documents by directory or by name
    from calkit.detect import is_publication_path

    assert is_publication_path("paper/manuscript.pdf")
    assert is_publication_path("publications/report.docx")
    assert is_publication_path("thesis/main.tex")
    # Publication-like name anywhere.
    assert is_publication_path("manuscript.pdf")
    assert is_publication_path("docs/main.tex")
    # A slide deck or figure is not a publication.
    assert not is_publication_path("slides/deck.pdf")
    assert not is_publication_path("figures/plot.pdf")
    # A document outside a publication dir without a publication name.
    assert not is_publication_path("notes/random.pdf")


def test_detect_artifact_kind():
    # Artifact kind is inferred from the path, with figures taking priority
    from calkit.detect import detect_artifact_kind

    assert detect_artifact_kind("figures/plot.png") == "figure"
    assert detect_artifact_kind("slides/slides.pdf") == "presentation"
    assert detect_artifact_kind("paper/manuscript.pdf") == "publication"
    assert detect_artifact_kind("data/raw.csv") == "dataset"
    # A figure PDF wins over presentation/publication detection.
    assert detect_artifact_kind("figures/diagram.pdf") == "figure"
    # Nothing recognizable.
    assert detect_artifact_kind("notes.txt") is None


def test_detect_results_and_presentations():
    """detect_results/detect_presentations filter hidden and reserved paths."""
    from calkit.detect import detect_presentations, detect_results

    results = detect_results(
        [
            "results/a.json",
            "results/b.csv",
            "data/c.csv",
            ".cache/results/d.json",
        ],
        reserved_paths=["results/b.csv"],
    )
    assert results == ["results/a.json"]
    presentations = detect_presentations(
        ["slides/x.pdf", "presentation.pdf", "figures/p.pdf"]
    )
    assert presentations == ["presentation.pdf", "slides/x.pdf"]


def test_detect_project_artifacts_includes_results_and_presentations(tmp_dir):
    """detect_project_artifacts reports the new kinds for a real repo."""
    import subprocess

    import calkit.detect

    subprocess.check_call(["git", "init", "-q"])
    os.makedirs("results")
    os.makedirs("slides")
    with open("results/metrics.json", "w") as f:
        f.write("{}")
    with open("slides/deck.pdf", "w") as f:
        f.write("%PDF-1.4")
    out = calkit.detect.detect_project_artifacts(ck_info={})
    assert "results/metrics.json" in out["results"]
    assert "slides/deck.pdf" in out["presentations"]


def test_detect_tables(tmp_dir):
    import subprocess

    import calkit.detect
    from calkit.detect import detect_tables, is_table_path

    # Tabular by extension, wherever it's kept
    assert is_table_path("results/kernels.csv")
    assert is_table_path("data/runs.parquet")
    assert is_table_path("summary.TSV")
    assert not is_table_path("results/metrics.json")
    assert not is_table_path("figures/plot.png")
    candidates = [
        "results/kernels.csv",
        "results/metrics.json",
        "data/runs.parquet",
        ".hidden/table.csv",
        "declared/table.csv",
    ]
    assert detect_tables(candidates, reserved_paths=["declared"]) == [
        "data/runs.parquet",
        "results/kernels.csv",
    ]
    subprocess.check_call(["git", "init", "-q"])
    os.makedirs("results")
    for name, text in [
        ("kernels.csv", "a,b\n1,2\n"),
        ("metrics.json", "{}"),
        ("stats.toml", "a = 1\n"),
    ]:
        with open(os.path.join("results", name), "w") as f:
            f.write(text)
    out = calkit.detect.detect_project_artifacts(ck_info={})
    # A tabular result is both a result and a table, and TOML is a result
    assert out["tables"] == ["results/kernels.csv"]
    assert "results/kernels.csv" in out["results"]
    assert "results/stats.toml" in out["results"]
    # Declaring a table reserves it from being detected as a table again,
    # but it's still a result, and a declared result is still a table
    out = calkit.detect.detect_project_artifacts(
        ck_info={"tables": [{"path": "results/kernels.csv"}]}
    )
    assert out["tables"] == []
    assert "results/kernels.csv" in out["results"]
    out = calkit.detect.detect_project_artifacts(
        ck_info={"results": [{"path": "results/kernels.csv"}]}
    )
    assert out["tables"] == ["results/kernels.csv"]
    assert "results/kernels.csv" not in out["results"]


def test_detection_ignore(tmp_dir):
    from calkit.detect import (
        detect_artifact_kind,
        detect_figures,
        load_detection_ignore,
    )

    # (e) No ignore file -> unchanged detection.
    assert load_detection_ignore() is None
    assert detect_figures(["figures/a.png"]) == ["figures/a.png"]
    os.makedirs(".calkit", exist_ok=True)
    with open(".calkit/ignore", "w") as f:
        f.write(
            "\n".join(
                [
                    "# this is a comment",
                    "",
                    "paper/figs/report.pdf",
                    "*.ipynb",
                    "*.csv",
                    "notebooks/scratch/",
                ]
            )
        )
    ignore = load_detection_ignore()
    # (a) a path listed in .calkit/ignore is not detected as ANY artifact type
    path = "paper/figs/report.pdf"
    assert detect_artifact_kind(path) == "figure"
    assert detect_artifact_kind(path, ignore=ignore) is None
    assert path not in detect_figures([path], ignore=ignore)
    # (b) comments and blank lines are ignored (implied by parsing succeeding)
    assert ignore is not None
    assert not ignore.match_file("# this is a comment")
    # (c) a glob pattern excludes matching files
    globbed = "data/raw.csv"
    assert detect_artifact_kind(globbed) == "dataset"
    assert detect_artifact_kind(globbed, ignore=ignore) is None
    assert ignore.match_file("analysis.ipynb") is True
    # (d) a directory pattern excludes files under it
    in_dir = "notebooks/scratch/data/raw.parquet"
    assert detect_artifact_kind(in_dir) == "dataset"
    assert detect_artifact_kind(in_dir, ignore=ignore) is None


def test_filter_covered_inputs():
    from calkit.detect import filter_covered_inputs

    # A declared directory covers everything inside it, at any depth
    assert filter_covered_inputs(
        ["figures/a.png", "figures/sub/b.png", "refs.bib"], ["figures"]
    ) == ["refs.bib"]
    # A trailing slash on either side means the same directory
    assert filter_covered_inputs(["figures/a.png"], ["figures/"]) == []
    # An exact repeat is covered too, and duplicates within the detected
    # list collapse
    assert filter_covered_inputs(
        ["refs.bib", "refs.bib", "paper/x.cls"], ["refs.bib"]
    ) == ["paper/x.cls"]
    # A partial name segment is not a parent directory
    assert filter_covered_inputs(["figures-old/a.png"], ["figures"]) == [
        "figures-old/a.png"
    ]
    # Nothing declared means nothing filtered, and order is preserved
    assert filter_covered_inputs(["b.png", "a.png"], []) == ["b.png", "a.png"]


def test_detect_latex_io_finds_class_and_style_files(tmp_dir):
    # What LaTeX resolves by name rather than by path: the document class,
    # a local style file the class itself loads, the bibliography style,
    # and a figure written without its extension
    with open("jfm.cls", "w") as f:
        f.write("\\usepackage{upmath}\n")
    with open("upmath.sty", "w") as f:
        f.write(
            "\\InputIfFileExists{abbrev-all.ldf}{}{}\n"
            "\\InputIfFileExists{abbrev-\\abbrev@lang.ldf}{}{}\n"
            "\\InputIfFileExists{\\jobname.cfg}{}{}\n"
        )
    for fname in ["abbrev-all.ldf", "abbrev-en.ldf", "abbrev-fr.ldf"]:
        with open(fname, "w") as f:
            f.write("% nothing\n")
    with open("paper.cfg", "w") as f:
        f.write("% nothing\n")
    with open("jfm.bst", "w") as f:
        f.write("% nothing\n")
    os.makedirs("figures", exist_ok=True)
    with open("figures/fig.pdf", "wb") as f:
        f.write(b"%PDF-1.4")
    with open("refs.bib", "w") as f:
        f.write("@article{a, title={A}}\n")
    os.makedirs("_calkit", exist_ok=True)
    with open("calkit.sty", "w") as f:
        f.write("% nothing\n")
    with open("_calkit/values.tex", "w") as f:
        f.write("% nothing\n")
    with open("paper.tex", "w") as f:
        f.write(
            "\\documentclass{jfm}\n"
            "\\usepackage{graphicx}\n"
            "\\usepackage{calkit}\n"
            "\\input{_calkit/values}\n"
            "\\bibliographystyle{jfm}\n"
            "\\includegraphics{figures/fig}\n"
            "\\bibliography{refs}\n"
        )
    inputs = detect_latex_io("paper.tex")["inputs"]
    assert "jfm.cls" in inputs
    assert "upmath.sty" in inputs
    assert "jfm.bst" in inputs
    assert "figures/fig.pdf" in inputs
    assert "refs.bib" in inputs
    # A file loaded by name, and every file a name built from a macro could
    # be, but not one whose name is all macro
    assert "abbrev-all.ldf" in inputs
    assert "abbrev-en.ldf" in inputs
    assert "abbrev-fr.ldf" in inputs
    assert "paper.cfg" not in inputs
    # graphicx comes from TeX Live, not the project
    assert "graphicx.sty" not in inputs
    # Calkit writes calkit.sty and _calkit for the build
    assert "calkit.sty" not in inputs
    assert "_calkit/values.tex" not in inputs


def test_detect_project_artifacts_considers_ignored_pipeline_outputs(tmp_dir):
    import subprocess

    import calkit.detect

    subprocess.check_call(["git", "init", "-q"])
    os.makedirs("figures")
    os.makedirs("paper/figures")
    for path in ("figures/plot.png", "paper/figures/plot.png"):
        with open(path, "w") as f:
            f.write("png")
    # Neither Git nor DVC holds these
    with open(".gitignore", "w") as f:
        f.write("figures/plot.png\npaper/figures/plot.png\n")
    ck_info = {
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "python-script",
                    "script_path": "plot.py",
                    "environment": "py",
                    "outputs": ["figures/plot.png"],
                },
                "copy": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-file",
                            "src": "figures/plot.png",
                            "dest": "paper/figures/plot.png",
                        }
                    ],
                },
            }
        }
    }
    figures = calkit.detect.detect_project_artifacts(ck_info=ck_info)[
        "figures"
    ]
    assert "figures/plot.png" in figures
    # A map-paths destination, declared under 'paths'
    assert "paper/figures/plot.png" in figures
    # An output not produced yet isn't on disk
    ck_info["pipeline"]["stages"]["plot"]["outputs"].append("figures/none.png")
    figures = calkit.detect.detect_project_artifacts(ck_info=ck_info)[
        "figures"
    ]
    assert "figures/none.png" not in figures
    # Paths are relative to a stage's wdir, and a directory mapping's files
    # are found under its destination
    os.makedirs("analysis/figures")
    os.makedirs("shared/figures")
    for path in ("analysis/figures/fit.png", "shared/figures/logo.png"):
        with open(path, "w") as f:
            f.write("png")
    with open(".gitignore", "a") as f:
        f.write("analysis/figures/\npaper/shared/\n")
    stages = ck_info["pipeline"]["stages"]
    stages["plot"]["wdir"] = "analysis"
    stages["plot"]["outputs"] = ["figures/fit.png"]
    stages["copy"]["paths"].append(
        {"kind": "dir-to-dir-merge", "src": "shared", "dest": "paper/shared"}
    )
    os.makedirs("paper/shared/figures")
    with open("paper/shared/figures/logo.png", "w") as f:
        f.write("png")
    figures = calkit.detect.detect_project_artifacts(ck_info=ck_info)[
        "figures"
    ]
    assert "analysis/figures/fit.png" in figures
    assert "paper/shared/figures/logo.png" in figures
    # A pipeline can be null
    calkit.detect.detect_project_artifacts(ck_info={"pipeline": None})


def test_rewrite_paths():
    from calkit.detect import rewrite_paths

    code = (
        'folder = "/Users/me/Box-Box/Lab Data/runs/"\n'
        'files = glob.glob(folder + "Run*.csv")\n'
        'cal = open("/Users/me/Box-Box/Lab Data/runs/cal.txt")\n'
        "win = open('C:\\\\Users\\\\me\\\\t.csv')\n"
        "fwd = open(r'C:/Users/me/t.csv')\n"
        # What follows a Windows folder gets slashes too
        "raw = open(r'C:\\Users\\me\\runs\\Run1.csv')\n"
        "sub = 'C:\\\\Users\\\\me\\\\runs\\\\'\n"
        'home = open(os.path.expanduser("~/Desktop/t.csv"))\n'
        # Only whole paths, not ones that merely start the same
        'other = open("/Users/me/Box-Box/Lab Data/runs2/x.csv")\n'
        'parts = open(Path.home() / "Dropbox" / "data.csv")\n'
    )
    moves = {
        "/Users/me/Box-Box/Lab Data/runs": "data/runs",
        "/Users/me/Box-Box/Lab Data/runs/cal.txt": "data/cal.txt",
        "C:\\Users\\me\\t.csv": "data/t.csv",
        "C:\\Users\\me\\runs": "data/win-runs",
        "~/Desktop/t.csv": "data/desk.csv",
        "~/Dropbox/data.csv": "data/data.csv",
    }
    text, found = rewrite_paths(code, moves)
    assert text.splitlines() == [
        'folder = "data/runs/"',
        'files = glob.glob(folder + "Run*.csv")',
        'cal = open("data/cal.txt")',
        "win = open('data/t.csv')",
        "fwd = open(r'data/t.csv')",
        "raw = open(r'data/win-runs/Run1.csv')",
        "sub = 'data/win-runs/'",
        'home = open(os.path.expanduser("data/desk.csv"))',
        'other = open("/Users/me/Box-Box/Lab Data/runs2/x.csv")',
        'parts = open(Path.home() / "Dropbox" / "data.csv")',
    ]
    # One put together from pieces isn't found
    assert sorted(found) == sorted(set(moves) - {"~/Dropbox/data.csv"})
    # In a notebook, where the JSON escapes it again
    source = [
        'x = open("C:\\\\Users\\\\me\\\\t.csv")',
        'y = open(r"C:\\Users\\me\\runs\\Run1.csv")',
    ]
    notebook = json.dumps({"cells": [{"source": source}]})
    text, found = rewrite_paths(notebook, moves)
    assert json.loads(text)["cells"][0]["source"] == [
        'x = open("data/t.csv")',
        'y = open(r"data/win-runs/Run1.csv")',
    ]
    assert sorted(found) == ["C:\\Users\\me\\runs", "C:\\Users\\me\\t.csv"]
    # A new path that would need escaping in the string isn't put in it
    with pytest.raises(ValueError):
        rewrite_paths(code, {"C:\\Users\\me\\t.csv": "data/O'Brien.csv"})
