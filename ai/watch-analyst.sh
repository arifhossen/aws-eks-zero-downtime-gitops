#!/usr/bin/env bash
# Follow the AI canary analyst: streams the logs of each analysis Job as it starts.
# Usage: ai/watch-analyst.sh [namespace]
NS="${1:-awscd-demo}"
seen=""
echo "Waiting for AI canary analysis Jobs in $NS ... (Ctrl-C to stop)"
while true; do
  pod=$(kubectl -n "$NS" get pods -l app=ai-canary-analyst \
        --sort-by=.metadata.creationTimestamp -o jsonpath='{.items[-1:].metadata.name}' 2>/dev/null)
  if [ -n "$pod" ] && [ "$pod" != "$seen" ]; then
    seen="$pod"
    echo; echo "### $pod"
    kubectl -n "$NS" wait --for=condition=Ready "pod/$pod" --timeout=120s >/dev/null 2>&1 || true
    kubectl -n "$NS" logs -f "$pod" 2>/dev/null | grep -v '^\s*"\|^\s*[{}\]]\|^\s*\],\?$'
  fi
  sleep 2
done
