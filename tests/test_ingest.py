"""Tests for ingestion against a small in-memory GitHub that enforces the real search limits."""

import dataclasses
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from buildcast.config import IngestionConfig, Repository
from buildcast.github import GitHubClient, GitHubConfig, GitHubError
from buildcast.ingest import (
    fetch_commit,
    fetch_earlier_attempts,
    fetch_run,
    ingest_all,
    ingest_repository,
    list_runs,
)
from buildcast.storage import COMMITS, JOBS, RUNS, RawStore

CONFIG = GitHubConfig.from_yaml(Path(__file__).parents[1] / "configs" / "github.yaml")
REPO = "octo/app"
WORKFLOW = "ci.yml"
START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC)


class FakeGitHub:
    """Answers run searches like GitHub: filtered by time, in pages, 1,000 results at most."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.searches: list[str] = []
        self.hidden_runs = 0
        self.delete_after_search: tuple[int, int] | None = None
        self.replies: dict[str, Any] = {}
        self.max_page_size = 100
        self.paths: list[str] = []

    def client(self) -> GitHubClient:
        return GitHubClient(CONFIG, "token", transport=httpx.MockTransport(self._answer))

    def add_run(self, created: datetime) -> None:
        self.runs.append(run(id=len(self.runs) + 1, created_at=f"{created:%Y-%m-%dT%H:%M:%SZ}"))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if REPO not in request.url.path:
            return httpx.Response(404, json={"message": "Not Found"})
        if "created" not in params:
            path = request.url.path.removeprefix(f"/repos/{REPO}")
            self.paths.append(path)
            if int(params.get("per_page", "0")) > self.max_page_size:
                return httpx.Response(400, json={"message": "Page too large"})
            reply = self.replies.get(path, httpx.Response(404, json={"message": "Not Found"}))
            return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)
        self.searches.append(params["created"])
        start, end = params["created"].split("..")
        found = [run for run in self.runs if start <= run["created_at"] <= end]
        size, page = int(params["per_page"]), int(params.get("page", "1"))
        reachable = found[:1000]
        body = {
            "total_count": len(found) + self.hidden_runs,
            "workflow_runs": reachable[(page - 1) * size : page * size],
        }
        headers = {}
        if page * size < len(reachable):
            headers["Link"] = f'<{request.url.copy_set_param("page", page + 1)}>; rel="next"'
        if self.delete_after_search and len(self.searches) == self.delete_after_search[0]:
            del self.runs[self.delete_after_search[1]]
        return httpx.Response(200, json=body, headers=headers)


@pytest.mark.parametrize(
    ("count", "searches"),
    [(0, 1), (100, 1), (101, 1 + 2), (1000, 1 + 10), (1001, 1 + (1 + 6) + (1 + 5))],
)
def test_lists_every_run_once(count: int, searches: int) -> None:
    github = FakeGitHub()
    for n in range(count):
        github.add_run(START + n * timedelta(days=1) / max(count, 1))

    runs = list_runs(github.client(), REPO, WORKFLOW, START, END)

    assert sorted(run["id"] for run in runs) == [run["id"] for run in github.runs]
    assert len(github.searches) == searches


def test_splits_repeatedly_when_runs_are_bunched_together() -> None:
    github = FakeGitHub()
    for n in range(2500):
        github.add_run(START + timedelta(hours=9, seconds=n // 5))
    github.add_run(START)
    github.add_run(END)

    runs = list_runs(github.client(), REPO, WORKFLOW, START, END)

    assert len(runs) == len({run["id"] for run in runs}) == 2502


def test_too_many_runs_in_one_second_is_an_error() -> None:
    github = FakeGitHub()
    for _ in range(1001):
        github.add_run(START)

    with pytest.raises(GitHubError, match="can't split"):
        list_runs(github.client(), REPO, WORKFLOW, START, END)


@pytest.mark.parametrize("search", [1, 2, 3])
@pytest.mark.parametrize("position", [0, 249])
def test_run_deleted_while_listing_loses_no_other_run(search: int, position: int) -> None:
    """GitHub removed a run of fmtlib/fmt between two pages during the first backfill."""
    github = FakeGitHub()
    for n in range(250):
        github.add_run(END - timedelta(seconds=n))
    github.delete_after_search = (search, position)

    runs = list_runs(github.client(), REPO, WORKFLOW, START, END)

    assert sorted(run["id"] for run in runs) == [run["id"] for run in github.runs]


def test_fewer_runs_than_reported_is_an_error() -> None:
    github = FakeGitHub()
    github.add_run(START)
    github.hidden_runs = 1

    with pytest.raises(GitHubError, match=r"got 1 of \[2\]"):
        list_runs(github.client(), REPO, WORKFLOW, START, END)


def run(attempt: int = 1, conclusion: str | None = "success", **changes: Any) -> dict[str, Any]:
    return {
        "id": 5,
        "node_id": "WFR_5",
        "run_attempt": attempt,
        "run_number": 40,
        "event": "pull_request",
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "head_branch": "fix",
        "head_sha": "abc",
        "head_repository": {"id": 11, "full_name": "someone/app"},
        "actor": {"id": 21, "login": "someone"},
        "triggering_actor": {"id": 22, "login": "maintainer"},
        "created_at": "2026-12-01T10:00:00Z",
        "run_started_at": "2026-12-01T10:00:01Z",
        "updated_at": "2026-12-01T10:09:00Z",
        **changes,
    }


def job(job_id: int, conclusion: str, steps: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "id": job_id,
        "name": f"test {job_id}",
        "conclusion": conclusion,
        "started_at": "2026-12-01T10:01:00Z",
        "completed_at": "2026-12-01T10:08:00Z",
        "steps": [{"name": name, "conclusion": result} for name, result in steps],
    }


def test_earlier_attempts_are_fetched_in_order() -> None:
    github = FakeGitHub()
    github.replies = {
        "/actions/runs/5/attempts/1": run(1, "failure"),
        "/actions/runs/5/attempts/2": run(2, "cancelled"),
    }

    attempts = fetch_earlier_attempts(github.client(), REPO, run(3, "success"))

    assert [(a["run_attempt"], a["conclusion"]) for a in attempts] == [
        (1, "failure"),
        (2, "cancelled"),
    ]
    assert fetch_earlier_attempts(github.client(), REPO, run(1)) == []


def test_failed_run_gets_its_jobs_and_failed_steps(tmp_path: Path) -> None:
    github = FakeGitHub()
    github.replies["/actions/runs/5/attempts/2/jobs"] = {
        "jobs": [
            job(1, "success", [("Checkout", "success")]),
            job(2, "failure", [("Checkout", "success"), ("Test", "failure")]),
            job(3, "failure", []),
        ]
    }

    row, jobs = fetch_run(github.client(), REPO, WORKFLOW, run(2, "failure"))

    assert row["job_count"] == 3
    assert [j["failed_steps"] for j in jobs] == [[], ["Test"], None]
    assert {(j["run_id"], j["run_attempt"]) for j in jobs} == {(5, 2)}
    store = RawStore(tmp_path)
    store.write_day(RUNS, REPO, START.date(), [row])
    store.write_day(JOBS, REPO, START.date(), jobs)
    assert store.read_day(RUNS, REPO, START.date()) == [row]
    assert store.read_day(JOBS, REPO, START.date()) == jobs


def test_deleted_run_is_saved_without_job_details(tmp_path: Path) -> None:
    """laravel/framework stopped on this: GitHub deleted a run after it was listed."""
    github = FakeGitHub()

    row, jobs = fetch_run(github.client(), REPO, WORKFLOW, run(1, "failure"))

    assert (row["conclusion"], row["job_count"], jobs) == ("failure", None, [])
    RawStore(tmp_path).write_day(RUNS, REPO, START.date(), [row])


def test_deleted_earlier_attempt_is_skipped() -> None:
    """tauri-apps/tauri stopped on this."""
    github = FakeGitHub()
    github.replies["/actions/runs/5/attempts/2"] = run(2, "failure")

    attempts = fetch_earlier_attempts(github.client(), REPO, run(3, "success"))

    assert [attempt["run_attempt"] for attempt in attempts] == [2]


@pytest.mark.parametrize("path", ["/actions/runs/5/attempts/1", "/actions/runs/5/attempts/2/jobs"])
def test_other_errors_for_a_run_are_raised(path: str) -> None:
    github = FakeGitHub()
    github.replies = {
        "/actions/runs/5/attempts/1": run(1, "cancelled"),
        path: httpx.Response(401, json={"message": "Bad credentials"}),
    }
    latest = run(2, "failure")

    with pytest.raises(GitHubError, match="Bad credentials"):
        fetch_earlier_attempts(github.client(), REPO, latest)
        fetch_run(github.client(), REPO, WORKFLOW, latest)


def test_jobs_are_requested_in_small_pages() -> None:
    """pydantic/pydantic stopped on this: 71 jobs on one page made GitHub answer 502."""
    github = FakeGitHub()
    github.max_page_size = 30
    path = "/actions/runs/5/attempts/1/jobs"
    github.replies[path] = {"jobs": [job(1, "failure", [])]}

    row, _ = fetch_run(github.client(), REPO, WORKFLOW, run(1, "failure"))

    assert row["job_count"] == 1


def test_failed_run_that_never_ran_has_zero_jobs() -> None:
    github = FakeGitHub()
    github.replies["/actions/runs/5/attempts/1/jobs"] = {"jobs": []}

    row, jobs = fetch_run(github.client(), REPO, WORKFLOW, run(1, "failure"))

    assert row["job_count"] == 0
    assert jobs == []


@pytest.mark.parametrize("conclusion", ["success", "cancelled", "action_required", None])
def test_jobs_are_not_fetched_for_runs_that_did_not_fail(conclusion: str | None) -> None:
    github = FakeGitHub()

    row, jobs = fetch_run(github.client(), REPO, WORKFLOW, run(1, conclusion))

    assert row["job_count"] is None
    assert jobs == []
    assert github.paths == []


def test_run_row_keeps_ids_only_and_allows_deleted_accounts() -> None:
    github = FakeGitHub()

    row, _ = fetch_run(
        github.client(), REPO, WORKFLOW, run(triggering_actor=None, head_repository=None)
    )

    assert (row["actor_id"], row["triggering_actor_id"], row["head_repository_id"]) == (
        21,
        None,
        None,
    )
    assert row["created_at"] == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert "someone" not in str(row)


def test_commit_with_files_on_several_pages(tmp_path: Path) -> None:
    def page(filename: str) -> dict[str, Any]:
        return {
            "author": None,
            "commit": {
                "author": {"name": "Someone", "email": "someone@example.com"},
                "committer": {"date": "2026-12-01T09:00:00Z"},
                "message": "Secret plans",
            },
            "parents": [{"sha": "p"}],
            "stats": {"additions": 3, "deletions": 1, "total": 4},
            "files": [
                {"filename": filename, "status": "added", "additions": 1, "deletions": 0}
                | {"patch": "+x"}
            ],
        }

    github = FakeGitHub()
    link = f'<{CONFIG.base_url}/repos/{REPO}/commits/abc/page2>; rel="next"'
    github.replies = {
        "/commits/abc": httpx.Response(200, json=page("a.py"), headers={"Link": link}),
        "/commits/abc/page2": page("b.py"),
    }

    row = fetch_commit(github.client(), REPO, "abc")

    assert [file["filename"] for file in row["files"]] == ["a.py", "b.py"]
    assert (row["available"], row["additions"], row["parent_count"]) == (True, 3, 1)
    assert not any(text in str(row) for text in ("Someone", "example.com", "Secret", "+x"))
    RawStore(tmp_path).write_day(COMMITS, REPO, START.date(), [row])


def test_missing_commit_is_saved_as_unavailable(tmp_path: Path) -> None:
    github = FakeGitHub()
    message = {"message": "No commit found for SHA: abc"}
    github.replies["/commits/abc"] = httpx.Response(422, json=message)

    row = fetch_commit(github.client(), REPO, "abc")

    assert (row["sha"], row["available"], row["files"]) == ("abc", False, None)
    RawStore(tmp_path).write_day(COMMITS, REPO, START.date(), [row])


def test_other_commit_errors_are_raised() -> None:
    github = FakeGitHub()
    github.replies["/commits/abc"] = httpx.Response(401, json={"message": "Bad credentials"})

    with pytest.raises(GitHubError, match="Bad credentials"):
        fetch_commit(github.client(), REPO, "abc")


def commit_page(date: str = "2026-12-01T09:00:00Z") -> dict[str, Any]:
    return {
        "author": {"id": 21},
        "commit": {"committer": {"date": date}},
        "parents": [],
        "stats": {"additions": 1, "deletions": 0},
        "files": [],
    }


class Project:
    """A repository on the fake GitHub, its local store, and the command to ingest it."""

    def __init__(self, root: Path) -> None:
        self.github = FakeGitHub()
        self.root = root
        self.store = RawStore(root)
        self.config = IngestionConfig(
            data_dir=root,
            backfill_start=date(2026, 11, 1),
            lookback_days=10,
            parallel_repositories=2,
            max_run_days=35,
            finish_time_batch=100,
        )

    def publish(self, new: dict[str, Any], jobs: list[dict[str, Any]] | None = None) -> None:
        """Add an attempt. Like GitHub, the run list shows only the latest one."""
        self.github.runs = [old for old in self.github.runs if old["id"] != new["id"]] + [new]
        attempt = f"/actions/runs/{new['id']}/attempts/{new['run_attempt']}"
        self.github.replies |= {
            attempt: new,
            f"{attempt}/jobs": {"jobs": jobs or []},
            f"/commits/{new['head_sha']}": commit_page(),
        }

    def ingest(self, last_day: date) -> list[str]:
        """Ingest and return the detail requests that were made."""
        self.github.paths.clear()
        self.github.searches.clear()
        repository = Repository(REPO, "Python", (WORKFLOW,))
        ingest_repository(self.github.client(), self.store, repository, self.config, last_day)
        return list(self.github.paths)

    def attempts(self, day: date) -> list[tuple[int, int, str | None]]:
        rows = self.store.read_day(RUNS, REPO, day)
        return [(row["run_id"], row["run_attempt"], row["conclusion"]) for row in rows]

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


DAY = date(2026, 12, 1)


def test_second_run_changes_nothing_and_fetches_no_details(project: Project) -> None:
    project.publish(run(1, "failure"), [job(1, "failure", [("Test", "failure")])])
    project.publish(run(2, "success", updated_at="2026-12-01T12:00:00Z"))
    project.publish(run(1, "failure", id=6, head_sha="def"), [job(2, "failure", [])])
    project.ingest(DAY)
    before = project.files()

    assert project.attempts(DAY) == [(5, 1, "failure"), (5, 2, "success"), (6, 1, "failure")]
    assert [row["job_id"] for row in project.store.read_day(JOBS, REPO, DAY)] == [1, 2]
    assert project.ingest(DAY) == []
    assert project.files() == before


def test_next_run_searches_only_from_the_lookback(project: Project) -> None:
    project.ingest(DAY)
    assert project.github.searches == ["2026-11-01T00:00:00Z..2026-12-01T23:59:59Z"]

    project.ingest(DAY + timedelta(days=1))

    assert project.github.searches == ["2026-11-21T00:00:00Z..2026-12-02T23:59:59Z"]
    assert project.store.read_cursor(REPO) == DAY + timedelta(days=1)


def test_stopping_during_the_lookback_does_not_move_the_cursor_back(project: Project) -> None:
    project.publish(run())
    project.ingest(DAY)

    changed = run(updated_at="2026-12-02T00:00:00Z", head_sha="gone")
    project.publish(changed)
    project.github.replies["/commits/gone"] = httpx.Response(401, json={"message": "Bad"})
    with pytest.raises(GitHubError):
        project.ingest(DAY + timedelta(days=1))

    assert project.store.read_cursor(REPO) == DAY


def test_run_in_progress_is_updated_when_it_completes(project: Project) -> None:
    project.publish(run(1, None))
    project.ingest(DAY)
    assert project.attempts(DAY) == [(5, 1, None)]

    project.publish(run(1, "failure", updated_at="2026-12-02T01:00:00Z"), [job(1, "failure", [])])
    project.ingest(DAY + timedelta(days=1))

    assert project.attempts(DAY) == [(5, 1, "failure")]
    assert len(project.store.read_day(JOBS, REPO, DAY)) == 1


def test_late_rerun_is_added_next_to_the_first_attempt(project: Project) -> None:
    project.publish(run(1, "failure"), [job(1, "failure", [])])
    project.ingest(DAY)

    project.publish(run(2, "success", updated_at="2026-12-09T12:00:00Z"))
    requests = project.ingest(date(2026, 12, 9))

    assert project.attempts(DAY) == [(5, 1, "failure"), (5, 2, "success")]
    assert requests == []


def test_attempt_saved_in_progress_is_fetched_again_after_a_rerun(project: Project) -> None:
    project.publish(run(1, None))
    project.ingest(DAY)

    project.publish(run(1, "failure"), [job(1, "failure", [])])
    project.publish(run(2, "success", updated_at="2026-12-02T12:00:00Z"))
    project.ingest(DAY + timedelta(days=1))

    assert project.attempts(DAY) == [(5, 1, "failure"), (5, 2, "success")]


def test_runs_removed_from_github_are_kept(project: Project) -> None:
    project.publish(run(1, "failure"), [job(1, "failure", [])])
    project.ingest(DAY)
    before = project.files()

    project.github.runs.clear()
    project.ingest(DAY)

    assert project.files() == before


def test_shared_commit_is_fetched_once(project: Project) -> None:
    project.publish(run())
    project.publish(run(id=6, created_at="2026-12-02T10:00:00Z"))

    assert project.ingest(date(2026, 12, 2)) == ["/commits/abc"]


@pytest.mark.parametrize("crash_after", range(9))
def test_stopping_anywhere_and_restarting_loses_nothing(
    crash_after: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop before each file write in turn, then compare with a run that never stopped."""
    projects = [Project(tmp_path / name) for name in ("stopped", "complete")]
    for project in projects:
        for day in (1, 2):
            created = f"2026-12-0{day}T10:00:00Z"
            new = run(1, "failure", id=day, head_sha=f"sha{day}", created_at=created)
            project.publish(new, [job(day, "failure", [])])
        project.config = dataclasses.replace(
            project.config, backfill_start=DAY, lookback_days=0, parallel_repositories=1
        )
    stopped, complete = projects

    writes = 0
    replace = Path.replace

    def crash(source: Path, target: Path) -> Path:
        nonlocal writes
        if writes == crash_after:
            raise KeyboardInterrupt
        writes += 1
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", crash)
        if crash_after < 8:
            with pytest.raises(KeyboardInterrupt):
                stopped.ingest(date(2026, 12, 2))
        else:
            stopped.ingest(date(2026, 12, 2))
            assert writes == 8

    stopped.ingest(date(2026, 12, 2))
    complete.ingest(date(2026, 12, 2))

    def contents(project: Project) -> dict[str, bytes]:
        files = {
            str(path.relative_to(project.root)): data for path, data in project.files().items()
        }
        return {name: data for name, data in files.items() if not name.endswith(".tmp")}

    assert contents(stopped) == contents(complete)


def test_one_failing_repository_does_not_stop_the_others(project: Project) -> None:
    project.publish(run())
    repositories = [Repository(name, "Python", (WORKFLOW,)) for name in ("octo/broken", REPO)]

    failed = ingest_all(
        project.github.client, project.store, repositories, project.config, last_day=DAY
    )

    assert failed == ["octo/broken"]
    assert project.attempts(DAY) == [(5, 1, "success")]
    assert project.store.read_cursor("octo/broken") is None
