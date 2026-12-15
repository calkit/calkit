# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "marimo",
#     "matplotlib",
#     "pandas",
# ]
# ///

import marimo

__generated_with = "0.26.1"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    import matplotlib.pyplot as plt
    import pandas as pd

    return mo, pd, plt


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # Figures

    Plot the processed data `process.py` writes.
    The figures and table this notebook defines are included in the paper,
    e.g., `\ckfigure{figures/cooling.pdf}`.
    """)
    return


@app.cell
def _(pd):
    data = pd.read_csv("results/cooling.csv")
    return (data,)


@app.cell
def _(data, plt):
    fig_cooling, _ax = plt.subplots(figsize=(4.5, 3))
    _ax.plot(data.time_min, data.temp_c, "o", ms=4, label="Measured")
    _ax.plot(data.time_min, data.model_temp_c, "-", label="Model")
    _ax.set_xlabel("Time (min)")
    _ax.set_ylabel("Temperature (°C)")
    _ax.legend()
    fig_cooling.tight_layout()
    fig_cooling
    return (fig_cooling,)


@app.cell
def _(data, plt):
    fig_residuals, _ax = plt.subplots(figsize=(4.5, 2.2))
    _ax.axhline(0, color="gray", lw=0.8)
    _ax.plot(data.time_min, data.residual_c, "o", ms=4)
    _ax.set_xlabel("Time (min)")
    _ax.set_ylabel("Residual (°C)")
    fig_residuals.tight_layout()
    fig_residuals
    return (fig_residuals,)


@app.cell
def _(data):
    # Every ten minutes
    checkpoints = (
        data[data.time_min % 10 == 0]
        .rename(
            columns={
                "time_min": "Time (min)",
                "temp_c": "Measured (°C)",
                "model_temp_c": "Model (°C)",
            }
        )
        .drop(columns="residual_c")
        .reset_index(drop=True)
    )
    checkpoints
    return (checkpoints,)


if __name__ == "__main__":
    app.run()
