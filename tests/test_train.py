"""Tests for the preparation of the features in ADR 0020."""

from typing import Any

import numpy as np
import pandas as pd
import pytest

from buildcast.features import FEATURE_FIELDS
from buildcast.train import (
    COUNTS,
    EVENT,
    HOUR,
    NUMBERS,
    RATES,
    YES_NO,
    logistic_regression_input,
    model_input,
    xgboost_input,
)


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
