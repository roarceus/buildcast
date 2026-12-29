"""Plot of the final evaluation: failures found per repository, model and previous result.

`python -m buildcast.final_evaluation_plot validation` (or `test`) reads the report of that period.
matplotlib is a development dependency, so nothing in the service may import this module.
"""

import argparse
import json
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.ticker import PercentFormatter

from buildcast.split import TEST, VALIDATION

_MODEL, _PREVIOUS = "#257de0", "#f47230"
_INK, _MUTED, _GRID = "#191919", "#666666", "#e7e7e7"


def plot(report: dict[str, Any], period: str) -> Figure:
    """Return the plot for the report of one period, the largest gain at the top."""
    rows = sorted(
        (row for row in report["by_repository"] if row["failures"]),
        key=lambda row: row["comparison_recall"] - row["previous_recall"],
    )
    figure, axes = plt.subplots(figsize=(8, 0.32 * len(rows) + 1.6), layout="constrained")
    places = range(len(rows))
    model = [row["comparison_recall"] for row in rows]
    previous = [row["previous_recall"] for row in rows]
    axes.hlines(places, previous, model, color="#c2c2c2", linewidth=2, zorder=1)
    # The model is drawn smaller and on top, so that both are visible if they are equal.
    axes.scatter(previous, places, s=80, color=_PREVIOUS, label="Previous result", zorder=2)
    axes.scatter(model, places, s=45, color=_MODEL, edgecolor="white", label="Model", zorder=3)
    names = [
        f"{row['group']} ({row['failures']}{', too few' if row['too_few_failures'] else ''})"
        for row in rows
    ]
    axes.set_yticks(places, names)
    axes.set_title(
        f"Failures found per repository, {period} period",
        loc="left",
        color=_INK,
    )
    axes.set_xlabel(
        "Recall at the comparison threshold. In brackets: number of failures.", color=_MUTED
    )
    axes.set_xlim(-0.02, 1)
    axes.xaxis.set_major_formatter(PercentFormatter(1))
    axes.grid(axis="x", color=_GRID, linewidth=1)
    axes.set_axisbelow(True)
    axes.tick_params(colors=_MUTED, length=0)
    axes.spines[:].set_visible(False)
    axes.legend(frameon=False, labelcolor=_MUTED, loc="lower right")
    return figure


def main() -> None:
    """Write the plot next to the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("period", choices=[VALIDATION, TEST])
    period = parser.parse_args().period
    path = Path(f"reports/final_evaluation_{period}.json")
    report = json.loads(path.read_text())[period]
    plot(report, period).savefig(path.with_suffix(".png"), dpi=150, metadata={"Software": None})


if __name__ == "__main__":
    main()
