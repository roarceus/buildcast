"""Tests for the rules of the final evaluation in ADR 0021."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from buildcast import final_evaluation
from buildcast.final_evaluation import (
    FinalConfig,
    assess,
    breakdown,
    check_open,
    evaluate_period,
    flaky_failures,
    ranges,
)
from buildcast.final_evaluation_plot import plot
from buildcast.split import SplitConfig

SETTINGS = FinalConfig.from_yaml(Path("configs/final_evaluation.yaml"))
SPLIT = SplitConfig.from_yaml(Path("configs/split.yaml"))
CONFIG = replace(SETTINGS, warning_threshold=0.8, comparison_threshold=0.5, draws=500)
START = datetime(2026, 11, 1, 12, tzinfo=UTC)


def day(
    number: int, *, caught: int, missed: int, false_alarms: int, previous: int, wrong: int
) -> pd.DataFrame:
    """Return the runs of one day.

    The model catches the first `caught` failures at the comparison threshold, the previous result
    the first `previous`. `false_alarms` and `wrong` are warnings of the two on runs that passed.
    """
    failures = caught + missed
    passes = max(false_alarms, wrong, 1)
    return pd.DataFrame(
        {
            "repo": "o/r",
            "started_at": START + timedelta(days=number),
            "failed": [True] * failures + [False] * passes,
            "score": [0.6] * caught
            + [0.1] * missed
            + [0.6] * false_alarms
            + [0.1] * (passes - false_alarms),
            "previous_failed": [i < previous for i in range(failures)]
            + [i < wrong for i in range(passes)],
            "likely_flaky": False,
        }
    )


def month(**counts: int) -> pd.DataFrame:
    return pd.concat([day(number, **counts) for number in range(30)], ignore_index=True)


def test_passes_with_more_failures_found_at_the_same_precision() -> None:
    # Model: 5 of 10 found, 5 of 10 warnings right. Previous result: 3 of 10, 3 of 6.
    report = assess(month(caught=5, missed=5, false_alarms=5, previous=3, wrong=3), CONFIG, 0.5)
    assert report["ranges"]["recall_difference"] == pytest.approx([0.2, 0.2])
    assert report["passes"]


def test_fails_if_the_range_of_the_difference_includes_zero() -> None:
    # On average the model finds more, but on half of the days it finds less.
    good = dict(caught=8, missed=2, false_alarms=2, previous=3, wrong=3)
    bad = dict(caught=1, missed=9, false_alarms=1, previous=5, wrong=5)
    runs = pd.concat([day(i, **(good if i % 2 else bad)) for i in range(6)], ignore_index=True)
    report = assess(runs, CONFIG, 0.5)
    found = report["model_at_comparison_threshold"]["recall"]
    assert found > report["previous_result"]["recall"]
    assert report["precision_is_close"]
    assert not report["recall_is_higher"]
    assert not report["passes"]


@pytest.mark.parametrize(("false_alarms", "passes"), [(56, True), (60, False)])
def test_fails_if_precision_is_more_than_3_points_lower(false_alarms: int, passes: bool) -> None:
    # Previous result: 50%. Model: 50 of 106 (47.2%) or 50 of 110 (45.5%).
    counts = dict(caught=50, missed=50, previous=30, wrong=30)
    report = assess(month(**counts, false_alarms=false_alarms), CONFIG, 0.5)
    assert report["recall_is_higher"]
    assert report["passes"] is passes


def test_ranges_are_repeatable_and_come_from_whole_days() -> None:
    same = month(caught=5, missed=5, false_alarms=5, previous=3, wrong=3)
    same["score"] += 0.3
    assert ranges(same, CONFIG) == ranges(same, CONFIG)
    # Every day is the same, so drawing days changes nothing. Drawing single runs would.
    low, high = ranges(same, CONFIG)["recall"]
    assert low == high == pytest.approx(0.5)


def test_low_precision_at_the_warning_threshold_is_reported_and_does_not_decide() -> None:
    runs = month(caught=5, missed=5, false_alarms=6, previous=3, wrong=4)
    report = assess(runs, replace(CONFIG, warning_threshold=0.5), 0.5)
    warning = report["model_at_warning_threshold"]
    assert warning["precision"] == pytest.approx(5 / 11)
    assert warning["recall_at_min_precision"] == 0.0
    assert report["passes"]


def test_all_repositories_are_shown_and_small_ones_are_marked() -> None:
    counts = dict(caught=1, missed=0, false_alarms=0, previous=0, wrong=0)
    big = month(**counts)
    small = big[big["started_at"] < START + timedelta(days=29)].assign(repo="o/small")
    runs = pd.concat([big, small], ignore_index=True)
    rows = breakdown(runs, runs["repo"], CONFIG)
    assert [(r["group"], r["failures"], r["too_few_failures"]) for r in rows] == [
        ("o/r", 30, False),
        ("o/small", 29, True),
    ]


def test_flaky_failures_are_judged_separately() -> None:
    runs = month(caught=1, missed=1, false_alarms=0, previous=0, wrong=0)
    runs["likely_flaky"] = runs["failed"] & (runs["score"] < 0.5)
    recall = {r["likely_flaky"]: r["comparison_recall"] for r in flaky_failures(runs, CONFIG)}
    assert recall == {False: 1.0, True: 0.0}


def test_runs_without_a_previous_result_are_their_own_group() -> None:
    runs = month(caught=1, missed=1, false_alarms=0, previous=1, wrong=0)
    runs["previous_failed"] = runs["previous_failed"].astype(object).where(runs["score"] > 0.5)
    groups = evaluate_period(runs, CONFIG, 0.5)["by_previous_result"]
    assert {r["group"]: r["runs"] for r in groups} == {"known": 30, "unknown": 60}


@pytest.mark.parametrize(
    ("today", "dirty", "last_run", "error"),
    [
        pytest.param("2027-01-01", False, "2027-01-02", "can be opened from", id="too early"),
        pytest.param("2027-01-02", True, "2027-01-02", "commit everything", id="not committed"),
        pytest.param("2027-01-02", False, "2026-12-31", "update it first", id="old data"),
        pytest.param("2027-01-02", False, "2027-01-02", None, id="ready"),
    ],
)
def test_test_period_opens_only_when_everything_is_ready(
    today: str,
    dirty: bool,
    last_run: str,
    error: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "split.parquet"
    pd.DataFrame({"started_at": [pd.Timestamp(last_run, tz="UTC")]}).to_parquet(path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(final_evaluation, "SPLIT_PATH", path)
    monkeypatch.setattr(final_evaluation, "git_state", lambda: ("sha", dirty))
    if error is None:
        check_open(SETTINGS, SPLIT, date.fromisoformat(today))
    else:
        with pytest.raises(ValueError, match=error):
            check_open(SETTINGS, SPLIT, date.fromisoformat(today))


def test_plot_shows_every_repository_with_failures() -> None:
    runs = month(caught=1, missed=0, false_alarms=0, previous=0, wrong=0)
    small = runs[:4].assign(repo="o/small")
    report = evaluate_period(pd.concat([runs, small], ignore_index=True), CONFIG, 0.5)
    names = [label.get_text() for label in plot(report, "test").axes[0].get_yticklabels()]
    assert sorted(names) == ["o/r (30)", "o/small (2, too few)"]


def test_test_period_can_not_be_opened_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("reports").mkdir()
    Path("reports/final_evaluation_test.json").write_text("{}")
    with pytest.raises(ValueError, match="already used"):
        check_open(SETTINGS, SPLIT, date(2027, 1, 5))
