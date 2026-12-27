# 0016: Data quality checks: strict rules, and one labeled table

- Status: accepted
- Date: 2026-12-26
- Issue: #12

## Context
Raw data comes from the GitHub API, which can return nulls, duplicates or new values (0003). Bad
rows don't make training fail. They make the model slightly worse, and nobody can tell why.

Raw data also contains eight repositories that are no longer in `configs/repos.yaml` (0012), and labels
(0015) exist only as a function so far. Later steps need one table with the right repositories.

I checked possible rules against the real data first. An obvious one was wrong: 13,526 of 371,350 jobs
end before they start. All of them were skipped or cancelled.

## Options considered
**How strict**
1. **Every rule stops the pipeline at the first bad row**
   - Pros: simple; no limit to choose; nothing gets through.
   - Cons: one wrong clock at GitHub blocks the pipeline until somebody looks at it.
2. **Strict on structure, with a small allowed share of rows with odd times**
   - Pros: harmless quirks don't block.
   - Cons: a limit to choose and defend; more code.
3. **Warnings only**
   - Pros: never blocks.
   - Cons: warnings get ignored, so bad data reaches the model.

**Where the repository list is applied**
1. **Once, when labels are written**: later steps read the labeled table and can't get it wrong.
2. **In every step that reads raw data**: no new table, but each step has to remember it.

## Decision
Every rule stops the pipeline. All 23 repositories pass today without an allowance. In the full raw
data, one of 131,697 rows breaks a time rule, and it belongs to a repository that left the list.

The pipeline is `ingest`, `label`, `validate`:
- `label` writes one row per run to `data/processed/labels.parquet`, for the repositories in
  `configs/repos.yaml` only.
- `validate` checks runs, jobs, commits and labels of those repositories. If it passes, it writes a
  report with row counts. Later stages depend on that report, so they don't run after a failure.
- An error names the table, the check and the failing rows.

| Table | Rules |
|---|---|
| All | expected columns and types; no nulls except in columns that allow them; no duplicate keys; at least one run for every repository |
| Runs | known status, conclusion and event; workflow listed for that repository; created after the backfill start and not in the future; attempts and job counts within limits; a conclusion only if completed; not updated before it started; no missing attempts |
| Jobs | known conclusion; a job that passed or failed does not end before it starts |
| Commits | valid hash; no negative line counts; details present if the commit is available |
| Labels | one row per run; either a label or a reason, never both; likely flaky only if failed |
| Between tables | every run has a commit row; the job count of a run matches its saved jobs |

Limits are in `configs/validation.yaml`.

## Consequences
- Easier: a new GitHub value, a duplicate or a missing file is found on the day it arrives. Training
  reads one table with the right repositories.
- Harder: a new event type or an odd timestamp stops the pipeline until I decide what to do. Bad rows
  are never repaired or dropped automatically.
- The checks find wrong data, not unusual data. A sudden change in the failure rate is drift (6.3).
- 52 commits of the 23 repositories have exactly 3,000 files, which looks like a limit of the API. They
  pass, but features that count files (2.1) have to treat 3,000 as "3,000 or more".
- Revisit if: odd timestamps stop the pipeline more than once. Then a small allowed share is worth it.
