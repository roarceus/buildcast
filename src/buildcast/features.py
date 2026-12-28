"""Features: what is known about a run at the moment it starts. The rules are in ADR 0017.

`compute_features` handles one run and is the only place where features are computed, for training
and for serving. `python -m buildcast.features` calls it for every labeled run of the repositories
in `configs/repos.yaml`. Each feature is described in `docs/features.md`.
"""

import re
from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from buildcast.config import IngestionConfig, load_repositories
from buildcast.labels import LABELS_PATH
from buildcast.storage import COMMITS, RUNS, RawStore, Row

FEATURES_PATH = Path("data/processed/features.parquet")

KEY_FIELDS = [
    pa.field("repo", pa.string(), nullable=False),
    pa.field("run_id", pa.int64(), nullable=False),
]

# Null means unknown, for example no history or no commit.
FEATURE_FIELDS = [
    pa.field("previous_failed", pa.bool_()),
    pa.field("branch_failure_rate", pa.float64()),
    pa.field("branch_runs", pa.int32(), nullable=False),
    pa.field("workflow_failure_rate", pa.float64()),
    pa.field("workflow_runs", pa.int32(), nullable=False),
    pa.field("author_failure_rate", pa.float64()),
    pa.field("author_runs", pa.int32(), nullable=False),
    pa.field("repository_failure_rate", pa.float64()),
    pa.field("repository_runs", pa.int32(), nullable=False),
    pa.field("files_changed", pa.int32()),
    pa.field("lines_added", pa.int64()),
    pa.field("lines_deleted", pa.int64()),
    pa.field("is_merge", pa.bool_()),
    pa.field("touches_tests", pa.bool_()),
    pa.field("touches_docs", pa.bool_()),
    pa.field("touches_ci", pa.bool_()),
    pa.field("touches_dependencies", pa.bool_()),
    pa.field("event", pa.string(), nullable=False),
    pa.field("hour", pa.int32(), nullable=False),
]

_PATH_GROUPS = ("tests", "docs", "ci", "dependencies")


@dataclass(frozen=True)
class FeatureConfig:
    """Feature settings, see `configs/features.yaml`."""

    window_days: int
    paths: Mapping[str, re.Pattern[str]]

    @classmethod
    def from_yaml(cls, path: Path) -> "FeatureConfig":
        """Load settings. A missing or unknown path group raises ValueError."""
        values = yaml.safe_load(path.read_text())
        if set(values["paths"]) != set(_PATH_GROUPS):
            raise ValueError(f"{path}: expected the path groups {', '.join(_PATH_GROUPS)}")
        paths = {
            group: re.compile("|".join(patterns), re.IGNORECASE)
            for group, patterns in values["paths"].items()
        }
        return cls(**{**values, "paths": paths})


@dataclass(frozen=True)
class StartedRun:
    """What GitHub says about a run when it starts. Features can use nothing else about the run."""

    run_id: int
    started_at: datetime
    workflow_file: str
    event: str
    # None if GitHub no longer has the fork or the user.
    head_repository_id: int | None
    head_branch: str | None
    actor_id: int | None


@dataclass(frozen=True)
class FinishedRun:
    """A run with a label and the time it ended."""

    run: StartedRun
    failed: bool
    finished_at: datetime


class History:
    """The finished runs of one repository, grouped by branch, workflow, author and repository."""

    def __init__(self, finished: Iterable[FinishedRun]) -> None:
        groups: dict[tuple[str, Hashable], list[FinishedRun]] = defaultdict(list)
        for past in sorted(finished, key=lambda past: (past.run.started_at, past.run.run_id)):
            for group in _groups(past.run).items():
                groups[group].append(past)
        # Per group and in order of start: run IDs, finish times in seconds, and failed or not.
        self._groups = {
            group: (
                np.array([past.run.run_id for past in runs]),
                np.array([past.finished_at.timestamp() for past in runs]),
                np.array([past.failed for past in runs]),
            )
            for group, runs in groups.items()
        }

    def known(self, name: str, run: StartedRun) -> tuple[np.ndarray, np.ndarray]:
        """Return finish times and results of the group's runs that had ended when `run` started."""
        group = self._groups.get((name, _groups(run).get(name)))
        if group is None:
            return np.array([]), np.array([], dtype=bool)
        run_ids, finished_at, failed = group
        known = (finished_at <= run.started_at.timestamp()) & (run_ids != run.run_id)
        return finished_at[known], failed[known]


def compute_features(
    run: StartedRun, history: History, commit: Row | None, config: FeatureConfig
) -> Row:
    """Compute the features of one run, as known when it started.

    `history` holds runs of the same repository and may contain later ones, which are ignored.
    `commit` is the row of the run's commit in the raw `commits` table, or None if there is none.
    """
    features: Row = {}
    window_start = (run.started_at - timedelta(days=config.window_days)).timestamp()
    for name in ("branch", "workflow", "author", "repository"):
        finished_at, failed = history.known(name, run)
        if name == "branch":
            features["previous_failed"] = bool(failed[-1]) if len(failed) else None
        recent = failed[finished_at > window_start]
        features[f"{name}_failure_rate"] = float(recent.mean()) if len(recent) else None
        features[f"{name}_runs"] = len(recent)
    features |= _commit_features(commit, config)
    features |= {"event": run.event, "hour": run.started_at.astimezone(UTC).hour}
    return features


def _groups(run: StartedRun) -> dict[str, Hashable]:
    """Return the key of the run in each group it belongs to."""
    groups: dict[str, Hashable] = {"workflow": run.workflow_file, "repository": None}
    if run.head_repository_id is not None and run.head_branch is not None:
        groups["branch"] = (run.workflow_file, run.head_repository_id, run.head_branch)
    if run.actor_id is not None:
        groups["author"] = run.actor_id
    return groups


def _commit_features(commit: Row | None, config: FeatureConfig) -> Row:
    names = ["files_changed", "lines_added", "lines_deleted", "is_merge"]
    if commit is None or not commit["available"]:
        return dict.fromkeys([*names, *(f"touches_{group}" for group in _PATH_GROUPS)])
    files = [file["filename"] for file in commit["files"]]
    return {
        "files_changed": len(files),
        "lines_added": commit["additions"],
        "lines_deleted": commit["deletions"],
        "is_merge": commit["parent_count"] > 1,
        **{
            f"touches_{group}": any(config.paths[group].search(file) for file in files)
            for group in _PATH_GROUPS
        },
    }


def feature_rows(
    repo: str,
    runs: Iterable[Row],
    commits: Iterable[Row],
    labels: Iterable[Row],
    config: FeatureConfig,
) -> list[Row]:
    """Compute the features of every labeled run of one repository, sorted by run ID.

    A run is taken at the start of the attempt that gave its label.
    """
    attempts = {(row["run_id"], row["run_attempt"]): row for row in runs}
    commit_by_sha = {row["sha"]: row for row in commits}
    labeled = sorted(
        (row for row in labels if row["failed"] is not None), key=lambda row: int(row["run_id"])
    )
    started = []
    finished = []
    for label in labeled:
        row = attempts[label["run_id"], label["labeled_attempt"]]
        run = _started_run(row)
        started.append((run, row["head_sha"]))
        if label["finished_at"] is not None:
            finished.append(FinishedRun(run, label["failed"], label["finished_at"]))
    history = History(finished)
    return [
        {"repo": repo, "run_id": run.run_id}
        | compute_features(run, history, commit_by_sha.get(sha), config)
        for run, sha in started
    ]


def _started_run(row: Row) -> StartedRun:
    return StartedRun(
        run_id=row["run_id"],
        started_at=row["run_started_at"],
        workflow_file=row["workflow_file"],
        event=row["event"],
        head_repository_id=row["head_repository_id"],
        head_branch=row["head_branch"],
        actor_id=row["actor_id"],
    )


def feature_table(
    store: RawStore, repos: Sequence[str], labels: Iterable[Row], config: FeatureConfig
) -> pa.Table:
    """Compute the features of every labeled run of these repositories."""
    labels_by_repo = defaultdict(list)
    for label in labels:
        labels_by_repo[label["repo"]].append(label)
    rows = []
    for repo in sorted(repos):
        runs = store.read_repository(RUNS, repo).to_pylist()
        commits = store.read_repository(COMMITS, repo).to_pylist()
        rows += feature_rows(repo, runs, commits, labels_by_repo[repo], config)
    return pa.Table.from_pylist(rows, schema=pa.schema(KEY_FIELDS + FEATURE_FIELDS))


def main() -> None:
    """Write the features of all configured repositories to `FEATURES_PATH`."""
    table = feature_table(
        RawStore(IngestionConfig.from_yaml(Path("configs/ingestion.yaml")).data_dir),
        [repository.name for repository in load_repositories(Path("configs/repos.yaml"))],
        pq.read_table(LABELS_PATH).to_pylist(),
        FeatureConfig.from_yaml(Path("configs/features.yaml")),
    )
    table.validate(full=True)
    pq.write_table(table, FEATURES_PATH)
    missing = {name: table[name].null_count for name in table.schema.names}
    print(f"{FEATURES_PATH}: {table.num_rows} runs, missing values: {missing}")


if __name__ == "__main__":
    main()
