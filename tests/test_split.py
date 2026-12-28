"""Tests for the periods in ADR 0018: nothing from a later period gets into an earlier one."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from buildcast.split import SplitConfig, assign_periods, labeled_runs

CONFIG = SplitConfig(date(2026, 5, 1), date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1))
VALIDATION_START = datetime(2026, 11, 1, tzinfo=UTC)
TEST_START = datetime(2026, 12, 1, tzinfo=UTC)
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)


def run(started: datetime, sha: str, **changes: Any) -> dict[str, Any]:
    """A run that finished as soon as it started."""
    row = {"repo": "a/b", "head_sha": sha, "started_at": started, "finished_at": started}
    return row | changes


def periods(*runs: dict[str, Any]) -> list[str | None]:
    result = assign_periods(pd.DataFrame(runs), CONFIG)
    return [None if pd.isna(period) else period for period in result]


@pytest.mark.parametrize(
    ("started", "expected"),
    [
        (datetime(2026, 5, 1, tzinfo=UTC) - SECOND, None),
        (datetime(2026, 5, 1, tzinfo=UTC), "training"),
        (VALIDATION_START - SECOND, "training"),
        (VALIDATION_START, "validation"),
        (TEST_START - SECOND, "validation"),
        (TEST_START, "test"),
        (datetime(2027, 1, 1, tzinfo=UTC) - SECOND, "test"),
        (datetime(2027, 1, 1, tzinfo=UTC), None),
    ],
)
def test_period_follows_the_start(started: datetime, expected: str | None) -> None:
    assert periods(run(started, "x")) == [expected]


def test_commit_on_both_sides_is_dropped_from_the_earlier_period() -> None:
    assert periods(
        run(VALIDATION_START - HOUR, "x"),
        run(VALIDATION_START + HOUR, "x"),
        run(VALIDATION_START - HOUR, "y"),
    ) == [None, "validation", "training"]


def test_commit_in_all_periods_stays_only_in_the_last() -> None:
    assert periods(
        run(VALIDATION_START - HOUR, "x"), run(VALIDATION_START, "x"), run(TEST_START, "x")
    ) == [None, None, "test"]


def test_same_sha_in_another_repository_is_another_commit() -> None:
    assert periods(run(VALIDATION_START - HOUR, "x"), run(VALIDATION_START, "x", repo="c/d")) == [
        "training",
        "validation",
    ]


@pytest.mark.parametrize(
    ("finished", "expected"),
    [
        (VALIDATION_START, "training"),
        (VALIDATION_START + SECOND, None),
        (None, None),
    ],
)
def test_run_without_a_result_at_the_boundary_is_dropped(
    finished: datetime | None, expected: str | None
) -> None:
    unfinished = run(VALIDATION_START - HOUR, "x", finished_at=finished)
    assert periods(unfinished, run(VALIDATION_START, "y")) == [expected, "validation"]


def test_a_dropped_validation_run_still_keeps_its_commit_out_of_training() -> None:
    assert periods(
        run(VALIDATION_START - HOUR, "x"),
        run(TEST_START - HOUR, "x", finished_at=TEST_START + HOUR),
    ) == [None, None]


def test_no_training_run_starts_later_and_no_commit_is_on_both_sides() -> None:
    # One run every 7 hours from April to January. Every fourth has the commit of the one before.
    first = datetime(2026, 4, 1, tzinfo=UTC)
    runs = pd.DataFrame(
        run(first + 7 * n * HOUR, str(n - 1 if n % 4 == 0 else n)) for n in range(1000)
    )
    runs["period"] = assign_periods(runs, CONFIG)
    parts = [runs[runs["period"] == name] for name in ("training", "validation", "test")]
    assert all(len(part) for part in parts)
    for earlier, later in zip(parts, parts[1:], strict=False):
        assert earlier["started_at"].max() < later["started_at"].min()
    shas = [set(part["head_sha"]) for part in parts]
    assert not (shas[0] & shas[1] or shas[0] & shas[2] or shas[1] & shas[2])


def test_a_run_starts_with_the_attempt_that_gave_the_label() -> None:
    attempts = [
        {"run_id": 1, "run_attempt": n, "head_sha": "x", "run_started_at": started}
        for n, started in ((1, VALIDATION_START - HOUR), (2, VALIDATION_START + HOUR))
    ]
    finished = VALIDATION_START + 2 * HOUR
    label = {"run_id": 1, "labeled_attempt": 2, "failed": False, "finished_at": finished}
    unlabeled = {"run_id": 2, "labeled_attempt": None, "failed": None, "finished_at": None}
    assert labeled_runs("a/b", attempts, [label, unlabeled]) == [
        {
            "repo": "a/b",
            "run_id": 1,
            "head_sha": "x",
            "started_at": VALIDATION_START + HOUR,
            "finished_at": finished,
            "failed": False,
        }
    ]


def test_config_has_the_dates_of_the_decision() -> None:
    assert SplitConfig.from_yaml(Path(__file__).parents[1] / "configs/split.yaml") == CONFIG


def test_periods_out_of_order_are_an_error() -> None:
    with pytest.raises(ValueError, match="order"):
        SplitConfig(date(2026, 5, 1), date(2026, 12, 1), date(2026, 11, 1), date(2027, 1, 1))
