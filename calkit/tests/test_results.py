"""Tests for ``results``."""

import os

import git
import pytest

import calkit
import calkit.results

SUMMARY = """{
  "speedup_pct": 5.35,
  "device": {"baseline_ms": 22635.7, "mod_ms": 21221.5, "change_pct": -6.25},
  "pairs": [{"sypd": 1.4603}, {"sypd": 1.5429}],
  "arms": ["baseline", "mod"],
  "reproducible": true,
  "note": null
}
"""


def test_read_result(tmp_dir):
    with open("summary.json", "w") as f:
        f.write(SUMMARY)
    result = calkit.results.read_result("summary.json")
    keys = {item["key"]: item["value"] for item in result["items"]}
    # Nested keys are dotted the way a question's evidence names them, a
    # list of objects is indexed into, and a list of scalars is one value
    assert keys["speedup_pct"] == "5.35"
    assert keys["device.change_pct"] == "-6.25"
    assert keys["pairs.0.sypd"] == "1.4603"
    assert keys["pairs.1.sypd"] == "1.5429"
    assert keys["arms"] == '["baseline", "mod"]'
    assert keys["reproducible"] == "true"
    assert keys["note"] == "null"
    assert result["n_keys"] == len(keys)
    # A key selection shows that subtree, prefixed as it was asked for
    result = calkit.results.read_result("summary.json", keys=["device"])
    assert [item["key"] for item in result["items"]] == [
        "device.baseline_ms",
        "device.mod_ms",
        "device.change_pct",
    ]
    result = calkit.results.read_result(
        "summary.json", keys=["device.mod_ms", "speedup_pct"]
    )
    assert [item["value"] for item in result["items"]] == ["21221.5", "5.35"]
    # A key that isn't there says what the result does have
    with pytest.raises(ValueError, match="speedup_pct"):
        calkit.results.read_result("summary.json", keys=["speedup"])
    # Depth stops flattening and leaves the rest as JSON on one line
    result = calkit.results.read_result("summary.json", depth=1)
    keys = {item["key"]: item["value"] for item in result["items"]}
    assert keys["device"].startswith("{")
    assert "22635.7" in keys["device"]
    # TOML and YAML are read the same way
    with open("stats.toml", "w") as f:
        f.write("[device]\nmod_ms = 21221.5\n")
    assert calkit.results.read_result("stats.toml")["items"] == [
        {"key": "device.mod_ms", "value": "21221.5", "type": "float"}
    ]
    with open("stats.yaml", "w") as f:
        f.write("device:\n  mod_ms: 21221.5\n")
    assert calkit.results.read_result("stats.yaml")["items"][0]["value"] == (
        "21221.5"
    )
    # Contents can be given instead of a path, which is how a result is
    # read at a Git ref
    result = calkit.results.read_result(
        "summary.json", content=SUMMARY.encode(), keys=["speedup_pct"]
    )
    assert result["items"][0]["value"] == "5.35"
    # A tabular file is listed as a result too, since its values are a
    # result, but its keys are columns, so it's read as a table
    with pytest.raises(ValueError, match="calkit show table"):
        calkit.results.read_result("table.csv")


def test_list_results(tmp_dir):
    git.Repo.init()
    os.makedirs("results", exist_ok=True)
    with open("results/summary.json", "w") as f:
        f.write(SUMMARY)
    with open("results/stats.toml", "w") as f:
        f.write("a = 1\n")
    with open("results/kernels.csv", "w") as f:
        f.write("a,b\n1,2\n")
    os.makedirs("results/runs")
    ck_info = {
        "results": [
            {"path": "results/summary.json", "title": "Run summary"},
            {"path": "results/runs"},
        ],
        "pipeline": {
            "stages": {
                "summarize": {
                    "kind": "shell-command",
                    "command": "echo hi",
                    "outputs": ["results/summary.json"],
                },
                "later": {
                    "kind": "shell-command",
                    "command": "echo hi",
                    "outputs": ["results/not-yet.json"],
                },
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    results = {r["path"]: r for r in calkit.results.list_results()}
    assert results["results/summary.json"]["title"] == "Run summary"
    assert results["results/summary.json"]["stages"] == ["summarize"]
    # A TOML result is detected, and one the pipeline hasn't written yet
    # is listed so its status can say so
    assert results["results/stats.toml"]["detected"] is True
    assert results["results/not-yet.json"]["exists"] is False
    # A tabular result is listed here as well as under tables
    assert results["results/kernels.csv"]["detected"] is True
    # A directory result exists too
    assert results["results/runs"]["exists"] is True


def test_format_with_spec():
    from calkit.results import (
        SpecFormatter,
        format_with_spec,
        get_unicode_math,
        split_math,
    )

    # r is significant figures without exponents, where g would switch
    assert format(868.37, ".2g") == "8.7e+02"
    for value, spec, text in [
        (868.37, ".2r", "870"),
        (0.0123, ".2r", "0.012"),
        (1.78, ".2r", "1.8"),
        (165.15, ".2r", "170"),
        (1234567, ",.2r", "1,200,000"),
        (-868.37, "+.3r", "-868"),
        (868.37, "+.3r", "+868"),
        (0.123456, "r", "0.123456"),
        # Zeros that are significant are kept, and zero is as written
        (1.0, ".2r", "1.0"),
        (170, ".4r", "170.0"),
        (0.0, ".2r", "0.0"),
        (0, ".2r", "0"),
        # Rounding up to a power of 10 doesn't add a figure
        (9.96, ".2r", "10"),
        (99.5, ".2r", "100"),
        # Half up from the digits as written, as calkit.sty rounds
        (125, ".2r", "130"),
        (2.675, ".3r", "2.68"),
        (0.995, ".2r", "1.0"),
        # Written in full however far it is from 1, and an integer from its
        # own digits, which a float can't hold
        (1.23e-120, ".2r", "0." + "0" * 119 + "12"),
        (1.7976931348623157e308, ",.2r", "180" + ",000" * 102),
        (1249999999999999999, ".2r", "1200000000000000000"),
        # Non-finite numbers and zeros are as Python writes them
        (float("inf"), ".2r", "inf"),
        (float("-inf"), ".2r", "-inf"),
        (float("nan"), "+.2r", "+nan"),
        (-0.0, "+.2r", "-0.0"),
        # m is scientific notation as e writes it, but as math
        (12345.678, ".2m", r"$1.23 \times 10^{4}$"),
        (-0.000123456, "+.2m", r"$-1.23 \times 10^{-4}$"),
        (1.5e17, "+,.1m", r"$+1.5 \times 10^{17}$"),
        (1, ".2m", r"$1.00 \times 10^{0}$"),
        (3.0, "m", r"$3.000000 \times 10^{0}$"),
        (float("nan"), "+.2m", "+nan"),
        # A space for a sign is outside the math
        (1.0, " .1m", r" $1.0 \times 10^{0}$"),
        # Other specs are Python's
        (868.37, ".2f", "868.37"),
        ("text", "", "text"),
    ]:
        assert format_with_spec(value, spec) == text, (value, spec)
    # Or as Unicode text, for what doesn't read Markdown's math
    for value, spec, text in [
        (12345.678, ".2m", "1.23 × 10⁴"),
        (-0.000123456, ".2m", "\u22121.23 × 10⁻⁴"),
        (1.5e17, "+.1m", "+1.5 × 10¹⁷"),
        (float("-inf"), ".2m", "-inf"),
    ]:
        assert format_with_spec(value, spec, "unicode") == text, value
    # Or marked, to tell from dollar signs in a template's text
    marked = SpecFormatter("marked").format("${:.1m} USD", 868.37)
    assert split_math(marked) == [
        ("$", False),
        (r"8.7 \times 10^{2}", True),
        (" USD", False),
    ]
    assert get_unicode_math(r"-8.7 \times 10^{-2}") == "\u22128.7 × 10⁻²"
    # Math isn't padded, since a fill could read as its sign, e.g., -
    for value, spec in [
        ("text", ".2r"),
        ("text", ".2m"),
        (1.0, "->12.2m"),
        (1.0, "012.2m"),
        (1.0, "^9m"),
    ]:
        with pytest.raises(ValueError):
            format_with_spec(value, spec)
    assert SpecFormatter().format("{value:.2r} kg/h", value=868.37) == (
        "870 kg/h"
    )
    assert SpecFormatter("unicode").format("{:.1m} kg/h", 868.37) == (
        "8.7 × 10² kg/h"
    )
