"""Training: prepares the features, trains both models and searches for good settings.

The rules are in ADR 0020. `python -m buildcast.train` trains on the training period, compares on
the validation period and saves every try in MLflow. It writes a summary to `REPORT_PATH` and the
scores of the best models to `SCORES_PATH`. The test period is not read here.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import mlflow
import mlflow.sklearn
import numpy as np
import pandas as pd
import yaml
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from xgboost.sklearn import XGBClassifier

from buildcast.evaluation import (
    Evaluation,
    EvaluationConfig,
    evaluate,
    judge_warnings,
    load_period,
    previous_result,
)
from buildcast.split import TRAINING, VALIDATION
from buildcast.tracking import TrackingConfig, start_run

YES_NO = [
    "previous_failed",
    "is_merge",
    "touches_tests",
    "touches_docs",
    "touches_ci",
    "touches_dependencies",
]
RATES = [
    "branch_failure_rate",
    "workflow_failure_rate",
    "author_failure_rate",
    "repository_failure_rate",
]
COUNTS = [
    "branch_runs",
    "workflow_runs",
    "author_runs",
    "repository_runs",
    "files_changed",
    "lines_added",
    "lines_deleted",
]
NUMBERS = YES_NO + RATES + COUNTS
EVENT = "event"
HOUR = "hour"

LOGISTIC_REGRESSION = "logistic-regression"
XGBOOST = "xgboost"

REPORT_PATH = Path("reports/training.json")
SCORES_PATH = Path("data/processed/validation_scores.parquet")

# skops only loads types that it knows. These are also needed to load the saved model.
TRUSTED_TYPES = ["numpy.dtype", "xgboost.core.Booster", "xgboost.sklearn.XGBClassifier"]

Settings = dict[str, Any]


@dataclass(frozen=True)
class Range:
    """The values a setting can take, both ends included."""

    low: float
    high: float
    scale: str

    def __post_init__(self) -> None:
        if self.scale not in ("linear", "log", "integer"):
            raise ValueError(f"unknown scale {self.scale!r}")

    def pick(self, random: np.random.Generator) -> float:
        """Return a random value."""
        if self.scale == "integer":
            return int(random.integers(int(self.low), int(self.high), endpoint=True))
        if self.scale == "log":
            return float(np.exp(random.uniform(np.log(self.low), np.log(self.high))))
        return float(random.uniform(self.low, self.high))


@dataclass(frozen=True)
class TrainConfig:
    """Training settings, see `configs/train.yaml`."""

    search_settings: int
    search_seed: int
    seeds: Sequence[int]
    max_iter: int
    threads: int
    # For each model, the range or the list of values of each setting.
    spaces: Mapping[str, Mapping[str, Range | list[Any]]]

    @classmethod
    def from_yaml(cls, path: Path) -> "TrainConfig":
        """Load settings. A missing key raises KeyError."""
        values = yaml.safe_load(path.read_text())
        return cls(
            search_settings=values["search"]["settings"],
            search_seed=values["search"]["seed"],
            seeds=values["seeds"],
            max_iter=values["max_iter"],
            threads=values["threads"],
            spaces={
                model: {
                    name: Range(**space) if isinstance(space, dict) else space
                    for name, space in values[key].items()
                }
                for model, key in [
                    (LOGISTIC_REGRESSION, "logistic_regression"),
                    (XGBOOST, "xgboost"),
                ]
            },
        )


@dataclass(frozen=True)
class Try:
    """One trained model and its scores on the validation period."""

    model: str
    settings: Settings
    with_hour: bool
    seed: int
    evaluation: Evaluation
    pipeline: Any = field(default=None, repr=False, compare=False)

    @property
    def primary(self) -> float:
        """Return the primary metric."""
        return self.evaluation.recall_at_min_precision


def model_input(runs: pd.DataFrame) -> pd.DataFrame:
    """Return only the columns a model may see. Yes, no and unknown become 1, 0 and NaN."""
    return runs[[*NUMBERS, EVENT, HOUR]].astype(dict.fromkeys(NUMBERS, float))


def logistic_regression_input(*, with_hour: bool) -> ColumnTransformer:
    """Return the preparation for logistic regression, to be fitted on the training period.

    Missing values become the median, with an extra column that says the value was missing. Counts
    are on a log scale, because a few commits are thousands of times larger than most.
    """
    # The size of the penalty on a weight depends on the scale of its column, so all get the same.
    numbers = make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler())
    counts = make_pipeline(
        FunctionTransformer(np.log1p, feature_names_out="one-to-one"),
        SimpleImputer(strategy="median", add_indicator=True),
        StandardScaler(),
    )
    # Failures don't rise or fall steadily with the hour, so each hour gets its own weight.
    categories = [EVENT, HOUR] if with_hour else [EVENT]
    return ColumnTransformer(
        [
            ("numbers", numbers, YES_NO + RATES),
            ("counts", counts, COUNTS),
            ("categories", _one_column_per_value(), categories),
        ]
    )


def xgboost_input(*, with_hour: bool) -> ColumnTransformer:
    """Return the preparation for XGBoost. It handles missing values and large numbers itself."""
    numbers = [*NUMBERS, HOUR] if with_hour else NUMBERS
    return ColumnTransformer(
        [
            ("numbers", "passthrough", numbers),
            ("categories", _one_column_per_value(), [EVENT]),
        ]
    )


def _one_column_per_value() -> OneHotEncoder:
    # A value that was not in the training period gets 0 in every column.
    return OneHotEncoder(handle_unknown="ignore", sparse_output=False)


def pick_settings(config: TrainConfig, model: str) -> list[Settings]:
    """Return the random settings to try for a model. The same config gives the same settings."""
    random = np.random.default_rng(config.search_seed)
    return [
        {
            name: space.pick(random)
            if isinstance(space, Range)
            else space[int(random.integers(len(space)))]
            for name, space in config.spaces[model].items()
        }
        for _ in range(config.search_settings)
    ]


def train(
    model: str,
    settings: Settings,
    seed: int,
    runs: pd.DataFrame,
    config: TrainConfig,
    *,
    with_hour: bool,
) -> Pipeline:
    """Train a model on runs with `failed`. Returns the preparation and the model as one object."""
    settings = dict(settings)
    balanced = settings.pop("class_weight") == "balanced"
    failed = runs["failed"].to_numpy()
    if model == LOGISTIC_REGRESSION:
        pipeline = make_pipeline(
            logistic_regression_input(with_hour=with_hour),
            LogisticRegression(
                **settings,
                class_weight="balanced" if balanced else None,
                max_iter=config.max_iter,
                random_state=seed,
            ),
        )
    else:
        # The same idea as "balanced": all failures together weigh as much as all passes.
        weight = (~failed).sum() / failed.sum() if balanced else 1.0
        pipeline = make_pipeline(
            xgboost_input(with_hour=with_hour),
            XGBClassifier(
                **settings,
                scale_pos_weight=float(weight),
                random_state=seed,
                n_jobs=config.threads,
            ),
        )
    return pipeline.fit(model_input(runs), failed)


def score(pipeline: Pipeline, runs: pd.DataFrame, min_precision: float) -> Evaluation:
    """Evaluate a trained model on runs with `failed`."""
    return evaluate(
        runs["failed"].to_numpy(),
        pipeline.predict_proba(model_input(runs))[:, 1],
        previous_result(runs),
        min_precision,
    )


class Trainer:
    """Trains on one period, evaluates on another and saves every try in MLflow."""

    def __init__(
        self,
        training: pd.DataFrame,
        validation: pd.DataFrame,
        config: TrainConfig,
        min_precision: float,
        tracking: TrackingConfig,
    ) -> None:
        self.training = training
        self.validation = validation
        self.config = config
        self.min_precision = min_precision
        self.tracking = tracking

    def run(
        self,
        name: str,
        model: str,
        settings: Settings,
        seed: int,
        *,
        with_hour: bool = False,
        save: bool = False,
    ) -> Try:
        """Train and evaluate one model. `save` also stores the model itself."""
        params = {
            "model": model,
            "period": VALIDATION,
            "min_precision": self.min_precision,
            "with_hour": with_hour,
            **settings,
        }
        with start_run(name, params, seed, self.tracking):
            pipeline = train(
                model,
                settings,
                seed,
                self.training,
                self.config,
                with_hour=with_hour,
            )
            result = score(pipeline, self.validation, self.min_precision)
            mlflow.log_metrics(_metrics(result))
            # Far better on training than on validation means that the model memorized runs.
            on_training = score(pipeline, self.training, self.min_precision)
            mlflow.log_metric(
                "training_recall_at_min_precision", on_training.recall_at_min_precision
            )
            if save:
                mlflow.sklearn.log_model(
                    pipeline,
                    name="model",
                    serialization_format="skops",
                    skops_trusted_types=TRUSTED_TYPES,
                )
        return Try(model, settings, with_hour, seed, result, pipeline)

    def search(self, model: str) -> list[Try]:
        """Try every random setting of a model with the first seed."""
        return [
            self.run(f"{model}-search-{number}", model, settings, self.config.seeds[0])
            for number, settings in enumerate(pick_settings(self.config, model), start=1)
        ]

    def repeat(self, winner: Try, *, with_hour: bool) -> list[Try]:
        """Train the best setting once per seed. Logistic regression has no random step."""
        seeds = self.config.seeds if winner.model == XGBOOST else self.config.seeds[:1]
        hour = "hour" if with_hour else "no-hour"
        return [
            self.run(
                f"{winner.model}-{hour}-seed-{seed}",
                winner.model,
                winner.settings,
                seed,
                with_hour=with_hour,
            )
            for seed in seeds
        ]


def best(tries: Sequence[Try]) -> Try:
    """Return the try with the highest primary metric. PR-AUC breaks ties."""
    return max(tries, key=lambda t: (t.primary, t.evaluation.pr_auc))


def average(tries: Sequence[Try]) -> float:
    """Return the average primary metric."""
    return sum(t.primary for t in tries) / len(tries)


def spread(tries: Sequence[Try]) -> float:
    """Return the distance between the highest and the lowest primary metric."""
    return max(t.primary for t in tries) - min(t.primary for t in tries)


def clearly_better(new: Sequence[Try], simple: Sequence[Try], luck: float) -> bool:
    """Return whether `new` beats the simpler choice by more than seeds alone can explain."""
    return average(new) - average(simple) > luck


Groups = Mapping[tuple[str, bool], Sequence[Try]]


def finalists(groups: Groups) -> dict[str, Sequence[Try]]:
    """Return the tries of each model with the hour, if it clearly helps, or without it."""
    luck = spread(groups[XGBOOST, False])
    return {
        model: groups[model, clearly_better(groups[model, True], groups[model, False], luck)]
        for model in (LOGISTIC_REGRESSION, XGBOOST)
    }


def choose(groups: Groups) -> Try:
    """Return the model to keep, from the tries per model and with or without the hour.

    The simpler choice wins unless the other is clearly better: no hour before hour, and logistic
    regression before XGBoost. Of the seeds, the first one is kept and not the best one.
    """
    simple, strong = finalists(groups).values()
    luck = spread(groups[XGBOOST, False])
    return (strong if clearly_better(strong, simple, luck) else simple)[0]


def summary(groups: Groups, kept: Try, config: TrainConfig, validation: pd.DataFrame) -> Settings:
    """Return the results on the validation period, for the report."""
    baseline = judge_warnings(validation["failed"].to_numpy(), previous_result(validation))
    return {
        "period": VALIDATION,
        "search_settings_per_model": config.search_settings,
        "luck": spread(groups[XGBOOST, False]),
        "previous_result": asdict(baseline),
        "models": [
            {
                "model": model,
                "with_hour": with_hour,
                "settings": group[0].settings,
                "seeds": [t.seed for t in group],
                "recall_at_min_precision": {
                    "average": average(group),
                    "lowest": min(t.primary for t in group),
                    "highest": max(t.primary for t in group),
                },
                "average_pr_auc": sum(t.evaluation.pr_auc for t in group) / len(group),
                "average_recall_at_baseline_precision": sum(
                    t.evaluation.recall_at_baseline_precision for t in group
                )
                / len(group),
            }
            for (model, with_hour), group in groups.items()
        ],
        "kept": {
            "model": kept.model,
            "settings": kept.settings,
            "with_hour": kept.with_hour,
            "seed": kept.seed,
            **asdict(kept.evaluation),
        },
    }


def _metrics(result: Evaluation) -> dict[str, float]:
    # A threshold of None means that no threshold is precise enough. MLflow can't store None.
    return {name: float(value) for name, value in asdict(result).items() if value is not None}


def main() -> None:
    """Search both models, repeat the best settings, and save the model that is kept."""
    config = TrainConfig.from_yaml(Path("configs/train.yaml"))
    validation = load_period(VALIDATION)
    trainer = Trainer(
        load_period(TRAINING),
        validation,
        config,
        EvaluationConfig.from_yaml(Path("configs/evaluation.yaml")).min_precision,
        TrackingConfig.from_yaml(Path("configs/tracking.yaml")),
    )
    groups = {}
    for model in (LOGISTIC_REGRESSION, XGBOOST):
        winner = best(trainer.search(model))
        for with_hour in (False, True):
            groups[model, with_hour] = trainer.repeat(winner, with_hour=with_hour)
    kept = choose(groups)
    trainer.run(
        f"{kept.model}-kept",
        kept.model,
        kept.settings,
        kept.seed,
        with_hour=kept.with_hour,
        save=True,
    )

    scores = validation[["repo", "run_id", "failed"]].assign(
        previous_failed=previous_result(validation),
        **{
            model: group[0].pipeline.predict_proba(model_input(validation))[:, 1]
            for model, group in finalists(groups).items()
        },
    )
    scores.to_parquet(SCORES_PATH, index=False)
    REPORT_PATH.parent.mkdir(exist_ok=True)
    report = summary(groups, kept, config, validation)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
