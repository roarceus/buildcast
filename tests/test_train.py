"""Tests for the training rules in ADR 0020."""

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from buildcast.evaluation import Evaluation
from buildcast.features import FEATURE_FIELDS
from buildcast.train import (
    COUNTS,
    EVENT,
    HOUR,
    LOGISTIC_REGRESSION,
    NUMBERS,
    RATES,
    XGBOOST,
    YES_NO,
    Range,
    TrainConfig,
    Try,
    best,
    logistic_regression_input,
    model_input,
    pick_settings,
    score,
    train,
    xgboost_input,
)

CONFIG = TrainConfig.from_yaml(Path("configs/train.yaml"))


def runs(count: int = 3, **columns: list[Any]) -> pd.DataFrame:
    """Return runs without missing values, except for the given columns."""
    values: dict[str, list[Any]] = {
        **{name: [False] * count for name in YES_NO},
        **{name: [0.0] * count for name in RATES},
        **{name: [0] * count for name in COUNTS},
        EVENT: ["push"] * count,
        HOUR: [12] * count,
        "repo": ["o/r"] * count,
        "failed": [True] * count,
    }
    return pd.DataFrame({**values, **columns})


def prepare(preparation: Any, training: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Fit on training runs and return the prepared new runs with column names."""
    preparation.fit(model_input(training))
    return pd.DataFrame(
        preparation.transform(model_input(new)), columns=preparation.get_feature_names_out()
    )


def test_every_feature_is_used_and_nothing_else() -> None:
    assert sorted([*NUMBERS, EVENT, HOUR]) == sorted(field.name for field in FEATURE_FIELDS)
    assert set(model_input(runs())) == {*NUMBERS, EVENT, HOUR}


def test_yes_no_and_unknown_become_numbers() -> None:
    values = model_input(runs(previous_failed=[True, False, None]))["previous_failed"]
    np.testing.assert_array_equal(values, [1.0, 0.0, np.nan])


def test_missing_value_becomes_the_training_median_and_is_marked() -> None:
    training = runs(5, branch_failure_rate=[0.0, 0.2, 0.2, 1.0, None])
    new = runs(3, branch_failure_rate=[None, 0.2, 0.9])
    result = prepare(logistic_regression_input(with_hour=False), training, new)
    rate = result["numbers__branch_failure_rate"]
    marked = result["numbers__missingindicator_branch_failure_rate"]
    assert rate[0] == rate[1] < rate[2]
    assert marked[0] > marked[1] == marked[2]


def test_logistic_regression_gets_counts_on_a_log_scale() -> None:
    # 0, 9 and 99 are one step of 10 apart after adding 1.
    values = runs(3, files_changed=[0, 9, 99])
    result = prepare(logistic_regression_input(with_hour=False), values, values)
    count = result["counts__files_changed"]
    assert count[1] - count[0] == pytest.approx(count[2] - count[1])


def test_xgboost_gets_missing_values_and_counts_unchanged() -> None:
    values = runs(3, files_changed=[0, 3000, None])
    result = prepare(xgboost_input(with_hour=False), values, values)
    np.testing.assert_array_equal(result["numbers__files_changed"], [0, 3000, np.nan])


@pytest.mark.parametrize("preparation", [logistic_regression_input, xgboost_input])
def test_event_that_was_not_in_training_is_zero_everywhere(preparation: Any) -> None:
    training = runs(2, event=["push", "schedule"])
    new = runs(2, event=["push", "release"])
    result = prepare(preparation(with_hour=False), training, new).filter(like="event_")
    assert result.to_numpy().tolist() == [[1, 0], [0, 0]]


@pytest.mark.parametrize("preparation", [logistic_regression_input, xgboost_input])
def test_hour_is_optional(preparation: Any) -> None:
    without = prepare(preparation(with_hour=False), runs(), runs())
    with_hour = prepare(preparation(with_hour=True), runs(), runs())
    assert not without.filter(like="hour").shape[1]
    assert with_hour.filter(like="hour").shape[1]


def history(seed: int, count: int = 600) -> pd.DataFrame:
    """Return made-up runs that fail more often if the branch failed before."""
    random = np.random.default_rng(seed)
    rate = random.random(count)
    values = runs(count, branch_failure_rate=list(rate), files_changed=list(rate[::-1] * 100))
    return values.assign(failed=random.random(count) < rate**2)


@pytest.mark.parametrize("model", [LOGISTIC_REGRESSION, XGBOOST])
def test_search_settings_are_repeatable_and_inside_the_ranges(model: str) -> None:
    picked = pick_settings(CONFIG, model)
    assert picked == pick_settings(CONFIG, model)
    assert len(picked) == CONFIG.search_settings
    for name, space in CONFIG.spaces[model].items():
        values = [settings[name] for settings in picked]
        if isinstance(space, Range):
            assert all(space.low <= value <= space.high for value in values)
            assert len(set(values)) > 1
        else:
            assert set(values) == set(space)


def test_unknown_scale_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown scale"):
        Range(1, 2, "lgo")


@pytest.mark.parametrize("model", [LOGISTIC_REGRESSION, XGBOOST])
def test_same_seed_gives_the_same_scores(model: str) -> None:
    settings = pick_settings(CONFIG, model)[0]
    first, second = (
        score(train(model, settings, 7, history(1), max_iter=1000), history(2), 0.5)
        for _ in range(2)
    )
    assert first == second
    assert first.recall_at_min_precision > 0


@pytest.mark.parametrize("model", [LOGISTIC_REGRESSION, XGBOOST])
def test_balanced_weights_raise_the_scores(model: str) -> None:
    settings = pick_settings(CONFIG, model)[0]
    none, balanced = (
        train(model, {**settings, "class_weight": weight}, 7, history(1), max_iter=1000)
        .predict_proba(model_input(history(2)))[:, 1]
        .mean()
        for weight in ("none", "balanced")
    )
    assert balanced > none


def test_best_try_has_the_highest_primary_metric_then_pr_auc() -> None:
    tries = [
        Try(XGBOOST, {"number": number}, Evaluation(recall, 0.5, pr_auc, 0.0, False))
        for number, (recall, pr_auc) in enumerate([(0.2, 0.9), (0.3, 0.4), (0.3, 0.5)])
    ]
    assert best(tries).settings == {"number": 2}
