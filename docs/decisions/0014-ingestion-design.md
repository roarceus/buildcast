# 0014: Ingestion: rewrite day partitions, job details for failed runs only

- Status: accepted
- Date: 2026-12-24
- Issue: #9

## Context
The ingestion job copies workflow runs, jobs and commit metadata from GitHub into Parquet files
(0002). It has to be safe to stop and rerun, and it must notice runs that change after they were
first saved. GitHub allows a rerun up to 30 days after the first attempt, and its run list shows
only the latest attempt, so a run that failed and then passed looks like a plain success.

The 30 repositories have about 121,000 runs (0012). At 5,000 requests per hour, jobs and commits
for all of them take at least 48 hours. Runs rarely share a commit: a sample of 583 runs from four
repositories had 563 different commits. In a small test, jobs requests ran at 0.4 per second one
at a time, 1.4 with four at once and 2.7 with eight. The quota allows 1.39 per second.

A `failure` conclusion does not always mean that something ran. In a random sample of 300 recent
failed runs, 10 per repository, 92 had no jobs at all. All 92 were pull request runs and 79 came
from forks. Labels (1.4) need the job count to tell them apart.

Added after the backfill (2026-12-25): 4,267 of the 14,142 failed attempts from August to December
have no jobs, against 56 of 7,491 from April to July. Some are runs that nobody approved: four
runs in `helm/helm` and `meta/docusaurus` changed from `action_required` to `failure` exactly 30 days
after they were created, without running a job.

## Options considered
**How to save**
1. **Rewrite the whole day**
   - Pros: no duplicates by design; a stopped run is resumed by redoing one day; readers just
     read the files.
   - Cons: unchanged rows are written again; the history of how a row changed is not kept.
2. **Append new versions, remove duplicates when reading**
   - Pros: keeps every version of a row.
   - Cons: every reader has to deduplicate in the same way.
3. **A database with updates**
   - Pros: made for rows that change.
   - Cons: harder to version with DVC; goes against 0002.

**Which job details to fetch**
1. **Every run**: complete, but at least 48 hours.
2. **Failed runs only**: about 28 hours, and still shows which job failed. No job data, such as
   durations, for runs that passed.
3. **None**: about 24 hours, but no information on what failed.

## Decision
Rewrite whole day partitions, and fetch job details only for failed runs.

The rules:
- **Partition**: one repository and one UTC day, by the time the run was created. Only days that
  have ended are ingested.
- **Row key**: repository, run ID and attempt. Every attempt is kept.
- **Listing**: only the workflows in `configs/repos.yaml`. A time window with more than 1,000 runs
  is split until each part fits GitHub's search limit.
- **Merge**: a rewritten day keeps saved rows that GitHub no longer lists, because GitHub removes
  old runs. Commits and jobs already saved are not fetched again.
- **Jobs**: for attempts that ended in `failure` or `timed_out`. The number of jobs is stored on the
  run, because many failed runs have none (see below).
- **Write order**: each file is written under a temporary name and renamed. The cursor moves only
  after all files of the day are in place, so a crash means redoing that day.
- **Cursor and lookback**: one cursor per repository, stored next to the data. Each run starts 31
  days before it, to catch late reruns.
- **Concurrency**: four repositories at once, each with its own client sending one request at a
  time. This replaces the "one at a time" rule in 0013.
- **Deleted runs**: GitHub can delete an old run after it was listed. The run is saved with what the
  list says and an unknown job count. Earlier attempts that are gone are skipped.
- **Missing commits**: if GitHub no longer has a commit, it is saved as unavailable. Other errors
  stop that repository, and the command exits with an error after the others finish.
- **Personal data**: no names, emails or commit messages. The person who started a run is stored
  as a numeric GitHub user ID.

The backfill start date, lookback and number of repositories at once are set in `configs/`.

## Consequences
- Easier: the job can be stopped and rerun at any time; one file per day and table is easy to
  inspect and version.
- Harder: features can't use job details of runs that passed. Job rows exist only because a run
  failed, so having them is itself an outcome and must never be used as a feature of that run.
- The commit endpoint lists the files of one commit. For a pull request with several commits, that
  is only the last one, not the whole change. Feature work (2.1) has to take this into account.
- GitHub drops the steps of older jobs: in a check of two repositories they were missing for May
  and June 2026 and present from September. Names of failed steps are therefore empty for the first
  part of the backfill.
- A rerun that finishes more than 31 days after the run was created can be missed.
- Revisit if: features need job data for passed runs, the history of changed rows is needed, or
  several machines have to write at once.

## Finish times (added 2026-12-26, #22)
A run may only use the results of runs that had finished when it started, so every labeled run
needs a finish time. `updated_at` was meant to be that time, but GitHub changes it on old runs. For
37,915 of the 74,892 labeled passed runs it is at least 90 days after the start. For all others it
is at most 16 hours after the start. Failed runs have the end of their last job in the jobs table.

**Where the missing times come from**
1. **GraphQL API, 100 runs per request** (chosen)
   - Pros: minutes instead of hours. In a test with 400 old runs from four repositories all had job
     end times, and 20 of 20 matched the REST API.
   - Cons: a second kind of request in the client.
2. **REST jobs endpoint, one run per request**
   - Pros: the client has it already.
   - Cons: about 8 hours of quota.

**Where they are stored**
1. **A separate file, combined in `labels.parquet`** (chosen)
   - Pros: the raw runs, which can't be downloaded again, are not rewritten.
   - Cons: a finish time can come from three places.
2. **A new column in the raw runs**
   - Pros: one place.
   - Cons: rewrites thousands of files for one column.
3. **All jobs of passed runs**
   - Pros: more data for later features.
   - Cons: much larger, and nothing needs it yet.

The rules:
- `labels.parquet` gets a column `finished_at` for the attempt that gave the label:
  - failed: the end of its last job
  - passed: `updated_at`, if it is at most 35 days after the start. GitHub stops workflow runs
    after 35 days, so a later date can't be a finish time.
  - passed, with a later `updated_at`: the end of its last job from `data/finish_times.parquet`
- A new pipeline stage, `finish_times`, runs between `ingest` and `label`. It asks GitHub only for
  runs that need a time and don't have one, so normally it sends no requests.
- A run that GitHub no longer has gets no finish time. The validation report counts these runs. In
  the first download on 2026-12-26 these were 2,493 of the 37,915 runs, all started before
  2026-04-27.
- `validate` stops the pipeline if a finish time is before the start of the attempt or more than
  35 days after it.
- `finished_at` is known only after the run ends. It decides which runs count as history and must
  never be a feature of the same run.

**April is biased.** Only passed runs are missing finish times, because failed runs have their jobs
saved. A passed run without a time can't count as history, so failures are overrepresented: 54% of
the previous results of April runs are failures, against 21% with estimated times. From May on the
two agree for 99.4% of runs. Runs that started before 2026-05-01 should not be used to train or
test models that depend on earlier results.

Revisit if features need job data for passed runs. Option 3 of the storage choice then replaces
the file.
