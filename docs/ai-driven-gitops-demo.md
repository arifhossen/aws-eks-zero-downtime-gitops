# Stage runbook: AI-driven GitOps with Argo CD and Amazon EKS

**Talk:** Zero-Downtime at Scale on AWS: AI-Driven GitOps with ArgoCD and Amazon EKS

**Story in one line:** the AI writes the change, a human merges it, Argo CD deploys it, and an
AI-guarded canary promotes it or rolls it back, while the blog stays up the whole time.

```
 "Ship v2"  ──►  Claude (Bedrock)  ──►  PR on eks_demo  ──►  human merges  ──►  Argo CD sync
                 writes the change      guardrails checked                         │
                                                                                   ▼
            stable keeps serving  ◄── rollback ◄── FAIL ┐        Argo Rollouts canary
                                                        ├── AI gate: probe canary pods,
            100% new release     ◄── promote  ◄── PASS ┘   error rate + p95, Claude explains
                                                           (25% ─► gate ─► 50% ─► gate ─► 100%)
```

## What is in the repos

| Piece | Where |
|---|---|
| AI writes the change (Bedrock script) | `ai/gitops_ai.py` |
| AI writes the change (GitHub Actions button) | `.github/workflows/ai-gitops-change.yml` |
| AI writes the change (Claude Code, live) | `CLAUDE.md` rules + `/gitops-change` command in `.claude/commands/` |
| Argo Rollouts controller | `argocd/demo/applications/argo-rollouts.yaml` |
| Canary + AI gate | `apps/frontend/components/ai-canary/` (Rollout, AnalysisTemplate, analyst script, nginx config) |
| Bedrock IAM (IRSA for the gate, OIDC role for the Action) | infra repo `modules/eks/irsa.tf`, `modules/github-oidc/main.tf` |
| Stage helpers | `ai/traffic.sh`, `ai/watch-analyst.sh` |

Design points worth saying out loud:

- **Thresholds decide, the AI explains.** The gate fails on error rate > 2% or p95 > 500 ms.
  Claude turns the numbers into a plain-English verdict, likely cause and next step.
  Set `AI_VETO=true` in the AnalysisTemplate to let the model also fail a run.
  If Bedrock is down, the gate still works on thresholds alone.
- **The AI never touches the cluster.** It can only open a PR. Argo CD is the only thing
  that applies to the cluster, and only after a human merges.
- **Guardrails are code.** `gitops_ai.py` renders the overlay and refuses any change that
  breaks `maxUnavailable: 0`, readiness probes, the PDB, the replica floor or the canary steps.
- **The migration itself is zero-downtime.** The Rollout adopts the existing Deployment
  (`workloadRef` + `scaleDown: progressively`), so moving to Argo Rollouts drops no traffic.

---

## One-time setup (the day before)

1. **Bedrock model access.** In the Bedrock console, region `ap-southeast-1`, open *Model access*
   and make sure **Claude Opus 5.5** is enabled for the account.

2. **Infra (Terraform).** In the infra repo PR, replace `GITOPS_REPO_ID` in
   `environments/demo/terraform.tfvars` (`gh api repos/arifhossen/aws-eks-zero-downtime-gitops --jq .id`), then:
   ```bash
   cd environments/demo
   terraform plan    # expect: 2 roles + 2 inline policies, nothing else changed
   terraform apply
   ```
   Creates `awscd-irsa-canary-analyst-demo` (the gate's Job) and `awscd-gha-bedrock-demo` (the Action).

3. **GitOps.** Merge the gitops PR into `eks_demo`. Argo CD installs Argo Rollouts, then adopts the
   frontend into a Rollout with 4 pods. Check:
   ```bash
   kubectl argo rollouts get rollout frontend -n awscd-demo     # Healthy, 4/4, release v1
   kubectl -n awscd-demo get deploy frontend                    # 0/0, held by Argo Rollouts
   ```

4. **Laptop tools.**
   ```bash
   brew install argoproj/tap/kubectl-argo-rollouts kustomize gh
   gh auth login
   cd aws-eks-zero-downtime-gitops
   python3 -m venv .venv && source .venv/bin/activate && pip install -r ai/requirements.txt
   export AWS_PROFILE=developersandbox AWS_REGION=ap-southeast-1
   aws eks update-kubeconfig --name awscd_eks_cluster_demo --region ap-southeast-1
   ```

5. **GitHub setting** (only for the Actions button): gitops repo > Settings > Actions > General >
   *Allow GitHub Actions to create and approve pull requests*.

6. **Optional Slack.** `kubectl -n awscd-demo create secret generic ai-canary-slack --from-literal=webhook-url=https://hooks.slack.com/services/...`

7. **Rehearse once end to end** (Acts 1 to 4 below), then put the cluster back on a clean release.
   The rehearsal also caches the analyst's Python image on the nodes, so the live gate is faster.

---

## On stage

### Screen layout

| Pane | Command |
|---|---|
| Browser tab 1 | the blog (ELB URL) |
| Browser tab 2 | Argo CD UI, app `frontend` (Rollout shows its steps; Resume / Abort actions in the menu) |
| Terminal 1 | `kubectl argo rollouts get rollout frontend -n awscd-demo --watch` |
| Terminal 2 | `ai/traffic.sh` (one line per user request: status, release, pod) |
| Terminal 3 | `ai/watch-analyst.sh` (the AI gate's verdicts) |
| Terminal 4 | the AI prompt (Claude Code, or `python ai/gitops_ai.py`) |

Tip: Argo CD polls Git every 3 minutes. After each merge, run
`argocd app get frontend --refresh` (or click *Refresh* in the UI) so the sync starts at once.

### Act 1: the AI writes the change (about 2 min)

Pick one; keep the others as backups.

- **Claude Code** (most visual):
  ```text
  claude
  > /gitops-change ship release v2 of the blog
  ```
- **Bedrock script** (shows Claude on Amazon Bedrock directly):
  ```bash
  python ai/gitops_ai.py "Ship release v2 of the blog" --pr
  ```
- **GitHub Actions button:** gitops repo > Actions > *ai-gitops-change* > Run workflow >
  `Ship release v2 of the blog`.

Show the PR: a one-line change (`RELEASE: v1 -> v2`), a risk note and a rollout plan written by
the AI. **Merge it**, then `argocd app get frontend --refresh`.

### Act 2: the AI-guarded canary promotes a good release (about 3 min)

- Terminal 1: `25%` (1 of 4 pods on v2), pause, then the AnalysisRun starts.
- Terminal 2: mostly `release=v1`, about one in four `release=v2`, **all 200**.
- Terminal 3: the gate prints `CANARY 25%: PASS`, then Claude's headline and explanation.
- Then 50%, a second gate, then 100%. Terminal 2 shows only v2, still all 200.

Line to say: *"No human watched dashboards. Every step was checked on the new pods, and the AI told us why it was safe."*

### Act 3: a bad release gets caught and rolled back (about 3 min)

```bash
python ai/gitops_ai.py "Ship release v3 with the CHAOS fault-injection switch on, to demo a bad release" --pr
```
(or `/gitops-change ship a bad release v3 with CHAOS on, for the demo`). Merge, refresh.

- 25%: one pod runs v3 and fails about 30% of page requests. Terminal 2 shows a few `503 release=v3`:
  that is the blast radius the canary limits (about 7% of requests, for under a minute).
- Terminal 3: `CANARY 25%: FAIL (error rate ~30% > 2%)` and Claude explains: v3 returns 503s on
  roughly a third of requests while the health check passes, so roll back and revert the commit.
- Terminal 1: the Rollout is **Degraded / aborted**, the canary is scaled to 0, the 4 stable pods
  still serve v2. Terminal 2 goes back to all `200 release=v2`.

Line to say: *"Kubernetes thought the pod was healthy. The AI gate didn't, and the rollback needed nobody."*

### Act 4: close the loop, Git back in sync (about 1 min)

Git still says v3, so the AI writes the revert:
```bash
python ai/gitops_ai.py "Revert the bad v3 release: back to v2 with CHAOS off" --pr
```
Merge and refresh. Argo Rollouts sees the stable template again and goes Healthy at once, without a new canary.

---

## Reset after a rehearsal

```bash
# Git: put RELEASE back to v1 and CHAOS off on eks_demo (via a PR, or the bot):
python ai/gitops_ai.py "Set the release back to v1 with CHAOS off" --pr
# If a rollout is stuck mid-way:
kubectl argo rollouts abort   frontend -n awscd-demo
kubectl argo rollouts retry rollout frontend -n awscd-demo
kubectl argo rollouts promote frontend -n awscd-demo --full     # skip the remaining steps
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `[ai] Bedrock call failed ... AccessDenied` in the gate | IRSA role not applied, or SA annotation wrong. `kubectl -n awscd-demo get sa canary-analyst -o yaml` |
| `[ai] Bedrock call failed ... model` / 403 on the model | Enable Claude Opus 5.5 in Bedrock *Model access* (ap-southeast-1) |
| `404 The model ... does not exist` | Singapore serves Opus 5.5 through **Global** routing on `bedrock-runtime`. Use the defaults (`--endpoint runtime`, model `global.anthropic.claude-opus-5-5`). `--endpoint mantle` only works where bedrock-mantle serves the model for your account |
| Gate Job stuck `Pending` / `ImagePullBackOff` | Nodes need egress to `public.ecr.aws` and PyPI; check `kubectl -n awscd-demo describe pod -l app=ai-canary-analyst` |
| Gate fails with `no-response` errors | No canary endpoints: `kubectl -n awscd-demo get endpoints frontend-canary` |
| Argo CD `frontend` sync error "no matches for kind Rollout" | Argo Rollouts not installed yet; the app retries for about 3 minutes. Check the `argo-rollouts` app |
| `gitops_ai.py`: "Change discarded, guardrails failed" | Working as designed: the AI proposed something that breaks zero downtime. Rephrase the request |
| Actions run fails at "Configure AWS credentials" | Terraform not applied, or `bedrock_github_subs` does not match the repo's OIDC subject |
| Want the gate to run faster | Lower `REQUESTS` and the `pause` durations; bake `anthropic[bedrock]` into an image instead of `pip install` |
