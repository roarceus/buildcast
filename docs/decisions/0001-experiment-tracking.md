# 0001: Experiment tracking and model registry: MLflow

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Every training run needs a record of what went in (code version, data version, seed,
hyperparameters, training window) and what came out (metrics, the model file, plots). Without
that record I can't tell whether a better score came from a real change or from noise, and I
can't rebuild an old model.

Several later parts depend on this record:
- the promotion gate (3.2) compares a challenger's metrics with the champion's
- the registry (3.3) marks which model version is `champion` and links it to its run, git SHA
  and DVC data version
- reproducibility (3.5) rebuilds a model from the logged SHA and data version
- the model card (2.6) is generated from a run
- the model service (4.1) loads whatever version the `champion` alias points to

Constraints: it has to run on my own infrastructure (docker compose locally, kind in M4, GKE
in M7), cost nothing, and give the service a stable way to ask for the current champion.

## Options considered
1. **MLflow** (open source, self-hosted tracking server and model registry)
   - Pros: free; runs anywhere I can run a container, with Postgres for metadata and local
     disk or GCS for artifacts; registry with versions and movable aliases, so the service
     loads `models:/buildcast@champion`; each version links back to its run; widely used,
     so its behavior is well documented.
   - Cons: I run and upgrade the server myself; the UI is plain; comparing many runs is less
     convenient than in hosted tools.
2. **Weights & Biases** (hosted service)
   - Pros: the best dashboards and reports of the three; good at comparing large numbers of
     runs and running hyperparameter sweeps; no server to run.
   - Cons: closed source. The hosted service puts an external dependency inside the
     retraining loop. A free local server exists, but its license is personal use only, so
     a team or company deploying this setup would need an Enterprise license. Serving would
     fetch models through the W&B API rather than a standard registry lookup.
3. **DVC experiments** (experiments stored as git refs, no server)
   - Pros: DVC is already in the stack for data, so no new tool; nothing to host.
   - Cons: no registry that a running service can query for "which version is champion";
     comparison is mostly through the CLI or a separate hosted UI.

## Decision
MLflow. It is the only option that gives me tracking and a registry with aliases on my own
infrastructure at no cost and under an open-source license that also allows team use, and the alias model maps directly to the champion/challenger
promotion gate. Self-hosting keeps run history and model files in my own storage, next to the
data they came from.

## Consequences
- Easier: the gate, the registry workflow, reproducibility and serving all read from one
  place; every model version can be traced to a run, a git SHA and a data version.
- Harder: I operate another stateful service (backups of the Postgres metadata and the
  artifact store, version upgrades). Training code must log the seed, data version and git
  SHA on every run, or the record is incomplete.
- Revisit if: several people need shared dashboards or large hyperparameter sweeps (look at
  W&B), or running the server becomes a real cost (look at a managed MLflow before leaving
  MLflow).
