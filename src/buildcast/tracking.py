"""Start MLflow runs that can be traced to their code, data and settings, see ADR 0019."""

import hashlib
import subprocess
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import mlflow
import yaml

from buildcast.features import FEATURES_PATH
from buildcast.labels import LABELS_PATH
from buildcast.split import SPLIT_PATH

DATA_PATHS = (LABELS_PATH, FEATURES_PATH, SPLIT_PATH)


@dataclass(frozen=True)
class TrackingConfig:
    """Tracking settings, see `configs/tracking.yaml`."""

    tracking_uri: str
    experiment: str
    timeout_seconds: float

    @classmethod
    def from_yaml(cls, path: Path) -> "TrackingConfig":
        """Load settings. A missing or unknown key raises TypeError."""
        return cls(**yaml.safe_load(path.read_text()))


@contextmanager
def start_run(
    name: str, params: Mapping[str, Any], seed: int, config: TrackingConfig
) -> Iterator[mlflow.ActiveRun]:
    """Start a run that records parameters, seed, git SHA and data hashes.

    Everything is checked first, so a failed check leaves no run behind. An error inside the `with`
    block marks the run as failed. Must be called from the root of the repository.
    """
    if not params:
        raise ValueError("a run needs parameters")
    if seed is None or "seed" in params:
        raise ValueError("pass the seed as its own argument")
    sha, dirty = git_state()
    tags = {"git_sha": sha, "git_dirty": str(dirty).lower()}
    tags |= {f"dvc_md5.{path.stem}": md5 for path, md5 in data_hashes().items()}
    check_server(config)

    mlflow.set_tracking_uri(config.tracking_uri)
    mlflow.set_experiment(config.experiment)
    with mlflow.start_run(run_name=name, tags=tags) as run:
        mlflow.log_params({**params, "seed": seed})
        yield run


def git_state() -> tuple[str, bool]:
    """Return the current commit, and whether the code differs from it.

    New files that git doesn't know count as a difference, because the commit doesn't have them.
    """
    return _git("rev-parse", "HEAD"), bool(_git("status", "--porcelain"))


def data_hashes() -> dict[Path, str]:
    """Return the hash in `dvc.lock` of each file in `DATA_PATHS`.

    Raises RuntimeError if a file on disk is not that version, because the hash would be wrong.
    """
    stages = yaml.safe_load(Path("dvc.lock").read_text())["stages"]
    locked = {out["path"]: out["md5"] for stage in stages.values() for out in stage["outs"]}
    hashes = {}
    for path in DATA_PATHS:
        md5 = locked.get(str(path))
        if md5 is None:
            raise RuntimeError(f"{path} is not in dvc.lock. Run `uv run dvc repro`.")
        if not path.exists() or _md5(path) != md5:
            raise RuntimeError(
                f"{path} is missing or is not the version in dvc.lock. Run `uv run dvc checkout` "
                "for that version, or `uv run dvc repro` for a new one."
            )
        hashes[path] = md5
    return hashes


def check_server(config: TrackingConfig) -> None:
    """Raise RuntimeError if the server doesn't answer. MLflow itself retries for minutes."""
    try:
        httpx.get(
            f"{config.tracking_uri}/health", timeout=config.timeout_seconds
        ).raise_for_status()
    except httpx.HTTPError as error:
        raise RuntimeError(
            f"no MLflow server at {config.tracking_uri}. Start it with "
            "`docker compose up --detach --wait`."
        ) from error


def _git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], stdout=subprocess.PIPE, text=True, check=True
    ).stdout.strip()


def _md5(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "md5").hexdigest()
