# GitOps repo rules for AI assistants (Claude Code, the Bedrock change bot)

This repo is the desired state of the demo EKS cluster. Argo CD syncs branch `eks_demo`
to the cluster; nothing is ever applied with kubectl by hand. Every change goes through
a pull request against `eks_demo`, and a human merges it.

## What you may change
- Files under `apps/frontend/` only, unless the person explicitly asks for something else.
- To ship a new release of the blog: bump `RELEASE` in
  `apps/frontend/components/ai-canary/patch-deployment.yaml` (v1 -> v2 -> ...).
- To change the running image: the `images:` block in `apps/frontend/overlays/demo/kustomization.yaml`
  (CI normally does this; keep the ECR repo name).
- Replica counts: `apps/frontend/overlays/demo/patch-hpa.yaml` (keep min = max and at least 4,
  so canary steps map to whole pods).

## Zero-downtime guardrails (never break these)
- Deployment strategy keeps `maxUnavailable: 0`.
- Every container keeps a `readinessProbe` (on `/healthz`) and the `preStop` sleep.
- The PodDisruptionBudget stays, with `minAvailable` >= 1.
- The Rollout keeps its canary steps with the `ai-canary-gate` analysis; never remove
  the analysis or jump straight to `setWeight: 100`.
- `CHAOS` is a demo-only fault-injection switch. Only set it to `on` when the person
  explicitly asks for a bad or broken release, and say so in the PR title.
- No secrets, tokens or account credentials in Git.

## Before you open the PR
- Render: `kustomize build apps/frontend/overlays/demo` (or `kubectl kustomize ...`) must succeed.
- Branch name `ai/<short-slug>`, base branch `eks_demo`.
- PR body: what changed, why, the risk, and how Argo Rollouts will roll it out
  (25% -> AI gate -> 50% -> AI gate -> 100%) and roll it back if the gate fails.
