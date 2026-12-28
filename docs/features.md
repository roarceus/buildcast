# Features

One row per labeled run, in `data/processed/features.parquet`. The code is
`src/buildcast/features.py`, the rules and the reasons are in
[ADR 0017](decisions/0017-point-in-time-features.md).

"Start" is the start of the attempt that gave the label. "History" is every labeled run of the same
repository that had finished at the start. "Recent" means finished in the 14 days before the start.

| Feature | Definition | Without data | Why it is known at the start |
|---|---|---|---|
| `previous_failed` | Result of the latest started run in history with the same workflow file, source repository and branch | missing | Only finished runs count |
| `branch_failure_rate` | Failed share of recent runs with the same workflow file, source repository and branch | missing | Only finished runs count |
| `branch_runs` | Number of those runs | 0 | Only finished runs count |
| `workflow_failure_rate` | Failed share of recent runs of the same workflow file | missing | Only finished runs count |
| `workflow_runs` | Number of those runs | 0 | Only finished runs count |
| `author_failure_rate` | Failed share of recent runs caused by the same user or bot (`actor_id`) | missing | Only finished runs count |
| `author_runs` | Number of those runs | 0 | Only finished runs count |
| `repository_failure_rate` | Failed share of recent runs of the repository | missing | Only finished runs count |
| `repository_runs` | Number of those runs | 0 | Only finished runs count |
| `files_changed` | Files in the commit. 3,000 means 3,000 or more. | missing | The commit exists before the run |
| `lines_added` | Added lines in the commit | missing | The commit exists before the run |
| `lines_deleted` | Deleted lines in the commit | missing | The commit exists before the run |
| `is_merge` | The commit has more than one parent | missing | The commit exists before the run |
| `touches_tests` | A changed file matches the `tests` patterns in `configs/features.yaml` | missing | The commit exists before the run |
| `touches_docs` | The same for `docs` | missing | The commit exists before the run |
| `touches_ci` | The same for `ci` | missing | The commit exists before the run |
| `touches_dependencies` | The same for `dependencies` | missing | The commit exists before the run |
| `event` | What triggered the run, for example `push` or `pull_request` | always known | Part of the trigger |
| `hour` | Hour of the start in UTC, 0 to 23 | always known | The start itself |

For pull requests, the commit is the last one, not the whole pull request.
