#!/usr/bin/env bash
# Live user traffic through the public ELB: one line per request with the HTTP status,
# the release that answered and the pod. Proves zero downtime and shows the canary split.
# Usage: ai/traffic.sh [namespace]
NS="${1:-awscd-demo}"
ELB=$(kubectl -n "$NS" get svc frontend -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')
echo "Hitting http://$ELB/ (Ctrl-C to stop)"
while true; do
  curl -s -o /dev/null --max-time 3 \
    -w '%{http_code}  release=%header{x-release}  pod=%header{x-pod}\n' "http://$ELB/" \
    || echo "000  (no response)"
  sleep 0.25
done
