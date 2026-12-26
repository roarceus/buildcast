"""Labels: did a run fail, and was the failure likely flaky? The rules are in ADR 0015.

Everything here is known only after a run ends, so none of it can be a feature of that run.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from buildcast.storage import Row

_COMPLETED = "completed"
_PASSED = "success"
_FAILED = frozenset({"failure", "timed_out"})


class NoLabel(StrEnum):
    """Why a run has no label. The last six are GitHub conclusions."""

    UNFINISHED = "unfinished"
    NO_JOBS = "no_jobs"
    UNKNOWN_JOB_COUNT = "unknown_job_count"
    ACTION_REQUIRED = "action_required"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    STARTUP_FAILURE = "startup_failure"
    NEUTRAL = "neutral"
    STALE = "stale"


_NO_RESULT = frozenset(
    {
        NoLabel.ACTION_REQUIRED,
        NoLabel.CANCELLED,
        NoLabel.SKIPPED,
        NoLabel.STARTUP_FAILURE,
        NoLabel.NEUTRAL,
        NoLabel.STALE,
    }
)


@dataclass(frozen=True)
class RunLabel:
    """The label of one run. Either `failed` and `labeled_attempt` are set, or `no_label` is."""

    failed: bool | None
    labeled_attempt: int | None
    likely_flaky: bool
    no_label: NoLabel | None


def label_run(attempts: Sequence[Row]) -> RunLabel:
    """Label one run from its rows in the raw `runs` table, one row per attempt.

    Raises ValueError if there are no rows, if they belong to different runs, or if GitHub
    reports a conclusion that ADR 0015 doesn't cover.
    """
    if len({row["run_id"] for row in attempts}) != 1:
        raise ValueError("expected the attempts of exactly one run")
    ordered = sorted(attempts, key=lambda row: int(row["run_attempt"]))
    results = [_result(row) for row in ordered]

    for index, result in enumerate(results):
        if isinstance(result, bool):
            return RunLabel(
                failed=result,
                labeled_attempt=ordered[index]["run_attempt"],
                likely_flaky=result and any(later is False for later in results[index + 1 :]),
                no_label=None,
            )
    last = results[-1]
    assert isinstance(last, NoLabel)
    return RunLabel(None, None, likely_flaky=False, no_label=last)


def _result(row: Row) -> bool | NoLabel:
    """Return True if the attempt failed, False if it passed, or why it has no real result."""
    if row["status"] != _COMPLETED:
        return NoLabel.UNFINISHED
    conclusion = row["conclusion"]
    if conclusion == _PASSED:
        return False
    if conclusion in _FAILED:
        if row["job_count"] is None:
            return NoLabel.UNKNOWN_JOB_COUNT
        return True if row["job_count"] > 0 else NoLabel.NO_JOBS
    if conclusion in _NO_RESULT:
        return NoLabel(conclusion)
    raise ValueError(f"run {row['run_id']}: no label rule for conclusion {conclusion!r}")
