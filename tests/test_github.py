"""Tests for the GitHub client. No test here uses the network.

Files in tests/fixtures/github are real responses, with bodies cut down to a few fields.
Server errors and rate limit responses can't be recorded on demand, so those are written by hand
from GitHub's documentation.
"""

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from buildcast.github import GitHubClient, GitHubConfig, GitHubError

FIXTURES = Path(__file__).parent / "fixtures" / "github"
CONFIG = GitHubConfig.from_yaml(Path(__file__).parents[1] / "configs" / "github.yaml")
TOKEN = "ghp_test_token_value"
RUNS_PATH = "/repos/cli/cli/actions/workflows/go.yml/runs"
NOW = "Thu, 24 Dec 2026 12:00:00 GMT"
NOW_EPOCH = 1798113600

Reply = httpx.Response | Exception


class FakeGitHub:
    """Answers requests from a fixed list of replies and records requests and waits."""

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []
        self.waits: list[float] = []
        self.time = 0.0
        self.client = GitHubClient(
            CONFIG,
            TOKEN,
            transport=httpx.MockTransport(self._answer),
            sleep=self._sleep,
            clock=lambda: self.time,
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def _sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.time += seconds


def recorded(name: str) -> httpx.Response:
    data = json.loads((FIXTURES / name).read_text())
    return httpx.Response(data["status"], headers=data["headers"], json=data["body"])


def reply(status: int = 200, body: Any = None, **headers: str) -> httpx.Response:
    names = {name.replace("_", "-"): value for name, value in headers.items()}
    return httpx.Response(status, headers={"Date": NOW, **names}, json=body or {})


def test_follows_every_page_in_order() -> None:
    github = FakeGitHub(*[recorded(f"runs_page_{n}.json") for n in (1, 2, 3)])

    pages = github.client.get_all_pages(RUNS_PATH, {"per_page": 6})

    runs = [run["id"] for page in pages for run in page["workflow_runs"]]
    assert len(runs) == len(set(runs)) == pages[0]["total_count"]
    assert [request.url.params.get("page") for request in github.requests] == [None, "2", "3"]
    assert github.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_failed_page_fails_the_whole_call() -> None:
    errors = [reply(502) for _ in range(CONFIG.max_attempts)]
    github = FakeGitHub(recorded("runs_page_1.json"), *errors)

    with pytest.raises(GitHubError, match="page=2"):
        github.client.get_all_pages(RUNS_PATH)


def test_unchanged_data_returns_not_modified() -> None:
    github = FakeGitHub(recorded("runs_page_1.json"), recorded("not_modified.json"))

    first = github.client.get(RUNS_PATH)
    second = github.client.get(RUNS_PATH, etag=first.etag)

    assert first.modified and first.data["workflow_runs"]
    assert not second.modified and second.data is None and second.etag == first.etag
    assert "If-None-Match" not in github.requests[0].headers
    assert github.requests[1].headers["If-None-Match"] == first.etag


def test_broken_body_with_status_200_is_retried() -> None:
    """GitHub sent this once while 38,000 finish times were being fetched."""
    broken = [httpx.Response(200, content=body) for body in (b"", b"<html>")]
    github = FakeGitHub(*broken, reply(body={"data": {"x": 1}}))

    assert github.client.graphql("{x}", {}) == {"x": 1}
    assert len(github.waits) == 2


@pytest.mark.parametrize("failure", [lambda: reply(502), lambda: httpx.ConnectError("down")])
def test_retries_temporary_failures_with_growing_waits(failure: Callable[[], Reply]) -> None:
    github = FakeGitHub(failure(), failure(), failure(), reply(body={"ok": True}))

    assert github.client.get("/x").data == {"ok": True}

    base = CONFIG.backoff_base_seconds
    assert len(github.waits) == 3
    for wait, expected in zip(github.waits, (base, 2 * base, 4 * base), strict=True):
        assert expected <= wait <= expected + base


@pytest.mark.parametrize("failure", [lambda: reply(503), lambda: httpx.ReadTimeout("slow")])
def test_gives_up_after_max_attempts(failure: Callable[[], Reply]) -> None:
    github = FakeGitHub(*[failure() for _ in range(CONFIG.max_attempts + 1)])

    with pytest.raises(GitHubError, match=f"after {CONFIG.max_attempts} attempts"):
        github.client.get("/x")

    assert len(github.requests) == CONFIG.max_attempts
    assert len(github.waits) == CONFIG.max_attempts - 1


@pytest.mark.parametrize(
    "response",
    [
        lambda: recorded("not_found.json"),
        lambda: reply(401, {"message": "Bad credentials"}),
        lambda: reply(403, {"message": "Resource not accessible by personal access token"}),
        lambda: reply(301, {"message": "Moved Permanently"}, Location="/repositories/1"),
    ],
)
def test_other_errors_are_not_retried(response: Callable[[], httpx.Response]) -> None:
    github = FakeGitHub(response())

    with pytest.raises(GitHubError) as error:
        github.client.get("/x")

    assert error.value.status in (301, 401, 403, 404)
    assert len(github.requests) == 1
    assert github.waits == []


def quota(remaining: int, reset_in: int) -> dict[str, Any]:
    return {
        "X_RateLimit_Remaining": str(remaining),
        "X_RateLimit_Reset": str(NOW_EPOCH + reset_in),
    }


def test_waits_for_reset_when_quota_reaches_the_reserve() -> None:
    github = FakeGitHub(
        reply(**quota(CONFIG.quota_reserve + 1, reset_in=600)),
        reply(**quota(CONFIG.quota_reserve, reset_in=600)),
        reply(**quota(4999, reset_in=3600)),
        reply(**quota(4998, reset_in=3600)),
    )

    github.client.get("/1")
    github.client.get("/2")
    assert github.waits == []

    github.client.get("/3")
    assert github.waits == [601]

    github.client.get("/4")
    assert github.waits == [601]


def test_secondary_limit_waits_for_retry_after() -> None:
    limited = reply(403, {"message": "You have exceeded a secondary rate limit"}, Retry_After="90")
    github = FakeGitHub(limited, reply(body={"ok": True}))

    assert github.client.get("/x").data == {"ok": True}
    assert github.waits == [90]


def test_secondary_limit_without_retry_after_waits_longer_each_time() -> None:
    message = {"message": "You have exceeded a secondary rate limit"}
    github = FakeGitHub(reply(403, message), reply(429, message), reply())

    github.client.get("/x")

    first = CONFIG.rate_limit_wait_seconds
    assert github.waits == [first, 2 * first]


def test_exhausted_quota_waits_for_reset() -> None:
    github = FakeGitHub(reply(403, **quota(0, reset_in=300)), reply(**quota(4999, 3600)))

    github.client.get("/x")

    assert github.waits == [301]


def test_graphql_returns_data_with_none_for_missing_objects() -> None:
    github = FakeGitHub(recorded("graphql_missing_run.json"))

    data = github.client.graphql("query($ids:[ID!]!){...}", {"ids": ["a", "b"]})

    found, missing = data["nodes"]
    assert found["databaseId"] == 26223805100 and missing is None
    request = github.requests[0]
    assert (request.method, request.url.path) == ("POST", "/graphql")
    assert json.loads(request.content)["variables"] == {"ids": ["a", "b"]}


@pytest.mark.parametrize(
    "body",
    [
        {"data": {"nodes": [None]}, "errors": [{"type": "FORBIDDEN", "message": "no"}]},
        {"data": {"nodes": [None]}, "errors": [{"message": "Something went wrong"}]},
        {"errors": [{"message": "Parse error"}]},
        {"data": None},
    ],
)
def test_graphql_errors_with_status_200_raise(body: dict[str, Any]) -> None:
    github = FakeGitHub(reply(body=body))

    with pytest.raises(GitHubError, match="GraphQL query failed"):
        github.client.graphql("{x}", {})


def test_graphql_rate_limit_with_status_200_waits_for_reset() -> None:
    limited = reply(
        body={"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]},
        X_RateLimit_Remaining="0",
        X_RateLimit_Reset=str(NOW_EPOCH + 300),
    )
    github = FakeGitHub(limited, reply(body={"data": {"x": 1}}))

    assert github.client.graphql("{x}", {}) == {"x": 1}
    assert sum(github.waits) == 301


def test_rest_and_graphql_quotas_are_separate() -> None:
    at_reserve = reply(
        X_RateLimit_Remaining=str(CONFIG.quota_reserve), X_RateLimit_Reset=str(NOW_EPOCH + 600)
    )
    graphql = reply(body={"data": {}}, X_RateLimit_Remaining="4000")
    github = FakeGitHub(at_reserve, graphql, reply())

    github.client.get("/a")
    github.client.graphql("{x}", {})
    assert github.waits == []

    github.client.get("/b")
    assert github.waits == [601]


def test_token_is_not_sent_to_another_host() -> None:
    link = '<https://example.com/page2>; rel="next"'
    github = FakeGitHub(reply(Link=link), reply())

    with pytest.raises(GitHubError, match="example.com"):
        github.client.get_all_pages("/x")

    assert len(github.requests) == 1


def test_token_is_not_in_logs_or_errors(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    github = FakeGitHub(*[reply(502) for _ in range(CONFIG.max_attempts)])

    with pytest.raises(GitHubError) as error:
        github.client.get("/x")

    assert caplog.text
    assert TOKEN not in caplog.text + str(error.value) + repr(error.value)


@pytest.mark.parametrize("token", ["", "  \n", "abc\ndef", "abc def"])
def test_bad_token_is_rejected_without_showing_it(token: str) -> None:
    with pytest.raises(GitHubError) as error:
        GitHubClient(CONFIG, token)

    assert "abc" not in str(error.value)


def test_from_env_reads_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(GitHubError):
        GitHubClient.from_env(CONFIG)

    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    GitHubClient.from_env(CONFIG)


def test_recorded_responses_hold_no_credentials() -> None:
    for path in FIXTURES.glob("*.json"):
        text = path.read_text().lower()
        assert not any(word in text for word in ("authorization", "ghp_", "gho_", "github_pat_"))
