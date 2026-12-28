# 0018: Time split, baselines and primary metric

- Status: accepted
- Date: 2026-12-28
- Issue: #28

## Context
Models are trained on the past and used on the future, so they have to be judged the same way. The
measure of success has to be fixed before any model is scored, otherwise it can be chosen to fit the
result.

Measured on labeled runs from May to October 2026:
- The failure rate fell from 22.3% in May to 12.5% in October. The cause is unknown.
- 25% of runs share their commit with another run. For 80% of the commits with several runs, all runs
  have the same result.
- "Same result as the previous finished run on the branch" has a precision of 46.8% and a recall of
  36.8%. In October alone: 38.9% and 30.9%.

Results from November and December were not used for this decision. Some rates from these months were
seen in earlier work, before #13.

## Options considered
**Start of training**
1. **1 May**: keeps the most data. The missing finish times (ADR 0014) end on 24 April, and the
   repository failure rates look normal from 1 May.
2. **15 May**: no 14-day window reaches into April, but about 3,700 runs are lost.
3. **April**: 45% of its runs have no finish time.

**Periods**
1. **Fixed months**: simple, and results stay comparable. One month may be unusual.
2. **Rolling validation over several months**: steadier, but more work, on months already explored.
3. **Shares of the runs, such as 70/15/15**: the dates move with every data update.

**Commits with runs on both sides of a boundary**
1. **Drop their runs from the earlier period**: the later period stays complete.
2. **Drop them from both**: removes real validation and test runs.
3. **Move them to one side**: puts runs in a period in which they didn't happen.

**Primary metric**
1. **Recall at a minimum precision**: matches how warnings are used. Depends on one threshold, so it
   can jump.
2. **PR-AUC**: steadier, but also rewards thresholds nobody would use.
3. **F1**: treats a false alarm and a missed failure as equally bad.

**Minimum precision**: 50%, or 60% to 70%. Higher means more trust and fewer failures caught. A rule
that warns when the branch failed at least 80% of 3 or more recent runs has 70% precision and catches
11% of failures.

## Decision
**Periods**, by the start of the attempt that gave the label, in UTC. The end is not included.

| Period | From | To | Labeled runs, data up to 2026-12-26 |
|---|---|---|---|
| training | 2026-05-01 | 2026-11-01 | 57,626 |
| validation | 2026-11-01 | 2026-12-01 | 12,242 |
| test | 2026-12-01 | 2027-01-01 | 13,917 so far |

The test period is used once, in #31, after the data for all of December is there. `load_period`
refuses to load it unless the caller passes `open_test=True`, so it can't be opened by accident.

**Runs dropped from the earlier period**
- Runs of a commit (same repository and SHA) that also has a run in a later period.
- Runs that had not finished when their period ended. Their result was not known yet.

On the current data this drops 13 training runs and 10 validation runs.

**History may cross a boundary.** A run in November can use results from October, because they were
known when it started.

**Baselines**: always pass, and the previous result (`previous_failed`). Without a previous result, the
second one doesn't warn.

**Primary metric**: recall at a precision of at least 50%, over all repositories together, with one
threshold for all of them. It is the highest recall of any threshold that reaches the minimum, and 0 if
none does. PR-AUC is reported next to it.

**Threshold**: chosen on the validation period and kept for the test period, where the precision and
recall it really reaches are reported.

**Beating the baseline**: the previous result gives one precision and one recall, and its precision can
be below 50%. Its primary metric is then 0, which any useful model beats. So a model must also have a
higher recall than the previous result at the same or a higher precision.

## Consequences
- Easier: every model is compared on the same runs with the same number.
- Harder: one validation month may be unusual, and December has holidays.
- If the failure rate keeps falling, 50% precision gets harder to reach.
- The dates stay fixed until they are changed here. Retraining in M3 needs its own periods.
- Revisit if: November turns out to be unusual (rolling validation), or users complain about false
  alarms (higher minimum).
