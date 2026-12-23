# 0010: Monitoring: Prometheus, Grafana, Evidently and Postgres

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
Two kinds of monitoring are needed. Service health (request rate, errors, latency) feeds the
canary analysis (0008) and alerts. Model health needs every prediction stored and later
joined with the actual outcome when the run finishes (6.1), live precision and recall
(6.2), and drift checks on feature distributions that can trigger retraining (6.3, 6.4).
Everything runs in the cluster and has to be free.

## Options considered
1. **Prometheus, Grafana, Evidently, Postgres**
   - Prometheus scrapes `/metrics` from the service and is what Argo Rollouts analysis
     queries; Grafana shows service and model dashboards from Prometheus and Postgres;
     Evidently is an open-source Python library that compares feature distributions between
     a reference and a current window and produces drift reports and tests; Postgres stores
     the prediction log, takes concurrent writes from the service and supports the
     prediction-outcome join, and it is already needed for MLflow.
   - Cons: four components to run; drift thresholds and the reference window are my
     responsibility (6.3 ADR).
2. **Managed monitoring (Grafana Cloud or Google Cloud Monitoring)**
   - Pros: nothing to host for metrics and dashboards.
   - Cons: an external dependency and account; no model drift checks, so Evidently or
     similar is still needed; doesn't help locally.
3. **Commercial ML monitoring platforms (for example Arize or Fiddler)**
   - Pros: drift, performance tracking and dashboards in one product.
   - Cons: paid; with the hosted versions, prediction data leaves my infrastructure; drift
     rules live in a vendor product instead of versioned code next to the retraining flow
     that acts on them.
4. **NannyML** (open source)
   - Pros: estimates model performance before labels arrive.
   - Cons: no commits since July 2025; outcomes for CI runs arrive within minutes or hours,
     so estimating performance without labels matters less here.

## Decision
Prometheus and Grafana for service metrics and dashboards, Evidently for drift, and Postgres
for the prediction log. They are free, run in the cluster, and Prometheus is what Argo
Rollouts already needs.

## Consequences
- Easier: one Prometheus feeds dashboards, alerts and canary analysis; drift checks are
  Python code that the retraining flow can call directly.
- Harder: Prometheus retention and Postgres backups are mine to run; drift checks depend on
  choosing the reference window well.
- Revisit if: metrics retention or scale outgrows a single Prometheus (Thanos or a managed
  service), or several models need monitoring (a platform may then pay off).
