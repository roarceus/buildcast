# 0019: MLflow setup: slim client, artifacts through the server, no run without its data version

- Status: accepted
- Date: 2026-12-28
- Issue: #29

## Context
ADR 0001 chose MLflow. Every result has to be traceable to its code, data and settings, so this
decides how code talks to the server, where files are stored, and what happens when a record would be
incomplete or wrong.

The newest MLflow (3.19.0) requires `pyarrow` below 27. This project uses 27.0.0. Adding `mlflow`
without a version makes uv pick 1.26.1 from 2022, without an error.

## Options considered
**Package**
1. **`mlflow-skinny`, plus `skops` to save scikit-learn models**: the client without the server
   parts. Fits the current versions. Saving and loading a scikit-learn and an XGBoost model through a
   3.19.0 server worked.
2. **Full `mlflow` with an older `pyarrow`**: one package, but downgrades the library that writes the
   data files, which may change their hashes.
3. **`mlflow` 1.26.1**: too old for a 3.x server and for model aliases (3.3).

**Artifacts**
1. **Through the server, stored in a Docker volume**: clients only need the address of the server.
2. **A local folder that clients write to**: every client needs access to it, which doesn't work on
   Kubernetes.
3. **MinIO**: closest to cloud storage, but a third service to run.

**Data on disk differs from `dvc.lock`**
1. **Error**: the logged hash would be false.
2. **Mark the run**: flexible, but nobody can get that data back.
3. **Trust `dvc.lock`**: wrong without anyone noticing.

## Decision
**Server**: MLflow and Postgres in docker compose. MLflow uses the official `-full` image, which
includes the Postgres driver. Image versions are pinned. The server has no login, so its port is only
open on the local machine. The Postgres password is in `.env`.

**Storage**: Postgres holds parameters, metrics and tags. Files go through the server into a volume.
In M7 the server gets a GCS address and clients don't change.

**Client**: `mlflow-skinny`, in the same version as the server, and `skops`.

**Every run records**

| What | If it is missing or wrong |
|---|---|
| git SHA | error |
| uncommitted changes, yes or no | the run is marked, not refused |
| DVC hashes of the labels, features and split | error, also if a file on disk differs from `dvc.lock` |
| seed | error. The baselines have no randomness, but record one too |
| parameters | error |

Code is often tried before it is committed, so uncommitted changes are allowed. There is rarely a
reason to train on data without a version.

## Consequences
- Easier: a run can be traced to its inputs, and the storage can change without changing clients.
- Harder: two volumes to back up. Losing them loses the history of every model.
- A run marked with uncommitted changes can't be reproduced, so it must not be promoted (3.2).
- The same SHA, data and seed can still give slightly different scores, for example with several
  threads.
- Revisit if: MLflow supports `pyarrow` 27 (full package), or files need to be shared before M7 (MinIO).
