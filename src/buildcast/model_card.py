"""Writes the model card from the MLflow run of a final evaluation.

`python -m buildcast.model_card RUN_ID` fills `docs/model-card.template.md`. Every number comes from
MLflow. A missing value is an error, so the card never has a gap.
"""

import argparse
import json
from collections.abc import Mapping
from pathlib import Path
from string import Template
from typing import Any

import mlflow
from mlflow.entities import Run

from buildcast.split import TEST
from buildcast.tracking import TrackingConfig, check_server

TEMPLATE_PATH = Path("docs/model-card.template.md")
CARD_PATH = Path("docs/model-card.md")

_MODEL_NAMES = {"xgboost": "XGBoost", "logistic-regression": "Logistic regression"}


def model_card(template: str, report: Mapping[str, Any], evaluation: Run, training: Run) -> str:
    """Return the card for a final evaluation.

    `report` is the file that the run `evaluation` saved. The run `training` saved the model.
    Raises KeyError or TypeError if a value is missing, and ValueError if a run can't be reproduced.
    """
    for run in (evaluation, training):
        if run.data.tags["git_dirty"] != "false":
            raise ValueError(f"run {run.info.run_id} had uncommitted changes")
    result = report[report["period"]]
    learned = report["training"]
    used, compared = result["model_at_warning_threshold"], result["model_at_comparison_threshold"]
    previous, former = result["previous_result"], report["former_repositories"]
    ranges = {
        f"{name}_{end}": _percent(value)
        for name in ("recall", "precision")
        for end, value in zip(("low", "high"), result["ranges"][name], strict=True)
    }
    low, high = result["ranges"]["recall_difference"]
    history = {
        row["group"]: _percent(row["warning_recall"]) for row in result["by_previous_result"]
    }
    flaky = {row["likely_flaky"]: _percent(row["warning_recall"]) for row in result["by_flaky"]}
    repositories = result["by_repository"]
    worse_in_both = [row["group"] for row in repositories if _worse_in_both(row)]
    tags, params = evaluation.data.tags, evaluation.data.params
    return Template(template).substitute(
        ranges,
        model_type=_MODEL_NAMES[training.data.params["model"]],
        model_id=report["model_id"],
        model_run=training.info.run_id,
        model_sha=training.data.tags["git_sha"][:7],
        seed=training.data.params["seed"],
        run_id=evaluation.info.run_id,
        sha=tags["git_sha"][:7],
        labels_md5=tags["dvc_md5.labels"][:8],
        features_md5=tags["dvc_md5.features"][:8],
        split_md5=tags["dvc_md5.split"][:8],
        period=report["period"],
        days=result["days"],
        threshold=f"{float(params['warning_threshold']):.3f}",
        comparison_threshold=f"{float(params['comparison_threshold']):.3f}",
        range=f"{float(params['range']):.0%}",
        min_failures=params["min_failures"],
        training_start=learned["start"],
        training_end=learned["end"],
        training_repositories=learned["repositories"],
        training_runs=f"{learned['runs']:,}",
        training_failures=f"{learned['failures']:,}",
        training_failure_rate=_percent(learned["failures"] / learned["runs"]),
        runs=f"{used['runs']:,}",
        failures=f"{used['failures']:,}",
        failure_rate=_percent(used["failures"] / used["runs"]),
        previous_recall=_percent(previous["recall"]),
        previous_precision=_percent(previous["precision"]),
        recall=_percent(used["recall"]),
        precision=_percent(used["precision"]),
        missed=_percent(1 - used["recall"]),
        wrong_warnings=_percent(1 - used["precision"]),
        comparison_recall=_percent(compared["recall"]),
        comparison_precision=_percent(compared["precision"]),
        pr_auc=f"{result['pr_auc']:.3f}",
        difference=_points(compared["recall"] - previous["recall"]),
        difference_low=_points(low),
        difference_high=_points(high),
        passes="passes" if result["passes"] else "does not pass",
        repositories=_repository_table(repositories),
        repository_count=len(repositories),
        worse_in_both=len(worse_in_both),
        worse_names=", ".join(worse_in_both) or "none",
        worse=sum(
            row["comparison_recall"] < row["previous_recall"]
            for row in repositories
            if row["failures"]
        ),
        former_count=len(former["by_repository"]),
        former_recall=_percent(former["model_at_warning_threshold"]["recall"]),
        former_precision=_percent(former["model_at_warning_threshold"]["precision"]),
        known_recall=history["known"],
        unknown_recall=history["unknown"],
        flaky_recall=flaky[True],
        not_flaky_recall=flaky[False],
    )


def _worse_in_both(row: Mapping[str, Any]) -> bool:
    """Return whether the previous result has a higher recall and a higher precision."""
    pairs = [
        (row["warning_recall"], row["previous_recall"]),
        (row["warning_precision"], row["previous_precision"]),
    ]
    return all(
        model is not None and previous is not None and model < previous for model, previous in pairs
    )


def _repository_table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| Repository | Runs | Failed | Recall | Precision | Previous result: recall | precision |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        # A repository without warnings has no precision, and one without failures no recall.
        shares = [
            "none" if row[name] is None else _percent(row[name])
            for name in ("warning_recall", "warning_precision", "previous_recall")
        ]
        previous_precision = row["previous_precision"]
        shares.append("none" if previous_precision is None else _percent(previous_precision))
        few = " (few)" if row["too_few_failures"] else ""
        cells = [row["group"], f"{row['runs']:,}", f"{row['failures']}{few}", *shares]
        lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines)


def _percent(share: float) -> str:
    return f"{share:.1%}"


def _points(share: float) -> str:
    return f"{share * 100:.1f}"


def main() -> None:
    """Write the card, or print a draft."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="MLflow run of a final evaluation")
    parser.add_argument("--draft", action="store_true", help="print the card, for any period")
    arguments = parser.parse_args()

    tracking = TrackingConfig.from_yaml(Path("configs/tracking.yaml"))
    check_server(tracking)
    mlflow.set_tracking_uri(tracking.tracking_uri)
    client = mlflow.MlflowClient()
    evaluation = client.get_run(arguments.run_id)
    period = evaluation.data.params["period"]
    if period != TEST and not arguments.draft:
        raise ValueError(f"the {period} period was used to choose the model, use --draft")
    artifacts = evaluation.info.artifact_uri
    report = json.loads(mlflow.artifacts.load_text(f"{artifacts}/final_evaluation_{period}.json"))
    model_run = client.get_logged_model(report["model_id"]).source_run_id
    if model_run is None:
        raise ValueError(f"no training run is known for model {report['model_id']}")
    training = client.get_run(model_run)
    card = model_card(TEMPLATE_PATH.read_text(), report, evaluation, training)
    if arguments.draft:
        print(card)
    else:
        CARD_PATH.write_text(card)


if __name__ == "__main__":
    main()
