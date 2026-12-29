"""Training: turns features into numbers for the models. The rules are in ADR 0020."""

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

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
