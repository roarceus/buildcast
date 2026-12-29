# 0020: Model training: random search on the validation period, seeds to measure luck

- Status: accepted
- Date: 2026-12-28
- Issue: #30

## Context
ADR 0005 chose logistic regression and XGBoost. ADR 0018 fixed the periods and the primary metric.
This decides how settings are searched, where they are compared, and when a difference between two
models counts as more than luck.

## Options considered
**Where settings are compared**
1. **On the validation period (November)**: simple, and trains on all six months. The winner's score
   is somewhat too high, because it is the best of many tries.
2. **Inside the training period**: train on May to September, choose on October, use November only for
   the finalists. A fairer November score, but more code and a second set of boundary rules.

**Search**
1. **Random search, 20 settings per model**: the number of tries is fixed in advance.
2. **Every combination of a grid**: four settings with four values each is already 256 runs.
3. **Optuna**: uses earlier results to pick the next setting. A new tool for 40 runs.

**Luck**
1. **Five seeds for the best setting**: shows how far the score moves without any real change.
2. **One seed**: faster, but a small win can't be told apart from luck.

## Decision
**Search**: 20 random settings for each model, compared on the validation period by the primary
metric. PR-AUC breaks ties. The ranges, the number of settings and the seeds are in
`configs/train.yaml` before the first run.

**Class weights** are one of the searched settings: none, or failures weighted by how rare they are.

**Seeds**: the best XGBoost setting is trained with five seeds. The average and the lowest and highest
score are reported. The model that is kept uses the first seed in the config, not the best one.
Logistic regression has no random step here, so it is trained once.

**Features**
- Everything from ADR 0017 except `repo` and `run_id`. The repository name is left out so that the
  model also works for repositories it has never seen. The failure rate of the repository stays in.
- `hour` is tested on the best setting of each model. It is dropped unless it improves the score by
  more than the spread between seeds.
- Logistic regression gets the median for missing values plus a "was missing" flag, and the logarithm
  of counts. XGBoost handles missing values itself.

**Choice**: if the two models are closer than the spread between seeds, logistic regression wins,
because it is easier to explain.

## Consequences
- Easier: every try is in MLflow, and the number of tries is known.
- Harder: the validation score of the winner is too high by an unknown amount. Only the test period
  (2.5) gives a fair number.
- Seeds only show the luck in training. They don't show how much the score depends on November.
- Revisit if: hundreds of settings are needed (compare inside the training period), or training gets
  slow (Optuna).
