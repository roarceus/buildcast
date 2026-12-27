# 0004: Data versioning: DVC

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Every model must be traceable to the exact data it was trained on, and reproducing a model
(3.5) means checking out a git SHA and getting that data back. Datasets are Parquet files
(0002), too large for git. Storage starts on local disk and moves to GCS in M7.

## Options considered
1. **DVC**
   - Pros: git stores small pointer files with content hashes, and the data lives in a remote
     (local directory now, GCS later), so a git checkout plus `dvc pull` restores the data
     for that commit; `dvc.yaml` pipelines rerun only stages whose inputs changed; no server;
     open source.
   - Cons: another CLI to learn; pointer files and the cache need discipline (forgetting
     `dvc push` leaves a commit pointing at data no one else has).
2. **lakeFS**
   - Pros: git-like branches and commits over an object store; built for large data lakes
     with many users.
   - Cons: a server to run; versions live apart from the code's git history, so linking a
     model to code and data takes extra work; more than one person with one dataset needs.
3. **Git LFS**
   - Pros: plain git workflow.
   - Cons: GitHub storage and bandwidth quotas; no pipeline or caching; not built for
     datasets that change on every ingest.
4. **Dated folders in object storage, no tool**
   - Pros: nothing to install.
   - Cons: nothing ties a commit to a dataset, so reproducing a model depends on naming
     conventions and memory.

## Decision
DVC. It ties each dataset version to a git commit, which is exactly what reproducibility and
model lineage need, and it needs no server.

## Consequences
- Easier: the DVC hash goes into every MLflow run (0001); `make reproduce SHA=...` can
  restore code and data together; the ingest stage becomes a `dvc.yaml` pipeline step.
- Harder: CI and the training flow must be able to reach the DVC remote; `dvc push` has to
  be part of the ingest and training flows, not a manual step. Until those flows exist, a pre-push
  hook runs it for every push that changes `dvc.lock`. `git push --no-verify` skips the hook.
- Revisit if: several teams write to shared data at terabyte scale. lakeFS fits that.
