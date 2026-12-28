# 0017: Features: what is known when a run starts

- Status: accepted
- Date: 2026-12-27
- Issue: #27

## Context
The model predicts at the moment a run starts, so a feature may only use what was known then. The
training data is built much later, when every result is known, so this is easy to get wrong without
an error. The same code has to compute features for training and in the service (ADR 0007).

Measured on labeled runs from May to October 2026, by the failure rate of the last 14 days:

| Rate | Same branch and workflow: runs that fail | Same author: runs that fail |
|---|---|---|
| no history | 19.3% | 24.6% |
| 0% | 6.8% | 9.6% |
| above 0% to 20% | 10.4% | 11.2% |
| above 20% to 50% | 21.7% | 24.4% |
| above 50% | 48.2% | 45.7% |

33% of runs have no history on their branch in that window, 9% have none for their author. Almost
every run has history for its workflow and repository.

## Options considered
1. **How far back**: 7, 14 or 30 days. Branch history exists for 64%, 67% and 68% of runs. Longer
   windows add little and react later to a change. The last N runs instead of days would reach back
   months on quiet branches.
2. **No history**: a missing value, or 0. Runs without branch history fail about three times as
   often as runs with a rate of 0%, so 0 would be wrong.
3. **Rate only, or rate and count**: a rate of 100% can mean 1 run or 20.

## Decision
**Time.** Everything is computed for the start of the attempt that gave the label
(`run_started_at`). History is every labeled run of the same repository with `finished_at` at or
before that moment, except the run itself. Runs without a label or a finish time are never history.

**History features**, for runs that finished in the last 14 days: the failure rate and the number of
runs, for each of

| Group | Same repository and |
|---|---|
| branch | workflow file, source repository (fork) and branch |
| workflow | workflow file |
| author | `actor_id`, the user or bot that caused the run |
| repository | nothing else |

`previous_failed` is the result of the latest started run in the branch group that had finished. It
has no time limit, so it is exactly the baseline.

**Commit features**: number of files, added and deleted lines, whether it is a merge commit, and
whether it touches tests, docs, CI files or dependency files. The path patterns are in
`configs/features.yaml`. `docs/features.md` describes every feature.

**Run features**: event and hour of the start (UTC).

**Missing values**
- No history: rate and `previous_failed` are missing, the count is 0.
- Commit no longer available: all commit features are missing.
- Source repository missing (the fork was deleted): no branch history. GitHub removes the ID later,
  so the model must not learn from the fact that it is missing.

**Left out**
- Everything about the run itself that is known only later: label, flaky flag, number of attempts,
  jobs, `finished_at`, `updated_at`.
- Recent flaky rate: a failed run is known to be flaky only when a later attempt passes, and the
  label table doesn't have that time.
- Month: later months do not occur in the training data.
- Repository name, and IDs of users: the model should learn from behavior, so that it can also work
  for a repository it has not seen.

## Consequences
- Easier: one function serves training and the service, and leakage tests can change the future and
  expect the same features.
- Harder: the service needs recent history, not only the event it receives.
- For pull requests, the files are those of the last commit, not of the whole pull request.
- A commit that lists 3,000 files has 3,000 or more (ADR 0016).
- Windows that reach into April miss passed runs (ADR 0014), so rates in the first days of May are
  too high.
- Hour was unstable in the exploratory analysis (#13). Remove it if it doesn't help in #30.
- Revisit if: the time of the passing attempt is stored (flaky rate), or the files of the whole pull
  request are.
