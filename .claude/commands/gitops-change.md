---
description: Make a GitOps change to the demo cluster and open a PR (AI writes the change)
argument-hint: what to change, e.g. "ship release v2 of the blog"
---
You are changing the desired state of the demo EKS cluster through GitOps.

Request: $ARGUMENTS

1. Read CLAUDE.md and follow its rules and guardrails exactly.
2. `git fetch origin && git checkout -b ai/<short-slug> origin/eks_demo`.
3. Make the smallest change under apps/frontend/ that does what was asked.
4. Run `kustomize build apps/frontend/overlays/demo` (or `kubectl kustomize`) and fix any error.
   Then confirm in the rendered output: maxUnavailable 0, readinessProbe on the container,
   the PodDisruptionBudget, and the Rollout steps with the ai-canary-gate analysis.
5. Commit with a clear message, push the branch, and open a PR against eks_demo with
   `gh pr create --base eks_demo`. The body says what changed, why, the risk, and how the
   canary will roll it out and roll it back.
6. Reply with the PR link and a two-line summary. Do not merge it.
