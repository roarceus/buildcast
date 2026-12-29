# Model card: buildcast failure prediction

Written by `python -m buildcast.model_card` from an MLflow run. Change the text in
`docs/model-card.template.md`, not here.

| | |
|---|---|
| Model | $model_type, `$model_id` |
| Trained in | MLflow run `$model_run`, commit `$model_sha`, seed $seed |
| Evaluated in | MLflow run `$run_id`, commit `$sha` |
| Data version (DVC) | labels `$labels_md5`, features `$features_md5`, split `$split_md5` |
| Learned from | $training_start to $training_end |
| Evaluated on | the $period period, $runs runs on $days days |

A model that was trained later has another card. Compare the model ID before you use these numbers.

## What it does
The model gives a run of GitHub Actions a score when it starts. If the score is at least $threshold,
it warns that the run will probably fail.

**Intended use**: an early hint for the developers of a repository.

**Before you use it on a repository**, compare it with the simple rule "warn if the previous run on the
branch failed". For some repositories the rule is better, see [Per repository](#per-repository).

**Not intended for**
- Blocking merges or skipping tests. $wrong_warnings of the warnings were wrong, and $missed of the
  failures got no warning.
- Judging people. The recent failure rate of the author is one of the features. It says nothing about
  the quality of their work.
- Reading the score as a probability. Nobody checked that runs with a score of 0.4 fail 40% of the time.

## Data
- $training_runs runs from $training_repositories public repositories, $training_failures of them failed
  ($training_failure_rate).
- **Label**: a run failed if its first attempt with a result failed after running a job. Runs that were
  cancelled or skipped are not used. Details are in [ADR 0015](decisions/0015-label-definition.md).
- **Features**: only what is known when the run starts: the history of the branch, workflow, author and
  repository, the size and kind of the commit, and the event. Each one is in [features.md](features.md).

## Results
On the $period period, $failures of $runs runs failed ($failure_rate).

| | Recall (failures found) | Precision (warnings that are right) |
|---|---|---|
| Always pass | 0% | no warnings |
| Previous result on the branch | $previous_recall | $previous_precision |
| **Model, warning threshold ($threshold)** | **$recall** ($recall_low to $recall_high) | **$precision** ($precision_low to $precision_high) |
| Model, comparison threshold ($comparison_threshold) | $comparison_recall | $comparison_precision |

The ranges cover $range of the results if whole days are drawn at random. PR-AUC is $pr_auc.

A warning is given at the warning threshold. The comparison threshold only exists to compare the
model with the previous result, because it was chosen to have about the same precision. There the
model finds $difference points more failures ($difference_low to $difference_high). By the rules of
[ADR 0021](decisions/0021-final-evaluation.md), it **$passes**.

### Per repository
At the warning threshold. Repositories with fewer than $min_failures failures say little.

$repositories

In $worse_in_both of $repository_count repositories, the previous result was better in both numbers:
$worse_names.

At the comparison threshold, the model finds fewer failures than the previous result in $worse
repositories.

## Limitations
- **Kind of repositories**: it learned from large, public open source projects and only from the
  workflows that run their main tests. Private projects, small ones and other workflows may behave
  differently. On $former_count other public repositories that it had never seen, it found $former_recall
  of the failures with a precision of $former_precision. Those $former_count were left out of the training
  because their failure rates were very low or very high.
- **Runs without history**: if the workflow has no earlier result on the branch, it finds $unknown_recall of the
  failures. With one, it finds $known_recall.
- **Flaky failures**: it finds $flaky_recall of the failures that passed when they were run again, and
  $not_flaky_recall of the others.
- **Changing failure rate**: $training_failure_rate of the runs failed in the training period and
  $failure_rate in the $period period. If fewer runs fail, more warnings are wrong.
- **Time**: it was evaluated on $days days. A model can get worse when projects change, and this card
  does not show that.
