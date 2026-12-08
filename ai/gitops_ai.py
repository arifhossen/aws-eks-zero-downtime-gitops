#!/usr/bin/env python3
"""GitOps change bot: Claude on Amazon Bedrock writes the change, a human merges it.

    python ai/gitops_ai.py "Ship release v2 of the blog"            # edit files, show the diff
    python ai/gitops_ai.py "Ship release v2 of the blog" --pr       # ... and open a pull request

Flow:
  1. Reads CLAUDE.md (the rules) and the frontend manifests.
  2. Asks Claude on Amazon Bedrock (your AWS credentials) for the change as
     structured JSON: PR title, body, risk notes and full new file contents.
  3. Refuses any path outside apps/frontend/, writes the files and renders the overlay
     with kustomize.
  4. Checks the zero-downtime guardrails on the rendered manifests. Any violation
     discards the change.
  5. With --pr: branch ai/<slug>, commit, push, `gh pr create --base eks_demo`.

Argo CD deploys only after the PR is merged; Argo Rollouts then runs the AI-guarded canary.

Needs: Python 3.10+, `pip install -r ai/requirements.txt`, git, kustomize (or kubectl),
gh (for --pr), and AWS credentials allowed bedrock:InvokeModel* on the Claude
inference profile (e.g. `export AWS_PROFILE=developersandbox`).

Bedrock endpoint (--endpoint / BEDROCK_ENDPOINT):
  runtime (default)  bedrock-runtime, model global.anthropic.claude-opus-5-5. Works in every
                     region that offers Global routing, including ap-southeast-1 (Singapore).
  mantle             bedrock-mantle (Claude in Amazon Bedrock), model anthropic.claude-opus-5-5,
                     only where that endpoint serves the model for your account.
"""

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import yaml
from anthropic import AnthropicBedrock, AnthropicBedrockMantle, BadRequestError

ROOT = pathlib.Path(__file__).resolve().parent.parent
EDITABLE_PREFIX = "apps/frontend/"
OVERLAY = "apps/frontend/overlays/demo"
BASE_BRANCH = os.environ.get("GITOPS_BASE_BRANCH", "eks_demo")
CONTEXT_SUFFIXES = {".yaml", ".yml", ".template"}
DEFAULT_MODELS = {
    "runtime": "global.anthropic.claude-opus-5-5",
    "mantle": "anthropic.claude-opus-5-5",
}

CHANGE_SCHEMA = {
    "type": "object",
    "properties": {
        "branch_slug": {"type": "string", "description": "short kebab-case slug for the branch"},
        "pr_title": {"type": "string"},
        "pr_body": {"type": "string", "description": "markdown: what, why, risk, rollout/rollback"},
        "risk_level": {"type": "string", "enum": ["low", "medium", "high"]},
        "risk_notes": {"type": "array", "items": {"type": "string"}},
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "repo-relative path"},
                    "new_content": {"type": "string", "description": "the complete new file content"},
                },
                "required": ["path", "new_content"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["branch_slug", "pr_title", "pr_body", "risk_level", "risk_notes", "changes"],
    "additionalProperties": False,
}

SYSTEM = """You are a platform engineer who changes a Kubernetes cluster only through GitOps.
You receive the repository rules (CLAUDE.md), the current manifests, and a request.
Return the smallest change that does what was asked, as complete new contents for each
file you change. Change only files under apps/frontend/. Keep every zero-downtime
guardrail in CLAUDE.md. Keep existing comments and formatting in files you touch.
If the request is unsafe or breaks a guardrail, return no changes and explain why in
pr_body. The PR body must say what changed, why, the risk, and how Argo Rollouts will
roll it out (25% -> AI gate -> 50% -> AI gate -> 100%) and roll it back if the gate fails."""


def sh(*cmd, check=True, capture=True):
    r = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=capture)
    if check and r.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{r.stderr or r.stdout}")
    return r.stdout if capture else ""


def collect_context():
    files = {}
    for p in sorted((ROOT / "apps/frontend").rglob("*")):
        if p.is_file() and p.suffix in CONTEXT_SUFFIXES:
            files[str(p.relative_to(ROOT))] = p.read_text()
    rules = (ROOT / "CLAUDE.md").read_text()
    return rules, files


def make_client(endpoint, region):
    if endpoint == "mantle":
        return AnthropicBedrockMantle(aws_region=region)
    return AnthropicBedrock(aws_region=region)


def ask_claude(request, rules, files, region, model, endpoint):
    client = make_client(endpoint, region)
    listing = "\n\n".join(f"<file path=\"{k}\">\n{v}</file>" for k, v in files.items())
    user = f"<rules>\n{rules}\n</rules>\n\n<manifests>\n{listing}\n</manifests>\n\n<request>{request}</request>"
    params = dict(
        model=model,
        max_tokens=32000,
        system=SYSTEM,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": CHANGE_SCHEMA}},
        messages=[{"role": "user", "content": user}],
    )
    try:
        with client.messages.stream(**params) as stream:
            msg = stream.get_final_message()
    except BadRequestError as e:
        if "effort" not in str(e):
            raise
        # Some Bedrock deployments reject output_config.effort: retry with the model's default.
        params["output_config"] = {"format": params["output_config"]["format"]}
        with client.messages.stream(**params) as stream:
            msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        sys.exit("Claude declined this request.")
    if msg.stop_reason == "max_tokens":
        sys.exit("Claude's answer was cut off (max_tokens); try a smaller request.")
    return json.loads(next(b.text for b in msg.content if b.type == "text"))


def render():
    if shutil.which("kustomize"):
        cmd = ["kustomize", "build", OVERLAY]
    elif shutil.which("kubectl"):
        cmd = ["kubectl", "kustomize", OVERLAY]
    else:
        sys.exit("need kustomize or kubectl to render the overlay")
    r = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
    return r.returncode, r.stdout, r.stderr


def guardrail_violations(rendered):
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    by_kind = {}
    for d in docs:
        by_kind.setdefault(d["kind"], []).append(d)
    problems = []

    for dep in by_kind.get("Deployment", []):
        ru = dep["spec"].get("strategy", {}).get("rollingUpdate", {})
        if str(ru.get("maxUnavailable", "25%")) not in ("0", "0%"):
            problems.append("Deployment rollingUpdate.maxUnavailable must stay 0")
        for c in dep["spec"]["template"]["spec"]["containers"]:
            if "readinessProbe" not in c:
                problems.append(f"container {c['name']} lost its readinessProbe")
    pdbs = by_kind.get("PodDisruptionBudget", [])
    if not pdbs or any(int(str(p["spec"].get("minAvailable", 0)).rstrip("%") or 0) < 1 for p in pdbs):
        problems.append("PodDisruptionBudget with minAvailable >= 1 is required")
    for hpa in by_kind.get("HorizontalPodAutoscaler", []):
        if hpa["spec"].get("minReplicas", 1) < 2:
            problems.append("HPA minReplicas must be at least 2")
    rollouts = by_kind.get("Rollout", [])
    if not rollouts:
        problems.append("the Argo Rollouts canary (Rollout frontend) must stay")
    for ro in rollouts:
        steps = ro["spec"].get("strategy", {}).get("canary", {}).get("steps", [])
        if not any("analysis" in s for s in steps):
            problems.append("Rollout canary steps must keep the ai-canary-gate analysis")
        if steps and steps[0].get("setWeight") == 100:
            problems.append("Rollout must not jump straight to 100%")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("request", help='what to change, e.g. "ship release v2 of the blog"')
    ap.add_argument("--pr", action="store_true", help="commit, push and open a pull request")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "ap-southeast-1"))
    ap.add_argument("--endpoint", choices=["runtime", "mantle"], default=os.environ.get("BEDROCK_ENDPOINT", "runtime"))
    ap.add_argument("--model", default=os.environ.get("BEDROCK_MODEL"), help="default depends on --endpoint")
    args = ap.parse_args()
    args.model = args.model or DEFAULT_MODELS[args.endpoint]

    if sh("git", "status", "--porcelain", "--", "apps/frontend").strip():
        sys.exit("apps/frontend has uncommitted changes; commit or stash them first")

    rules, files = collect_context()
    print(f"Asking {args.model} on Amazon Bedrock ({args.endpoint}, {args.region}) ...")
    plan = ask_claude(args.request, rules, files, args.region, args.model, args.endpoint)

    print(f"\n  {plan['pr_title']}   [risk: {plan['risk_level']}]")
    for note in plan["risk_notes"]:
        print(f"   - {note}")
    if not plan["changes"]:
        print("\nNo changes proposed:\n" + plan["pr_body"])
        return 1

    originals = {}
    for ch in plan["changes"]:
        rel = os.path.normpath(ch["path"])
        target = (ROOT / rel).resolve()
        if not rel.startswith(EDITABLE_PREFIX) or ROOT.resolve() not in target.parents:
            sys.exit(f"refusing to write outside {EDITABLE_PREFIX}: {ch['path']}")
        originals[target] = target.read_text() if target.exists() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        content = ch["new_content"] if ch["new_content"].endswith("\n") else ch["new_content"] + "\n"
        target.write_text(content)

    code, out, err = render()
    problems = [f"kustomize build failed: {err.strip()}"] if code else guardrail_violations(out)
    if problems:
        for target, old in originals.items():
            target.unlink() if old is None else target.write_text(old)
        print("\nChange discarded, guardrails failed:")
        for p in problems:
            print(f"   x {p}")
        return 2
    print("\nRendered OK, zero-downtime guardrails pass.\n")
    print(sh("git", "--no-pager", "diff", "--stat") + sh("git", "--no-pager", "diff"))

    if not args.pr:
        print("Dry run: files changed locally. Re-run with --pr to open a pull request.")
        return 0

    slug = re.sub(r"[^a-z0-9-]+", "-", plan["branch_slug"].lower()).strip("-")[:40] or "change"
    branch = f"ai/{slug}-{dt.datetime.now(dt.timezone.utc):%m%d%H%M}"
    sh("git", "checkout", "-b", branch)
    sh("git", "add", "--", *[str(t.relative_to(ROOT.resolve())) for t in originals])
    body = (
        plan["pr_body"]
        + "\n\n**Risk:** " + plan["risk_level"]
        + "".join(f"\n- {n}" for n in plan["risk_notes"])
        + f"\n\n---\n_Change written by Claude ({args.model}) on Amazon Bedrock from the request:_ "
        + f"\"{args.request}\". _Rendered and checked against the zero-downtime guardrails. "
        + "Argo CD deploys it after a human merges this PR._"
    )
    sh("git", "commit", "-m", plan["pr_title"], "-m", f"Requested: {args.request}\nGenerated by Claude on Amazon Bedrock.")
    sh("git", "push", "-u", "origin", branch, capture=False)
    url = sh("gh", "pr", "create", "--base", BASE_BRANCH, "--head", branch, "--title", plan["pr_title"], "--body", body)
    print(f"\nPull request: {url.strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
