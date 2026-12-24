"""Tests for ingestion against a small in-memory GitHub that enforces the real search limits."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from buildcast.github import GitHubClient, GitHubConfig, GitHubError
from buildcast.ingest import fetch_commit, fetch_earlier_attempts, fetch_run, list_runs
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
        self.replies: dict[str, Any] = {}
        self.paths: list[str] = []

    def client(self) -> GitHubClient:
        return GitHubClient(CONFIG, "token", transport=httpx.MockTransport(self._answer))

    def add_run(self, created: datetime) -> None:
        self.runs.append({"id": len(self.runs) + 1, "created_at": f"{created:%Y-%m-%dT%H:%M:%SZ}"})

    def _answer(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if "created" not in params:
            path = request.url.path.removeprefix(f"/repos/{REPO}")
            self.paths.append(path)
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


def test_fewer_runs_than_reported_is_an_error() -> None:
    github = FakeGitHub()
    github.add_run(START)
    github.hidden_runs = 1

    with pytest.raises(GitHubError, match="got 1 of 2"):
        list_runs(github.client(), REPO, WORKFLOW, START, END)


def run(attempt: int = 1, conclusion: str | None = "success", **changes: Any) -> dict[str, Any]:
    return {
        "id": 5,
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
