from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest

from buildcast.storage import COMMITS, RawStore, Row

REPO = "cli/cli"
DAY = date(2026, 12, 15)


def commit(sha: str, additions: int = 1) -> Row:
    return {
        "sha": sha,
        "available": True,
        "author_id": 7,
        "committed_at": datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
        "parent_count": 1,
        "additions": additions,
        "deletions": 0,
        "files": [{"filename": "a.go", "status": "modified", "additions": 1, "deletions": 0}],
    }


def test_rows_survive_a_round_trip(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    gone = dict.fromkeys(COMMITS.schema.names) | {"sha": "b", "available": False}

    store.write_day(COMMITS, REPO, DAY, [gone, commit("a")])

    assert store.read_day(COMMITS, REPO, DAY) == [commit("a"), gone]
    assert store.read_day(COMMITS, REPO, date(2026, 12, 16)) == []


def test_writing_a_day_again_replaces_it(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    store.write_day(COMMITS, REPO, DAY, [commit("a"), commit("b")])

    store.write_day(COMMITS, REPO, DAY, [commit("b", additions=5)])

    assert store.read_day(COMMITS, REPO, DAY) == [commit("b", additions=5)]


def test_same_rows_in_any_order_give_the_same_file(tmp_path: Path) -> None:
    contents = []
    for name, rows in (("x", [commit("a"), commit("b")]), ("y", [commit("b"), commit("a")])):
        RawStore(tmp_path / name).write_day(COMMITS, REPO, DAY, rows)
        [path] = (tmp_path / name).rglob("*.parquet")
        contents.append(path.read_bytes())

    assert contents[0] == contents[1]


def test_crash_while_writing_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RawStore(tmp_path)
    store.write_day(COMMITS, REPO, DAY, [commit("a")])

    def crash(_: object, path: Path) -> None:
        path.write_bytes(b"half a file")
        raise KeyboardInterrupt

    monkeypatch.setattr(pq, "write_table", crash)
    with pytest.raises(KeyboardInterrupt):
        store.write_day(COMMITS, REPO, DAY, [commit("b")])

    assert store.read_day(COMMITS, REPO, DAY) == [commit("a")]


def test_bad_rows_are_rejected(tmp_path: Path) -> None:
    store = RawStore(tmp_path)

    with pytest.raises(ValueError, match="duplicate"):
        store.write_day(COMMITS, REPO, DAY, [commit("a"), commit("a", additions=2)])
    with pytest.raises(ValueError, match="email"):
        store.write_day(COMMITS, REPO, DAY, [commit("a") | {"email": "x"}])
    with pytest.raises(ValueError, match="null"):
        store.write_day(COMMITS, REPO, DAY, [commit("a") | {"available": None}])
    assert not list(tmp_path.rglob("*.parquet"))


def test_duckdb_reads_repo_and_date_from_the_folders(tmp_path: Path) -> None:
    RawStore(tmp_path).write_day(COMMITS, REPO, DAY, [commit("a")])

    rows = (
        duckdb.connect()
        .execute(
            f"SELECT repo, date, sha FROM read_parquet('{tmp_path}/commits/**/*.parquet', "
            "hive_partitioning = true)"
        )
        .fetchall()
    )

    assert rows == [(REPO, DAY, "a")]


def test_cursor_is_kept_per_repository(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    assert store.read_cursor(REPO) is None

    store.write_cursor(REPO, DAY)

    assert store.read_cursor(REPO) == DAY
    assert store.read_cursor("psf/black") is None


def test_repository_is_read_across_days(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    store.write_day(COMMITS, REPO, date(2026, 12, 16), [commit("b")])
    store.write_day(COMMITS, REPO, DAY, [commit("a")])
    store.write_day(COMMITS, "other/repo", DAY, [commit("c")])

    assert store.read_repository(COMMITS, REPO)["sha"].to_pylist() == ["a", "b"]
    assert store.read_repository(COMMITS, "no/files").num_rows == 0


def test_file_with_other_types_is_named(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    store.write_day(COMMITS, REPO, DAY, [commit("a")])
    store.write_day(COMMITS, REPO, date(2026, 12, 16), [commit("b")])
    [path] = tmp_path.glob("**/date=2026-12-16/data.parquet")
    pq.write_table(pq.ParquetFile(path).read().drop_columns("files"), path)

    with pytest.raises(ValueError, match="date=2026-12-16/data.parquet: columns or types differ"):
        store.read_repository(COMMITS, REPO)
