"""Training, validation and test periods. The rules are in ADR 0018.

`python -m buildcast.split` writes the period of every labeled run to `SPLIT_PATH`.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from buildcast.config import IngestionConfig, load_repositories
from buildcast.labels import LABELS_PATH
from buildcast.storage import RUNS, RawStore, Row

SPLIT_PATH = Path("data/processed/split.parquet")
SPLIT_SCHEMA = pa.schema(
    [
        pa.field("repo", pa.string(), nullable=False),
        pa.field("run_id", pa.int64(), nullable=False),
        pa.field("started_at", pa.timestamp("ms", tz="UTC"), nullable=False),
        # Null if the run is outside all periods or was dropped at a boundary.
        pa.field("period", pa.string()),
    ]
)

TRAINING = "training"
VALIDATION = "validation"
TEST = "test"


@dataclass(frozen=True)
class SplitConfig:
    """First day of each period, see `configs/split.yaml`."""

    training_start: date
    validation_start: date
    test_start: date
    test_end: date

    def __post_init__(self) -> None:
        if not self.training_start < self.validation_start < self.test_start < self.test_end:
            raise ValueError("the periods are not in order")

    @classmethod
    def from_yaml(cls, path: Path) -> "SplitConfig":
        """Load settings. A missing or unknown key raises TypeError."""
        return cls(**yaml.safe_load(path.read_text()))


def assign_periods(runs: pd.DataFrame, config: SplitConfig) -> pd.Series:
    """Return the period of each run, missing for runs that are not used.

    `runs` has the columns `repo`, `head_sha`, `started_at` and `finished_at`.
    """
    periods = [
        (TRAINING, _midnight(config.training_start), _midnight(config.validation_start)),
        (VALIDATION, _midnight(config.validation_start), _midnight(config.test_start)),
        (TEST, _midnight(config.test_start), _midnight(config.test_end)),
    ]
    result = pd.Series(None, index=runs.index, dtype=object)
    commits = pd.MultiIndex.from_frame(runs[["repo", "head_sha"]])
    later = pd.Series(False, index=runs.index)
    # From the last period to the first, so that `later` marks the runs of all later periods.
    for name, start, end in reversed(periods):
        inside = (runs["started_at"] >= start) & (runs["started_at"] < end)
        keep = inside
        if name != TEST:
            # A run without a finish time is dropped too: nothing shows that its result was known.
            keep = inside & (runs["finished_at"] <= end) & ~commits.isin(commits[later])
        result[keep] = name
        later |= inside
    return result


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def labeled_runs(repo: str, runs: Iterable[Row], labels: Iterable[Row]) -> list[Row]:
    """Return start, end and commit of every labeled run of one repository.

    A run starts with the attempt that gave its label, the same moment its features are for.
    """
    attempts = {(row["run_id"], row["run_attempt"]): row for row in runs}
    result = []
    for label in labels:
        if label["failed"] is None:
            continue
        attempt = attempts[label["run_id"], label["labeled_attempt"]]
        result.append(
            {
                "repo": repo,
                "run_id": label["run_id"],
                "head_sha": attempt["head_sha"],
                "started_at": attempt["run_started_at"],
                "finished_at": label["finished_at"],
                "failed": label["failed"],
            }
        )
    return result


def split_table(
    store: RawStore, repos: Sequence[str], labels: Iterable[Row], config: SplitConfig
) -> pd.DataFrame:
    """Return every labeled run of these repositories with its `period`."""
    labels_by_repo = defaultdict(list)
    for label in labels:
        labels_by_repo[label["repo"]].append(label)
    rows: list[Row] = []
    for repo in sorted(repos):
        runs = store.read_repository(RUNS, repo).to_pylist()
        rows += labeled_runs(repo, runs, labels_by_repo[repo])
    table = pd.DataFrame(rows)
    table["period"] = assign_periods(table, config)
    return table


def main() -> None:
    """Write the split to `SPLIT_PATH` and print the size of each period."""
    split = split_table(
        RawStore(IngestionConfig.from_yaml(Path("configs/ingestion.yaml")).data_dir),
        [repository.name for repository in load_repositories(Path("configs/repos.yaml"))],
        pq.read_table(LABELS_PATH).to_pylist(),
        SplitConfig.from_yaml(Path("configs/split.yaml")),
    )
    table = pa.Table.from_pandas(split, schema=SPLIT_SCHEMA, preserve_index=False)
    table.validate(full=True)
    pq.write_table(table, SPLIT_PATH)
    print(f"{SPLIT_PATH}: {len(split)} runs, {split['period'].isna().sum()} not used")
    for name in (TRAINING, VALIDATION):
        failed = split.loc[split["period"] == name, "failed"]
        print(f"{name}: {len(failed)} runs, {failed.sum()} failed ({failed.mean():.1%})")
    # Results of the test period stay unseen until the final evaluation.
    print(f"{TEST}: {(split['period'] == TEST).sum()} runs")


if __name__ == "__main__":
    main()
