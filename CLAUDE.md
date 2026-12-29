# CLAUDE.md for buildcast

## What this project is
buildcast predicts whether a GitHub Actions run will fail, at the moment it starts,
and runs as a production MLOps system: live ingestion from the GitHub API, versioned
data, tracked experiments, a promotion gate, Kubernetes serving with GitOps and canary
rollouts, a GitHub App that posts predictions as check runs, drift monitoring and
drift-triggered retraining. Full design: `docs/architecture.md`. Plan: `docs/roadmap.md`.

## Rules
- One issue per branch and PR. If you notice other work, draft a new issue instead of doing it.
- Never merge PRs, push to `main` or close issues.
- Never invent results. Metrics in docs and PRs come from actual runs.
- Don't add tools or services beyond the stack below without an ADR in `docs/decisions/`.
- Secrets live in `.env` (local) or Kubernetes secrets, never in code, logs or commits.
- Branch names: `<type>/<issue#>-<slug>`, e.g. `feat/14-point-in-time-features`.
- If `CLAUDE.local.md` exists, follow it too.

## Writing style (docs, comments, commit messages, issues and PRs)
- **No em dashes (U+2014) or en dashes (U+2013). Ever.** Use a period, comma, colon or parentheses.
  For ranges write "2 to 3" or "2-3". Before saving any file, search it for both characters
  and rewrite those sentences.
- Plain, direct sentences, the way an engineer writes for teammates. Short is fine.
- No filler or hype words: "seamless", "robust", "leverage", "delve", "comprehensive",
  "cutting-edge", "powerful", "streamline", "game-changer", "it's worth noting".
- No "not just X, but Y" or "it's not X, it's Y" constructions, no rhetorical questions
  as openers, no summary sentence that restates the paragraph.
- No emoji in files, commits, issues or PRs (the one exception is the PR footer below).
  No curly "smart" quotes or the ... character.
- A pre-commit hook (issue 0.1) rejects em and en dashes in text files. Don't bypass it.

## Conventions
- Conventional commits (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`, `ci:`).
  Small commits. Every PR links an issue and passes CI.
- Attribution: commits made with Claude Code end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, and PR descriptions made with
  it end with the standard Claude Code footer (`🤖 Generated with [Claude Code](https://claude.com/claude-code)`).
- Python 3.12, managed by **uv**. Source in `src/buildcast/`, tests in `tests/`.
  ruff (lint+format), mypy, pytest. `make check` runs all three.
- Type hints everywhere, docstrings on public functions, no notebooks in `src/`.
  Notebooks (EDA only) live in `notebooks/` and must run top to bottom.
- Config in `configs/*.yaml`; no magic numbers in code.
- Smallest change that meets the acceptance criteria. Before writing new code, check the
  codebase, then the standard library, then installed dependencies.
- No abstractions, wrappers or options the issue doesn't ask for. Config values still go
  in `configs/*.yaml`.
- Fix bugs at the root cause, after checking every caller.
- Every bug fix gets a regression test. Every feature gets tests for its acceptance criteria.
- Docs are part of done: update `docs/architecture.md` when the design changes.

## Tech stack (change only via ADR)
Each choice and the alternatives it beat are recorded in `docs/decisions/`.

| Concern | Choice | ADR |
|---|---|---|
| Data | GitHub REST API (own client on httpx) → Parquet, DuckDB for queries, pandera for validation | [0002](docs/decisions/0002-data-storage.md), [0003](docs/decisions/0003-data-validation.md), [0013](docs/decisions/0013-github-api-client.md), [0014](docs/decisions/0014-ingestion-design.md), [0015](docs/decisions/0015-label-definition.md), [0016](docs/decisions/0016-data-quality-checks.md), [0017](docs/decisions/0017-point-in-time-features.md) |
| Versioning | git + DVC (local remote, GCS in M7) | [0004](docs/decisions/0004-data-versioning.md) |
| Training | scikit-learn, XGBoost; MLflow tracking + model registry | [0005](docs/decisions/0005-training-libraries.md), [0001](docs/decisions/0001-experiment-tracking.md), [0018](docs/decisions/0018-time-split-and-metric.md), [0019](docs/decisions/0019-tracking-setup.md), [0020](docs/decisions/0020-model-training-and-selection.md), [0021](docs/decisions/0021-final-evaluation.md) |
| Orchestration | Prefect | [0006](docs/decisions/0006-orchestration.md) |
| Serving | FastAPI model service, Docker, GHCR | [0007](docs/decisions/0007-model-serving.md) |
| Platform | kind locally, GKE in M7 (Terraform); Helm; Argo CD; Argo Rollouts | [0008](docs/decisions/0008-platform-and-delivery.md) |
| GitHub App | Probot (TypeScript) | [0009](docs/decisions/0009-github-app.md) |
| Monitoring | Prometheus, Grafana, Evidently; Postgres for prediction logs | [0010](docs/decisions/0010-monitoring.md) |
| CI | GitHub Actions; uv for Python and the lockfile | [0011](docs/decisions/0011-ci-and-python-toolchain.md) |

## ML pitfalls to guard against (raise them when relevant)
- **Leakage**: features may only use information available when the run *starts*.
  Anything about the run's outcome, duration or logs is forbidden as a feature.
- **Random splits**: always split by time.
- **Accuracy on imbalanced data**: most runs pass; use PR-AUC / recall at fixed precision.
- **Weak baselines**: always compare against "same result as the last run on this branch".
- **Training/serving skew**: online features must use the same code as offline features.
- **Noisy labels**: failures that pass on rerun are likely flaky; handle them explicitly.

## Useful commands
`make check` · `make test` · `uv run <cmd>` · `dvc repro` · `gh issue list --milestone "M1: Data"`
