# 0021: Final evaluation: rules for the test period, fixed before it is opened

- Status: accepted
- Date: 2026-12-29
- Issue: #31

## Context
December is the test period and is used once (ADR 0018). The rules have to be fixed before anyone
sees its results, otherwise they can be chosen to fit them. This decides how the model is compared
with the previous result, when it passes, and what happens if it doesn't.

On November, with whole days drawn at random 5,000 times, the kept model has a recall of 29.3% (95%
range 25.3% to 33.4%) and a precision of 50.0% (44.0% to 55.4%). The previous result has 31.0% and
41.7%. At that threshold neither is better in both numbers.

## Options considered
**Comparison with the previous result**
1. **A second threshold, also fixed on November**: about the same precision as the previous result,
   so recall can be compared. The two precisions may drift apart in December.
2. **Pick that threshold on December**: the precisions match, but it is tuning on the test.
3. **Report both numbers only**: honest, but gives no answer.

**When the model passes**
1. **The whole 95% range of the difference is above 0**: hard to explain by luck.
2. **The difference is above 0**: luck can be enough.

**Repositories with few failures**
1. **Show and mark them**: nothing is hidden.
2. **Leave them out**: a shorter table.

**The eight repositories removed in #17**
1. **Report them separately**: they were removed for very low or very high failure rates.
2. **Add them to the main result**: no longer comparable with November.

**If the model fails**
1. **Publish it, and plan new work with a new test month.**
2. **Improve it and test on December again**: December is then no longer a fair test.

## Decision
**Fixed in one commit before the test period is opened**: the saved model from #30 (trained on May to
October, seed 0), both thresholds, and the code. The model is not trained again with November,
because the thresholds belong to this exact model.

| Threshold | Chosen on November | Used for |
|---|---|---|
| warning, 0.364 | highest recall at a precision of at least 50% | what users would get |
| comparison, 0.268 | highest recall at the precision of the previous result or higher | comparing with the previous result |

The config holds the exact values.

**The test period is opened** on 2 January 2027 or later, after a data update, so that the last runs
of December have finished. Before that, the saved model has to give the same November scores as in #30.

**The model passes** if both are true at the comparison threshold:
1. The whole 95% range of the recall difference to the previous result is above 0.
2. Its precision is at most 3 points below the precision of the previous result.

The result at the warning threshold is reported whatever it is, also if the precision is below 50%.

**Range**: whole days (UTC) are drawn at random 5,000 times with a fixed seed, because runs of one
day are not independent.

**Breakdowns**: per repository, with and without a previous result on the branch, likely flaky
failures, and November next to December. All repositories are shown. Those with fewer than 30
failures are marked as too few to judge. No breakdown can change whether the model passes.

**The eight former repositories** are evaluated separately, after the main result, on runs from
1 November to 25 December 2026, where their data ends. The model has never seen them.

**If the model fails**, the result is published and nothing is changed. Improvements are new work with
a new test month. Every change made after the test period was opened is listed in the results.

## Consequences
- Easier: the result can't be improved by changing a rule afterwards.
- Harder: a real but small improvement can fail, because 31 days give a wide range.
- The range shows luck between days. It doesn't show that December, with its holidays, may differ
  from other months.
- Revisit if: the promotion gate (3.2) needs a smaller margin or a longer period.
