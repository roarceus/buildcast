"""Tests for the label rules in ADR 0015."""

from typing import Any

import pytest

from buildcast.labels import NoLabel, RunLabel, label_run

PASSED = RunLabel(failed=False, labeled_attempt=1, likely_flaky=False, no_label=None)
FAILED = RunLabel(failed=True, labeled_attempt=1, likely_flaky=False, no_label=None)


def attempts(*conclusions: str | None, jobs: int | None = 3) -> list[dict[str, Any]]:
    """Build one run. A conclusion of None is an attempt that is still running."""
    return [
        {
            "run_id": 5,
            "run_attempt": number,
            "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion,
            "job_count": jobs if conclusion in ("failure", "timed_out") else None,
        }
        for number, conclusion in enumerate(conclusions, start=1)
    ]


def unlabeled(reason: NoLabel) -> RunLabel:
    return RunLabel(failed=None, labeled_attempt=None, likely_flaky=False, no_label=reason)


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("success", PASSED),
        ("failure", FAILED),
        ("timed_out", FAILED),
        ("action_required", unlabeled(NoLabel.ACTION_REQUIRED)),
        ("cancelled", unlabeled(NoLabel.CANCELLED)),
        ("skipped", unlabeled(NoLabel.SKIPPED)),
        ("startup_failure", unlabeled(NoLabel.STARTUP_FAILURE)),
        ("neutral", unlabeled(NoLabel.NEUTRAL)),
        ("stale", unlabeled(NoLabel.STALE)),
        (None, unlabeled(NoLabel.UNFINISHED)),
    ],
)
def test_single_attempt(conclusion: str | None, expected: RunLabel) -> None:
    assert label_run(attempts(conclusion)) == expected


@pytest.mark.parametrize("conclusion", ["failure", "timed_out"])
@pytest.mark.parametrize(
    ("jobs", "reason"), [(0, NoLabel.NO_JOBS), (None, NoLabel.UNKNOWN_JOB_COUNT)]
)
def test_failure_needs_a_job_that_ran(conclusion: str, jobs: int | None, reason: NoLabel) -> None:
    assert label_run(attempts(conclusion, jobs=jobs)) == unlabeled(reason)


@pytest.mark.parametrize(
    ("conclusions", "failed", "attempt", "flaky"),
    [
        (("failure", "success"), True, 1, True),
        (("failure", "failure"), True, 1, False),
        (("failure", "failure", "success"), True, 1, True),
        (("failure", "cancelled", "success"), True, 1, True),
        (("failure", "cancelled"), True, 1, False),
        (("failure", None), True, 1, False),
        (("success", "failure"), False, 1, False),
        (("success", "failure", "success"), False, 1, False),
        (("action_required", "success"), False, 2, False),
        (("action_required", "failure"), True, 2, False),
        (("action_required", "failure", "success"), True, 2, True),
        (("cancelled", "success"), False, 2, False),
    ],
)
def test_first_real_result_decides(
    conclusions: tuple[str | None, ...], failed: bool, attempt: int, flaky: bool
) -> None:
    assert label_run(attempts(*conclusions)) == RunLabel(failed, attempt, flaky, None)


def test_failure_without_jobs_does_not_decide_or_make_a_run_flaky() -> None:
    first, second = attempts("failure", "success")

    label = label_run([{**first, "job_count": 0}, second])

    assert label == RunLabel(failed=False, labeled_attempt=2, likely_flaky=False, no_label=None)


@pytest.mark.parametrize(
    ("conclusions", "reason"),
    [
        (("action_required", "cancelled"), NoLabel.CANCELLED),
        (("cancelled", "skipped"), NoLabel.SKIPPED),
        (("action_required", None), NoLabel.UNFINISHED),
    ],
)
def test_reason_comes_from_the_last_attempt(
    conclusions: tuple[str | None, ...], reason: NoLabel
) -> None:
    assert label_run(attempts(*conclusions)) == unlabeled(reason)


def test_unfinished_attempt_is_skipped_if_a_later_one_exists() -> None:
    label = label_run(attempts("action_required", None, "success"))

    assert label == RunLabel(failed=False, labeled_attempt=3, likely_flaky=False, no_label=None)


def test_order_of_rows_does_not_matter() -> None:
    assert label_run(attempts("failure", "success")[::-1]).likely_flaky


@pytest.mark.parametrize("conclusion", ["brand_new", "no_jobs", "unfinished", None])
def test_unknown_conclusion_is_an_error(conclusion: str | None) -> None:
    row = {**attempts("success")[0], "conclusion": conclusion}

    with pytest.raises(ValueError, match="run 5: no label rule for conclusion"):
        label_run([row])


def test_rows_of_other_runs_are_an_error() -> None:
    first, second = attempts("failure", "success")

    with pytest.raises(ValueError, match="exactly one run"):
        label_run([first, {**second, "run_id": 6}])
    with pytest.raises(ValueError, match="exactly one run"):
        label_run([])
