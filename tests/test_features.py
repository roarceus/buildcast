"""Tests for the features: the rules of ADR 0017, and that nothing leaks from the future."""

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from buildcast.features import (
    FEATURE_FIELDS,
    FeatureConfig,
    FinishedRun,
    History,
    StartedRun,
    compute_features,
    feature_rows,
)

ROOT = Path(__file__).parents[1]
CONFIG = FeatureConfig.from_yaml(ROOT / "configs/features.yaml")
NOW = datetime(2026, 6, 15, 12, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
RUN = StartedRun(
    run_id=100,
    started_at=NOW,
    workflow_file="test.yml",
    event="pull_request",
    head_repository_id=1,
    head_branch="fix",
    actor_id=7,
)


def past(run_id: int, failed: bool, finished: datetime = NOW - DAY, **changes: Any) -> FinishedRun:
    """A run like RUN that started 10 minutes before it finished."""
    started: dict[str, Any] = {"run_id": run_id, "started_at": finished - 10 * MINUTE}
    return FinishedRun(dataclasses.replace(RUN, **(started | changes)), failed, finished)


def commit(*files: str, **changes: Any) -> dict[str, Any]:
    details = {"available": True, "parent_count": 1, "additions": 5, "deletions": 2}
    return {"sha": "a", "files": [{"filename": name} for name in files]} | details | changes


def features(
    history: list[FinishedRun], run: StartedRun = RUN, commit: dict[str, Any] | None = None
) -> dict[str, Any]:
    return compute_features(run, History(history), commit, CONFIG)


def test_rates_and_counts_per_group() -> None:
    result = features(
        [
            past(1, True),
            past(2, False, head_branch="other"),
            past(3, True, workflow_file="lint.yml"),
            past(4, False, actor_id=8, head_branch="other", workflow_file="lint.yml"),
        ]
    )
    names = ("branch", "workflow", "author", "repository")
    assert {n: (result[f"{n}_failure_rate"], result[f"{n}_runs"]) for n in names} == {
        "branch": (1.0, 1),
        "workflow": (0.5, 2),
        "author": (pytest.approx(2 / 3), 3),
        "repository": (0.5, 4),
    }


def test_same_branch_name_in_another_fork_is_another_branch() -> None:
    assert features([past(1, True, head_repository_id=2)])["branch_runs"] == 0


def test_no_history_is_missing_and_not_zero() -> None:
    result = features([])
    assert result["previous_failed"] is None
    assert result["branch_failure_rate"] is None
    assert result["repository_failure_rate"] is None
    assert result["branch_runs"] == 0


def test_only_runs_that_finished_before_the_start_count() -> None:
    running = past(1, True, NOW + MINUTE)
    assert features([running]) == features([])
    assert features([past(1, True, NOW)])["branch_runs"] == 1


def test_window_has_fourteen_days_but_the_previous_result_has_no_limit() -> None:
    inside = features([past(1, True, NOW - 14 * DAY + MINUTE)])
    assert (inside["branch_runs"], inside["previous_failed"]) == (1, True)
    outside = features([past(1, True, NOW - 14 * DAY)])
    assert (outside["branch_runs"], outside["previous_failed"]) == (0, True)
    assert outside["branch_failure_rate"] is None


def test_previous_result_is_the_latest_started_run() -> None:
    slow = past(1, True, NOW - MINUTE, started_at=NOW - DAY)
    quick = past(2, False, NOW - 30 * MINUTE)
    assert features([slow, quick])["previous_failed"] is False


def test_a_run_is_never_its_own_history() -> None:
    # A run that ends in the second in which it starts would otherwise see its own result.
    itself = FinishedRun(RUN, True, NOW)
    assert features([itself]) == features([])


@pytest.mark.parametrize("field", ["head_repository_id", "head_branch"])
def test_deleted_fork_has_no_branch_history(field: str) -> None:
    missing: dict[str, Any] = {field: None}
    run = dataclasses.replace(RUN, **missing)
    result = features([past(1, True, **missing)], run)
    assert (result["branch_runs"], result["previous_failed"]) == (0, None)
    assert result["workflow_runs"] == 1


def test_deleted_user_has_no_author_history() -> None:
    run = dataclasses.replace(RUN, actor_id=None)
    assert features([past(1, True, actor_id=None)], run)["author_runs"] == 0


def test_commit_features() -> None:
    result = features([], commit=commit("src/app.py", "docs/index.md", parent_count=2))
    assert {
        name: result[name] for name in ("files_changed", "lines_added", "lines_deleted", "is_merge")
    } == {"files_changed": 2, "lines_added": 5, "lines_deleted": 2, "is_merge": True}
    assert (result["touches_docs"], result["touches_tests"]) == (True, False)


@pytest.mark.parametrize("row", [None, commit(available=False, files=None)])
def test_unavailable_commit_gives_missing_values(row: dict[str, Any] | None) -> None:
    result = features([], commit=row)
    names = [f.name for f in FEATURE_FIELDS if f.name.startswith(("files", "lines", "is_", "tou"))]
    assert len(names) == 8
    assert {result[name] for name in names} == {None}


def test_commit_at_the_limit_of_listed_files() -> None:
    files = [f"src/file{number}.py" for number in range(3000)]
    assert features([], commit=commit(*files))["files_changed"] == 3000


@pytest.mark.parametrize(
    ("group", "path"),
    [
        ("tests", "tests/helpers.py"),
        ("tests", "src/test_app.py"),
        ("tests", "pkg/server_test.go"),
        ("tests", "packages/app/index.spec.ts"),
        ("tests", "src/ParserTests.cs"),
        ("docs", "README.md"),
        ("docs", "docs/logo.png"),
        ("ci", ".github/workflows/ci.yml"),
        ("dependencies", "Cargo.lock"),
        ("dependencies", "requirements/dev.txt"),
        ("dependencies", "docs/package.json"),
        ("dependencies", "src/App.csproj"),
    ],
)
def test_path_groups(group: str, path: str) -> None:
    assert features([], commit=commit(path))[f"touches_{group}"] is True


@pytest.mark.parametrize("path", ["src/latest.py", "src/contest/app.go", "src/requirements.py"])
def test_paths_that_only_look_similar(path: str) -> None:
    result = features([], commit=commit(path))
    assert not any(result[f"touches_{group}"] for group in CONFIG.paths)


def test_event_and_hour_in_utc() -> None:
    result = features([])
    assert (result["event"], result["hour"]) == ("pull_request", 12)


def test_every_feature_is_computed_and_documented() -> None:
    names = [field.name for field in FEATURE_FIELDS]
    assert list(features([])) == names
    documented = (ROOT / "docs/features.md").read_text()
    assert [name for name in names if f"| `{name}` |" not in documented] == []


# The dataset: twelve runs on one branch, an hour apart, each running for 90 minutes.
def dataset() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    runs, commits, labels = [], [], []
    for number in range(12):
        started = NOW + number * timedelta(hours=1)
        run: dict[str, Any] = dataclasses.asdict(RUN) | {"run_id": number, "run_attempt": 1}
        run["run_started_at"] = run.pop("started_at") + number * timedelta(hours=1)
        run |= {"head_sha": f"sha{number}", "job_count": 3, "updated_at": started + 90 * MINUTE}
        run["conclusion"] = "failure" if number % 3 == 0 else "success"
        runs.append(run)
        commits.append(commit(f"src/{number}.py") | {"sha": f"sha{number}"})
        label = {"run_id": number, "failed": number % 3 == 0, "labeled_attempt": 1}
        labels.append(label | {"likely_flaky": False, "finished_at": started + 90 * MINUTE})
    return runs, commits, labels


TARGET = 6
START = NOW + TARGET * timedelta(hours=1)


def target_features(
    runs: list[dict[str, Any]], commits: list[dict[str, Any]], labels: list[dict[str, Any]]
) -> dict[str, Any]:
    rows = feature_rows("a/app", runs, commits, labels, CONFIG)
    return next(row for row in rows if row["run_id"] == TARGET)


def test_changing_the_future_changes_nothing() -> None:
    expected = target_features(*dataset())
    assert expected["branch_runs"] == 5
    runs, commits, labels = dataset()
    for label in labels:
        if label["finished_at"] > START:
            label |= {"failed": not label["failed"], "likely_flaky": True}
            label["finished_at"] += DAY
    for run in runs[TARGET + 1 :]:
        run |= {"event": "push", "workflow_file": "other.yml", "head_branch": "other"}
    assert target_features(runs, commits, labels) == expected


def test_removing_the_future_changes_nothing() -> None:
    expected = target_features(*dataset())
    runs, commits, labels = dataset()
    known = [label for label in labels if label["finished_at"] <= START]
    known.append(labels[TARGET])
    ids = {label["run_id"] for label in known}
    kept = [run for run in runs if run["run_id"] in ids]
    assert target_features(kept, commits, known) == expected


def test_changing_the_past_changes_the_features() -> None:
    # Otherwise the two tests above would also pass for features that ignore history.
    runs, commits, labels = dataset()
    labels[0]["failed"] = False
    assert target_features(runs, commits, labels) != target_features(*dataset())


@pytest.mark.parametrize(
    ("table", "changes"),
    [
        ("labels", {"failed": False}),
        ("labels", {"likely_flaky": True}),
        ("labels", {"finished_at": START}),
        ("labels", {"finished_at": None}),
        ("runs", {"job_count": 99}),
        ("runs", {"conclusion": "success"}),
        ("runs", {"updated_at": START + 9 * DAY}),
    ],
)
def test_what_happens_to_the_run_itself_is_not_used(table: str, changes: dict[str, Any]) -> None:
    runs, commits, labels = dataset()
    row = (runs if table == "runs" else labels)[TARGET]
    assert all(row[name] != value for name, value in changes.items())
    row |= changes
    assert target_features(runs, commits, labels) == target_features(*dataset())


def test_later_attempts_are_not_used() -> None:
    runs, commits, labels = dataset()
    runs.append(runs[TARGET] | {"run_attempt": 2, "run_started_at": START + DAY})
    assert target_features(runs, commits, labels) == target_features(*dataset())


def test_rerun_is_computed_for_the_start_of_the_labeled_attempt() -> None:
    runs, commits, labels = dataset()
    runs.append(runs[TARGET] | {"run_attempt": 2, "run_started_at": START + 2 * 60 * MINUTE})
    labels[TARGET] |= {"labeled_attempt": 2, "finished_at": START + DAY}
    result = target_features(runs, commits, labels)
    assert result["hour"] == (START + 2 * 60 * MINUTE).hour
    assert result["branch_runs"] == 6


def test_runs_without_a_finish_time_are_not_history_but_get_features() -> None:
    runs, commits, labels = dataset()
    labels[0]["finished_at"] = None
    assert target_features(runs, commits, labels)["branch_runs"] == 4
    assert len(feature_rows("a/app", runs, commits, labels, CONFIG)) == 12


def test_runs_without_a_label_get_no_row() -> None:
    runs, commits, labels = dataset()
    labels[0] |= {"failed": None, "labeled_attempt": None, "finished_at": None}
    assert len(feature_rows("a/app", runs, commits, labels, CONFIG)) == 11


def test_one_run_alone_gets_the_same_features_as_in_the_dataset() -> None:
    runs, commits, labels = dataset()
    history = []
    for run, label in list(zip(runs, labels, strict=True))[:TARGET]:
        started = dataclasses.replace(RUN, run_id=run["run_id"], started_at=run["run_started_at"])
        history.append(FinishedRun(started, label["failed"], label["finished_at"]))
    target = dataclasses.replace(RUN, run_id=TARGET, started_at=START)
    alone = compute_features(target, History(history), commits[TARGET], CONFIG)
    assert {"repo": "a/app", "run_id": TARGET} | alone == target_features(*dataset())


def test_config_with_a_missing_path_group_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "features.yaml"
    path.write_text("window_days: 14\npaths: {tests: ['x']}\n")
    with pytest.raises(ValueError, match="expected the path groups"):
        FeatureConfig.from_yaml(path)
