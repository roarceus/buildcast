"""Tests for the settings in dvc.yaml that protect the raw data."""

from pathlib import Path

import yaml

STAGES = yaml.safe_load((Path(__file__).parents[1] / "dvc.yaml").read_text())["stages"]
STAGE = STAGES["ingest"]


def test_raw_data_is_kept_when_the_ingest_stage_runs() -> None:
    # Without persist, DVC deletes data/raw before a run. GitHub no longer has the oldest runs.
    assert STAGE["outs"] == [{"data/raw": {"persist": True}}]


def test_saved_finish_times_are_kept_when_the_stage_runs() -> None:
    assert STAGES["finish_times"]["outs"] == [{"data/finish_times.parquet": {"persist": True}}]


def test_ingest_stage_always_runs() -> None:
    assert STAGE["always_changed"] is True


def test_training_only_runs_on_data_that_passed_the_checks() -> None:
    assert "data/processed/validation.json" in STAGES["train"]["deps"]


def test_training_does_not_delete_the_committed_results_first() -> None:
    # A deleted file is an uncommitted change, so every try would be marked as dirty in MLflow.
    assert STAGES["train"]["metrics"] == [
        {"reports/training.json": {"cache": False, "persist": True}}
    ]
