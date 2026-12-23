# 0007: Model serving: FastAPI service, container image on GHCR

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
The service receives a request when a workflow run starts, computes features at request time
using the same code as training (4.2), loads the champion model from the MLflow registry and
returns a failure probability (4.1). It needs input validation, `/healthz` and `/metrics`, and
it is deployed with Helm, Argo CD and Argo Rollouts canaries (0008). One CPU model with modest
traffic.

## Options considered
1. **FastAPI**
   - Pros: a plain Python web service, so online feature code imports the same
     `buildcast.features` module as training; pydantic request validation; easy to add a
     Prometheus `/metrics` endpoint; deploys like any service with the Helm chart and canary
     setup I control.
   - Cons: I write the model loading, health checks and metrics myself; no batching or
     autoscaling built in.
2. **KServe**
   - Pros: Kubernetes custom resource for model serving; standard model servers; autoscaling,
     including scale to zero in its serverless mode; canary traffic splitting built in.
   - Cons: brings extra platform components (Knative and a networking layer in serverless
     mode); request-time feature logic needs a custom predictor or transformer anyway; its
     canary handling would overlap with Argo Rollouts.
3. **BentoML**
   - Pros: packages a model and its code into a service and container; adaptive batching.
   - Cons: another framework between the code and the web layer; the main gains (batching,
     packaging many models) don't apply to one small model.
4. **`mlflow models serve`**
   - Pros: no code; serves a registered model directly.
   - Cons: no place for request-time feature computation, custom validation or app metrics.

Image registry for the service container: **GHCR** (GitHub Container Registry) vs Docker
Hub vs Google Artifact Registry. GHCR uses the same account and permissions as the
repository, CI pushes to it with the workflow token, and public images are free. Docker Hub
adds a separate account and pull rate limits. Artifact Registry keeps pulls inside GCP but
needs cloud credentials in CI from M4, before the cloud exists.

## Decision
FastAPI. Request-time features must use the training code, and a plain Python service is the
simplest way to guarantee that while keeping full control of metrics and rollout. The image
is built with Docker and pushed to GHCR.

## Consequences
- Easier: one feature code path for offline and online, tested by a skew test; standard
  container and Helm deployment.
- Harder: I own model loading, reload on version change, health checks and metrics.
- Revisit if: the system serves many models, needs GPUs, or needs scale to zero (KServe);
  several models or services need the same precomputed features, or request-time feature
  computation gets too slow (a feature store such as Feast); or image pulls from GKE become
  slow or costly (Artifact Registry).
