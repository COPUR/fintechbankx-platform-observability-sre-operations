#!/usr/bin/env bash
# Regenerate SLO rules from slo/*.yaml with Sloth, then render every rule file
# under prometheus/rules into PrometheusRule CRs for the kustomize base.
# Usage: scripts/rules/generate.sh            (needs sloth v0.11.0 on PATH or $SLOTH)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SLOTH="${SLOTH:-sloth}"
cd "${ROOT}"

expected="v0.11.0"
actual="$("${SLOTH}" version 2>/dev/null | tr -d '[:space:]')"
if [ "${actual}" != "${expected}" ]; then
  echo "sloth ${expected} required (found '${actual:-none}')" >&2
  exit 1
fi

rm -f prometheus/rules/generated/slo-*.rules.yml
for spec in slo/*.yaml; do
  sid="$(basename "${spec}" .yaml)"
  "${SLOTH}" generate --input "${spec}" --out "prometheus/rules/generated/slo-${sid}.rules.yml" >/dev/null 2>&1
done

python3 scripts/rules/rules_tool.py render
