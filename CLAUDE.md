# GitOps repo rules

This repo is the desired state of the demo EKS cluster. Argo CD syncs branch `eks_demo`
to the cluster; nothing is ever applied with kubectl by hand. Every change goes through
a pull request against `eks_demo`, and a human merges it.

## What you may change
- Files under `apps/frontend/` only, unless the person explicitly asks for something else.
- To change the running image: the `images:` block in `apps/frontend/overlays/demo/kustomization.yaml`
  (CI normally does this; keep the ECR repo name).
- Replica counts: `apps/frontend/overlays/demo/patch-hpa.yaml`.

## Zero-downtime guardrails (never break these)
- Deployment strategy keeps `maxUnavailable: 0`.
- Every container keeps a `readinessProbe` and the `preStop` sleep.
- The PodDisruptionBudget stays, with `minAvailable` >= 1.
- No secrets, tokens or account credentials in Git.

## Before you open the PR
- Render: `kustomize build apps/frontend/overlays/demo` (or `kubectl kustomize ...`) must succeed.
- Branch name `<short-slug>`, base branch `eks_demo`.
- PR body: what changed, why, and the risk.
