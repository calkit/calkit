"""Write the cases the format tests check against, as Calkit formats them
for slides, i.e., as Python does, with Calkit's ``r`` and ``m``.

Run with ``uv run python scripts/format-cases.py`` from ``office-addin``.
"""

import json

from calkit.results import format_with_spec

VALUES = [
    0,
    1,
    -1,
    3,
    1234567,
    0.5,
    1.5,
    2.5,
    0.125,
    0.12345,
    1.3333,
    -0.001,
    1e-5,
    123456.789,
    1e16,
    1.5e300,
    0.0001234,
    9.995,
    99.95,
    2.675,
    1 / 3,
    -2.5,
    0.0,
    868.37,
    9.96,
    0.0123,
    -0.0001234,
]
SPECS = [
    ".2f",
    ".0f",
    "+.2f",
    ".1%",
    ".0%",
    ",.0%",
    ",.1%",
    "+.0%",
    ",.0e",
    ",g",
    ".3e",
    "e",
    ".2E",
    ".3g",
    "g",
    ".1g",
    ".10g",
    "G",
    ",.2f",
    "_.1f",
    ",",
    "10.2f",
    "<10.2f",
    "^10.1f",
    "*>12,.2f",
    "010.3f",
    "=+10.1f",
    " .2f",
    ".3",
    "",
    "f",
    "n",
    "d",
    ",d",
    "+d",
    "08d",
    ".2r",
    ".3r",
    ".1r",
    ".0r",
    "r",
    ",.3r",
    "+.2r",
    "10.2r",
    "<8.2r",
    "08.2r",
    ".2m",
    ".3m",
    ".0m",
    "m",
    "+.1m",
    " .2m",
    ",.2m",
    "10.2m",
]
cases = []
for value in VALUES:
    # JSON can't tell a float with a whole value from an int
    if isinstance(value, float) and value.is_integer():
        continue
    for spec in SPECS:
        try:
            out = format_with_spec(value, spec, math_style="unicode")
        except ValueError:
            out = None
        cases.append([value, spec, out])
with open("src/core/format-cases.json", "w") as f:
    json.dump(cases, f, indent=0)
