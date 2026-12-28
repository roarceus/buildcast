# 0011: CI and Python toolchain: GitHub Actions and uv

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Every pull request must pass the same checks as local development (lint, types, tests,
writing rules) before it can merge to `main`. Training, CI and the serving image must install
identical package versions, because a different version of numpy or scikit-learn can change
model results without any error. The repository is on GitHub.

## Options considered
1. **CI system**
   - **GitHub Actions** (pick): built into the repository; free standard runners for public
     repositories; its checks plug into the `protect-main` ruleset as a required status check;
     also used later for retraining dispatch (3.4) and image builds (4.3).
   - **Jenkins**: flexible, but a server and plugins for me to run and secure.
   - **GitLab CI**: strong, but the code would have to move to GitLab or be mirrored.
2. **Pinning third-party actions**
   - **Full commit SHA with the version as a comment** (pick): a SHA can't be moved. Tags
     can be repointed, as in the 2025 tj-actions/changed-files incident, where existing tags
     were pointed at code that leaked secrets from CI logs.
   - **Exact tag** (`@v10.4.2`) or **major tag** (`@v10`): readable and easier to update, but
     whoever controls the tag controls what runs.
3. **Python environment and lockfile**
   - **uv** (pick): installs Python itself, resolves quickly and writes one lockfile
     (`uv.lock`) used locally, in CI (`uv sync --locked`, which fails on a stale lock) and in
     the image; the uv version is pinned with `required-version` in `pyproject.toml`.
   - **Poetry**: lockfile and dependency groups, but slower resolution and no Python version
     management.
   - **pip with pip-tools**: lock files through `pip-compile`, but a separate tool is needed
     for virtual environments and for Python versions.

## Decision
GitHub Actions for CI, running `make check` in one job named `ci`, with actions pinned by
commit SHA. uv for Python versions, dependencies and the lockfile.

## Consequences
- Easier: one command (`make check`) means the same thing locally and in CI; a stale lockfile
  fails CI; the uv cache is keyed on `uv.lock`.
- Harder: the runner image (OS packages, system Python patch version) still changes without a
  commit.
- Revisit if: builds need GPUs or long-running jobs (self-hosted runners).

## Dependency updates
Dependabot (`.github/dependabot.yml`) opens at most two pull requests in a normal month: one for
GitHub Actions and one for Python packages. New releases wait 7 days. Security updates come
separately and don't wait. I merge every update myself.

- **Renovate** has more options, but it is a third-party app with write access to the repository, or
  another job to run. I would switch if Dependabot can't express a rule I need.
- **Updating by hand** needs no setup, but it is easy to forget and gives no security alerts.

Dependabot brings its own uv, which can be older than mine (0.13.7 on 2026-12-27).
`required-version` in `pyproject.toml` has to include it, or every Python update fails
([dependabot-core#13199](https://github.com/dependabot/dependabot-core/issues/13199)).

Passing tests don't prove that a model still predicts as well as before. Updates of libraries that
train or run the model also need a comparison of its scores on the same data.
