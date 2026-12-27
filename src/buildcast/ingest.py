"""Ingestion of workflow runs, jobs and commits from GitHub into raw storage (ADR 0014)."""

import logging
import signal
import sys
from collections import defaultdict
from collections.abc import Callable, Container, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from buildcast.config import IngestionConfig, Repository, load_repositories
from buildcast.github import GitHubClient, GitHubConfig, GitHubError
from buildcast.lock import update_lock
from buildcast.storage import COMMITS, JOBS, RUNS, RawStore, Row

logger = logging.getLogger(__name__)

# Limits set by the GitHub API.
_PAGE_SIZE = 100
_MAX_SEARCH_RESULTS = 1000

# GitHub answers 502 when a page of jobs gets too large. A run with 71 jobs failed at 100 per page.
_JOBS_PAGE_SIZE = 30

_ONE_SECOND = timedelta(seconds=1)
_ONE_DAY = timedelta(days=1)

# The parts of a run that are used. A full run is about 12 KB, too much to keep for thousands.
_RUN_FIELDS = (
    "id",
    "node_id",
    "run_attempt",
    "run_number",
    "event",
    "status",
    "conclusion",
    "head_branch",
    "head_sha",
    "created_at",
    "run_started_at",
    "updated_at",
)
_RUN_ENTITIES = ("head_repository", "actor", "triggering_actor")

# GitHub deletes old runs, sometimes while they are being listed. The list is then read again.
_LISTING_ATTEMPTS = 3

# Conclusions that need job details. Jobs of other runs are not fetched (ADR 0014).
_FAILED = frozenset({"failure", "timed_out"})

_NOT_FOUND = 404
# GitHub answers 422 for a commit it doesn't have. 404 is handled the same way.
_COMMIT_MISSING = frozenset({_NOT_FOUND, 422})


def list_runs(
    client: GitHubClient, repo: str, workflow: str, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """List the latest attempt of every run created from `start` to `end`, both included.

    A search returns at most 1,000 runs, so a window with more is split in half until each part
    fits. Raises GitHubError if GitHub keeps returning a different number of runs than it reports.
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

    for _ in range(_LISTING_ATTEMPTS):
        pages = [first] if total <= _PAGE_SIZE else client.get_all_pages(path, params)
        runs = {run["id"]: _trim_run(run) for page in pages for run in page["workflow_runs"]}
        # A total that changes between pages means runs moved to another page and may be missed.
        reported = {page["total_count"] for page in pages}
        if reported == {len(runs)}:
            return list(runs.values())
        problem = f"{repo} {workflow}: got {len(runs)} of {sorted(reported)} runs for {window}"
        logger.warning("%s, listing again", problem)
        first = client.get(path, params).data
    raise GitHubError(problem)


def fetch_earlier_attempts(
    client: GitHubClient, repo: str, run: dict[str, Any], skip: Container[int] = ()
) -> list[dict[str, Any]]:
    """Fetch the attempts before the one in `run`, because a run list shows only the latest.

    Attempts whose number is in `skip` are left out, and so are attempts GitHub has deleted.
    """
    attempts = []
    for attempt in range(1, run["run_attempt"]):
        if attempt in skip:
            continue
        path = f"/repos/{repo}/actions/runs/{run['id']}/attempts/{attempt}"
        try:
            attempts.append(client.get(path).data)
        except GitHubError as error:
            if error.status != _NOT_FOUND:
                raise
            logger.warning("%s run %d attempt %d was deleted", repo, run["id"], attempt)
    return attempts


def fetch_run(
    client: GitHubClient, repo: str, workflow: str, run: dict[str, Any]
) -> tuple[Row, list[Row]]:
    """Turn one attempt into a row of `runs`, and fetch its rows of `jobs` if it failed."""
    jobs = fetch_jobs(client, repo, run) if run["conclusion"] in _FAILED else None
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


def ingest_repository(
    client: GitHubClient,
    store: RawStore,
    repository: Repository,
    config: IngestionConfig,
    last_day: date,
) -> None:
    """Save every run created up to `last_day`, starting a lookback before the cursor.

    The cursor moves after each day, so a stopped run continues at the day it was working on.
    """
    repo = repository.name
    cursor = store.read_cursor(repo)
    first_day = config.backfill_start
    if cursor is not None:
        first_day = max(first_day, cursor - timedelta(days=config.lookback_days))
    start = datetime.combine(first_day, time.min, UTC)
    end = datetime.combine(last_day + _ONE_DAY, time.min, UTC) - _ONE_SECOND

    listed = defaultdict(list)
    for workflow in repository.ci_workflows:
        for run in list_runs(client, repo, workflow, start, end):
            listed[datetime.fromisoformat(run["created_at"]).date()].append((workflow, run))

    saved_shas = store.saved_shas(repo)
    day = first_day
    while day <= last_day:
        _ingest_day(client, store, repo, day, listed[day], saved_shas)
        if cursor is None or day > cursor:
            store.write_cursor(repo, day)
        day += _ONE_DAY


def _ingest_day(
    client: GitHubClient,
    store: RawStore,
    repo: str,
    day: date,
    listed: Sequence[tuple[str, dict[str, Any]]],
    saved_shas: set[str],
) -> None:
    """Fetch what is new or changed on one day and rewrite its files.

    Saved rows are kept even if GitHub no longer lists them. `saved_shas` is updated.
    """
    runs = {(row["run_id"], row["run_attempt"]): row for row in store.read_day(RUNS, repo, day)}
    jobs = store.read_day(JOBS, repo, day)
    commits = store.read_day(COMMITS, repo, day)

    for workflow, run in listed:
        finished = {
            attempt
            for (run_id, attempt), row in runs.items()
            if run_id == run["id"] and row["status"] == "completed"
        }
        attempts = fetch_earlier_attempts(client, repo, run, skip=finished)
        saved = runs.get((run["id"], run["run_attempt"]))
        if saved is None or saved["updated_at"] != _time(run["updated_at"]):
            attempts.append(run)
        for attempt in attempts:
            row, new_jobs = fetch_run(client, repo, workflow, attempt)
            key = (row["run_id"], row["run_attempt"])
            runs[key] = row
            jobs = [job for job in jobs if (job["run_id"], job["run_attempt"]) != key] + new_jobs

    for sha in sorted({row["head_sha"] for row in runs.values()} - saved_shas):
        commits.append(fetch_commit(client, repo, sha))

    # Runs go last: a run that is on disk always has its commit and jobs on disk too.
    store.write_day(COMMITS, repo, day, commits)
    store.write_day(JOBS, repo, day, jobs)
    store.write_day(RUNS, repo, day, list(runs.values()))
    saved_shas.update(row["sha"] for row in commits)
    logger.info("%s %s: %d attempts, %d jobs", repo, day, len(runs), len(jobs))


def ingest_all(
    new_client: Callable[[], GitHubClient],
    store: RawStore,
    repositories: Sequence[Repository],
    config: IngestionConfig,
    last_day: date,
) -> list[str]:
    """Ingest several repositories at once and return the names of those that failed.

    An error stops only its own repository.
    """

    def ingest(repository: Repository) -> bool:
        try:
            ingest_repository(new_client(), store, repository, config, last_day)
        except Exception:
            logger.exception("%s failed", repository.name)
            return False
        return True

    with ThreadPoolExecutor(config.parallel_repositories) as executor:
        succeeded = list(executor.map(ingest, repositories))
    return [r.name for r, ok in zip(repositories, succeeded, strict=True) if not ok]


def main() -> None:
    """Ingest every repository in `configs/repos.yaml` up to yesterday (UTC)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Stop at once on Ctrl+C instead of waiting for the threads. A stopped run can be continued.
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    config = IngestionConfig.from_yaml(Path("configs/ingestion.yaml"))
    github = GitHubConfig.from_yaml(Path("configs/github.yaml"))
    with update_lock():
        failed = ingest_all(
            lambda: GitHubClient.from_env(github),
            RawStore(config.data_dir),
            load_repositories(Path("configs/repos.yaml")),
            config,
            last_day=datetime.now(UTC).date() - _ONE_DAY,
        )
    if failed:
        sys.exit(f"Ingestion failed for: {', '.join(failed)}")


def _trim_run(run: dict[str, Any]) -> dict[str, Any]:
    entities = {name: run[name] and {"id": run[name]["id"]} for name in _RUN_ENTITIES}
    return {name: run[name] for name in _RUN_FIELDS} | entities


def fetch_jobs(client: GitHubClient, repo: str, run: dict[str, Any]) -> list[Row] | None:
    """Fetch the jobs of one attempt, or None if GitHub deleted the run after it was listed."""
    path = f"/repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    try:
        pages = client.get_all_pages(path, {"per_page": _JOBS_PAGE_SIZE})
    except GitHubError as error:
        if error.status != _NOT_FOUND:
            raise
        logger.warning("%s run %d was deleted, its jobs are unknown", repo, run["id"])
        return None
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


if __name__ == "__main__":
    main()
