"""Model a turbine's power curve and wake for the composite figure, the
talk, and the paper.
"""

import csv
import json
import os

import matplotlib.pyplot as plt
import numpy as np

if __name__ == "__main__":
    os.makedirs("figures", exist_ok=True)
    os.makedirs("results", exist_ok=True)
    # Power coefficient against tip speed ratio, from a simple fit
    tsr = np.linspace(1, 8, 200)
    cp = 0.4537 * np.exp(-(((tsr - 4.13) / 1.9) ** 2))
    fig, ax = plt.subplots(figsize=(3.2, 2.4))
    ax.plot(tsr, cp)
    ax.set_xlabel(r"$\lambda$")
    ax.set_ylabel(r"$C_P$")
    fig.tight_layout()
    fig.savefig("figures/cp-curve.png", dpi=200)
    # Velocity deficit across the wake, a few diameters downstream
    y_d = np.linspace(-1.5, 1.5, 200)
    fig, ax = plt.subplots(figsize=(3.2, 2.4))
    for x_d in (3, 6, 9):
        sigma = 0.35 + 0.05 * x_d
        ax.plot(
            0.8 / x_d * np.exp(-((y_d / sigma) ** 2) / 2),
            y_d,
            label=f"$x/D = {x_d}$",
        )
    ax.set_xlabel(r"$\Delta U / U_\infty$")
    ax.set_ylabel("$y/D$")
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout()
    fig.savefig("figures/wake-profile.png", dpi=200)
    # Values and a table the slides and paper show
    best = int(np.argmax(cp))
    with open("results/summary.json", "w") as f:
        json.dump(
            {
                "cp_max": round(float(cp[best]), 4),
                "tsr_opt": round(float(tsr[best]), 2),
                "n_runs": 4,
            },
            f,
            indent=2,
        )
        f.write("\n")
    with open("results/runs.csv", "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["Run", "Wind speed (m/s)", "TSR", "Power coefficient"])
        for n, (u, lam) in enumerate(
            [(6, 3.0), (8, 4.0), (10, 5.0), (12, 6.0)]
        ):
            c = 0.4537 * np.exp(-(((lam - 4.13) / 1.9) ** 2))
            w.writerow([n + 1, u, f"{lam:.1f}", f"{c:.3f}"])
