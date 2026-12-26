# 0015: Label definition: the first attempt with a real result

- Status: accepted
- Date: 2026-12-26
- Issue: #10

## Context
The label is what the model learns to predict: 1 if a run failed, 0 if it passed. GitHub's
`conclusion` can't be used directly:
- A run can have several attempts with different results. All attempts use the same commit.
- Some runs with the conclusion `failure` never ran a job, for example when nobody approved them
  (0014).
- Cancelled and skipped runs, and runs waiting for approval, have no result.

buildcast warns when a run starts, so the label should say what happens next.

## Options considered
**Which attempt decides**
1. **The first attempt with a real result**, with a flag for likely flaky runs
   - Pros: matches what the developer sees after the prediction; does not depend on whether
     somebody clicked rerun.
   - Cons: some failures are not caused by the commit.
2. **The last attempt with a real result**
   - Pros: closer to "is this code good?".
   - Cons: the model learns not to warn about failures that developers did see; the label changes
     when somebody reruns.
3. **Option 1, without the runs that failed and then passed**
   - Pros: fewer misleading labels.
   - Cons: drops 1,298 runs of a kind that will keep happening in production, so test results
     would look better than reality.

## Decision
Option 1. There is one label per run.

An attempt has a **real result** if it passed, or if it failed after running at least one job.
Per attempt:

| Conclusion | Meaning |
|---|---|
| `success` | passed |
| `failure`, `timed_out` with at least one job | failed |
| `failure`, `timed_out` with no jobs | no real result: nothing was tested |
| `failure`, `timed_out` with an unknown job count | no real result: can't tell if anything ran |
| `action_required` | no real result: waiting for approval |
| `cancelled`, `skipped`, `startup_failure`, `neutral`, `stale` | no real result |
| none, still queued or running | not finished |
| anything else | error, so that a new GitHub value gets a decision |

Per run:
- **Label**: the result of the first attempt that has one. The number of that attempt is stored,
  because features (2.1) must use what was known when it started.
- **Unfinished attempts**: if the last attempt is unfinished and no earlier one has a real result,
  the run has no label yet. An unfinished attempt followed by a later one is skipped, because
  GitHub sometimes leaves an attempt queued for good.
- **Excluded**: a run without a real result gets no label. The reason comes from its last attempt.
- **Likely flaky**: true if the label is "failed" and a later attempt passed. The run keeps its
  label.

`timed_out` counts as failed because the developer sees a failed run. The cause can be the code or a
slow machine, and the data can't tell them apart.

Labels are computed from the raw data each time, never edited in place, because a late rerun or an
expired approval can change them.

## Consequences
On the data ingested up to 2026-12-25 (122,397 runs):

| | Runs |
|---|---|
| Failed | 16,785 (16.0% of labeled runs) |
| Passed | 88,318 |
| Excluded or unfinished | 17,294 |
| Likely flaky | 1,298 (7.7% of failed) |

- Easier: labels match the moment of the prediction, and the effect of flaky runs can be measured
  later (7.3) without changing the label.
- Harder: some failed labels say nothing about the commit. The flag misses flaky failures that
  nobody reran, and it includes failures that passed because something outside the repository was
  fixed.
- The flag, the label and the number of attempts are known only after a run ends. They must never
  be features of the same run.
- The model gives no answer for "will this run be cancelled?".
- Revisit if: `timed_out`, `neutral` or `stale` turn up in numbers that matter (none so far), or the
  goal changes from warning about a run to judging a commit.
