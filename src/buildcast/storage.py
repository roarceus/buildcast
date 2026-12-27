"""Raw data on disk: one Parquet file per table, repository and day, plus a cursor per repository.

Layout, readable by DuckDB with `hive_partitioning = true`:

    <root>/runs/repo=cli%2Fcli/date=2026-12-15/data.parquet
    <root>/cursors/cli%2Fcli.txt
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq

Row = dict[str, Any]

_TIME = pa.timestamp("s", tz="UTC")


@dataclass(frozen=True)
class Table:
    """A raw table: its name, columns, and the columns that identify a row."""

    name: str
    key: tuple[str, ...]
    schema: pa.Schema


RUNS = Table(
    name="runs",
    key=("run_id", "run_attempt"),
    schema=pa.schema(
        [
            pa.field("run_id", pa.int64(), nullable=False),
            pa.field("run_attempt", pa.int32(), nullable=False),
            pa.field("run_number", pa.int64(), nullable=False),
            pa.field("workflow_file", pa.string(), nullable=False),
            pa.field("event", pa.string(), nullable=False),
            pa.field("status", pa.string(), nullable=False),
            pa.field("conclusion", pa.string()),
            pa.field("head_branch", pa.string()),
            pa.field("head_sha", pa.string(), nullable=False),
            pa.field("head_repository_id", pa.int64()),
            pa.field("actor_id", pa.int64()),
            pa.field("triggering_actor_id", pa.int64()),
            pa.field("created_at", _TIME, nullable=False),
            pa.field("run_started_at", _TIME),
            pa.field("updated_at", _TIME),
            # Only fetched for failed attempts. Zero means nothing ever ran. Null means not fetched,
            # or unknown because GitHub deleted the run first.
            pa.field("job_count", pa.int32()),
        ]
    ),
)

JOBS = Table(
    name="jobs",
    key=("job_id",),
    schema=pa.schema(
        [
            pa.field("job_id", pa.int64(), nullable=False),
            pa.field("run_id", pa.int64(), nullable=False),
            pa.field("run_attempt", pa.int32(), nullable=False),
            pa.field("name", pa.string(), nullable=False),
            pa.field("conclusion", pa.string()),
            pa.field("started_at", _TIME),
            pa.field("completed_at", _TIME),
            # Null if GitHub lists no steps. It drops them from older jobs.
            pa.field("failed_steps", pa.list_(pa.string())),
        ]
    ),
)

COMMITS = Table(
    name="commits",
    key=("sha",),
    schema=pa.schema(
        [
            pa.field("sha", pa.string(), nullable=False),
            # False if GitHub no longer has the commit. The other columns are then null.
            pa.field("available", pa.bool_(), nullable=False),
            pa.field("author_id", pa.int64()),
            pa.field("committed_at", _TIME),
            pa.field("parent_count", pa.int32()),
            pa.field("additions", pa.int64()),
            pa.field("deletions", pa.int64()),
            pa.field(
                "files",
                pa.list_(
                    pa.struct(
                        [
                            ("filename", pa.string()),
                            ("status", pa.string()),
                            ("additions", pa.int64()),
                            ("deletions", pa.int64()),
                        ]
                    )
                ),
            ),
        ]
    ),
)

# End of the last job for passed runs whose `updated_at` can't be used (ADR 0014).
FINISH_TIMES_PATH = Path("data/finish_times.parquet")
FINISH_TIMES_SCHEMA = pa.schema(
    [
        pa.field("repo", pa.string(), nullable=False),
        pa.field("run_id", pa.int64(), nullable=False),
        pa.field("run_attempt", pa.int32(), nullable=False),
        # Null if GitHub no longer has the run or its jobs.
        pa.field("finished_at", _TIME),
    ]
)


class RawStore:
    """Reads and writes raw tables and cursors under one directory."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def read_day(self, table: Table, repo: str, day: date) -> list[Row]:
        """Return the saved rows of one day, or an empty list if there are none."""
        path = self._day_path(table, repo, day)
        if not path.exists():
            return []
        rows: list[Row] = pq.ParquetFile(path).read().to_pylist()
        return rows

    def read_repository(self, table: Table, repo: str) -> pa.Table:
        """Return all saved rows of one repository, in order of day. Without files, no rows.

        Columns keep the types they have on disk, so that checks can see a wrong one. Raises
        ValueError if a file has other columns or types than the files before it.
        """
        folder = self._root / table.name / _repo_folder(repo)
        parts: list[pa.Table] = []
        for path in sorted(folder.glob("*/data.parquet")):
            part = pq.ParquetFile(path).read()
            if parts and part.schema != parts[0].schema:
                raise ValueError(f"{path}: columns or types differ from the files before it")
            parts.append(part)
        return pa.concat_tables(parts) if parts else table.schema.empty_table()

    def write_day(self, table: Table, repo: str, day: date, rows: Sequence[Row]) -> None:
        """Replace one day with these rows, sorted by key so equal data gives equal files.

        Raises ValueError on duplicate keys or on columns that don't match the table. A day
        without rows writes no file.
        """
        if not rows:
            return
        columns = set(table.schema.names)
        keys = set()
        for row in rows:
            if row.keys() != columns:
                raise ValueError(f"{table.name}: wrong columns {sorted(row.keys() ^ columns)}")
            keys.add(_key(table, row))
        if len(keys) != len(rows):
            raise ValueError(f"{table.name}: duplicate keys for {repo} on {day}")
        data = pa.Table.from_pylist(
            sorted(rows, key=lambda row: _key(table, row)), schema=table.schema
        )
        data.validate(full=True)
        path = self._day_path(table, repo, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        pq.write_table(data, temporary)
        temporary.replace(path)

    def saved_shas(self, repo: str) -> set[str]:
        """Return every commit already saved for a repository, on any day."""
        folder = self._root / COMMITS.name / _repo_folder(repo)
        return {
            sha
            for path in folder.glob("*/data.parquet")
            for sha in pq.ParquetFile(path).read(columns=["sha"])["sha"].to_pylist()
        }

    def read_cursor(self, repo: str) -> date | None:
        """Return the last fully ingested day, or None before the first one."""
        path = self._cursor_path(repo)
        return date.fromisoformat(path.read_text().strip()) if path.exists() else None

    def write_cursor(self, repo: str, day: date) -> None:
        """Record that every day up to and including this one is saved."""
        path = self._cursor_path(repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(f"{day.isoformat()}\n")
        temporary.replace(path)

    def _day_path(self, table: Table, repo: str, day: date) -> Path:
        folder = self._root / table.name / _repo_folder(repo)
        return folder / f"date={day.isoformat()}" / "data.parquet"

    def _cursor_path(self, repo: str) -> Path:
        return self._root / "cursors" / f"{quote(repo, safe='')}.txt"


def _repo_folder(repo: str) -> str:
    return f"repo={quote(repo, safe='')}"


def _key(table: Table, row: Row) -> tuple[Any, ...]:
    return tuple(row[column] for column in table.key)
