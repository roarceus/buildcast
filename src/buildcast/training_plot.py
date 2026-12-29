"""Plot of precision against recall for the best models on the validation period.

`python -m buildcast.training_plot` reads the scores that `buildcast.train` wrote. matplotlib is a
development dependency, like DVC, so nothing in the service may import this module.
"""

from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.ticker import PercentFormatter
from sklearn.metrics import precision_recall_curve

from buildcast.evaluation import EvaluationConfig, best_recall, judge_warnings
from buildcast.train import LOGISTIC_REGRESSION, SCORES_PATH, XGBOOST

PLOT_PATH = Path("reports/precision_recall.png")

_LINES = {XGBOOST: ("XGBoost", "#257de0"), LOGISTIC_REGRESSION: ("Logistic regression", "#f47230")}
_INK, _MUTED, _GRID = "#191919", "#666666", "#e7e7e7"
# With only a few warnings, precision jumps up and down and the line can't be read.
_MIN_WARNINGS = 50


def plot(scores: pd.DataFrame, min_precision: float) -> Figure:
    """Return the plot for runs with `failed`, `previous_failed` and one score column per model."""
    failed = scores["failed"].to_numpy()
    figure, axes = plt.subplots(figsize=(8, 5), layout="constrained")
    axes.axhline(min_precision, color=_MUTED, linewidth=1.5, linestyle=(0, (6, 4)), zorder=1)
    axes.annotate(
        f"Minimum precision {min_precision:.0%}",
        (1, min_precision),
        (0, 5),
        textcoords="offset points",
        ha="right",
        color=_MUTED,
    )
    for model, (name, color) in _LINES.items():
        score = scores[model].to_numpy()
        precision, recall, thresholds = precision_recall_curve(failed, score)
        warnings = len(score) - np.searchsorted(np.sort(score), thresholds)
        shown = np.flatnonzero(warnings >= _MIN_WARNINGS)
        axes.plot(recall[shown], precision[shown], color=color, linewidth=2, label=name, zorder=2)
        if point := best_recall(failed, score, min_precision):
            # Below the line of the weaker model, so that it doesn't touch the other one.
            below = model == LOGISTIC_REGRESSION
            _mark(axes, point.recall, point.precision, color, f"{point.recall:.1%}", below=below)
    baseline = judge_warnings(failed, scores["previous_failed"].to_numpy())
    if baseline.precision is not None and baseline.recall is not None:
        label = f"Previous result, {baseline.recall:.1%}"
        _mark(axes, baseline.recall, baseline.precision, _INK, label, below=True)

    axes.set_title("Failures found on the validation period", loc="left", color=_INK)
    axes.set_xlabel("Recall: share of failures with a warning", color=_MUTED)
    axes.set_ylabel("Precision: share of warnings that are right", color=_MUTED)
    axes.set(xlim=(0, 1), ylim=(0, 1))
    for axis in (axes.xaxis, axes.yaxis):
        axis.set_major_formatter(PercentFormatter(1))
    axes.grid(color=_GRID, linewidth=1)
    axes.set_axisbelow(True)
    axes.tick_params(colors=_MUTED, length=0)
    axes.spines[:].set_visible(False)
    axes.legend(frameon=False, labelcolor=_MUTED, loc="upper right")
    return figure


def _mark(
    axes: Axes, recall: float, precision: float, color: str, label: str, *, below: bool = False
) -> None:
    axes.plot(recall, precision, "o", color=color, markersize=9, markeredgecolor="white", zorder=3)
    offset = (-8, -14) if below else (6, 7)
    axes.annotate(
        label,
        (recall, precision),
        offset,
        textcoords="offset points",
        ha="right" if below else "left",
        color=_INK,
    )


def main() -> None:
    """Write the plot."""
    min_precision = EvaluationConfig.from_yaml(Path("configs/evaluation.yaml")).min_precision
    PLOT_PATH.parent.mkdir(exist_ok=True)
    # Without the version of matplotlib in the file, an update alone doesn't change it.
    plot(pd.read_parquet(SCORES_PATH), min_precision).savefig(
        PLOT_PATH, dpi=150, metadata={"Software": None}
    )


if __name__ == "__main__":
    main()
