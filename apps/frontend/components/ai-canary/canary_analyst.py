"""AI canary analyst: the Argo Rollouts analysis Job for the frontend canary.

1. Sends REQUESTS requests (CONCURRENCY at a time) to the canary pods only.
2. Measures error rate and p95 latency and checks the page content.
3. Asks Claude on Amazon Bedrock (bedrock-runtime by default, IRSA credentials) to
   explain the result for humans: what happened, why it matters, what to do next.
4. Exits 0 (pass) or 1 (fail). A failure fails the AnalysisRun, and Argo Rollouts
   aborts the rollout: the canary is scaled away and stable keeps serving.

The thresholds decide. The model explains. With AI_VETO=true the model may also
fail a run the numbers would pass. If Bedrock is unreachable the gate still works
on thresholds alone, so an AI outage never blocks or forces a deploy.
"""

import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

CANARY_URL = os.environ.get("CANARY_URL", "http://frontend-canary").rstrip("/")
STEP = os.environ.get("CANARY_STEP", "canary")
REQUESTS = int(os.environ.get("REQUESTS", "150"))
CONCURRENCY = int(os.environ.get("CONCURRENCY", "5"))
MAX_ERROR_RATE = float(os.environ.get("MAX_ERROR_RATE", "0.02"))
MAX_P95_MS = float(os.environ.get("MAX_P95_MS", "500"))
EXPECT_TEXT = os.environ.get("EXPECT_TEXT", "")
REGION = os.environ.get("AWS_REGION", "ap-southeast-1")
# runtime: bedrock-runtime + global inference profile (works in ap-southeast-1, Global routing).
# mantle:  bedrock-mantle (Claude in Amazon Bedrock), model id without the "global." prefix.
ENDPOINT = os.environ.get("BEDROCK_ENDPOINT", "runtime")
MODEL = os.environ.get("BEDROCK_MODEL") or (
    "anthropic.claude-opus-5-5" if ENDPOINT == "mantle" else "global.anthropic.claude-opus-5-5"
)
AI_VETO = os.environ.get("AI_VETO", "false").lower() == "true"
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL", "")


def probe(_):
    """One GET against the canary. Returns (ok, status, latency_ms, release, pod, note)."""
    req = urllib.request.Request(CANARY_URL + "/", headers={"Cache-Control": "no-cache"})
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", "replace")
            ms = (time.perf_counter() - start) * 1000
            release = resp.headers.get("X-Release", "?")
            pod = resp.headers.get("X-Pod", "?")
            if EXPECT_TEXT and EXPECT_TEXT not in body:
                return False, resp.status, ms, release, pod, "content check failed"
            return True, resp.status, ms, release, pod, ""
    except urllib.error.HTTPError as e:
        ms = (time.perf_counter() - start) * 1000
        return False, e.code, ms, e.headers.get("X-Release", "?"), e.headers.get("X-Pod", "?"), ""
    except Exception as e:  # timeouts, connection refused, no endpoints
        ms = (time.perf_counter() - start) * 1000
        return False, 0, ms, "?", "?", type(e).__name__


def measure():
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        results = list(pool.map(probe, range(REQUESTS)))
    latencies = sorted(r[2] for r in results)
    errors = [r for r in results if not r[0]]
    status_counts = {}
    for r in results:
        key = str(r[1]) if r[1] else "no-response"
        if r[5]:
            key += f" ({r[5]})"
        status_counts[key] = status_counts.get(key, 0) + 1
    p95 = latencies[max(0, int(len(latencies) * 0.95) - 1)] if latencies else 0.0
    return {
        "step": STEP,
        "canary_url": CANARY_URL,
        "requests": len(results),
        "errors": len(errors),
        "error_rate": round(len(errors) / max(1, len(results)), 4),
        "p50_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "p95_ms": round(p95, 1),
        "max_ms": round(latencies[-1], 1) if latencies else 0.0,
        "status_counts": status_counts,
        "releases_seen": sorted({r[3] for r in results}),
        "canary_pods": sorted({r[4] for r in results if r[4] != "?"}),
        "thresholds": {"max_error_rate": MAX_ERROR_RATE, "max_p95_ms": MAX_P95_MS},
    }


def threshold_verdict(m):
    reasons = []
    if m["error_rate"] > MAX_ERROR_RATE:
        reasons.append(f"error rate {m['error_rate']:.1%} > {MAX_ERROR_RATE:.1%}")
    if m["p95_ms"] > MAX_P95_MS:
        reasons.append(f"p95 latency {m['p95_ms']:.0f} ms > {MAX_P95_MS:.0f} ms")
    return ("fail" if reasons else "pass"), reasons


VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "headline": {"type": "string"},
        "explanation": {"type": "string"},
        "likely_cause": {"type": "string"},
        "recommended_action": {"type": "string"},
    },
    "required": ["verdict", "headline", "explanation", "likely_cause", "recommended_action"],
    "additionalProperties": False,
}

SYSTEM = (
    "You are the SRE on call for a zero-downtime canary deployment on Amazon EKS, "
    "run by Argo Rollouts and Argo CD. You get the measurements from one canary step. "
    "Explain them for an audience at a conference: plain English, short, concrete numbers. "
    "headline: one line under 90 characters. explanation: 2 to 4 sentences. "
    "likely_cause: your best reading of the evidence, and say when it is a guess. "
    "recommended_action: what the operator should do next, such as promote, roll back, or "
    "revert the Git commit with a pull request. Set verdict to fail when the canary would "
    "hurt users, otherwise pass."
)


def ask_claude(m, gate, reasons):
    """Returns the model's structured verdict, or None if Bedrock is unavailable."""
    try:
        from anthropic import AnthropicBedrock, AnthropicBedrockMantle, BadRequestError

        # IRSA credentials via the default AWS chain
        if ENDPOINT == "mantle":
            client = AnthropicBedrockMantle(aws_region=REGION)
        else:
            client = AnthropicBedrock(aws_region=REGION)
        prompt = (
            f"Canary step: {STEP}\n"
            f"Threshold gate result: {gate}"
            + (f" ({'; '.join(reasons)})" if reasons else "")
            + "\nMeasurements (JSON):\n"
            + json.dumps(m, indent=2)
        )
        params = dict(
            model=MODEL,
            max_tokens=4000,
            system=SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": VERDICT_SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            response = client.messages.create(**params)
        except BadRequestError as e:
            if "effort" not in str(e):
                raise
            # Some Bedrock deployments reject output_config.effort: retry with the default.
            params["output_config"] = {"format": params["output_config"]["format"]}
            response = client.messages.create(**params)
        if response.stop_reason == "refusal":
            print("[ai] model declined to answer; using the threshold verdict only")
            return None
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception as e:  # never let the AI path break the gate
        print(f"[ai] Bedrock call failed ({type(e).__name__}: {e}); using the threshold verdict only")
        return None


def post_slack(final, m, ai):
    if not SLACK_WEBHOOK_URL:
        return
    icon = ":white_check_mark:" if final == "pass" else ":rotating_light:"
    text = f"{icon} *frontend canary {STEP}: {final.upper()}*  (errors {m['error_rate']:.1%}, p95 {m['p95_ms']:.0f} ms)"
    if ai:
        text += f"\n*{ai['headline']}*\n{ai['explanation']}\n_Likely cause:_ {ai['likely_cause']}\n_Next:_ {ai['recommended_action']}"
    try:
        req = urllib.request.Request(
            SLACK_WEBHOOK_URL,
            data=json.dumps({"text": text}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        print(f"[slack] post failed: {type(e).__name__}")


def main():
    print(f"== AI canary gate | step {STEP} | {REQUESTS} requests to {CANARY_URL}")
    m = measure()
    gate, reasons = threshold_verdict(m)
    print(json.dumps(m, indent=2))

    ai = ask_claude(m, gate, reasons)
    final = gate
    if ai and AI_VETO and ai["verdict"] == "fail":
        final = "fail"
        reasons.append("AI veto")

    bar = "=" * 72
    print(bar)
    print(f"  CANARY {STEP}: {final.upper()}" + (f"  ({'; '.join(reasons)})" if reasons else ""))
    print(f"  errors {m['errors']}/{m['requests']} ({m['error_rate']:.1%})   p95 {m['p95_ms']:.0f} ms   release {','.join(m['releases_seen'])}")
    if ai:
        print(bar)
        print(f"  Claude on Amazon Bedrock ({MODEL}, {ENDPOINT}):")
        print(f"  {ai['headline']}")
        print(f"  {ai['explanation']}")
        print(f"  Likely cause: {ai['likely_cause']}")
        print(f"  Next: {ai['recommended_action']}")
    print(bar)
    sys.stdout.flush()

    post_slack(final, m, ai)
    sys.exit(0 if final == "pass" else 1)


if __name__ == "__main__":
    main()
