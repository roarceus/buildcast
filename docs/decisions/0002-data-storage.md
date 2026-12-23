# 0002: Data storage and queries: Parquet files queried with DuckDB

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Ingestion (1.3) pulls workflow runs, jobs and commit metadata for 20 to 50 repositories.
That is likely hundreds of thousands of rows, a size that fits on one machine. The data is
written in batches by one job and read for analysis, feature building and training, which
scan many rows and few columns. Each snapshot also has to be versioned with DVC (0004), so
the storage format must work as plain files.

## Options considered
1. **Parquet files, queried with DuckDB**
   - Pros: Parquet is a compressed, columnar, typed file format that pandas, DuckDB and most
     data tools read; files partitioned by repo and date make incremental writes simple and
     version cleanly with DVC. DuckDB is an in-process analytical database: SQL over Parquet
     directly, no server, fast on this data size, usable from Python and tests.
   - Cons: no concurrent writers or transactions across files; I have to manage
     partitioning and file layout myself.
2. **Postgres**
   - Pros: transactions, concurrent writes, indexes; already in the stack for MLflow and the
     prediction log.
   - Cons: a running server for a batch dataset; row storage is slower for wide analytical
     scans; a database is hard to snapshot and version with DVC next to code.
3. **BigQuery**
   - Pros: managed, scales far past this dataset, SQL.
   - Cons: needs a cloud account and network from day one, including for local development
     and tests; billed by data scanned; ties M1 to GCP, which only arrives in M7.

## Decision
Parquet partitioned by repo and date, queried with DuckDB. It fits the batch write, scan-heavy
read pattern, needs no server, and gives DVC plain files to version.

## Consequences
- Easier: local development and CI need nothing running; a dataset snapshot is a set of files
  with a DVC hash; SQL is available for EDA and checks.
- Harder: only one writer at a time; schema changes need care across old and new files
  (enforced by validation, 0003). Data that has to be written continuously, such as the
  prediction log, does not belong here and goes to Postgres (0010).
- Revisit if: the dataset outgrows one machine, or several jobs need to write at the same
  time. A warehouse such as BigQuery would be the next step.
