"""Tests for the metric and the baselines in ADR 0018."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from buildcast.evaluation import (
    EvaluationConfig,
    OperatingPoint,
    WarningResult,
    always_pass,
    best_recall,
    evaluate,
    judge_warnings,
    load_period,
    previous_result,
)
from buildcast.features import FEATURES_PATH
from buildcast.labels import LABELS_PATH
from buildcast.split import SPLIT_PATH

# From the highest to the lowest score: fail, pass, fail, pass, pass, fail.
FAILED = np.array([1, 0, 1, 0, 0, 1], dtype=bool)
SCORES = np.array([0.9, 0.8, 0.7, 0.6, 0.5, 0.4])
NEVER = np.zeros(6, dtype=bool)


def test_highest_recall_at_the_minimum_precision() -> None:
    # Warning on the first three catches 2 of 3 failures with 2 of 3 warnings right.
    assert best_recall(FAILED, SCORES, 0.6) == OperatingPoint(0.7, 2 / 3, 2 / 3)


def test_minimum_precision_itself_is_allowed() -> None:
    # Warning on all six has a precision of exactly 50%.
    assert best_recall(FAILED, SCORES, 0.5) == OperatingPoint(0.4, 0.5, 1.0)


def test_equal_recall_takes_the_more_precise_threshold() -> None:
    failed = np.array([1, 0, 0], dtype=bool)
    assert best_recall(failed, np.array([0.9, 0.5, 0.1]), 0.3) == OperatingPoint(0.9, 1.0, 1.0)


def test_equal_scores_get_the_same_warning() -> None:
    # The first two can't be told apart, so 100% precision is out of reach.
    assert best_recall(FAILED, np.array([0.9, 0.9, 0.7, 0.6, 0.5, 0.4]), 0.9) is None


def test_primary_metric_is_zero_below_the_minimum_precision() -> None:
    # Equal scores for all runs: the only choice is to warn always, with a precision of 50%.
    result = evaluate(FAILED, np.full(6, 0.5), NEVER, 0.6)
    assert (result.recall_at_min_precision, result.threshold) == (0.0, None)
    assert result.pr_auc == 0.5
    assert not result.beats_previous_result


def test_model_must_also_win_at_the_precision_of_the_baseline() -> None:
    # 10 failures in 30 runs. The baseline warns 10 times and is right 4 times: 40% and 40%.
    failed = np.arange(30) < 10
    baseline = np.isin(np.arange(30), [0, 1, 2, 3, 10, 11, 12, 13, 14, 15])
    # Scores put 2 failures first, then all passed runs, then the other failures.
    weak = np.where(np.arange(30) < 2, 3.0, np.where(failed, 1.0, 2.0))
    result = evaluate(failed, weak, baseline, 0.5)
    # The primary metric of the baseline is 0, so the first condition alone would let this through.
    assert result.recall_at_min_precision == 0.2
    assert result.recall_at_baseline_precision == 0.2
    assert not result.beats_previous_result

    good = np.where(np.arange(30) < 6, 3.0, np.where(failed, 1.0, 2.0))
    assert evaluate(failed, good, baseline, 0.5).beats_previous_result


def test_equal_to_the_baseline_does_not_beat_it() -> None:
    warned = np.array([1, 0, 1, 0, 0, 0], dtype=bool)
    assert not evaluate(FAILED, warned.astype(float), warned, 0.5).beats_previous_result


def test_evaluation_without_failures_is_an_error() -> None:
    with pytest.raises(ValueError, match="no failed runs"):
        evaluate(NEVER, SCORES, NEVER, 0.5)


def test_warnings_are_counted() -> None:
    warned = np.array([1, 1, 0, 0, 0, 0], dtype=bool)
    assert judge_warnings(FAILED, warned) == WarningResult(6, 3, 2, 0.5, 1 / 3)
    assert judge_warnings(NEVER, NEVER) == WarningResult(6, 0, 0, None, None)


def test_baselines() -> None:
    runs = pd.DataFrame({"previous_failed": [True, False, None]})
    assert list(previous_result(runs)) == [True, False, False]
    assert list(always_pass(runs)) == [False, False, False]


def test_test_period_is_only_loaded_on_purpose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / SPLIT_PATH).parent.mkdir(parents=True)
    runs = pd.DataFrame({"repo": "a/b", "run_id": [1, 2]})
    runs.assign(period=["validation", "test"]).to_parquet(SPLIT_PATH)
    runs.assign(failed=[True, False]).to_parquet(LABELS_PATH)
    runs.assign(previous_failed=[False, True]).to_parquet(FEATURES_PATH)

    assert list(load_period("validation")["run_id"]) == [1]
    with pytest.raises(ValueError, match="final evaluation"):
        load_period("test")
    assert list(load_period("test", open_test=True)["run_id"]) == [2]


def test_config_has_the_minimum_of_the_decision() -> None:
    path = Path(__file__).parents[1] / "configs/evaluation.yaml"
    assert EvaluationConfig.from_yaml(path) == EvaluationConfig(min_precision=0.5)
