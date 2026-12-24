"""Tests for ingestion against a small in-memory GitHub that enforces the real search limits."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from buildcast.github import GitHubClient, GitHubConfig, GitHubError
from buildcast.ingest import list_runs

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

    def client(self) -> GitHubClient:
        return GitHubClient(CONFIG, "token", transport=httpx.MockTransport(self._answer))

    def add_run(self, created: datetime) -> None:
        self.runs.append({"id": len(self.runs) + 1, "created_at": f"{created:%Y-%m-%dT%H:%M:%SZ}"})

    def _answer(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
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
