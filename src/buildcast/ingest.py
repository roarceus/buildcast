"""Ingestion of workflow runs, jobs and commits from GitHub into raw storage (ADR 0014)."""

from datetime import datetime, timedelta
from typing import Any

from buildcast.github import GitHubClient, GitHubError

# Limits set by the GitHub API.
_PAGE_SIZE = 100
_MAX_SEARCH_RESULTS = 1000

_ONE_SECOND = timedelta(seconds=1)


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
