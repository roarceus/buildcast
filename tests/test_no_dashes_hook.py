"""The no-dashes pre-commit hook rejects commits that contain em or en dashes."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
# Built from code points so this file itself passes the hook.
EM_DASH = "\u2014"
EN_DASH = "\u2013"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throwaway git repo with this project's pre-commit config and the hook installed."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "test")
    shutil.copy(REPO_ROOT / ".pre-commit-config.yaml", tmp_path)
    pre_commit = shutil.which("pre-commit")
    assert pre_commit, "pre-commit must be installed in the dev environment"
    subprocess.run([pre_commit, "install"], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


def _commit_text(repo: Path, text: str) -> subprocess.CompletedProcess[str]:
    (repo / "note.md").write_text(text, encoding="utf-8")
    _git(repo, "add", "note.md", ".pre-commit-config.yaml")
    return _git(repo, "commit", "-m", "test")


@pytest.mark.parametrize("dash", [EM_DASH, EN_DASH])
def test_commit_with_dash_is_rejected(repo: Path, dash: str) -> None:
    result = _commit_text(repo, f"pages 2{dash}3\n")
    output = result.stdout + result.stderr
    assert result.returncode != 0
    # The hook must report the offending line, not fail for some other reason.
    assert "note.md:1:" in output, output


def test_commit_without_dash_is_accepted(repo: Path) -> None:
    result = _commit_text(repo, "pages 2 to 3, plain hyphen-ok\n")
    assert result.returncode == 0, result.stdout + result.stderr
