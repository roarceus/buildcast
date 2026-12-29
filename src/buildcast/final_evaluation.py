"""Final evaluation of the kept model. The rules are in ADR 0021.

`python -m buildcast.final_evaluation` runs everything on the validation period, to check the code
and the saved model. With `--open-test` it uses the test period, which is done once.
"""

import argparse
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import mlflow
import mlflow.sklearn
import numpy as np
import pandas as pd
import yaml
from sklearn.metrics import average_precision_score

from buildcast.config import IngestionConfig
from buildcast.evaluation import (
    EvaluationConfig,
    judge_warnings,
    load_period,
    previous_result,
    primary_metric,
)
from buildcast.features import FeatureConfig, feature_table
from buildcast.labels import LABELS_PATH, label_repository, label_table, needs_finish_time
from buildcast.split import SPLIT_PATH, TEST, VALIDATION, SplitConfig, labeled_runs
from buildcast.storage import RUNS, RawStore
from buildcast.tracking import TrackingConfig, check_server, git_state, start_run
from buildcast.train import model_input

Report = dict[str, Any]


@dataclass(frozen=True)
class FinalConfig:
    """Settings of the final evaluation, see `configs/final_evaluation.yaml`."""

    model_id: str
    training: Mapping[str, Any]
    warning_threshold: float
    comparison_threshold: float
    max_precision_loss: float
    draws: int
    seed: int
    range: float
    min_failures: int
    open_from: date
    former_start: date
    former_end: date
    former_repositories: Sequence[str]

    @classmethod
    def from_yaml(cls, path: Path) -> "FinalConfig":
        """Load settings. A missing or unknown key raises TypeError."""
        return cls(**yaml.safe_load(path.read_text()))


def assess(runs: pd.DataFrame, config: FinalConfig, min_precision: float) -> Report:
    """Compare the model with the previous result, and decide whether it passes.

    `runs` has one row per run with `failed`, `previous_failed`, `started_at` and the `score` of the
    model.
    """
    failed, score = runs["failed"].to_numpy(), runs["score"].to_numpy()
    baseline = judge_warnings(failed, previous_result(runs))
    warning = judge_warnings(failed, score >= config.warning_threshold)
    comparison = judge_warnings(failed, score >= config.comparison_threshold)
    report: Report = {
        "previous_result": asdict(baseline),
        "model_at_warning_threshold": asdict(warning)
        | {"recall_at_min_precision": primary_metric(warning, min_precision)},
        "model_at_comparison_threshold": asdict(comparison),
        "pr_auc": float(average_precision_score(failed, score)),
        "ranges": ranges(runs, config),
    }
    lowest, _ = report["ranges"]["recall_difference"]
    recall_shown = lowest > 0
    precision_kept = (
        comparison.precision is not None
        and comparison.precision >= (baseline.precision or 0.0) - config.max_precision_loss
    )
    return report | {
        "recall_is_higher": recall_shown,
        "precision_is_close": precision_kept,
        "passes": recall_shown and precision_kept,
    }


def ranges(runs: pd.DataFrame, config: FinalConfig) -> dict[str, list[float]]:
    """Return how far the results move if whole days are drawn at random, with repeats.

    Runs of one day are not independent, for example when one broken branch fails ten times.
    """
    failed, score = runs["failed"].to_numpy(), runs["score"].to_numpy()
    warned = score >= config.warning_threshold
    compared = score >= config.comparison_threshold
    previous = previous_result(runs)
    counts = pd.DataFrame(
        {
            "failures": failed,
            "warnings": warned,
            "caught": warned & failed,
            "compared_caught": compared & failed,
            "previous_caught": previous & failed,
        }
    ).astype(int)
    per_day = counts.groupby(runs["started_at"].dt.date.to_numpy()).sum()
    random = np.random.default_rng(config.seed)
    drawn = random.integers(len(per_day), size=(config.draws, len(per_day)))
    totals = pd.DataFrame(per_day.to_numpy()[drawn].sum(axis=1), columns=per_day.columns)
    results = {
        "recall": totals["caught"] / totals["failures"],
        "precision": totals["caught"] / totals["warnings"],
        "recall_difference": (totals["compared_caught"] - totals["previous_caught"])
        / totals["failures"],
    }
    outside = (1 - config.range) / 2
    return {
        name: [float(value) for value in values.quantile([outside, 1 - outside])]
        for name, values in results.items()
    }


def breakdown(runs: pd.DataFrame, by: pd.Series, config: FinalConfig) -> list[Report]:
    """Return the result of each group. The groups can't change whether the model passes."""
    rows = []
    for name, group in runs.groupby(by.to_numpy()):
        failed, score = group["failed"].to_numpy(), group["score"].to_numpy()
        baseline = judge_warnings(failed, previous_result(group))
        comparison = judge_warnings(failed, score >= config.comparison_threshold)
        warning = judge_warnings(failed, score >= config.warning_threshold)
        rows.append(
            {
                "group": str(name),
                "runs": baseline.runs,
                "failures": baseline.failures,
                "previous_recall": baseline.recall,
                "previous_precision": baseline.precision,
                "comparison_recall": comparison.recall,
                "comparison_precision": comparison.precision,
                "warning_recall": warning.recall,
                "warning_precision": warning.precision,
                "too_few_failures": baseline.failures < config.min_failures,
            }
        )
    return rows


def flaky_failures(runs: pd.DataFrame, config: FinalConfig) -> list[Report]:
    """Return the share of failures that get a warning, for likely flaky and other failures."""
    failures = runs[runs["failed"]]
    return [
        {
            "likely_flaky": bool(flaky),
            "failures": len(group),
            "warning_recall": float((group["score"] >= config.warning_threshold).mean()),
            "comparison_recall": float((group["score"] >= config.comparison_threshold).mean()),
            "previous_recall": float(previous_result(group).mean()),
        }
        for flaky, group in failures.groupby("likely_flaky")
    ]


def evaluate_period(runs: pd.DataFrame, config: FinalConfig, min_precision: float) -> Report:
    """Return the result of all runs, and of each group of runs."""
    history = runs["previous_failed"].notna().map({True: "known", False: "unknown"})
    return {
        "days": int(runs["started_at"].dt.date.nunique()),
        **assess(runs, config, min_precision),
        "by_repository": breakdown(runs, runs["repo"], config),
        "by_previous_result": breakdown(runs, history, config),
        "by_flaky": flaky_failures(runs, config),
    }


def check_open(config: FinalConfig, split: SplitConfig, today: date) -> None:
    """Raise ValueError if the test period may not be opened yet, or was opened before."""
    if _report_path(TEST).exists():
        raise ValueError(f"the test period was already used, see {_report_path(TEST)}")
    if today < config.open_from:
        raise ValueError(f"the test period can be opened from {config.open_from}")
    if git_state()[1]:
        raise ValueError("commit everything first, so that the rules are fixed before the results")
    # A run after the end shows that the data was updated after the period was over.
    started = pd.read_parquet(SPLIT_PATH, columns=["started_at"])["started_at"]
    if started.max() < _midnight(split.test_end):
        raise ValueError("the data ends inside the test period, update it first")


def former_runs(config: FinalConfig, end: date) -> pd.DataFrame:
    """Return the runs of the former repositories that started before `end`, with features."""
    ingestion = IngestionConfig.from_yaml(Path("configs/ingestion.yaml"))
    store = RawStore(ingestion.data_dir)
    repos = config.former_repositories
    # Finish times were only looked up for the configured repositories. The runs without one started
    # weeks before `former_start` and only count as history, so their start is close enough.
    finish_times = [
        {
            "repo": repo,
            "run_id": attempt["run_id"],
            "run_attempt": attempt["run_attempt"],
            "finished_at": attempt["run_started_at"],
        }
        for repo in repos
        for attempts, label in label_repository(store, repo)
        if (attempt := needs_finish_time(attempts, label, ingestion.max_run_days))
    ]
    late = max((row["finished_at"] for row in finish_times), default=None)
    if late and late + timedelta(days=ingestion.max_run_days) > _midnight(config.former_start):
        raise ValueError("a run without a finish time may have ended after former_start")
    labels = label_table(store, repos, finish_times, ingestion.max_run_days).to_pylist()
    features = feature_table(
        store, repos, labels, FeatureConfig.from_yaml(Path("configs/features.yaml"))
    )
    runs = pd.DataFrame(
        row
        for repo in repos
        for row in labeled_runs(
            repo,
            store.read_repository(RUNS, repo).to_pylist(),
            [label for label in labels if label["repo"] == repo],
        )
    )
    flaky = pd.DataFrame(labels)[["repo", "run_id", "likely_flaky"]]
    key = ["repo", "run_id"]
    runs = runs.merge(features.to_pandas(), on=key, validate="1:1").merge(flaky, on=key)
    start = runs["started_at"]
    inside = (start >= _midnight(config.former_start)) & (start < _midnight(end))
    return runs[inside].astype({"failed": bool}).reset_index(drop=True)


def _plain(value: Any) -> Any:
    # JSON has no dates.
    return value.isoformat() if isinstance(value, date) else value


def _report_path(period: str) -> Path:
    return Path(f"reports/final_evaluation_{period}.json")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def _with_flaky(runs: pd.DataFrame) -> pd.DataFrame:
    labels = pd.read_parquet(LABELS_PATH, columns=["repo", "run_id", "likely_flaky"])
    return runs.merge(labels, on=["repo", "run_id"], validate="1:1")


def main() -> None:
    """Evaluate the kept model and write the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open-test", action="store_true", help="use the test period, once")
    open_test = parser.parse_args().open_test

    config = FinalConfig.from_yaml(Path("configs/final_evaluation.yaml"))
    split = SplitConfig.from_yaml(Path("configs/split.yaml"))
    min_precision = EvaluationConfig.from_yaml(Path("configs/evaluation.yaml")).min_precision
    tracking = TrackingConfig.from_yaml(Path("configs/tracking.yaml"))
    if open_test:
        check_open(config, split, datetime.now(UTC).date())
    check_server(tracking)
    mlflow.set_tracking_uri(tracking.tracking_uri)
    model = mlflow.sklearn.load_model(f"models:/{config.model_id}")

    def scored(runs: pd.DataFrame) -> pd.DataFrame:
        return runs.assign(score=model.predict_proba(model_input(runs))[:, 1])

    period = TEST if open_test else VALIDATION
    params = {"period": period, "min_precision": min_precision} | {
        name: value for name, value in asdict(config).items() if name != "seed"
    }
    with start_run(f"final-evaluation-{period}", params, config.seed, tracking):
        report: Report = {
            "period": period,
            "model_id": config.model_id,
            "training": {name: _plain(value) for name, value in config.training.items()},
            VALIDATION: evaluate_period(
                scored(_with_flaky(load_period(VALIDATION))), config, min_precision
            ),
        }
        if open_test:
            report[TEST] = evaluate_period(
                scored(_with_flaky(load_period(TEST, open_test=True))), config, min_precision
            )
        # Without --open-test, the former repositories also stop before the test period.
        end = config.former_end if open_test else split.test_start
        report["former_repositories"] = evaluate_period(
            scored(former_runs(config, end)), config, min_precision
        )
        path = _report_path(period)
        path.write_text(json.dumps(report, indent=2) + "\n")
        mlflow.log_artifact(str(path))
        result = report[period]
        mlflow.log_metrics(
            {
                "recall": result["model_at_warning_threshold"]["recall"],
                "pr_auc": result["pr_auc"],
                "passes": float(result["passes"]),
            }
        )
    print(f"{path}: passes on {period}: {result['passes']}")


if __name__ == "__main__":
    main()
