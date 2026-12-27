"""Settings for ingestion and the list of repositories to ingest."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml


@dataclass(frozen=True)
class IngestionConfig:
    """Ingestion settings, see `configs/ingestion.yaml`."""

    data_dir: Path
    backfill_start: date
    lookback_days: int
    parallel_repositories: int
    max_run_days: int
    finish_time_batch: int

    @classmethod
    def from_yaml(cls, path: Path) -> "IngestionConfig":
        """Load settings. A missing or unknown key raises TypeError."""
        values = yaml.safe_load(path.read_text())
        return cls(**{**values, "data_dir": Path(values["data_dir"])})


@dataclass(frozen=True)
class Repository:
    """One repository to ingest and the workflow files to read runs from."""

    name: str
    language: str
    ci_workflows: tuple[str, ...]


def load_repositories(path: Path) -> list[Repository]:
    """Load the repositories in `configs/repos.yaml`."""
    entries = yaml.safe_load(path.read_text())["repositories"]
    return [Repository(**{**e, "ci_workflows": tuple(e["ci_workflows"])}) for e in entries]
