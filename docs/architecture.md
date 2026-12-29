# Architecture

## Problem
When a GitHub Actions workflow run starts, predict the probability it will fail, and
surface that on the PR as a check run with the main reasons. Keep the model accurate as
repositories change, automatically and safely.

## System overview
```
 TRAINING PIPELINE (Prefect)                                    PRODUCTION (Kubernetes)
 ┌─────────┐   ┌──────────┐   ┌──────────────┐   ┌──────────┐   ┌──────────────┐
 │ Ingest  │──▶│ Validate │──▶│ Point-in-time│──▶│ Train +  │──▶│ MLflow model │
 │ GH API  │   │ pandera  │   │ features     │   │ promotion│   │ registry     │
 └─────────┘   └──────────┘   └──────────────┘   │ gate     │   └──────┬───────┘
      ▲            data versioned with DVC       └────▲─────┘          │ GitOps PR bumps
      │                                               │ retrain        ▼ model version
      │                                        ┌──────┴──────┐   ┌──────────────┐
      │                                        │ Drift monitor│◀──│ Model service│◀── GitHub App
      │                                        │ Evidently    │   │ FastAPI,     │    (Probot):
      └──── outcomes of predicted runs ────────│ + outcome    │   │ Argo Rollouts│    check runs
                                               │ join         │   │ canary       │    on PRs
                                               └──────────────┘   └──────────────┘
```

## Components
- **Ingestion**: incremental, rate-limit-aware pulls of workflow runs, jobs and commit
  metadata for the repos in `configs/repos.yaml`. The API client
  (`src/buildcast/github.py`, ADR 0013) returns complete data or raises, so a failed page
  never becomes a silent gap. `make ingest` (`src/buildcast/ingest.py`, ADR 0014) starts 31
  days before each repo's cursor to catch late reruns, and can be stopped and restarted.
  Raw data as Parquet partitioned by repo/date. `dvc.yaml` runs ingestion as a stage and
  `dvc.lock` ties each commit to one version of the data (ADR 0004). A file lock
  (`src/buildcast/lock.py`) allows one download at a time, and a pre-push hook
  (`src/buildcast/push_data.py`) pushes the data before a commit that changes `dvc.lock`.
- **Labels**: one per run, from the first attempt that passed or failed after running a job
  (`src/buildcast/labels.py`, ADR 0015). Runs without such an attempt are excluded, with the
  reason. Runs that failed and then passed on a rerun are flagged as likely flaky.
- **Finish times**: the label table has the time each run ended, which decides which runs count as
  history for later runs. GitHub changes `updated_at` on old runs, so the `finish_times` stage
  (`src/buildcast/finish_times.py`, ADR 0014) looks up the end of the last job for those.
- **Data checks**: the `validate` stage checks raw data and labels of the configured repos
  (`src/buildcast/validation.py`, ADR 0016). One failing row stops the pipeline. Later stages
  depend on its report, so they only run on data that passed.
- **Features**: computed only from information available at run start (changed files,
  paths touched, commit size, author/workflow/branch recent failure rates, time). One code
  path for offline and online features (`src/buildcast/features.py`, ADR 0017). `docs/features.md`
  describes each one.
- **Split and evaluation**: the `split` stage assigns every labeled run to training, validation or
  test by its start (`src/buildcast/split.py`, ADR 0018). `src/buildcast/evaluation.py` judges every
  model by its recall at a precision of at least 50% and compares it with the baselines (always pass,
  previous result on the branch). `uv run python -m buildcast.evaluation` judges the
  baselines and saves them in MLflow.
- **Experiment tracking**: MLflow and Postgres in docker compose (`compose.yaml`, ADR 0019). Every run
  starts with `start_run` (`src/buildcast/tracking.py`), which records parameters, seed, git SHA and
  data hashes, and stops if one is missing or the data is not the version in `dvc.lock`.
- **Training**: the `train` stage searches settings for logistic regression and XGBoost, repeats the
  best ones with several seeds and saves the kept model, with its feature preparation, in MLflow
  (`src/buildcast/train.py`, ADR 0020). Results are in `docs/experiments/models.md`.
- **Final evaluation**: `src/buildcast/final_evaluation.py` judges the saved model once on the test
  period, by the rules in ADR 0021. The model and its thresholds are fixed in
  `configs/final_evaluation.yaml`. It is not a pipeline stage, because it must not run again on its own.
- **Model card**: `python -m buildcast.model_card RUN_ID` writes `docs/model-card.md` from the MLflow run
  of the final evaluation (`src/buildcast/model_card.py`). A missing value stops it.
- **Promotion gate**: challenger must beat the champion (and the last-run baseline) on the
  most recent time window by the margin defined in its ADR. Promotion = registry alias +
  a PR bumping the served model version (GitOps).
- **Serving**: FastAPI service loads the champion; `/predict`, `/healthz`, `/metrics`.
  Deployed with Helm via Argo CD; new model versions roll out as Argo Rollouts canaries.
- **GitHub App**: Probot app receives workflow/PR webhooks, calls the model service,
  posts a check run with probability, top contributing features and a feedback action.
- **Monitoring**: predictions logged to Postgres and joined with actual outcomes; service
  and model metrics in Prometheus/Grafana; Evidently drift reports; drift beyond threshold
  triggers the retraining flow.

## Environments
- **local**: kind cluster + docker compose (MLflow, Postgres) inside WSL2.
- **cloud** (M7): GKE + GCS via Terraform; torn down when not demoing.

## Open questions
Track as issues and resolve via ADRs in `docs/decisions/`.
