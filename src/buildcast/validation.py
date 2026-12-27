"""Data checks: stop the pipeline if the data is wrong. The rules are in ADR 0016.

`python -m buildcast.validation` checks the raw data and labels of the repositories in
`configs/repos.yaml`. It writes a report if everything is fine, and exits with an error if not.
"""

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pandera.pandas as pa
import pyarrow as arrow
import pyarrow.parquet as pq
import yaml
from pandera.errors import SchemaErrors

from buildcast.config import IngestionConfig, Repository, load_repositories
from buildcast.labels import LABELS_PATH, LABELS_SCHEMA, RUN_CONCLUSIONS
from buildcast.storage import COMMITS, JOBS, RUNS, RawStore

REPORT_PATH = Path("data/processed/validation.json")

_SHA = r"[0-9a-f]{40}"
_RUN_KEY = ["repo", "run_id"]
_ATTEMPT_KEY = [*_RUN_KEY, "run_attempt"]
KEYS = {
    "runs": _ATTEMPT_KEY,
    "jobs": ["repo", "job_id"],
    "commits": ["repo", "sha"],
    "labels": _RUN_KEY,
}


@dataclass(frozen=True)
class ValidationConfig:
    """Limits and allowed values, see `configs/validation.yaml`."""

    max_run_attempt: int
    max_job_count: int
    events: list[str]
    statuses: list[str]
    job_conclusions: list[str]
    rows_shown: int

    @classmethod
    def from_yaml(cls, path: Path) -> "ValidationConfig":
        """Load limits. A missing or unknown key raises TypeError."""
        return cls(**yaml.safe_load(path.read_text()))


def main() -> None:
    """Check the data and write the report, or exit with every problem found."""
    ingestion = IngestionConfig.from_yaml(Path("configs/ingestion.yaml"))
    repositories = load_repositories(Path("configs/repos.yaml"))
    tables = load_tables(RawStore(ingestion.data_dir), repositories, LABELS_PATH)
    problems = find_problems(
        tables,
        repositories,
        ValidationConfig.from_yaml(Path("configs/validation.yaml")),
        ingestion.backfill_start,
        datetime.now(UTC),
        ingestion.max_run_days,
    )
    if problems:
        sys.exit("\n".join(["Data checks failed.", *problems]))
    failed, finished_at = tables["labels"]["failed"], tables["labels"]["finished_at"]
    report = {
        "repositories": len(repositories),
        "rows": {name: len(frame) for name, frame in tables.items()},
        "labeled_runs": int(failed.count()),
        "failed_runs": int(failed.sum()),
        "labeled_runs_without_finish_time": int((failed.notna() & finished_at.isna()).sum()),
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Data checks passed: {json.dumps(report)}")


def load_tables(
    store: RawStore, repositories: Sequence[Repository], labels_path: Path
) -> dict[str, pd.DataFrame]:
    """Load the raw tables of these repositories, with a `repo` column, and the labels."""
    tables = {}
    for table in (RUNS, JOBS, COMMITS):
        frames = []
        for repository in repositories:
            rows = store.read_repository(table, repository.name)
            names = arrow.array([repository.name] * rows.num_rows, arrow.string())
            frames.append(_to_frame(rows.append_column("repo", names)))
        tables[table.name] = pd.concat(frames, ignore_index=True)
    return tables | {"labels": _to_frame(pq.read_table(labels_path))}


def _to_frame(table: arrow.Table) -> pd.DataFrame:
    """Convert to pandas and keep the exact Arrow types, also for columns with nulls."""
    frame: pd.DataFrame = table.to_pandas(types_mapper=pd.ArrowDtype)
    return frame


def find_problems(
    tables: Mapping[str, pd.DataFrame],
    repositories: Sequence[Repository],
    config: ValidationConfig,
    first_day: date,
    now: datetime,
    max_run_days: int,
) -> list[str]:
    """Check `runs`, `jobs`, `commits` and `labels`, and describe every broken rule.

    Each table needs a `repo` column and the Arrow types it has on disk. A description names the
    table, the rule, the number of failing rows and the keys of the first ones. The rules between
    tables are checked only if each table is fine by itself.
    """
    schemas = {
        "runs": _runs_schema(repositories, config, first_day, now),
        "jobs": _jobs_schema(config),
        "commits": _commits_schema(),
        "labels": _labels_schema(),
    }
    problems = [
        problem
        for name, schema in schemas.items()
        for problem in _table_problems(name, tables[name], schema, config.rows_shown)
    ]
    return problems or _cross_table_problems(tables, repositories, max_run_days, config.rows_shown)


def _runs_schema(
    repositories: Sequence[Repository], config: ValidationConfig, first_day: date, now: datetime
) -> pa.DataFrameSchema:
    workflows = {(r.name, workflow) for r in repositories for workflow in r.ci_workflows}
    return _schema(
        "runs",
        RUNS.schema,
        {
            "run_attempt": _in_range("run_attempt", 1, config.max_run_attempt),
            "job_count": _in_range("job_count", 0, config.max_job_count),
            "event": _known("event", config.events),
            "status": _known("status", config.statuses),
            "conclusion": _known("conclusion", sorted(RUN_CONCLUSIONS)),
            "head_sha": _valid_sha("head_sha"),
            "created_at": pa.Check.in_range(
                pd.Timestamp(first_day, tz="UTC"),
                pd.Timestamp(now),
                error=f"created_at is before {first_day} or in the future",
            ),
        },
        [
            pa.Check(
                lambda runs: pd.Series(
                    [
                        pair in workflows
                        for pair in zip(runs["repo"], runs["workflow_file"], strict=True)
                    ],
                    index=runs.index,
                ),
                error="workflow is not listed for the repository in configs/repos.yaml",
            ),
            pa.Check(
                lambda runs: (runs["status"] == "completed") == runs["conclusion"].notna(),
                error="a run has a conclusion exactly when it is completed",
            ),
            pa.Check(
                lambda runs: (runs["updated_at"] >= runs["run_started_at"]).fillna(True),
                error="updated_at is before run_started_at",
            ),
        ],
    )


def _jobs_schema(config: ValidationConfig) -> pa.DataFrameSchema:
    # Skipped and cancelled jobs often end before they start, so only jobs that ran are checked.
    return _schema(
        "jobs",
        JOBS.schema,
        {"conclusion": _known("conclusion", config.job_conclusions)},
        [
            pa.Check(
                lambda jobs: (
                    ~jobs["conclusion"].isin(["success", "failure", "timed_out"])
                    | (jobs["completed_at"] >= jobs["started_at"]).fillna(False)
                ),
                error="a job that passed or failed ends before it starts, or has no times",
            )
        ],
    )


def _commits_schema() -> pa.DataFrameSchema:
    details = ["committed_at", "parent_count", "additions", "deletions", "files"]
    return _schema(
        "commits",
        COMMITS.schema,
        {
            "sha": _valid_sha("sha"),
            "additions": pa.Check.ge(0, error="additions is negative"),
            "deletions": pa.Check.ge(0, error="deletions is negative"),
        },
        [
            pa.Check(
                lambda commits: commits["available"] == commits[details].notna().all(axis=1),
                error="a commit has details exactly when it is available",
            )
        ],
    )


def _labels_schema() -> pa.DataFrameSchema:
    return _schema(
        "labels",
        LABELS_SCHEMA,
        {},
        [
            pa.Check(
                lambda labels: labels["failed"].isna() == labels["no_label"].notna(),
                error="a run needs either a label or a reason for having none",
            ),
            pa.Check(
                lambda labels: labels["failed"].isna() == labels["labeled_attempt"].isna(),
                error="labeled_attempt is set exactly when there is a label",
            ),
            pa.Check(
                lambda labels: ~labels["likely_flaky"] | labels["failed"].fillna(False),
                error="only failed runs can be likely flaky",
            ),
            pa.Check(
                lambda labels: labels["failed"].notna() | labels["finished_at"].isna(),
                error="a run without a label must not have a finish time",
            ),
        ],
    )


def _cross_table_problems(
    tables: Mapping[str, pd.DataFrame],
    repositories: Sequence[Repository],
    max_run_days: int,
    rows_shown: int,
) -> list[str]:
    runs, jobs, commits, labels = (tables[name] for name in ("runs", "jobs", "commits", "labels"))
    attempts = runs.groupby(_RUN_KEY)["run_attempt"].agg(["max", "count"])
    job_rows = jobs.groupby(_ATTEMPT_KEY).size()
    job_count = runs.set_index(_ATTEMPT_KEY)["job_count"].fillna(0)
    without_runs = {r.name for r in repositories} - set(runs["repo"])
    run_keys = pd.MultiIndex.from_frame(runs[_RUN_KEY]).unique()
    label_keys = pd.MultiIndex.from_frame(labels[_RUN_KEY])
    commit_keys = pd.MultiIndex.from_frame(commits[["repo", "sha"]])
    finished = labels.dropna(subset="finished_at").merge(
        runs, left_on=[*_RUN_KEY, "labeled_attempt"], right_on=_ATTEMPT_KEY
    )
    duration = finished["finished_at"] - finished["run_started_at"]
    finished_keys = pd.MultiIndex.from_frame(finished[_RUN_KEY])
    needed = pd.MultiIndex.from_frame(runs[["repo", "head_sha"]]).unique()

    failing: dict[str, Sequence[object] | pd.Index] = {
        "runs: repository in configs/repos.yaml has no runs": sorted(without_runs),
        "runs: an attempt is missing": attempts.index[attempts["max"] != attempts["count"]],
        "runs: the commit is not in commits": needed.difference(commit_keys),
        "jobs: rows don't match job_count of the run": _different(job_count, job_rows),
        "labels: runs and labels don't match": run_keys.symmetric_difference(label_keys),
        "labels: finished_at is before the run started": finished_keys[
            (duration < timedelta(0)).to_numpy(dtype=bool)
        ],
        f"labels: finished_at is more than {max_run_days} days after the start": finished_keys[
            (duration > timedelta(days=max_run_days)).to_numpy(dtype=bool)
        ],
    }
    return [_describe(rule, list(rows), rows_shown) for rule, rows in failing.items() if len(rows)]


def _different(left: "pd.Series[int]", right: "pd.Series[int]") -> pd.Index:
    """Return the keys whose values differ. A key missing on one side counts as zero."""
    difference = left.astype("int64").sub(right.astype("int64"), fill_value=0)
    return difference.index[difference != 0]


def _schema(
    name: str,
    columns: arrow.Schema,
    checks: Mapping[str, pa.Check],
    table_checks: list[pa.Check],
) -> pa.DataFrameSchema:
    """Build a schema from the Arrow columns of a table, plus a `repo` column."""
    fields = [field for field in columns if field.name != "repo"]
    return pa.DataFrameSchema(
        {
            "repo": pa.Column(pd.ArrowDtype(arrow.string())),
            **{
                field.name: pa.Column(
                    pd.ArrowDtype(_type_on_disk(field.type)),
                    checks.get(field.name),
                    nullable=field.nullable,
                )
                for field in fields
            },
        },
        checks=table_checks,
        unique=KEYS[name],
        strict=True,
    )


def _type_on_disk(column_type: arrow.DataType) -> arrow.DataType:
    """Parquet has no timestamps in seconds. They are stored in milliseconds."""
    if arrow.types.is_timestamp(column_type):
        return arrow.timestamp("ms", tz=column_type.tz)
    return column_type


def _in_range(column: str, low: int, high: int) -> pa.Check:
    return pa.Check.in_range(low, high, error=f"{column} is not between {low} and {high}")


def _known(column: str, values: list[str]) -> pa.Check:
    return pa.Check.isin(values, error=f"{column} has an unknown value")


def _valid_sha(column: str) -> pa.Check:
    return pa.Check.str_matches(f"^{_SHA}$", error=f"{column} is not a commit hash")


def _table_problems(
    name: str, frame: pd.DataFrame, schema: pa.DataFrameSchema, rows_shown: int
) -> list[str]:
    frame = frame.reset_index(drop=True)
    try:
        schema.validate(frame, lazy=True)
    except SchemaErrors as error:
        cases = error.failure_cases
    else:
        return []

    problems = []
    failing: Sequence[object]
    # A rule about the whole row is reported once per column, so rules are grouped by name.
    for check, group in cases.groupby("check", sort=False):
        columns = sorted({str(column) for column in group["column"].dropna()})
        rule = {
            "not_nullable": f"{', '.join(columns)} must not be empty",
            "multiple_fields_uniqueness": f"duplicate {', '.join(KEYS[name])}",
        }.get(str(check), str(check))
        if str(check).startswith("dtype"):
            rule = f"{', '.join(columns)} has the wrong type, expected {check}"
        rows = sorted({int(index) for index in group["index"].dropna()})
        if rows and set(KEYS[name]) <= set(frame.columns):
            failing = [tuple(row) for row in frame.loc[rows, KEYS[name]].to_numpy()]
        else:
            failing = sorted({str(case) for case in group["failure_case"]})
        problems.append(_describe(f"{name}: {rule}", failing, rows_shown))
    return problems


def _describe(rule: str, failing: Sequence[object], rows_shown: int) -> str:
    shown = "".join(f"\n    {row}" for row in failing[:rows_shown])
    more = len(failing) - rows_shown
    return f"{rule} ({len(failing)} failing){shown}" + (
        f"\n    and {more} more" if more > 0 else ""
    )


if __name__ == "__main__":
    main()
