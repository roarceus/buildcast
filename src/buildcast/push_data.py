"""Push the DVC data of the commits that git is about to push. Runs as a pre-push hook."""

import json
import os
import subprocess
import sys


def push_data(commit: str) -> None:
    """Push the data that `dvc.lock` in `commit` points to, or exit if that isn't possible."""
    # DVC reads dvc.lock from the working copy, which can differ from the pushed commit.
    if _run("git", "diff", "--quiet", commit, "--", "dvc.lock").returncode:
        sys.exit(
            "dvc.lock in the working copy differs from the pushed commit, so DVC would push the "
            "data of another version. Check out that commit, or commit dvc.lock first."
        )
    if _run("dvc", "push").returncode:
        sys.exit("dvc push failed, so git push was stopped.")
    # dvc push only warns about data that is neither in the cache nor in the remote.
    status = _run("dvc", "data", "status", "--not-in-remote", "--json", capture=True)
    if status.returncode:
        sys.exit("dvc data status failed, so git push was stopped.")
    if missing := json.loads(status.stdout).get("not_in_remote"):
        sys.exit(f"Not in the DVC remote and not in the local cache: {', '.join(missing)}")


def _run(*command: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, stdout=subprocess.PIPE if capture else None, text=True, check=False
    )


if __name__ == "__main__":
    # Set by pre-commit: the last commit of the push.
    push_data(os.environ["PRE_COMMIT_TO_REF"])
