# 0008: Platform and delivery: kind and GKE, Terraform, Helm, Argo CD, Argo Rollouts

- Status: accepted
- Date: 2026-12-22
- Issue: #3

## Context
The model service, MLflow, Prefect, Postgres and monitoring run on Kubernetes: locally first
(M4), then on a small cloud cluster (M7) that is torn down when not in use. Promoting a model
must be a reviewed change (a PR that bumps the model version, 4.5), and a new model version
must roll out gradually with automatic rollback on bad error rate or latency (4.6). I already
operate Kubernetes, Terraform and GitOps tooling.

## Options considered
For each layer, the pick first.
1. **Local cluster: kind** vs minikube vs k3d
   - kind runs Kubernetes nodes as Docker containers, starts fast, works inside WSL2 and in
     CI. minikube supports more drivers and add-ons but is heavier; k3d (k3s in Docker) is
     also fast but uses a trimmed Kubernetes distribution, further from GKE.
2. **Cloud: GKE** vs EKS vs Cloud Run
   - GKE pairs with GCS for DVC and MLflow artifacts and Workload Identity for credentials.
     EKS needs more setup for the same result. Cloud Run is cheaper for one service, but
     canary rollouts with verification need another service (Cloud Deploy), and MLflow,
     Prefect and monitoring would still need somewhere to run.
3. **Infrastructure as code: Terraform** vs OpenTofu vs Pulumi
   - Terraform has the largest provider ecosystem and is what I already use. Its license
     changed to the Business Source License in 2023; OpenTofu is the open-source fork with
     the same language and would be a drop-in switch. Pulumi uses general-purpose languages,
     which this small setup doesn't need.
4. **Packaging: Helm** vs Kustomize
   - The served model version is a value in the chart, so a promotion PR changes one line in
     a values file. Kustomize overlays also work but have no values or templating for that.
5. **GitOps: Argo CD** vs Flux
   - Both sync the cluster from `deploy/` in git. Argo CD has a UI showing sync and health
     per app and supports app-of-apps; Flux is lighter and has no built-in UI.
6. **Progressive delivery: Argo Rollouts** vs Flagger
   - Argo Rollouts replaces a Deployment with a Rollout that shifts traffic in steps and runs
     analysis against Prometheus (0010), rolling back on failure. Flagger does the same with
     Flux and usually relies on a service mesh or ingress controller for traffic splitting.

## Decision
kind locally, GKE in the cloud, Terraform for cloud resources, a Helm chart for the service,
Argo CD for GitOps and Argo Rollouts for canaries. Each piece fits the next (Argo CD syncs the
Helm chart, Rollouts runs inside it, analysis reads Prometheus), and promotion stays a
reviewed git change.

## Consequences
- Easier: model promotion is a PR; rollback is automatic on bad canary metrics; the same
  chart runs on kind and GKE.
- Harder: several controllers to install and upgrade; a GKE cluster costs money while it
  runs, so teardown and rebuild scripts are needed (7.2).
- Revisit if: the Terraform license becomes a problem (switch to OpenTofu), the org already
  runs Flux (Flux and Flagger), or the cloud cost of a cluster isn't justified (Cloud Run
  without canaries).
