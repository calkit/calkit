"""Write the cases the format tests check against, as Python formats them.

Run with ``python scripts/format-cases.py`` from ``office-addin``.
"""

import json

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
]
SPECS = [
    ".2f",
    ".0f",
    "+.2f",
    ".1%",
    ".0%",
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
]
cases = []
for value in VALUES:
    # JSON can't tell a float with a whole value from an int
    if isinstance(value, float) and value.is_integer():
        continue
    for spec in SPECS:
        try:
            out = format(value, spec)
        except ValueError:
            out = None
        cases.append([value, spec, out])
with open("src/core/format-cases.json", "w") as f:
    json.dump(cases, f, indent=0)
