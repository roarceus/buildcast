"""How models and baselines are judged. The rules are in ADR 0018.

`evaluate` is used for every model. `python -m buildcast.evaluation` judges the baselines on the
validation period and saves them in MLflow. The test period is not read here.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import mlflow
import numpy as np
import pandas as pd
import yaml
from sklearn.metrics import average_precision_score, precision_recall_curve

from buildcast.features import FEATURES_PATH
from buildcast.labels import LABELS_PATH
from buildcast.split import SPLIT_PATH, TEST, VALIDATION
from buildcast.tracking import TrackingConfig, start_run


@dataclass(frozen=True)
class EvaluationConfig:
    """Evaluation settings, see `configs/evaluation.yaml`."""

    min_precision: float

    @classmethod
    def from_yaml(cls, path: Path) -> "EvaluationConfig":
        """Load settings. A missing or unknown key raises TypeError."""
        return cls(**yaml.safe_load(path.read_text()))


@dataclass(frozen=True)
class WarningResult:
    """How good a set of warnings was."""

    runs: int
    failures: int
    warnings: int
    # None without warnings.
    precision: float | None
    # None without failures.
    recall: float | None


@dataclass(frozen=True)
class OperatingPoint:
    """Warn if the score is at least `threshold`."""

    threshold: float
    precision: float
    recall: float


@dataclass(frozen=True)
class Evaluation:
    """Scores of one model on one period."""

    # Primary metric: recall at the minimum precision, 0 if no threshold reaches it.
    recall_at_min_precision: float
    # None if no threshold reaches the minimum precision.
    threshold: float | None
    pr_auc: float
    # Recall at the precision of the previous result, or higher.
    recall_at_baseline_precision: float
    beats_previous_result: bool


def judge_warnings(failed: np.ndarray, warned: np.ndarray) -> WarningResult:
    """Judge yes or no warnings: a baseline, or a model with a fixed threshold."""
    caught = int((failed & warned).sum())
    failures, warnings = int(failed.sum()), int(warned.sum())
    return WarningResult(
        runs=len(failed),
        failures=failures,
        warnings=warnings,
        precision=caught / warnings if warnings else None,
        recall=caught / failures if failures else None,
    )


def primary_metric(result: WarningResult, min_precision: float) -> float:
    """Return the recall, or 0 if the warnings are not precise enough."""
    precise = result.precision is not None and result.precision >= min_precision
    return result.recall or 0.0 if precise else 0.0


def best_recall(
    failed: np.ndarray, scores: np.ndarray, min_precision: float
) -> OperatingPoint | None:
    """Return the threshold with the highest recall at `min_precision` or more, None without one."""
    precision, recall, thresholds = precision_recall_curve(failed, scores)
    # The last point has no threshold: it stands for no warnings at all.
    allowed = np.flatnonzero(precision[:-1] >= min_precision)
    if not len(allowed):
        return None
    # Thresholds go up and recall goes down. With equal recall, fewer warnings are more precise.
    best = allowed[recall[allowed] == recall[allowed[0]]][-1]
    return OperatingPoint(float(thresholds[best]), float(precision[best]), float(recall[best]))


def evaluate(
    failed: np.ndarray, scores: np.ndarray, previous_failed: np.ndarray, min_precision: float
) -> Evaluation:
    """Score a model and compare it with the previous result on the same runs.

    `scores` are higher for runs that are more likely to fail. `previous_failed` are the warnings of
    `previous_result`. Raises ValueError if no run failed, because recall is not defined then.
    """
    if not failed.any():
        raise ValueError("no failed runs to evaluate on")
    baseline = judge_warnings(failed, previous_failed)
    baseline_precision = baseline.precision or 0.0
    baseline_recall = baseline.recall or 0.0
    baseline_primary = primary_metric(baseline, min_precision)

    point = best_recall(failed, scores, min_precision)
    primary = point.recall if point else 0.0
    same_precision = best_recall(failed, scores, baseline_precision)
    recall_at_baseline = same_precision.recall if same_precision else 0.0
    return Evaluation(
        recall_at_min_precision=primary,
        threshold=point.threshold if point else None,
        pr_auc=float(average_precision_score(failed, scores)),
        recall_at_baseline_precision=recall_at_baseline,
        beats_previous_result=primary > baseline_primary and recall_at_baseline > baseline_recall,
    )


def always_pass(runs: pd.DataFrame) -> np.ndarray:
    """Baseline: never warn."""
    return np.zeros(len(runs), dtype=bool)


def previous_result(runs: pd.DataFrame) -> np.ndarray:
    """Baseline: warn if the previous finished run on the branch failed. Unknown is no warning."""
    return (runs["previous_failed"] == True).to_numpy(dtype=bool)  # noqa: E712


BASELINES: dict[str, Callable[[pd.DataFrame], np.ndarray]] = {
    "always-pass": always_pass,
    "previous-result": previous_result,
}
# Every tracked run needs a seed (ADR 0019). Nothing in the baselines is random.
BASELINE_SEED = 0


def load_period(period: str, *, open_test: bool = False) -> pd.DataFrame:
    """Return the runs of one period with their features and `failed`.

    The test period is used once, for the final evaluation. Raises ValueError if it is asked for
    without `open_test`.
    """
    if period == TEST and not open_test:
        raise ValueError("the test period is only for the final evaluation, see ADR 0018")
    split = pd.read_parquet(SPLIT_PATH, filters=[("period", "==", period)])
    labels = pd.read_parquet(LABELS_PATH, columns=["repo", "run_id", "failed"])
    key = ["repo", "run_id"]
    runs = split.merge(labels, on=key, validate="1:1").merge(
        pd.read_parquet(FEATURES_PATH), on=key, validate="1:1"
    )
    if len(runs) != len(split):
        raise ValueError(f"{period}: labels or features are missing for some runs")
    return runs.astype({"failed": bool})


def track_baselines(runs: pd.DataFrame, min_precision: float, tracking: TrackingConfig) -> None:
    """Judge both baselines on runs of the validation period, print the results and save them."""
    params = {"period": VALIDATION, "min_precision": min_precision}
    for name, baseline in BASELINES.items():
        result = judge_warnings(runs["failed"].to_numpy(), baseline(runs))
        metrics = {
            "runs": result.runs,
            "failures": result.failures,
            "warnings": result.warnings,
            "recall_at_min_precision": primary_metric(result, min_precision),
        }
        # Not defined without warnings or without failures. Saving 0 would be wrong.
        if result.precision is not None:
            metrics["precision"] = result.precision
        if result.recall is not None:
            metrics["recall"] = result.recall
        table = _table(runs, baseline)
        with start_run(name, params, BASELINE_SEED, tracking):
            mlflow.log_metrics(metrics)
            mlflow.log_text(table, "per_repository.md")
        print(f"\n{name} on {VALIDATION}\n\n{table}")


def _table(runs: pd.DataFrame, baseline: Callable[[pd.DataFrame], np.ndarray]) -> str:
    """Return the result of a baseline over all runs and per repository, as a Markdown table."""
    lines = [
        "| Repository | Runs | Failed | Warnings | Precision | Recall |",
        "|---|---|---|---|---|---|",
    ]
    for repo, group in [("all", runs), *runs.groupby("repo")]:
        result = judge_warnings(group["failed"].to_numpy(), baseline(group))
        lines.append(
            f"| {repo} | {result.runs} | {result.failures} | {result.warnings} "
            f"| {_percent(result.precision)} | {_percent(result.recall)} |"
        )
    return "\n".join(lines)


def _percent(share: float | None) -> str:
    return "none" if share is None else f"{share:.1%}"


def main() -> None:
    """Judge both baselines on the validation period and save them in MLflow."""
    track_baselines(
        load_period(VALIDATION),
        EvaluationConfig.from_yaml(Path("configs/evaluation.yaml")).min_precision,
        TrackingConfig.from_yaml(Path("configs/tracking.yaml")),
    )


if __name__ == "__main__":
    main()
