# 0006: Orchestration: Prefect

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Retraining is a chain of steps: ingest, validate, build features, train, evaluate, gate (3.1,
3.2). It has to run on a schedule, on demand from GitHub Actions (3.4), and from a drift alert
(6.4), with retries on failed steps and a record of each run. There is one pipeline and one
maintainer.

## Options considered
1. **Prefect**
   - Pros: flows and tasks are plain Python functions with decorators, so they run and test
     like normal code, locally, without deploying a server first; retries, caching, schedules and
     a UI once a server is running; the server can run in the cluster.
   - Cons: smaller ecosystem than Airflow; the open-source server is lighter on access
     control than the paid cloud offering.
2. **Apache Airflow**
   - Pros: the most widely used orchestrator; large set of integrations; many teams already
     run it.
   - Cons: heavier to run (scheduler, web server, metadata database, executor); DAGs are
     harder to run and test as plain code; more machinery than one pipeline needs.
3. **Kubeflow Pipelines**
   - Pros: Kubernetes-native; each step runs as its own container; built for ML.
   - Cons: heavy installation and upkeep; pipelines are compiled from a Python DSL, which
     slows local iteration; mostly worth it as part of a full Kubeflow platform.
4. **Argo Workflows**
   - Pros: Kubernetes-native, fits next to Argo CD and Argo Rollouts (0008).
   - Cons: workflows are YAML with each step as a container, so local runs and unit tests of
     the pipeline are harder; no ML-specific features.

## Decision
Prefect. The pipeline stays ordinary Python that I can run and test locally, and it adds
schedules, retries and run history without running a large platform.

## Consequences
- Easier: the same flow runs from a laptop, a schedule, a GitHub Actions dispatch or a drift
  trigger; unit tests call flow functions directly.
- Harder: one more server to deploy in the cluster; steps share a Python environment unless
  I configure container-based workers.
- Revisit if: many pipelines or teams appear (Airflow), or steps need strict container
  isolation on Kubernetes (Argo Workflows or Kubeflow Pipelines).
