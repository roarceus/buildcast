"""Finish times of passed runs whose `updated_at` GitHub changed later (ADR 0014).

`python -m buildcast.finish_times` fetches the times that are needed and not saved yet, and adds
them to `data/finish_times.parquet`. Without missing times it sends no requests.
"""

import logging
import sys
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from buildcast.config import IngestionConfig, Repository, load_repositories
from buildcast.github import GitHubClient, GitHubConfig
from buildcast.ingest import fetch_jobs, list_runs
from buildcast.labels import label_repository, needs_finish_time
from buildcast.lock import update_lock
from buildcast.storage import FINISH_TIMES_PATH, FINISH_TIMES_SCHEMA, RawStore, Row

logger = logging.getLogger(__name__)

# GraphQL returns at most 100 jobs ("check runs") per run.
_MAX_JOBS = 100
_QUERY = f"""
query($ids: [ID!]!) {{
  nodes(ids: $ids) {{
    ... on WorkflowRun {{
      checkSuite {{ checkRuns(last: {_MAX_JOBS}) {{ totalCount nodes {{ completedAt }} }} }}
    }}
  }}
}}
"""


def update_finish_times(
    new_client: Callable[[], GitHubClient],
    store: RawStore,
    repositories: Sequence[Repository],
    config: IngestionConfig,
    path: Path,
) -> list[str]:
    """Fetch every missing finish time and return the repositories that failed.

    The file is saved after each repository, so an error or a stop loses only unfinished ones.
    """
    saved = pq.read_table(path).to_pylist() if path.exists() else []
    known = {(row["repo"], row["run_id"], row["run_attempt"]) for row in saved}

    def fetch(repository: Repository) -> list[Row]:
        name = repository.name
        missing = [
            row
            for attempts, label in label_repository(store, name)
            if (row := needs_finish_time(attempts, label, config.max_run_days))
            and (name, row["run_id"], row["run_attempt"]) not in known
        ]
        if not missing:
            return []
        times = fetch_finish_times(new_client(), repository, missing, config.finish_time_batch)
        logger.info("%s: %d finish times", name, len(times))
        return times

    with ThreadPoolExecutor(config.parallel_repositories) as executor:
        futures = {executor.submit(fetch, repository): repository for repository in repositories}
        failed = []
        for future in as_completed(futures):
            try:
                saved += future.result()
            except Exception:
                logger.exception("%s failed", futures[future].name)
                failed.append(futures[future].name)
            else:
                _save(path, saved)
    return failed


def _save(path: Path, rows: Sequence[Row]) -> None:
    ordered = sorted(rows, key=lambda row: (row["repo"], row["run_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    pq.write_table(pa.Table.from_pylist(ordered, schema=FINISH_TIMES_SCHEMA), temporary)
    temporary.replace(path)


def fetch_finish_times(
    client: GitHubClient, repository: Repository, runs: Sequence[Row], batch_size: int
) -> list[Row]:
    """Fetch the end of the last job for these rows of `runs`, one row each.

    The time is None if GitHub no longer has the run.
    """
    repo = repository.name
    listed = {}
    for workflow in repository.ci_workflows:
        created = [run["created_at"] for run in runs if run["workflow_file"] == workflow]
        if created:
            for run in list_runs(client, repo, workflow, min(created), max(created)):
                listed[run["id"]] = run

    times: dict[int, datetime | None] = dict.fromkeys(run["run_id"] for run in runs)
    batched: list[Row] = []
    single: list[Row] = []
    for run in runs:
        found = listed.get(run["run_id"])
        if found is None:
            continue
        # GraphQL only knows the latest attempt.
        same_attempt = found["run_attempt"] == run["run_attempt"]
        (batched if same_attempt else single).append(run)

    for start in range(0, len(batched), batch_size):
        batch = batched[start : start + batch_size]
        ids = [listed[run["run_id"]]["node_id"] for run in batch]
        nodes = client.graphql(_QUERY, {"ids": ids})["nodes"]
        for run, node in zip(batch, nodes, strict=True):
            jobs = node and node["checkSuite"]["checkRuns"]
            if jobs and jobs["totalCount"] > _MAX_JOBS:
                single.append(run)
            elif jobs:
                times[run["run_id"]] = _latest(
                    datetime.fromisoformat(job["completedAt"])
                    for job in jobs["nodes"]
                    if job["completedAt"]
                )
    for run in single:
        rows = fetch_jobs(client, repo, {"id": run["run_id"], "run_attempt": run["run_attempt"]})
        times[run["run_id"]] = _latest(
            job["completed_at"] for job in rows or [] if job["completed_at"]
        )
    return [
        {
            "repo": repo,
            "run_id": run["run_id"],
            "run_attempt": run["run_attempt"],
            "finished_at": times[run["run_id"]],
        }
        for run in runs
    ]


def _latest(times: Iterable[datetime]) -> datetime | None:
    return max(times, default=None)


def main() -> None:
    """Add missing finish times for the repositories in `configs/repos.yaml`."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = IngestionConfig.from_yaml(Path("configs/ingestion.yaml"))
    github = GitHubConfig.from_yaml(Path("configs/github.yaml"))
    with update_lock():
        failed = update_finish_times(
            lambda: GitHubClient.from_env(github),
            RawStore(config.data_dir),
            load_repositories(Path("configs/repos.yaml")),
            config,
            FINISH_TIMES_PATH,
        )
    if failed:
        sys.exit(f"Finish times failed for: {', '.join(sorted(failed))}")


if __name__ == "__main__":
    main()
