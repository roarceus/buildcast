# 0012: Repository selection: measured criteria across languages

- Status: accepted
- Date: 2026-12-23
- Issue: #7

## Context
Every later result depends on which repositories the training data comes from. The set needs
enough failed runs to learn from, enough variety that the model is not fitted to one project's
habits, and a backfill that fits the GitHub API limit of 5,000 requests per hour.

Two facts about the API shaped the rules:
- Run history is short. In four repositories probed on 2026-12-23, no runs were listed for
  sampled weeks from January to early March 2026, and runs were present from the week of
  April 6. I use 2026-04-09 as the start of the measurement window. I don't know the cause, or
  whether the cutoff moves forward over time.
- Filtered queries report at most 2,500 as the total count, so counts here are sums over
  monthly windows wherever a single query would reach that cap.

## Options considered
1. **Most popular repositories**
   - Pros: quick to choose, well-known names.
   - Cons: skewed to very large projects; the backfill would take weeks; popularity says
     nothing about how many failures there are to learn from.
2. **Measured criteria, spread across languages and sizes**
   - Pros: enough failures in every repository by rule; variety; each choice can be checked
     against numbers.
   - Cons: more work; the sample covers only active open source projects.
3. **Random public repositories**
   - Pros: least selection bias; results would carry over to GitHub repositories in general.
   - Cons: I expect most to have few runs or failures (not measured), so many would have to be
     scanned to find a few useful ones.

## Decision
Option 2, with 30 repositories in `configs/repos.yaml`. The thresholds were fixed before
measuring candidates.

Each repository must:
- be public, not archived, not a fork, and licensed under MIT, Apache-2.0 or BSD
- have main CI runs in every month of the window
- have at least 200 failed main CI runs. With the newest 20% as a test set that leaves about
  40 failures, enough for a rough per-repository recall (about plus or minus 15 points)
- have a failure share of 2% to 30%, where share = failed / (failed + succeeded)
- have at most 10,000 main CI runs, so that no repository dominates

The set must have at least 5 languages with none above 30% of repositories, at most 2
repositories per organization, at least a third with under 5,000 runs, and an estimated
backfill of at most 72 hours.

**Main CI** means the workflows that run the repository's main test suite on pull requests,
pushes or merge queues. Separate lint, docs, release and bot workflows are left out. Runs are
never sampled at random, because features such as the previous result on a branch need every run
in order.

The candidate pool was my own list of well-known projects in each language, not a systematic
search of GitHub. 32 candidates passed. The last two places went to the languages with the
fewest repositories, then to the candidate with the most failed runs.

## Measurements
Collected 2026-12-23 for runs created from 2026-04-09 to 2026-12-22. Failed and succeeded are
the raw `conclusion` values `failure` and `success`. The label definition comes in 1.4.

| Repository | Language | License | Runs | Failed | Failure share |
|---|---|---|---|---|---|
| `dotnet/BenchmarkDotNet` | C# | MIT | 1,173 | 215 | 25.8% |
| `MudBlazor/MudBlazor` | C# | MIT | 4,123 | 256 | 6.6% |
| `fmtlib/fmt` | C++ | MIT | 2,887 | 232 | 8.1% |
| `elixir-lang/elixir` | Elixir | Apache-2.0 | 2,161 | 514 | 24.0% |
| `cli/cli` | Go | MIT | 2,505 | 230 | 9.2% |
| `gohugoio/hugo` | Go | Apache-2.0 | 1,752 | 429 | 24.9% |
| `helm/helm` | Go | Apache-2.0 | 2,737 | 521 | 20.6% |
| `traefik/traefik` | Go | MIT | 7,145 | 1,461 | 21.3% |
| `spring-projects/spring-boot` | Java | Apache-2.0 | 5,563 | 1,140 | 22.3% |
| `eslint/eslint` | JavaScript | MIT | 2,050 | 248 | 12.1% |
| `mui/material-ui` | JavaScript | MIT | 8,025 | 559 | 7.0% |
| `detekt/detekt` | Kotlin | Apache-2.0 | 2,032 | 376 | 18.5% |
| `composer/composer` | PHP | MIT | 1,583 | 215 | 15.5% |
| `laravel/framework` | PHP | MIT | 7,584 | 1,555 | 20.6% |
| `aio-libs/aiohttp` | Python | Apache-2.0 | 6,842 | 1,124 | 22.3% |
| `psf/black` | Python | MIT | 2,054 | 465 | 27.3% |
| `pydantic/pydantic` | Python | MIT | 2,823 | 795 | 28.5% |
| `pytest-dev/pytest` | Python | MIT | 3,765 | 369 | 12.8% |
| `scikit-learn/scikit-learn` | Python | BSD-3-Clause | 7,341 | 1,462 | 24.6% |
| `puma/puma` | Ruby | BSD-3-Clause | 1,708 | 276 | 20.2% |
| `rubocop/rubocop` | Ruby | MIT | 4,171 | 206 | 6.4% |
| `diesel-rs/diesel` | Rust | Apache-2.0 | 2,106 | 458 | 26.2% |
| `nushell/nushell` | Rust | MIT | 5,880 | 851 | 17.5% |
| `rust-lang/rust-clippy` | Rust | Apache-2.0 | 5,033 | 931 | 19.9% |
| `sharkdp/bat` | Rust | Apache-2.0 | 1,609 | 271 | 18.0% |
| `tauri-apps/tauri` | Rust | Apache-2.0 | 4,999 | 1,025 | 27.5% |
| `tokio-rs/tokio` | Rust | MIT | 2,738 | 626 | 28.1% |
| `scala/scala3` | Scala | Apache-2.0 | 6,411 | 507 | 9.1% |
| `meta/docusaurus` | TypeScript | MIT | 4,841 | 775 | 18.3% |
| `vuejs/core` | TypeScript | MIT | 7,323 | 1,467 | 20.9% |

| Set rule | Limit | Measured |
|---|---|---|
| Repositories | 30 | 30 |
| Languages | at least 5 | 13 |
| Largest language share | 30% | 20% (Rust, 6 of 30) |
| Repositories per organization | 2 | 1 |
| Under 5,000 runs | at least 10 | 20 |
| Estimated backfill | 72 hours | about 48 hours |

In total there are 120,964 runs: 19,559 failed, 88,472 succeeded and 12,933 with another
conclusion or none yet. The failure share is 18.1%.

**Backfill estimate**: 120,964 runs at up to two requests each (jobs and commit) is about
242,000 requests, or 48 hours at 5,000 per hour. Runs that share a commit lower this. Earlier
attempts of rerun runs raise it and are not counted here.

**Candidates that failed a rule**, among those measured in full or close to it:
- Failure share above 30%: `containerd/containerd` (50%), `vitejs/vite` (50%),
  `quarkusio/quarkus` (48%), `prometheus/prometheus` (33%), `sveltejs/svelte` (32%),
  `dotnet/efcore` (31%)
- No runs in some months: `apache/arrow-rs`
- Passed, not needed: `nunit/nunit`, `fluent/fluentd`. These are the first replacements if a
  repository has to be dropped.

Other candidates were dropped earlier on license, on fewer than 200 failures or on more than
10,000 runs.

## Consequences
- Easier: every repository has enough failures for a per-repository breakdown (2.5), and
  ingestion (1.3) has a fixed list of repositories and workflows.
- Harder: the results describe active, well-known, permissively licensed open source projects.
  They may not carry over to small, private or quiet repositories.
- The 200-failure rule favors repositories that fail more often, most of all among the smaller
  ones. The 30% ceiling removes active projects whose CI fails a lot. Predicted probabilities
  may be off for repositories with a different failure rate, so calibration should be checked
  per repository.
- The window is about 8.5 months, which limits the decay backtest (3.6). If old runs disappear
  over time, ingestion should start soon and keep its own snapshots.
- Repository names, workflow files and failure rates change. `rubocop/rubocop` (206 failed runs)
  is the closest to the minimum.
- Revisit if: a repository is renamed, archived or replaces its main workflow, the model does
  badly on repositories outside the set, or the backfill takes far longer than estimated.
