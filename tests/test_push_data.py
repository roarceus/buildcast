"""Tests for the pre-push hook, with real git and DVC repositories."""

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from buildcast.push_data import push_data

DVC_YAML = """
stages:
  make:
    cmd: mkdir -p data && cp input data/file
    deps: [input]
    outs: [data]
"""


def run(*command: str) -> None:
    subprocess.run(command, check=True, capture_output=True)


def new_version(content: str) -> None:
    Path("input").write_text(content)
    run("dvc", "repro")


def commit() -> None:
    run("git", "add", "-A")
    run("git", "commit", "-qm", "data")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A repository with one committed data version that was never pushed."""
    repo = tmp_path_factory.mktemp("template") / "repo"
    repo.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(repo)
        run("git", "init", "-q")
        run("git", "config", "user.name", "test")
        run("git", "config", "user.email", "test@example.com")
        run("dvc", "init", "-q")
        run("dvc", "config", "core.analytics", "false")
        run("dvc", "remote", "add", "-q", "-d", "local", "../remote")
        Path("dvc.yaml").write_text(DVC_YAML)
        new_version("one")
        commit()
        yield repo


@pytest.fixture
def remote(template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Work in a copy of the repository. Returns the path of its DVC remote."""
    shutil.copytree(template, tmp_path / "repo")
    monkeypatch.chdir(tmp_path / "repo")
    return tmp_path / "remote"


def test_data_of_the_commit_is_pushed(remote: Path) -> None:
    push_data("HEAD")
    shutil.rmtree(".dvc/cache")
    shutil.rmtree("data")
    run("dvc", "pull")
    assert Path("data/file").read_text() == "one"


def test_stops_if_the_data_is_nowhere(remote: Path) -> None:
    shutil.rmtree(".dvc/cache")
    shutil.rmtree("data")
    with pytest.raises(SystemExit, match="Not in the DVC remote and not in the local cache: data"):
        push_data("HEAD")


def test_stops_if_the_remote_cannot_be_written(remote: Path) -> None:
    remote.write_text("a file, not a folder")
    with pytest.raises(SystemExit, match="dvc push failed"):
        push_data("HEAD")


def test_stops_if_the_working_copy_has_another_version(remote: Path) -> None:
    new_version("two")
    with pytest.raises(SystemExit, match=r"dvc\.lock in the working copy differs"):
        push_data("HEAD")
    assert not remote.exists()
