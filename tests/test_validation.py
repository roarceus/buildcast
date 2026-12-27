"""Tests for the data checks in ADR 0016."""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from buildcast import labels, validation
from buildcast.config import Repository
from buildcast.labels import LABELS_SCHEMA
from buildcast.storage import (
    COMMITS,
    FINISH_TIMES_PATH,
    FINISH_TIMES_SCHEMA,
    JOBS,
    RUNS,
    RawStore,
    Row,
)
from buildcast.validation import ValidationConfig, find_problems

CONFIG = ValidationConfig.from_yaml(Path(__file__).parents[1] / "configs" / "validation.yaml")
REPOSITORIES = [Repository("a/app", "Go", ("ci.yml",))]
CREATED = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
ENDED = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
SHA = "a" * 40

Tables = dict[str, list[Row]]


def valid_tables() -> Tables:
    """One run that failed with one job and then passed, with its commit and label."""
    run = {
        "repo": "a/app",
        "run_id": 1,
        "run_attempt": 1,
        "run_number": 10,
        "workflow_file": "ci.yml",
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": SHA,
        "head_repository_id": None,
        "actor_id": 2,
        "triggering_actor_id": 2,
        "created_at": CREATED,
        "run_started_at": CREATED,
        "updated_at": ENDED,
        "job_count": 1,
    }
    job = {
        "repo": "a/app",
        "job_id": 100,
        "run_id": 1,
        "run_attempt": 1,
        "name": "test",
        "conclusion": "failure",
        "started_at": CREATED,
        "completed_at": ENDED,
        "failed_steps": None,
    }
    commit = {
        "repo": "a/app",
        "sha": SHA,
        "available": True,
        "author_id": None,
        "committed_at": CREATED,
        "parent_count": 1,
        "additions": 3,
        "deletions": 0,
        "files": [{"filename": "a.go", "status": "modified", "additions": 3, "deletions": 0}],
    }
    label = {
        "repo": "a/app",
        "run_id": 1,
        "created_at": CREATED,
        "failed": True,
        "labeled_attempt": 1,
        "likely_flaky": True,
        "no_label": None,
        "finished_at": ENDED,
    }
    passed = {**run, "run_attempt": 2, "conclusion": "success", "job_count": None}
    return {"runs": [run, passed], "jobs": [job], "commits": [commit], "labels": [label]}


def problems(
    tables: Tables, repositories: Sequence[Repository] = REPOSITORIES, **column_types: pa.DataType
) -> list[str]:
    """Check tables after giving them the types they have on disk, except for `column_types`."""
    frames = {}
    schemas = {t.name: t.schema for t in (RUNS, JOBS, COMMITS)} | {"labels": LABELS_SCHEMA}
    for name, rows in tables.items():
        fields = {field.name: field.type for field in schemas[name]} | {"repo": pa.string()}
        columns = list(rows[0])
        schema = pa.schema(
            [
                pa.field(
                    column,
                    column_types.get(
                        column,
                        pa.timestamp("ms", tz="UTC")
                        if pa.types.is_timestamp(fields.get(column, pa.string()))
                        else fields.get(column, pa.string()),
                    ),
                )
                for column in columns
            ]
        )
        table = pa.Table.from_pylist(rows, schema=schema)
        frames[name] = table.to_pandas(types_mapper=pd.ArrowDtype)
    return find_problems(
        frames, repositories, CONFIG, date(2026, 4, 1), datetime(2026, 12, 20, tzinfo=UTC), 35
    )


def test_valid_tables_pass() -> None:
    assert problems(valid_tables()) == []


def change(table: str, row: int, **values: Any) -> Callable[[Tables], None]:
    return lambda tables: tables[table][row].update(values)


@pytest.mark.parametrize(
    ("break_it", "expected"),
    [
        (change("runs", 0, status=None), "runs: status must not be empty"),
        (change("runs", 0, event="brand_new"), "runs: event has an unknown value"),
        (change("runs", 0, status="lost"), "runs: status has an unknown value"),
        (change("runs", 0, conclusion="odd"), "runs: conclusion has an unknown value"),
        (change("runs", 0, run_attempt=0), "runs: run_attempt is not between 1 and 100"),
        (change("runs", 0, job_count=-1), "runs: job_count is not between 0 and 1000"),
        (change("runs", 0, head_sha="abc"), "runs: head_sha is not a commit hash"),
        (
            change("runs", 0, created_at=datetime(2027, 1, 1, tzinfo=UTC)),
            "runs: created_at is before 2026-04-01 or in the future",
        ),
        (
            change("runs", 0, created_at=datetime(2020, 1, 1, tzinfo=UTC)),
            "runs: created_at is before 2026-04-01 or in the future",
        ),
        (change("runs", 0, workflow_file="docs.yml"), "runs: workflow is not listed"),
        (change("runs", 0, repo="b/dropped"), "runs: workflow is not listed"),
        (change("runs", 0, status="queued"), "runs: a run has a conclusion exactly when"),
        (change("runs", 0, conclusion=None), "runs: a run has a conclusion exactly when"),
        (
            change("runs", 0, run_started_at=ENDED, updated_at=CREATED),
            "runs: updated_at is before run_started_at",
        ),
        (change("jobs", 0, conclusion="odd"), "jobs: conclusion has an unknown value"),
        (
            change("jobs", 0, started_at=ENDED, completed_at=CREATED),
            "jobs: a job that passed or failed ends before it starts",
        ),
        (change("jobs", 0, completed_at=None), "jobs: a job that passed or failed ends before"),
        (change("commits", 0, sha="abc"), "commits: sha is not a commit hash"),
        (change("commits", 0, additions=-1), "commits: additions is negative"),
        (change("commits", 0, deletions=-1), "commits: deletions is negative"),
        (change("commits", 0, files=None), "commits: a commit has details exactly when"),
        (change("commits", 0, available=False), "commits: a commit has details exactly when"),
        (change("labels", 0, no_label="cancelled"), "labels: a run needs either a label or"),
        (change("labels", 0, labeled_attempt=None), "labels: labeled_attempt is set exactly"),
        (change("labels", 0, failed=False), "labels: only failed runs can be likely flaky"),
        (
            change(
                "labels", 0, failed=None, labeled_attempt=None, likely_flaky=False, no_label="x"
            ),
            "labels: a run without a label must not have a finish time",
        ),
        # Between tables
        (
            change("labels", 0, finished_at=datetime(2026, 12, 14, 8, 59, tzinfo=UTC)),
            "labels: finished_at is before the run started",
        ),
        (
            change("labels", 0, finished_at=datetime(2027, 1, 18, 9, 1, tzinfo=UTC)),
            "labels: finished_at is more than 35 days after the start",
        ),
        (change("runs", 1, run_attempt=3), "runs: an attempt is missing"),
        (change("commits", 0, sha="b" * 40), "runs: the commit is not in commits"),
        (change("runs", 0, job_count=2), "jobs: rows don't match job_count of the run"),
        (change("runs", 0, job_count=0), "jobs: rows don't match job_count of the run"),
        (change("jobs", 0, run_attempt=2), "jobs: rows don't match job_count of the run"),
        (change("labels", 0, run_id=2), "labels: runs and labels don't match"),
    ],
)
def test_each_rule_finds_its_problem(break_it: Callable[[Tables], None], expected: str) -> None:
    tables = valid_tables()
    break_it(tables)

    found = problems(tables)

    assert any(problem.startswith(expected) for problem in found), found


@pytest.mark.parametrize("table", ["runs", "jobs", "commits", "labels"])
def test_duplicate_keys_are_found(table: str) -> None:
    tables = valid_tables()
    tables[table].append(tables[table][0])

    assert any(problem.startswith(f"{table}: duplicate repo, ") for problem in problems(tables))


def test_wrong_type_is_found() -> None:
    tables = valid_tables()
    for run in tables["runs"]:
        run["run_number"] = str(run["run_number"])

    [problem] = problems(tables, run_number=pa.string())

    assert problem.startswith("runs: run_number has the wrong type, expected")


@pytest.mark.parametrize("missing", [True, False])
def test_missing_and_unexpected_columns_are_found(missing: bool) -> None:
    tables = valid_tables()
    if missing:
        del tables["jobs"][0]["name"]
    else:
        tables["jobs"][0]["email"] = "someone"

    [problem] = problems(tables)

    assert problem.startswith("jobs: column_")
    assert ("name" if missing else "email") in problem


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", None])
def test_jobs_that_did_not_run_may_end_before_they_start(conclusion: str | None) -> None:
    tables = valid_tables()
    tables["jobs"][0].update(conclusion=conclusion, started_at=ENDED, completed_at=CREATED)

    assert problems(tables) == []


def test_repository_without_runs_is_found() -> None:
    silent = Repository("a/silent", "Go", ("ci.yml",))

    assert problems(valid_tables(), [*REPOSITORIES, silent]) == [
        "runs: repository in configs/repos.yaml has no runs (1 failing)\n    a/silent"
    ]


def test_problem_names_the_first_failing_rows_and_counts_the_rest() -> None:
    tables = valid_tables()
    first = tables["runs"][0]
    tables["runs"] = [{**first, "run_id": number, "event": "odd"} for number in range(1, 8)]

    [problem] = problems(tables)

    assert problem.splitlines() == [
        "runs: event has an unknown value (7 failing)",
        *[f"    ('a/app', {number}, 1)" for number in range(1, 6)],
        "    and 2 more",
    ]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RawStore:
    """A project folder with one repository, its raw data and its labels."""
    configs = tmp_path / "configs"
    configs.mkdir()
    for name in ("ingestion.yaml", "validation.yaml"):
        (configs / name).write_text((Path(__file__).parents[1] / "configs" / name).read_text())
    (configs / "repos.yaml").write_text(
        "repositories: [{name: a/app, language: Go, ci_workflows: [ci.yml]}]"
    )
    monkeypatch.chdir(tmp_path)
    store = RawStore(Path("data/raw"))
    tables = valid_tables()
    for table in (RUNS, JOBS, COMMITS):
        rows = [{k: v for k, v in row.items() if k != "repo"} for row in tables[table.name]]
        store.write_day(table, "a/app", CREATED.date(), rows)
    pq.write_table(FINISH_TIMES_SCHEMA.empty_table(), FINISH_TIMES_PATH)
    labels.main()
    return store


def test_command_writes_a_report_for_valid_data(project: RawStore) -> None:
    validation.main()

    assert json.loads(validation.REPORT_PATH.read_text()) == {
        "repositories": 1,
        "rows": {"runs": 2, "jobs": 1, "commits": 1, "labels": 1},
        "labeled_runs": 1,
        "failed_runs": 1,
        "labeled_runs_without_finish_time": 0,
    }


def test_a_missing_finish_time_is_allowed_and_counted(project: RawStore) -> None:
    rows = pq.read_table(labels.LABELS_PATH).to_pylist()
    table = pa.Table.from_pylist([{**rows[0], "finished_at": None}], schema=LABELS_SCHEMA)
    pq.write_table(table, labels.LABELS_PATH)

    validation.main()

    report = json.loads(validation.REPORT_PATH.read_text())
    assert report["labeled_runs_without_finish_time"] == 1


def test_command_exits_with_an_error_and_no_report_for_bad_data(project: RawStore) -> None:
    rows = project.read_day(RUNS, "a/app", CREATED.date())
    project.write_day(RUNS, "a/app", CREATED.date(), [{**row, "event": "odd"} for row in rows])

    with pytest.raises(SystemExit) as stopped:
        validation.main()

    assert str(stopped.value).startswith("Data checks failed.\nruns: event has an unknown value")
    assert "('a/app', 1, 2)" in str(stopped.value)
    assert not validation.REPORT_PATH.exists()
