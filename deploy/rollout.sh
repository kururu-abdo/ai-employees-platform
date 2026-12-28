#!/usr/bin/env bash
# Usage: bash deploy/rollout.sh CONTEXT employees-staging IMAGE@sha256:...
set -euo pipefail
context=${1:?supply the kubectl context}
namespace=${2:?supply the target namespace}
image=${3:?supply a registry image by digest}
[[ "$namespace" == employees-staging || "$namespace" == employees-production ]] || exit 2
[[ "$image" =~ ^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]] || exit 2
cd "$(dirname "$0")"
k() { kubectl --context "$context" --namespace "$namespace" "$@"; }
render() { sed "s|IMAGE_DIGEST|$image|g" "$1"; }
for secret in registry-pull employees-runtime employees-migration; do
  k get secret "$secret" -o name
done
render k8s/schema.yaml | k create --dry-run=server -f -
render k8s/platform.yaml | k apply --dry-run=server -f -
if [[ "${PREFLIGHT_ONLY:-0}" == 1 ]]; then exit 0; fi
if [[ "$namespace" == employees-production && "${APPROVED_DIGEST:-}" != "$image" ]]; then
  echo "Set APPROVED_DIGEST to the full approved staging image reference." >&2
  exit 2
fi
job=$(render k8s/schema.yaml | k create -f - -o name)
echo "Waiting for $job"
k wait --for=condition=complete --timeout=320s "$job"
render k8s/platform.yaml | k apply -f -
k rollout status deployment/employees --timeout=420s
for attempt in {1..60}; do
  count=$(k get deployment employees -o jsonpath='{.status.availableReplicas}')
  if [[ "${count:-0}" -ge 3 ]]; then break; fi
  sleep 2
done
[[ "${count:-0}" -ge 3 ]] || { echo 'Fewer than three available pods' >&2; exit 1; }
k get pods -l app=employees -o wide
k get hpa employees
