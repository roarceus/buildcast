#!/usr/bin/env bash
# One-time: creates labels, milestones and the Project board for buildcast.
# Run from the repo root after `gh auth login` and `gh auth refresh -s project`.
set -euo pipefail
REPO=$(gh repo view --json nameWithOwner -q .nameWithOwner)
echo "Bootstrapping $REPO"

label() { gh label create "$1" --color "$2" --description "$3" --force >/dev/null && echo "label: $1"; }
label "type:feature"        "1D76DB" "New capability"
label "type:infra"          "5319E7" "Platform, CI/CD, deployment"
label "type:experiment"     "D93F0B" "Answers a question with data"
label "type:docs"           "0075CA" "Documentation"
for a in data model pipeline serving app monitoring infra; do
  label "area:$a" "C5DEF5" "Area: $a"
done

ms() {
  gh api "repos/$REPO/milestones" -f title="$1" -f description="$2" >/dev/null 2>&1 \
    && echo "milestone: $1" || echo "milestone exists/skipped: $1"
}
ms "M0: Foundations"               "Team-grade repo and CI"
ms "M1: Data"                      "Reproducible, validated, versioned CI-run dataset with trustworthy labels"
ms "M2: Model"                     "Honest model that beats the last-run baseline, no leakage"
ms "M3: Pipeline"                  "Gated, reproducible retraining; decay backtest"
ms "M4: Serving"                   "Champion served on Kubernetes via GitOps with canary rollouts"
ms "M5: GitHub App"                "Predictions as check runs on real PRs"
ms "M6: Monitoring and closed loop" "Drift detection triggers safe automatic retraining"
ms "M7: Cloud and findings"        "Live on GKE; experiments and write-up"

# gh project link compares --owner literally with the repo owner, so "@me" fails there.
OWNER="${REPO%%/*}"
NUM=$(gh project list --owner "$OWNER" --format json \
  -q '.projects[] | select(.title == "buildcast") | .number' | head -n1)
if [ -n "$NUM" ]; then
  echo "project: buildcast (#$NUM) already exists"
else
  NUM=$(gh project create --owner "$OWNER" --title "buildcast" --format json -q .number)
  echo "project: buildcast (#$NUM) created"
fi
gh project link "$NUM" --owner "$OWNER" --repo "$REPO" >/dev/null
echo "project: buildcast (#$NUM) linked to $REPO"
echo "Done."
