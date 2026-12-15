# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "marimo",
#     "numpy",
#     "pandas",
# ]
# ///

import marimo

__generated_with = "0.26.1"
app = marimo.App()


@app.cell
def _():
    from pathlib import Path

    import marimo as mo
    import numpy as np
    import pandas as pd

    return Path, mo, np, pd


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # Processing

    Fit Newton's law of cooling,
    $T(t) = T_a + (T_0 - T_a) e^{-kt}$,
    to the temperature of a cup of coffee left in a room.
    The values this notebook defines are cited in the paper, e.g.,
    `\ckvalue{notebooks/process.py}{cooling_rate}`,
    and the processed data it writes is plotted by `figures.py`.
    """)
    return


@app.cell
def _(pd):
    raw = pd.read_csv("data/cooling.csv")
    # Read off a thermometer in the room
    ambient_temp = 21.0
    raw
    return ambient_temp, raw


@app.cell
def _(ambient_temp, np, raw):
    # A straight line through the log of the excess temperature
    _slope, _intercept = np.polyfit(
        raw.time_min, np.log(raw.temp_c - ambient_temp), 1
    )
    cooling_rate = -_slope
    time_constant = 1 / cooling_rate
    initial_temp = ambient_temp + np.exp(_intercept)
    return cooling_rate, initial_temp, time_constant


@app.cell
def _(ambient_temp, cooling_rate, initial_temp, np, raw):
    model_temp = ambient_temp + (initial_temp - ambient_temp) * np.exp(
        -cooling_rate * raw.time_min
    )
    rmse = float(np.sqrt(np.mean((raw.temp_c - model_temp) ** 2)))
    # When the coffee is cool enough to drink
    drinkable_temp = 60.0
    drinkable_time = (
        np.log((initial_temp - ambient_temp) / (drinkable_temp - ambient_temp))
        / cooling_rate
    )
    return drinkable_temp, drinkable_time, model_temp, rmse


@app.cell
def _(Path, model_temp, raw):
    processed = raw.assign(
        model_temp_c=model_temp.round(3),
        residual_c=(raw.temp_c - model_temp).round(3),
    )
    Path("results").mkdir(exist_ok=True)
    processed.to_csv("results/cooling.csv", index=False)
    processed
    return


@app.cell
def _(cooling_rate, drinkable_time, mo, rmse, time_constant):
    mo.md(f"""
    - Cooling rate: {cooling_rate:.4f} per minute
    - Time constant: {time_constant:.1f} minutes
    - Drinkable after {drinkable_time:.1f} minutes
    - RMS error: {rmse:.2f} °C
    """)
    return


if __name__ == "__main__":
    app.run()
