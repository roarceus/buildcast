"""Ingestion of workflow runs, jobs and commits from GitHub into raw storage (ADR 0014)."""

from datetime import datetime, timedelta
from typing import Any

from buildcast.github import GitHubClient, GitHubError
from buildcast.storage import COMMITS, Row

# Limits set by the GitHub API.
_PAGE_SIZE = 100
_MAX_SEARCH_RESULTS = 1000

_ONE_SECOND = timedelta(seconds=1)

# Conclusions that need job details. Jobs of other runs are not fetched (ADR 0014).
_FAILED = frozenset({"failure", "timed_out"})

# GitHub answers 422 for a commit it doesn't have. 404 is handled the same way.
_COMMIT_MISSING = frozenset({404, 422})


def list_runs(
    client: GitHubClient, repo: str, workflow: str, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """List the latest attempt of every run created from `start` to `end`, both included.

    A search returns at most 1,000 runs, so a window with more is split in half until each part
    fits. Raises GitHubError if GitHub returns a different number of runs than it reports.
    """
    path = f"/repos/{repo}/actions/workflows/{workflow}/runs"
    window = f"{start:%Y-%m-%dT%H:%M:%SZ}..{end:%Y-%m-%dT%H:%M:%SZ}"
    params: dict[str, str | int] = {"created": window, "per_page": _PAGE_SIZE}

    first = client.get(path, params).data
    total = first["total_count"]
    if total > _MAX_SEARCH_RESULTS:
        if start >= end:
            raise GitHubError(
                f"{repo} {workflow}: {total} runs in one second, can't split {window}"
            )
        middle = start + timedelta(seconds=(end - start) // _ONE_SECOND // 2)
        return [
            *list_runs(client, repo, workflow, start, middle),
            *list_runs(client, repo, workflow, middle + _ONE_SECOND, end),
        ]

    pages = [first] if total <= _PAGE_SIZE else client.get_all_pages(path, params)
    runs = {run["id"]: run for page in pages for run in page["workflow_runs"]}
    if len(runs) != pages[0]["total_count"]:
        raise GitHubError(
            f"{repo} {workflow}: got {len(runs)} of {pages[0]['total_count']} runs for {window}"
        )
    return list(runs.values())


def fetch_earlier_attempts(
    client: GitHubClient, repo: str, run: dict[str, Any]
) -> list[dict[str, Any]]:
    """Fetch the attempts before the one in `run`, because a run list shows only the latest."""
    return [
        client.get(f"/repos/{repo}/actions/runs/{run['id']}/attempts/{attempt}").data
        for attempt in range(1, run["run_attempt"])
    ]


def fetch_run(
    client: GitHubClient, repo: str, workflow: str, run: dict[str, Any]
) -> tuple[Row, list[Row]]:
    """Turn one attempt into a row of `runs`, and fetch its rows of `jobs` if it failed."""
    jobs = _fetch_jobs(client, repo, run) if run["conclusion"] in _FAILED else None
    row = {
        "run_id": run["id"],
        "run_attempt": run["run_attempt"],
        "run_number": run["run_number"],
        "workflow_file": workflow,
        "event": run["event"],
        "status": run["status"],
        "conclusion": run["conclusion"],
        "head_branch": run["head_branch"],
        "head_sha": run["head_sha"],
        "head_repository_id": _id(run["head_repository"]),
        "actor_id": _id(run["actor"]),
        "triggering_actor_id": _id(run["triggering_actor"]),
        "created_at": _time(run["created_at"]),
        "run_started_at": _time(run["run_started_at"]),
        "updated_at": _time(run["updated_at"]),
        "job_count": None if jobs is None else len(jobs),
    }
    return row, jobs or []


def fetch_commit(client: GitHubClient, repo: str, sha: str) -> Row:
    """Fetch one commit with its changed files, or a row marked unavailable if it's gone."""
    try:
        pages = client.get_all_pages(f"/repos/{repo}/commits/{sha}")
    except GitHubError as error:
        if error.status not in _COMMIT_MISSING:
            raise
        return dict.fromkeys(COMMITS.schema.names) | {"sha": sha, "available": False}
    commit = pages[0]
    return {
        "sha": sha,
        "available": True,
        "author_id": _id(commit["author"]),
        "committed_at": _time(commit["commit"]["committer"]["date"]),
        "parent_count": len(commit["parents"]),
        "additions": commit["stats"]["additions"],
        "deletions": commit["stats"]["deletions"],
        # Large commits list their files over several pages.
        "files": [
            {name: file[name] for name in ("filename", "status", "additions", "deletions")}
            for page in pages
            for file in page.get("files", [])
        ],
    }


def _fetch_jobs(client: GitHubClient, repo: str, run: dict[str, Any]) -> list[Row]:
    path = f"/repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    pages = client.get_all_pages(path, {"per_page": _PAGE_SIZE})
    return [
        {
            "job_id": job["id"],
            "run_id": run["id"],
            "run_attempt": run["run_attempt"],
            "name": job["name"],
            "conclusion": job["conclusion"],
            "started_at": _time(job["started_at"]),
            "completed_at": _time(job["completed_at"]),
            "failed_steps": _failed_steps(job["steps"]),
        }
        for page in pages
        for job in page["jobs"]
    ]


def _failed_steps(steps: list[dict[str, Any]] | None) -> list[str] | None:
    """Names of the failed steps, or None if GitHub lists no steps (it drops them after a while)."""
    if not steps:
        return None
    return [step["name"] for step in steps if step["conclusion"] in _FAILED]


def _id(entity: dict[str, Any] | None) -> int | None:
    """The numeric ID of a user or repository, or None if GitHub no longer has it."""
    return entity.get("id") if entity else None


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
