"""Tests for the model card."""

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from buildcast.model_card import TEMPLATE_PATH, model_card

# The committed report of the trial run on the validation period.
REPORT = json.loads(Path("reports/final_evaluation_validation.json").read_text())
TEMPLATE = TEMPLATE_PATH.read_text()


def run(run_id: str, sha: str, *, dirty: str = "false", **params: str) -> Any:
    """Return the parts of an MLflow run that the card reads."""
    tags = {"git_sha": sha, "git_dirty": dirty}
    tags |= {f"dvc_md5.{name}": f"{name}-hash" for name in ("labels", "features", "split")}
    return SimpleNamespace(
        info=SimpleNamespace(run_id=run_id), data=SimpleNamespace(tags=tags, params=params)
    )


EVALUATION = run(
    "eval-run",
    "abcdef123",
    warning_threshold="0.3636",
    comparison_threshold="0.2682",
    range="0.95",
    min_failures="30",
)
TRAINING = run("train-run", "123456abc", model="xgboost", seed="0")


def test_card_names_model_runs_commits_and_data() -> None:
    card = model_card(TEMPLATE, REPORT, EVALUATION, TRAINING)
    for text in (REPORT["model_id"], "eval-run", "train-run", "abcdef1", "123456a", "features"):
        assert text in card
    assert "$" not in card


def test_numbers_come_from_the_report() -> None:
    report = copy.deepcopy(REPORT)
    report["validation"]["model_at_warning_threshold"] |= {"recall": 0.1234, "precision": 0.5678}
    report["validation"]["passes"] = False
    card = model_card(TEMPLATE, report, EVALUATION, TRAINING)
    assert "**12.3%**" in card
    assert "**56.8%**" in card
    assert "87.7% of the\n  failures got no warning" in card
    assert "**does not pass**" in card


def test_template_has_no_results_of_its_own() -> None:
    # 40% explains what a probability is, and always pass finds nothing by definition. Every other
    # share has to be filled in.
    assert re.findall(r"[\d.]+%", TEMPLATE) == ["40%", "0%"]


@pytest.mark.parametrize("name", ["recall", "precision"])
def test_missing_result_stops_the_card(name: str) -> None:
    report = copy.deepcopy(REPORT)
    report["validation"]["model_at_warning_threshold"][name] = None
    with pytest.raises(TypeError):
        model_card(TEMPLATE, report, EVALUATION, TRAINING)


def test_missing_training_facts_stop_the_card() -> None:
    report = {name: value for name, value in REPORT.items() if name != "training"}
    with pytest.raises(KeyError):
        model_card(TEMPLATE, report, EVALUATION, TRAINING)


def test_gap_without_a_value_stops_the_card() -> None:
    with pytest.raises(KeyError):
        model_card(TEMPLATE + "$not_known", REPORT, EVALUATION, TRAINING)


def test_run_with_uncommitted_changes_gets_no_card() -> None:
    dirty = run("train-run", "123456abc", dirty="true", model="xgboost", seed="0")
    with pytest.raises(ValueError, match="uncommitted changes"):
        model_card(TEMPLATE, REPORT, EVALUATION, dirty)


def test_repository_without_warnings_or_failures_has_no_share() -> None:
    report = copy.deepcopy(REPORT)
    row = report["validation"]["by_repository"][0]
    row |= {"warning_recall": None, "warning_precision": None, "failures": 0}
    line = next(
        line
        for line in model_card(TEMPLATE, report, EVALUATION, TRAINING).splitlines()
        if line.startswith(f"| {row['group']} |")
    )
    assert "| none | none |" in line


def test_repositories_where_the_previous_result_is_better_are_named() -> None:
    report = copy.deepcopy(REPORT)
    better = {"warning_recall": 0.5, "previous_recall": 0.4}
    better |= {"warning_precision": 0.5, "previous_precision": 0.4}
    for row in report["validation"]["by_repository"]:
        row |= better
    first, second = report["validation"]["by_repository"][:2]
    first |= {"warning_recall": 0.3, "warning_precision": 0.3}
    second |= {"warning_recall": 0.3}
    card = model_card(TEMPLATE, report, EVALUATION, TRAINING)
    assert f"In 1 of {len(report['validation']['by_repository'])} repositories" in card
    assert f"better in both numbers:\n{first['group']}.\n" in card
