"""Labels: did a run fail, and was the failure likely flaky? The rules are in ADR 0015.

Everything here is known only after a run ends, so none of it can be a feature of that run.
`python -m buildcast.labels` writes one row per run of the repositories in `configs/repos.yaml`.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from buildcast.config import IngestionConfig, load_repositories
from buildcast.storage import FINISH_TIMES_PATH, JOBS, RUNS, RawStore, Row

LABELS_PATH = Path("data/processed/labels.parquet")

LABELS_SCHEMA = pa.schema(
    [
        pa.field("repo", pa.string(), nullable=False),
        pa.field("run_id", pa.int64(), nullable=False),
        pa.field("created_at", pa.timestamp("ms", tz="UTC"), nullable=False),
        # Null if the run has no label. `no_label` then says why.
        pa.field("failed", pa.bool_()),
        pa.field("labeled_attempt", pa.int32()),
        pa.field("likely_flaky", pa.bool_(), nullable=False),
        pa.field("no_label", pa.string()),
        # When the labeled attempt ended (ADR 0014). Null without a label, or if GitHub no longer
        # has the run. It decides which runs count as history for later runs.
        pa.field("finished_at", pa.timestamp("ms", tz="UTC")),
    ]
)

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


# Every conclusion that has a rule.
RUN_CONCLUSIONS = frozenset({_PASSED, *_FAILED, *_NO_RESULT})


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


def label_repository(store: RawStore, repo: str) -> Iterator[tuple[list[Row], RunLabel]]:
    """Yield the attempts and the label of every run of one repository, sorted by run ID."""
    runs = defaultdict(list)
    for row in store.read_repository(RUNS, repo).to_pylist():
        runs[row["run_id"]].append(row)
    for _, attempts in sorted(runs.items()):
        yield attempts, label_run(attempts)


def needs_finish_time(attempts: Sequence[Row], label: RunLabel, max_run_days: int) -> Row | None:
    """Return the labeled attempt if it passed and its `updated_at` can't be its finish time.

    GitHub changes `updated_at` on old runs, at least 90 days after they started.
    """
    if label.failed is not False:
        return None
    row = _labeled_row(attempts, label)
    late = row["updated_at"] - row["run_started_at"] > timedelta(days=max_run_days)
    return row if late else None


def finish_time(
    attempts: Sequence[Row],
    label: RunLabel,
    job_ends: Mapping[tuple[int, int], datetime],
    fetched: Mapping[tuple[int, int], datetime | None],
    max_run_days: int,
) -> datetime | None:
    """Return when the labeled attempt ended, or None if there is no label or no time.

    `job_ends` and `fetched` are keyed by run ID and attempt. Raises ValueError if a time that
    should have been fetched is missing, because that is not the same as an unavailable one.
    """
    if label.labeled_attempt is None:
        return None
    key = (attempts[0]["run_id"], label.labeled_attempt)
    if label.failed:
        return job_ends.get(key)
    if needs_finish_time(attempts, label, max_run_days):
        if key not in fetched:
            raise ValueError(f"run {key[0]}: no finish time, run buildcast.finish_times first")
        return fetched[key]
    updated_at: datetime = _labeled_row(attempts, label)["updated_at"]
    return updated_at


def label_table(
    store: RawStore, repos: Iterable[str], finish_times: Iterable[Row], max_run_days: int
) -> pa.Table:
    """Label every run of these repositories, sorted by repository and run ID."""
    fetched: dict[str, dict[tuple[int, int], datetime | None]] = defaultdict(dict)
    for row in finish_times:
        fetched[row["repo"]][row["run_id"], row["run_attempt"]] = row["finished_at"]
    rows = []
    for repo in sorted(repos):
        job_ends = _job_ends(store, repo)
        for attempts, label in label_repository(store, repo):
            run = {"run_id": attempts[0]["run_id"], "created_at": attempts[0]["created_at"]}
            finished_at = finish_time(attempts, label, job_ends, fetched[repo], max_run_days)
            rows.append({"repo": repo, **run, **asdict(label), "finished_at": finished_at})
    return pa.Table.from_pylist(rows, schema=LABELS_SCHEMA)


def main() -> None:
    """Write the labels of all configured repositories to `LABELS_PATH`."""
    config = IngestionConfig.from_yaml(Path("configs/ingestion.yaml"))
    repositories = load_repositories(Path("configs/repos.yaml"))
    labels = label_table(
        RawStore(config.data_dir),
        [repository.name for repository in repositories],
        pq.read_table(FINISH_TIMES_PATH).to_pylist(),
        config.max_run_days,
    )
    LABELS_PATH.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(labels, LABELS_PATH)
    print(f"{LABELS_PATH}: {labels.num_rows} runs from {len(repositories)} repositories")


def _labeled_row(attempts: Sequence[Row], label: RunLabel) -> Row:
    return next(row for row in attempts if row["run_attempt"] == label.labeled_attempt)


def _job_ends(store: RawStore, repo: str) -> dict[tuple[int, int], datetime]:
    """Return the end of the last job per run ID and attempt."""
    ends: dict[tuple[int, int], datetime] = {}
    for job in store.read_repository(JOBS, repo).to_pylist():
        if job["completed_at"]:
            key = (job["run_id"], job["run_attempt"])
            ends[key] = max(job["completed_at"], ends.get(key, job["completed_at"]))
    return ends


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


if __name__ == "__main__":
    main()
