# 0009: GitHub App framework: Probot

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Predictions reach users as a check run on the pull request: probability, risk level and top
reasons (5.2, 5.3), with a "prediction wrong?" button (5.4). The app must receive workflow run
and pull request webhooks from every repository it is installed on, authenticate as a GitHub
App, call the model service and handle the service being down.

## Options considered
1. **Probot (TypeScript)**
   - Pros: a framework for GitHub Apps on top of Octokit: webhook handling, app and
     installation authentication, local development through smee, testing patterns with
     mocked HTTP; actively maintained; I have built a Probot app before.
   - Cons: a second language in the repo next to Python; Probot's conventions add a layer
     over plain Octokit.
2. **Plain Octokit or a Python app (FastAPI and a GitHub client)**
   - Pros: no framework; a Python app would keep one language across the project.
   - Cons: I would rebuild webhook signature checks, installation tokens and local webhook
     forwarding that Probot already provides.
3. **A GitHub Action in each repository**
   - Pros: no hosted app; runs in the repository's own workflows.
   - Cons: every repository must add a workflow file; it uses runner minutes on every run;
     the check run's button sends its event to the app that created the check run, so a
     feedback button needs our own GitHub App anyway.

## Decision
Probot. It handles GitHub App authentication and webhooks out of the box, and the feedback
button requires a real GitHub App rather than a per-repository Action.

## Consequences
- Easier: installing the app on a repository is the only setup needed there; webhooks,
  check runs and button events all arrive at one service.
- Harder: TypeScript tooling (Node, its own lint and tests) alongside the Python stack and CI;
  the app is one more deployment with its own secrets (5.5).
- Revisit if: keeping two languages costs more than it saves (move to a Python app with a
  GitHub client library).
