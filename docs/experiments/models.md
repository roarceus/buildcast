# Logistic regression and XGBoost against the previous result

Issue #30, 2026-12-28. The rules are in [ADR 0018](../decisions/0018-time-split-and-metric.md) and
[ADR 0020](../decisions/0020-model-training-and-selection.md). All numbers are in
[`reports/training.json`](../../reports/training.json) or in MLflow.

**Question**: do the models find more failures than repeating the previous result, when at least 50% of
the warnings must be right?

## Results
Trained on May to October (57,613 runs), compared on November (12,232 runs, 1,695 failed).

| Model | Recall at 50% precision | Expected | Recall at 41.7% precision | PR-AUC |
|---|---|---|---|---|
| Always pass | 0% | | 0% | |
| Previous result | 0% (its precision is 41.7%) | | 31.0% | |
| Logistic regression | 20.1% | 25% | 41.2% | 0.366 |
| XGBoost, average of 5 seeds | **30.1%** (29.3% to 31.1%) | 30% | 40.0% | 0.407 |

![Precision and recall of both models](../../reports/precision_recall.png)

The plot shows the first seed of XGBoost. That is the model that is kept: 991 warnings, 496 of them
right, with a threshold of 0.364.

## Conclusion
- Both models beat the previous result, at 50% precision and at its own precision.
- XGBoost is kept. It leads by 10.0 points, and the seed alone moves its score by 1.8 points.
- The lead is only there when warnings must be precise. From about 45% precision down, both models are
  equal, and logistic regression would be the better choice because it is simpler.
- `hour` is dropped. It changed XGBoost by -0.9 points and logistic regression by +1.5 points, less than
  the 1.8 points of luck.
- Class weights did not help. Tries without them scored higher on average: 19.5% against 15.4% for
  logistic regression, 24.1% against 22.1% for XGBoost. The other settings of these tries also differ,
  so this is not an exact comparison.

## What was tried
20 random settings per model (40 in total), all with the same seed. Then the best setting of each model,
with and without `hour`: five seeds for XGBoost, one for logistic regression, which has no random step.
The whole search was repeated and gave the same scores.

## Limitations
- The settings and the threshold were chosen on November, so these scores are somewhat too high. The
  test period (2.5) gives the fair number.
- One month was used to compare. The seeds don't show how much the result depends on that month.
- XGBoost reaches 53.4% on the training period and 29.3% on November. Part of that gap is overfitting.
  Part can come from the lower failure rate in November (13.9%, training 17.5%), which makes
  precise warnings harder.
- The precision of logistic regression stays close to 50% between 8% and 20% recall, so a small change
  in the data can move its score a lot.
- 7 of 10 failures get no warning at this precision.
- Results per repository are not in here yet (2.5).
