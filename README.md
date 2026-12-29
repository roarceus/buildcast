# buildcast

Predicts whether a GitHub Actions run will fail as soon as it starts, and runs as a
production MLOps system: live data, versioned datasets, experiment tracking, a promotion
gate, GitOps-driven canary rollouts on Kubernetes, drift monitoring and automatic
retraining, shipped as a GitHub App.

In progress. See [architecture](docs/architecture.md) and [roadmap](docs/roadmap.md). The
[model card](docs/model-card.md) says how good the model is and where not to use it.

## Data

The raw data is not in git. [DVC](https://dvc.org) versions it: `dvc.lock` in git holds the hash of
the data that belongs to a commit, and the files are in a DVC remote.

**Setup.** Install [uv](https://docs.astral.sh/uv/), run `uv sync` and `uv run pre-commit install`, and put
a `GITHUB_TOKEN` in `.env` (see `.env.example`). The second command installs the git
hooks. The remote is a local folder next to the repository, `../buildcast-dvc-remote`. To use another
folder on one machine only:

```bash
uv run dvc remote modify --local local url /path/to/folder
```

**Get the data of the current commit** from the remote:

```bash
uv run dvc pull
```

**Download new runs and save a new version:**

```bash
uv run dvc repro
git add dvc.lock
git commit -m "data: update raw data"
git push
```

If the pushed commits change `dvc.lock`, `git push` first pushes the data to the DVC remote. It stops if
that fails, so git never points to data that exists on one machine only. The hook covers the last commit
of a push. For several data versions in one push, run `uv run dvc push` after each commit.

Only one download can run at a time. A second one exits with an error.

`dvc repro` downloads new runs, looks up missing finish times, labels the runs, checks the data and
computes the [features](docs/features.md). If a check fails, it stops and prints the failing rows. The
rules are in [ADR 0016](docs/decisions/0016-data-quality-checks.md), the limits in
`configs/validation.yaml`.

**Go back to the data of an older commit:**

```bash
git checkout <commit>
uv run dvc checkout
```

If that version is not in the local cache, use `dvc pull` instead. Both stop if `data/raw` has files that
were never saved. Don't answer that with `--force`: it deletes them, and GitHub removes runs after about
8.5 months, so they may be impossible to download again.

## Experiment tracking

[MLflow](https://mlflow.org) records every training run with its code, data and settings. It runs in
Docker with a Postgres database. The design is in [ADR 0019](docs/decisions/0019-tracking-setup.md).

**Setup.** Put a `POSTGRES_PASSWORD` in `.env` (see `.env.example`), for example from
`openssl rand -hex 24`. Postgres saves it at the first start.

**Start and stop the server:**

```bash
docker compose up --detach --wait
docker compose down
```

The web page is http://localhost:5000, also from Windows if this runs in WSL. The server has no login
and is only reachable from this machine. It uses about 2 GB of memory.

`docker compose down` keeps all runs and models. **`docker compose down --volumes` deletes them.**

**Judge the baselines and save them as runs:**

```bash
uv run python -m buildcast.evaluation
```

Commit first. A run started with uncommitted changes is saved with the tag `git_dirty = true`. If the
data is not the version in `dvc.lock`, no run is started.

**Train the models**, about 2 minutes on 8 threads. The results are in
[docs/experiments/models.md](docs/experiments/models.md):

```bash
uv run dvc repro --single-item train
uv run dvc repro --single-item training_plot
```

Without `--single-item`, DVC first fetches new runs from GitHub.

**Back up** the database and the files while the server runs. One is useless without the other:

```bash
mkdir -p ../buildcast-mlflow-backup
docker compose exec -T postgres pg_dump --username=mlflow --format=custom mlflow > ../buildcast-mlflow-backup/mlflow.dump
docker compose exec -T mlflow tar -C /artifacts -cf - . > ../buildcast-mlflow-backup/artifacts.tar
```

**Restore** on a machine without MLflow data. The database comes first, before MLflow creates its own
tables:

```bash
docker compose up --detach --wait postgres
docker compose exec -T postgres pg_restore --username=mlflow --dbname=mlflow --exit-on-error < ../buildcast-mlflow-backup/mlflow.dump
docker compose up --detach --wait
docker compose exec -T mlflow tar -C /artifacts -xf - < ../buildcast-mlflow-backup/artifacts.tar
```
