# aws-eks-zero-downtime-gitops

> ## 🎤 Zero-Downtime at Scale on AWS
> ### AI-Driven GitOps with Argo CD and Amazon EKS
>
> **Speaker:** Arif Hossen
> **Event:** AWS Community Day Bangladesh 2026
> **Date:** 12 December 2026
> **Venue:** IUB, Dhaka
>
> *This repository is the live demonstration that accompanies the talk.*

---

GitOps manifest repository for the **AWS Community Day** EKS demo — the single source of
truth for the desired state of the demo cluster. **Argo CD is the only actor that applies
to the cluster.** CI (living in each application's own repo) builds images, pushes them to
ECR by commit SHA, and bumps the image tag on this repo's branch; Argo CD reconciles the
change onto the cluster. Nothing is ever applied by hand with `kubectl`.

The headline goal is **zero-downtime delivery**: a progressive, metric-gated Argo Rollouts
canary, wrapped in guardrails (`maxUnavailable: 0`, readiness/liveness probes, `preStop`
drain, and a PodDisruptionBudget) so no request is dropped during a release or a node drain.

---

## Related repositories

The demo spans three repositories, each with a single responsibility:

| Repository | Responsibility |
|------------|----------------|
| [aws-eks-zero-downtime-infra](https://github.com/arifhossen/aws-eks-zero-downtime-infra) | Terraform: EKS cluster, VPC, ECR, IRSA roles, ACM, S3 buckets |
| [aws-eks-zero-downtime-gitops](https://github.com/arifhossen/aws-eks-zero-downtime-gitops) | **This repo** — Kubernetes manifests reconciled by Argo CD |
| [aws-eks-zero-downtime-frontend](https://github.com/arifhossen/aws-eks-zero-downtime-frontend) | Frontend app source + CI that builds the image and bumps the tag here |

---

## Environment

| Item             | Value                                                                 |
|------------------|-----------------------------------------------------------------------|
| Cluster          | `awscd_eks_cluster_demo`                                               |
| Region           | `ap-southeast-1` (Singapore)                                          |
| AWS account      | `xxxxxxxxxxxx`                                                         |
| Git branch       | `eks_demo` (Argo CD tracks this branch)                               |
| ECR repository   | `.../frontend_eks_ecr_repo_demo` (image tag = app commit SHA)        |
| Base domain      | `*.graaho.social` (ACM cert on the shared ALB)                       |

### Namespaces

| Namespace         | Purpose                                                   |
|-------------------|-----------------------------------------------------------|
| `awscd-demo`      | Application workloads (frontend)                          |
| `monitoring-demo` | Observability stack (Prometheus, Grafana, Loki, Tempo)   |
| `argocd`          | Argo CD control plane                                     |
| `kube-system`     | Cluster add-ons (ALB controller, metrics-server, storage)|

> Kubernetes namespaces use hyphens, not underscores.

---

## Repository layout

```
.
├── root-app-demo.yaml                      # app-of-apps: Argo CD entrypoint for the demo cluster
│
├── argocd/demo/
│   ├── projects/awscd-demo.yaml            # AppProject: allowed repos, destinations, resources
│   ├── applications/                       # one Argo CD Application per component
│   │   ├── aws-load-balancer-controller.yaml   # shared ALB + `alb` IngressClass   (sync-wave -5)
│   │   ├── metrics-server.yaml                  # metrics.k8s.io for the HPA        (sync-wave -4)
│   │   ├── platform-storage.yaml                # gp3 default StorageClass          (sync-wave -5)
│   │   ├── frontend.yaml                        # the demo app
│   │   ├── grafana-dashboards.yaml              # dashboards-as-code
│   │   ├── monitoring-kube-prometheus-stack.yaml
│   │   ├── monitoring-loki.yaml
│   │   ├── monitoring-promtail.yaml
│   │   └── monitoring-tempo.yaml
│   └── argocd-server-ingress.yaml          # exposes the Argo CD UI on the shared ALB
│
├── apps/
│   ├── frontend/
│   │   ├── base/                           # deployment, rollout, analysis, svc, ingress, hpa, pdb, configmap
│   │   └── overlays/demo/                  # namespace, ECR image, host, HPA bounds, OTEL env (kustomize patches)
│   └── grafana-dashboards/demo/            # JSON dashboards rendered into sidecar ConfigMaps
│
├── platform/storage/                       # gp3 (encrypted, default) StorageClass
│
└── bootstrap/argocd/values.yaml            # Helm values for the out-of-band Argo CD install (not self-managed)
```

---

## How delivery works

```
 app repo CI                      this repo (eks_demo)                 demo cluster
┌───────────┐  build & push    ┌──────────────────────┐  reconcile  ┌──────────────┐
│  git push ├─────────────────►│  bump images: newTag ├────────────►│   Argo CD    │
└───────────┘  image → ECR     │  in overlays/demo/   │   (pull)    │ app-of-apps  │
                               └──────────────────────┘             └──────┬───────┘
                                                                           │ Argo Rollouts
                                                                           ▼
                                                              canary 50% → pause → 100%
```

1. **CI** (in the application repo) builds the image, pushes it to ECR tagged with the
   commit SHA, and opens a PR that updates `newTag` in
   `apps/frontend/overlays/demo/kustomization.yaml`.
2. A human merges the PR into `eks_demo`.
3. The **root app** (`root-app-demo.yaml`) recurses `argocd/demo/` and keeps every
   `Application` in sync (`automated: { prune: true, selfHeal: true }`).
4. The `frontend` Application renders `apps/frontend/overlays/demo` and hands the new image
   to **Argo Rollouts**, which performs the canary described below.

### The Argo Rollouts canary (`apps/frontend/base/rollout.yaml`)

The `Deployment` is scaled to `replicas: 0` and acts purely as a pod template; the live pods
are owned by the `Rollout` via `workloadRef` (`scaleDown: progressively`). On each new image
the Rollout:

| Step | Action                         |
|------|--------------------------------|
| 0    | `setWeight: 50` — half the pods move to the new revision |
| 1    | `pause: 90s` — soak while analysis runs |
| 2    | `setWeight: 100` — promote (only if analysis passed)    |

Analysis runs from step 0 using the `frontend-canary-health` **AnalysisTemplate**
(`apps/frontend/base/analysis-template.yaml`), which queries Prometheus against the canary
pod hash:

- **`canary-pods-ready`** — the canary ReplicaSet's ready ratio must be `>= 1`.
- **`canary-no-restarts`** — the canary pods must record zero container restarts.

If either metric fails its threshold, the Rollout aborts and the canary is rolled back —
no traffic shift to a broken revision. `progressDeadlineSeconds: 120` bounds a stuck rollout.

---

## Zero-downtime guardrails

These are invariants — **do not break them** (see [`CLAUDE.md`](./CLAUDE.md)):

| Guardrail                 | Where                                   | Why                                        |
|---------------------------|-----------------------------------------|--------------------------------------------|
| `maxUnavailable: 0`       | `base/deployment.yaml` strategy         | Never remove a pod before its replacement is Ready |
| `readinessProbe`          | `base/deployment.yaml` (`GET / :80`)    | Only Ready pods receive traffic            |
| `livenessProbe`           | `base/deployment.yaml` (`GET / :80`)    | Restart a wedged container                 |
| `preStop: sleep 10`       | `base/deployment.yaml` lifecycle        | Drain in-flight requests before SIGTERM    |
| `terminationGracePeriodSeconds: 60` | `base/deployment.yaml`        | Allow graceful shutdown                    |
| `PodDisruptionBudget`     | `base/pdb.yaml` (`minAvailable: 1`)     | Keep ≥1 pod during node drains / upgrades  |
| Metric-gated canary       | `base/rollout.yaml` + analysis template | Abort before a bad revision takes traffic  |

---

## The frontend application

| Aspect        | Value                                                              |
|---------------|--------------------------------------------------------------------|
| Runtime       | Next.js web app, container port `80`                               |
| Service       | `ClusterIP` on port `80`                                           |
| Ingress       | ALB (`alb` IngressClass), host `awscd-app-demo.graaho.social`      |
| Scaling       | HPA targeting the `Rollout`, `min 1 / max 2`, CPU target `70%`     |
| Resources     | requests `100m / 256Mi`, limits `1 CPU / 512Mi`                    |
| Config        | `frontend-config` ConfigMap (`NEXT_PUBLIC_API_BASE_URL`)           |
| Tracing       | OTLP → Tempo (`tempo.monitoring-demo:4318`), via `patch-otel.yaml` |

**Common changes** (per `CLAUDE.md`, changes stay under `apps/frontend/` and go through a PR):

- **Image** → `images:` block in `apps/frontend/overlays/demo/kustomization.yaml` (keep the ECR repo name; CI normally does this).
- **Replica bounds** → `apps/frontend/overlays/demo/patch-hpa.yaml`.
- **Ingress host / API URL / tracing** → `patch-ingress.yaml`, `patch-configmap.yaml`, `patch-otel.yaml`.

---

## Shared ALB ingress

A single internet-facing ALB is shared by every Ingress carrying the annotation
`alb.ingress.kubernetes.io/group.name: awscd-demo`. The AWS Load Balancer Controller merges
them into one ALB that routes by `Host` header, terminates HTTPS (ACM cert), and redirects
HTTP→HTTPS:

| Host                               | Backend                 |
|------------------------------------|-------------------------|
| `awscd-app-demo.graaho.social`     | frontend (also default) |
| `awscd-grafana.graaho.social`      | Grafana                 |
| `awscd-argocd-demo.graaho.social`  | Argo CD UI (HTTPS re-encrypt) |

---

## Observability stack (`monitoring-demo`)

| Component             | Chart                      | Notes                                                        |
|-----------------------|----------------------------|--------------------------------------------------------------|
| Prometheus + Grafana  | `kube-prometheus-stack`    | 5-day retention, Alertmanager disabled, EKS-managed control-plane scrapes off |
| Loki                  | `loki` (SingleBinary)      | Logs → S3 bucket `awscd-loki-demo` (IRSA)                    |
| Promtail              | `promtail`                 | Ships node/pod logs to the Loki gateway                      |
| Tempo                 | `tempo`                    | Traces → S3 bucket `awscd-tempo-demo` (IRSA)                 |
| Dashboards-as-code    | `grafana-dashboards/demo`  | JSON → sidecar ConfigMaps (K8s, RDS, app-logs); pinned UIDs |

Grafana datasources: Prometheus, Loki, Tempo, and CloudWatch (via IRSA, `authType: default`
— no access keys in Git). The Grafana admin login reads from a pre-created
`grafana-admin-credentials` Secret so sync never rotates it.

**IRSA roles** (created in Terraform, referenced here by ARN — no static credentials in Git):
`awscd-irsa-alb-controller-demo`, `awscd-irsa-grafana-demo`, `awscd-irsa-loki-demo`,
`awscd-irsa-tempo-demo`.

---

## Bootstrap (run once, in the demo cluster's context)

Argo CD itself is **not** self-managed by GitOps — it was installed out-of-band with Helm.
`bootstrap/argocd/values.yaml` captures the resource overrides so the release stops drifting
from Git:

```bash
# 1. (first time) create the per-environment branch
git checkout -b eks_demo && git push -u origin eks_demo

# 2. install / pin Argo CD (out-of-band)
helm repo add argo https://argoproj.github.io/argo-helm
helm upgrade argocd argo/argo-cd \
  --version 10.9.5 --namespace argocd \
  --reuse-values -f bootstrap/argocd/values.yaml

# 3. register this repo and apply the app-of-apps
argocd repo add git@github.com:arifhossen/aws-eks-zero-downtime-gitops.git \
  --ssh-private-key-path ~/.ssh/awscd_gitops_deploy
kubectl apply -f root-app-demo.yaml
```

Sync waves ensure prerequisites land first: `platform-storage` and
`aws-load-balancer-controller` at wave `-5`, `metrics-server` at wave `-4`, then the
workloads.

**Replace before first sync:** the ACM certificate ARN, the IRSA role ARNs, the VPC ID, and
the `*.graaho.social` hostnames (CNAME each to the shared ALB's DNS name) with your own
values. Create the `grafana-admin-credentials` Secret manually in `monitoring-demo`.

---

## Making a change

Every change is a pull request against `eks_demo`; a human merges it. Before opening the PR:

```bash
# the overlay must render cleanly
kustomize build apps/frontend/overlays/demo     # or: kubectl kustomize ...
```

Then branch (`<short-slug>`, base `eks_demo`) and describe **what changed, why, and the
risk** in the PR body. See [`CLAUDE.md`](./CLAUDE.md) for the full repo rules and
zero-downtime guardrails.
