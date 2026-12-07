# aws-eks-zero-downtime-gitops

GitOps manifest repository for the AWS Community Day EKS demo. Demo and prod are SEPARATE EKS
clusters in SEPARATE regions, each running its own ArgoCD. ArgoCD is the only actor
that applies to a cluster; CI (in each app repo) builds images, pushes to the region's
ECR by commit SHA, and bumps the image tag on the matching branch of this repo.

| Environment | Cluster              | Region                    | Branch   | ECR region     |
|-------------|----------------------|---------------------------|----------|----------------|
| demo        | awscd_eks_cluster_demo  | us-east-1 (N. Virginia)   | eks_demo  | us-east-1      |
| prod        | awscd_eks_cluster_prod | ap-southeast-1 (Singapore)| eks_prod | ap-southeast-1 |

## AI-driven GitOps demo

The demo frontend ships through an **AI-guarded canary** (Argo Rollouts + Claude on Amazon Bedrock),
and changes can be **written by AI** as pull requests (`ai/gitops_ai.py`, the `ai-gitops-change`
workflow, or Claude Code with `/gitops-change`). Stage runbook: [docs/ai-driven-gitops-demo.md](docs/ai-driven-gitops-demo.md).

## Namespaces per environment

Workload ns `awscd-demo` / `awscd-prod`; monitoring ns `monitoring-demo` / `monitoring-prod`; ArgoCD control ns `argocd` (per cluster). Kubernetes namespaces use hyphens, not underscores.

## Layout

    apps/<app>/base/                  # deployment, service, ingress, hpa, pdb
    apps/<app>/overlays/{demo,prod}/  # namespace awscd-<env>, region ECR image, ingress host, hpa bounds, patches
    argocd/demo/{projects,applications}/  # demo cluster ArgoCD: apps + monitoring (us-east-1 buckets)
    argocd/prod/{projects,applications}/  # prod cluster ArgoCD: apps + monitoring (ap-southeast-1 buckets)
    root-app-demo.yaml               # app-of-apps for the DEMO cluster ArgoCD
    root-app-prod.yaml               # app-of-apps for the PROD cluster ArgoCD

Apps: frontend (Next.js, :3000).
Each cluster ArgoCD deploys in-cluster (destination kubernetes.default.svc); there is no
cross-cluster registration.

## Branch model (branch per environment)

- demo overlays + argocd/demo live on branch `eks_demo`  (demo ArgoCD tracks eks_demo)
- prod overlays + argocd/prod live on branch `eks_prod` (prod ArgoCD tracks eks_prod)

Create the branches before first sync:

    git checkout -b eks_demo  && git push -u origin eks_demo
    git checkout -b eks_prod && git push -u origin eks_prod

## Bootstrap (run once per cluster, in that cluster's context)

    # DEMO cluster
    kubectl config use-context awscd-demo
    argocd repo add git@github.com:arifhossen/aws-eks-zero-downtime-gitops.git --ssh-private-key-path ~/.ssh/awscd_gitops_deploy
    kubectl apply -f root-app-demo.yaml

    # PROD cluster
    kubectl config use-context awscd-prod
    argocd repo add git@github.com:arifhossen/aws-eks-zero-downtime-gitops.git --ssh-private-key-path ~/.ssh/awscd_gitops_deploy
    kubectl apply -f root-app-prod.yaml

## Replace before first sync (placeholders)

- Ingress hosts: *.awscommunityday.io -> real hostnames per env (ACM cert per region).
- IRSA role ARNs: awscd-irsa-loki-demo / awscd-irsa-tempo-demo (us-east-1), awscd-irsa-loki-prod / awscd-irsa-tempo-prod (ap-southeast-1).
- Helm chart versions: REPLACE_WITH_CHART_VERSION.
- Secrets Manager keys: demo/awscd/<app> in us-east-1, prod/awscd/<app> in ap-southeast-1.

## Validate locally

    kustomize build apps/frontend/overlays/demo
    kustomize build apps/frontend/overlays/prod

Demo
