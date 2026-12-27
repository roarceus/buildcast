"""Tests for finish times, against a fake GitHub with a run list, GraphQL and the jobs endpoint."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow.parquet as pq
import pytest

from buildcast.config import IngestionConfig, Repository
from buildcast.finish_times import update_finish_times
from buildcast.github import GitHubClient, GitHubConfig
from buildcast.storage import RUNS, RawStore

GITHUB = GitHubConfig.from_yaml(Path(__file__).parents[1] / "configs" / "github.yaml")
REPO = Repository("octo/app", "Python", ("ci.yml",))
START = datetime(2026, 5, 1, 10, tzinfo=UTC)
STALE = START + timedelta(days=90)
DONE = START + timedelta(minutes=9)


def stamp(time: datetime) -> str:
    return f"{time:%Y-%m-%dT%H:%M:%SZ}"


class Project:
    """Saved runs, and what GitHub still knows about them."""

    def __init__(self, root: Path) -> None:
        self.store = RawStore(root / "raw")
        self.path = root / "finish_times.parquet"
        self.config = IngestionConfig(root / "raw", START.date(), 31, 1, 35, finish_time_batch=2)
        self.rows: list[dict[str, Any]] = []
        self.listed: dict[int, int] = {}  # run ID to latest attempt
        self.job_ends: dict[int, list[datetime | None]] = {}
        self.rest_job_ends: dict[tuple[int, int], list[datetime]] = {}
        self.failing_repo: str | None = None
        self.requests: list[httpx.Request] = []
        self.batches: list[list[str]] = []

    def save(self, run_id: int, attempt: int = 1, **changes: Any) -> None:
        row = dict.fromkeys(RUNS.schema.names) | {
            "run_id": run_id,
            "run_attempt": attempt,
            "run_number": run_id,
            "workflow_file": "ci.yml",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
            "head_sha": "a" * 40,
            "created_at": START,
            "run_started_at": START,
            "updated_at": STALE,
        }
        self.rows.append(row | changes)
        self.store.write_day(RUNS, REPO.name, date(2026, 5, 1), self.rows)

    def run(self, *repositories: Repository) -> list[str]:
        def client() -> GitHubClient:
            return GitHubClient(GITHUB, "token", transport=httpx.MockTransport(self._answer))

        return update_finish_times(client, self.store, repositories, self.config, self.path)

    def update(self) -> dict[int, datetime | None]:
        assert self.run(REPO) == []
        return self.times()

    def times(self) -> dict[int, datetime | None]:
        return {row["run_id"]: row["finished_at"] for row in pq.read_table(self.path).to_pylist()}

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.failing_repo and self.failing_repo in request.url.path:
            return httpx.Response(403, json={"message": "no"})
        if request.url.path == "/graphql":
            return httpx.Response(200, json=self._graphql(json.loads(request.content)))
        if request.url.path.endswith("/jobs"):
            parts = request.url.path.split("/")
            ends = self.rest_job_ends[int(parts[-4]), int(parts[-2])]
            return httpx.Response(200, json={"jobs": [job(end) for end in ends]})
        runs = [listed_run(run_id, attempt) for run_id, attempt in self.listed.items()]
        return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})

    def _graphql(self, body: dict[str, Any]) -> dict[str, Any]:
        ids = body["variables"]["ids"]
        self.batches.append(ids)
        nodes = []
        for node_id in ids:
            ends = self.job_ends.get(int(node_id.removeprefix("node-")))
            nodes.append(ends and {"checkSuite": {"checkRuns": check_runs(ends)}})
        missing = [{"type": "NOT_FOUND"} for node in nodes if node is None]
        return {"data": {"nodes": nodes}, "errors": missing}


def check_runs(ends: list[datetime | None]) -> dict[str, Any]:
    nodes = [{"completedAt": end and stamp(end)} for end in ends[-100:]]
    return {"totalCount": len(ends), "nodes": nodes}


def job(end: datetime) -> dict[str, Any]:
    times = {"started_at": stamp(START), "completed_at": stamp(end)}
    return {"id": 1, "name": "test", "conclusion": "success", "steps": [], **times}


def listed_run(run_id: int, attempt: int) -> dict[str, Any]:
    empty = dict.fromkeys(["run_number", "event", "status", "conclusion", "head_branch"])
    entities = dict.fromkeys(["head_repository", "actor", "triggering_actor"])
    times = dict.fromkeys(["created_at", "run_started_at", "updated_at"], stamp(START))
    ids = {"id": run_id, "node_id": f"node-{run_id}", "run_attempt": attempt, "head_sha": "a"}
    return {**ids, **empty, **entities, **times}


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def test_finish_time_is_the_end_of_the_last_job(project: Project) -> None:
    for run_id in (1, 2, 3):
        project.save(run_id)
        project.listed[run_id] = 1
        project.job_ends[run_id] = [DONE + timedelta(minutes=run_id), None, DONE]

    assert project.update() == {n: DONE + timedelta(minutes=n) for n in (1, 2, 3)}
    assert project.batches == [["node-1", "node-2"], ["node-3"]]


def test_only_passed_runs_with_a_late_updated_at_are_fetched(project: Project) -> None:
    project.save(1, updated_at=START + timedelta(days=35))
    project.save(2, conclusion="failure", job_count=1)
    project.save(3, conclusion="cancelled")

    assert project.update() == {}
    assert project.requests == []


def test_saved_times_are_kept_and_not_fetched_again(project: Project) -> None:
    project.save(1)
    project.listed[1] = 1
    project.job_ends[1] = [DONE]
    first = project.update()
    project.requests.clear()
    project.listed.clear()

    assert project.update() == first == {1: DONE}
    assert project.requests == []


def test_runs_that_github_deleted_have_no_time(project: Project) -> None:
    for run_id in (1, 2, 3):
        project.save(run_id)
    project.listed = {2: 1, 3: 1}  # run 1 is gone, run 2 disappears after it was listed
    project.job_ends[3] = [DONE]

    assert project.update() == {1: None, 2: None, 3: DONE}


def test_more_jobs_than_graphql_returns_are_read_from_rest(project: Project) -> None:
    project.save(1)
    project.listed[1] = 1
    project.job_ends[1] = [DONE + timedelta(hours=1), *[DONE] * 100]
    project.rest_job_ends[1, 1] = [DONE + timedelta(hours=1), DONE]

    assert project.update() == {1: DONE + timedelta(hours=1)}


def test_labeled_attempt_that_is_not_the_latest_is_read_from_rest(project: Project) -> None:
    project.save(1)
    project.save(1, attempt=2, conclusion="cancelled")
    project.listed[1] = 2
    project.job_ends[1] = [DONE + timedelta(days=1)]
    project.rest_job_ends[1, 1] = [DONE]

    assert project.update() == {1: DONE}


def test_an_error_keeps_finished_repositories_and_is_reported(project: Project) -> None:
    project.save(1)
    project.listed[1] = 1
    project.job_ends[1] = [DONE]
    other = Repository("octo/broken", "Python", ("ci.yml",))
    project.store.write_day(RUNS, other.name, date(2026, 5, 1), [{**project.rows[0], "run_id": 9}])
    project.failing_repo = other.name

    assert project.run(other, REPO) == [other.name]
    assert project.times() == {1: DONE}

    project.failing_repo = None
    assert project.run(other, REPO) == []
    assert project.times() == {1: DONE, 9: None}
