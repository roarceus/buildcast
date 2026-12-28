# Roadmap

Milestones and work items. Each item becomes a GitHub issue in its milestone, tagged
with its area. AC = acceptance criteria.

---

## M0: Foundations
Goal: a repo that behaves like a real team's repo.
- **0.1 Project scaffold** `infra`: uv project (Python 3.12), `src/buildcast`
  layout, ruff, mypy, pytest, pre-commit, Makefile (`check`, `test`, `fmt`), `.env.example`,
  `.gitignore`, and a pre-commit hook plus CI step that fails if any tracked text file
  contains an em dash or en dash. AC: `make check` passes on a fresh clone; a test commit
  with an em dash is rejected.
- **0.2 CI on every PR** `infra`: GitHub Actions job named `ci` running
  `make check` with uv caching. AC: PR shows a green `ci` check; after merge, `ci` is a
  required status check in the `protect-main` ruleset.
- **0.3 Stack decisions** `docs`: an ADR for each major tool choice in the stack, with the
  alternatives considered (for example MLflow vs Weights & Biases, Prefect vs Airflow vs
  Kubeflow Pipelines, DVC vs lakeFS, FastAPI vs KServe vs BentoML). AC: ADRs merged.

## M1: Data
Goal: a reproducible, validated, versioned dataset of CI runs with trustworthy labels.
- **1.1 Choose repositories** `data`: criteria (active Actions usage, enough
  failures, language mix, permissive licenses), 20-50 repos in `configs/repos.yaml`. ADR.
- **1.2 GitHub API client** `data`: token auth, pagination, rate-limit
  awareness (respect remaining/reset), retries with backoff, conditional requests. AC: unit
  tests with recorded responses; never exceeds the rate limit.
- **1.3 Ingestion job** `data`: workflow runs, jobs, commit metadata (changed files)
  → Parquet partitioned by repo/date; incremental via stored cursor; idempotent re-runs.
- **1.4 Label definition** `data`: what counts as failure; exclude
  cancelled/skipped/startup_failure; detect reruns (`run_attempt`) and flag fail-then-pass
  as likely flaky. ADR. AC: tests for each label case.
- **1.5 Version the data** `data`: DVC init, local remote, `dvc.yaml` ingest stage.
- **1.6 Data quality checks** `data`: pandera schemas (types, nulls, duplicates,
  value ranges); pipeline fails loudly on bad data.
- **1.7 EDA** `experiment`: notebook: failure rate per repo, how often a run
  repeats the previous run's result, flaky share, time patterns. AC: 5 written observations.

## M2: Model
Goal: an honest model that beats a strong baseline, with nothing leaking.
- **2.1 Point-in-time features** `model`: feature builder using only
  information available at run start; **leakage tests** that fail if any feature uses data
  from after the run started.
- **2.2 Time split + baselines** `model`: train/validation/test by time;
  always-pass and last-run-on-branch baselines; choose the primary metric before any model is
  scored (ADR).
- **2.3 Experiment tracking** `model`: MLflow server via docker compose; log
  params, metrics, artifacts, data version (DVC hash), git SHA.
- **2.4 Models** `model`: logistic regression, XGBoost; class-imbalance handling;
  threshold selection.
- **2.5 Evaluation** `model`: PR-AUC, recall at fixed precision, comparison
  with baselines, per-repo breakdown, with the primary metric from 2.2.
- **2.6 Model card** `docs`: generated from MLflow run: data, metrics,
  limitations, intended use.

## M3: Pipeline
Goal: retraining is one command, gated, and reproducible.
- **3.1 Training flow** `pipeline`: Prefect flow: ingest → validate → features →
  train → evaluate.
- **3.2 Promotion gate** `pipeline`: challenger vs champion on the latest time
  window; must also beat the last-run baseline; margin and rules in an ADR.
- **3.3 Registry workflow** `pipeline`: MLflow aliases `champion`/`challenger`;
  gate sets aliases; full lineage to data and code.
- **3.4 Scheduled + manual retraining** `pipeline`: Prefect schedule;
  GitHub Actions `workflow_dispatch` trigger.
- **3.5 Reproducibility** `pipeline`: `make reproduce SHA=...` rebuilds a
  model from a git SHA + DVC data version; AC: metrics match within tolerance.
- **3.6 Decay backtest** `experiment`: train on early months, evaluate on each
  later month with and without retraining; plot. (First half of the findings.)

## M4: Serving
Goal: the champion model served on Kubernetes, deployed and rolled out the GitOps way.
- **4.1 Model service** `serving`: FastAPI: loads champion, `/predict`,
  `/healthz`, `/metrics`; input validation.
- **4.2 Online features without skew** `serving`: compute request-time
  features with the same code as training; skew test comparing online vs offline features.
- **4.3 Container + supply chain** `infra`: multi-stage image, GHCR push
  in CI, Trivy scan, pinned versions.
- **4.4 Local platform** `infra`: kind cluster script, Helm chart for the
  service, MLflow + Postgres in cluster.
- **4.5 GitOps** `infra`: Argo CD app-of-apps from `deploy/`; promotion
  = PR that bumps the model version in values.
- **4.6 Canary rollouts** `serving`: Argo Rollouts canary with analysis on error
  rate and latency; automatic rollback demo.
- **4.7 Load test + SLO** `serving`: k6 test; define and verify a p95 latency SLO.

## M5: GitHub App
Goal: real users see predictions on real PRs.
- **5.1 App scaffold** `app`: Probot (TypeScript), webhooks for workflow
  runs/PRs, local dev with smee, tests.
- **5.2 Check run** `app`: call the model service, post a check run with
  probability and risk level; handle service downtime gracefully.
- **5.3 Explanations** `app`: top contributing features per prediction;
  method in an ADR.
- **5.4 Feedback** `app`: "prediction wrong?" check-run action stored as labels.
- **5.5 Deploy the app** `infra`: in-cluster, secrets via Sealed Secrets,
  install on my own repos.

## M6: Monitoring and the closed loop
Goal: the system notices when the model goes stale and fixes itself safely.
- **6.1 Prediction log + outcomes** `monitoring`: log predictions to Postgres;
  job joins actual outcomes when runs complete.
- **6.2 Dashboards** `monitoring`: Prometheus metrics, Grafana: service
  health + live precision/recall + prediction distribution.
- **6.3 Drift detection** `monitoring`: Evidently: which features, which
  tests, thresholds (ADR).
- **6.4 Closed loop** `pipeline`: drift → retrain flow → gate → GitOps PR → canary.
- **6.5 Alerts + runbooks** `docs`: alert rules; `docs/runbooks/` for
  model degraded, drift alert, rollback, ingestion failure.

## M7: Cloud and findings
Goal: running live, with results worth writing about.
- **7.1 Terraform for GKE** `infra`: small cluster, GCS for DVC + MLflow
  artifacts, Workload Identity.
- **7.2 Cost guardrails** `infra`: budget alert, teardown/rebuild scripts.
- **7.3 Flaky-label experiment** `experiment`: model with vs without flaky
  cleanup; measured difference.
- **7.4 Live decay evidence** `experiment`: results from running live with
  drift-triggered retraining.
- **7.5 Findings write-up** `docs`: `docs/findings.md` + blog post.
- **7.6 README and demo** `docs`: architecture diagram, demo GIF, quick start.
