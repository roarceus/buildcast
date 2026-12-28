"""Tests for tracked runs, with a real git repository and MLflow writing to a folder."""

import hashlib
import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx
import mlflow
import pandas as pd
import pytest
import yaml

from buildcast import tracking
from buildcast.evaluation import track_baselines
from buildcast.features import FEATURES_PATH
from buildcast.tracking import DATA_PATHS, TrackingConfig, check_server, start_run

ROOT = Path(__file__).parents[1]
PARAMS = {"C": 1.0}


def git(*arguments: str) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    command = ["git", *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TrackingConfig:
    """A committed project with data that matches dvc.lock. The server check always passes."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    outs = []
    for path in DATA_PATHS:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(path.name)
        outs.append({"path": str(path), "md5": hashlib.md5(path.name.encode()).hexdigest()})
    Path("dvc.lock").write_text(yaml.safe_dump({"stages": {"all": {"outs": outs}}}))
    Path(".gitignore").write_text("data/\n")
    Path("train.py").write_text("")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "first")

    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setattr(tracking, "check_server", lambda config: None)
    return TrackingConfig((tmp_path / "runs").as_uri(), "test", timeout_seconds=1)


def saved_runs(config: TrackingConfig) -> list[mlflow.entities.Run]:
    client = mlflow.MlflowClient(config.tracking_uri)
    experiment = client.get_experiment_by_name(config.experiment)
    return list(client.search_runs([experiment.experiment_id])) if experiment else []


def test_run_records_parameters_seed_code_and_data(config: TrackingConfig) -> None:
    with start_run("model", PARAMS, 42, config):
        mlflow.log_metric("recall", 0.4)
    [run] = saved_runs(config)
    assert run.info.run_name == "model"
    assert run.info.status == "FINISHED"
    assert run.data.params == {"C": "1.0", "seed": "42"}
    assert run.data.metrics == {"recall": 0.4}
    expected = {
        "git_sha": git("rev-parse", "HEAD"),
        "git_dirty": "false",
        "dvc_md5.labels": hashlib.md5(b"labels.parquet").hexdigest(),
        "dvc_md5.features": hashlib.md5(b"features.parquet").hexdigest(),
        "dvc_md5.split": hashlib.md5(b"split.parquet").hexdigest(),
    }
    assert expected.items() <= run.data.tags.items()


@pytest.mark.parametrize("name", ["train.py", "tricks.py"])
def test_changed_or_new_file_marks_the_run(config: TrackingConfig, name: str) -> None:
    Path(name).write_text("changed")
    with start_run("model", PARAMS, 42, config):
        pass
    assert saved_runs(config)[0].data.tags["git_dirty"] == "true"


def remove_from_lock() -> None:
    lock = yaml.safe_load(Path("dvc.lock").read_text())
    outs = lock["stages"]["all"]["outs"]
    lock["stages"]["all"]["outs"] = [out for out in outs if out["path"] != str(FEATURES_PATH)]
    Path("dvc.lock").write_text(yaml.safe_dump(lock))


@pytest.mark.parametrize(
    "break_it",
    [lambda: FEATURES_PATH.write_text("other"), FEATURES_PATH.unlink, remove_from_lock],
    ids=["changed", "missing", "not in dvc.lock"],
)
def test_wrong_data_is_an_error_and_leaves_no_run(
    config: TrackingConfig, break_it: Callable[[], object]
) -> None:
    break_it()
    with pytest.raises(RuntimeError, match=str(FEATURES_PATH)):
        with start_run("model", PARAMS, 42, config):
            pass
    assert saved_runs(config) == []


def test_missing_commit_is_an_error_and_leaves_no_run(config: TrackingConfig) -> None:
    git("update-ref", "-d", "HEAD")
    with pytest.raises(subprocess.CalledProcessError):
        with start_run("model", PARAMS, 42, config):
            pass
    assert saved_runs(config) == []


@pytest.mark.parametrize(("params", "seed"), [({}, 42), (PARAMS, None), (PARAMS | {"seed": 1}, 42)])
def test_missing_parameters_or_seed_are_an_error(
    config: TrackingConfig, params: dict[str, float], seed: int
) -> None:
    with pytest.raises(ValueError):
        with start_run("model", params, seed, config):
            pass
    assert saved_runs(config) == []


def test_crash_during_training_marks_the_run_as_failed(config: TrackingConfig) -> None:
    with pytest.raises(ZeroDivisionError):
        with start_run("model", PARAMS, 42, config):
            raise ZeroDivisionError
    assert saved_runs(config)[0].info.status == "FAILED"


def test_baselines_are_saved(config: TrackingConfig) -> None:
    # 3 warnings, 1 of them right, and 2 failures.
    failed = [True, True, False, False]
    previous = [True, False, True, True]
    runs = pd.DataFrame({"repo": "a/b", "failed": failed, "previous_failed": previous})
    track_baselines(runs, 0.5, config)
    saved = {run.info.run_name: run for run in saved_runs(config)}
    counts = {"runs": 4, "failures": 2, "recall_at_min_precision": 0}
    # Without warnings there is no precision, and 0 would be wrong.
    assert saved["always-pass"].data.metrics == counts | {"warnings": 0, "recall": 0}
    assert saved["previous-result"].data.metrics == counts | {
        "warnings": 3,
        "recall": 0.5,
        "precision": pytest.approx(1 / 3),
    }
    table = mlflow.artifacts.load_text(
        f"{saved['previous-result'].info.artifact_uri}/per_repository.md"
    )
    assert "| a/b | 4 | 2 | 3 | 33.3% | 50.0% |" in table


@pytest.mark.parametrize(
    "answer", [httpx.ConnectError("refused"), httpx.Response(500)], ids=["down", "broken"]
)
def test_server_without_an_answer_is_an_error(
    answer: httpx.Response | Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    def get(url: str, timeout: float) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        answer.request = httpx.Request("GET", url)
        return answer

    monkeypatch.setattr(httpx, "get", get)
    with pytest.raises(RuntimeError, match="docker compose up"):
        check_server(TrackingConfig("http://127.0.0.1:5000", "test", timeout_seconds=1))


def test_server_image_has_the_version_of_the_client() -> None:
    services = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
    assert f":v{mlflow.__version__}-full@" in services["mlflow"]["image"]


def test_config_loads() -> None:
    TrackingConfig.from_yaml(ROOT / "configs/tracking.yaml")
