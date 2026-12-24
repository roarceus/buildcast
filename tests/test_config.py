from datetime import date
from pathlib import Path

from buildcast.config import IngestionConfig, load_repositories

CONFIGS = Path(__file__).parents[1] / "configs"


def test_ingestion_config_loads() -> None:
    config = IngestionConfig.from_yaml(CONFIGS / "ingestion.yaml")

    assert isinstance(config.backfill_start, date)
    assert config.data_dir == Path("data/raw")


def test_repositories_load_and_are_unique() -> None:
    repositories = load_repositories(CONFIGS / "repos.yaml")

    names = [repository.name for repository in repositories]
    assert len(names) == len(set(names))
    assert 20 <= len(names) <= 50
    assert all(repository.ci_workflows for repository in repositories)
