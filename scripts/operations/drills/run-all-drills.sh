#!/usr/bin/env bash
# Runs drills A (identity degradation), B (event lag surrogate) and C (pod/AZ
# disruption surrogate) in sequence against the configured target.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "${ROOT_DIR}"
log() { echo "[drill-run-all] $*"; }
for d in a-identity-degradation b-event-lag c-az-disruption; do
  log "Running drill ${d}"
  "scripts/operations/drills/run-drill-${d}.sh"
done
log "Evidence files:"
ls -1 "${OUTPUT_DIR:-docs/operations/evidence/drills}"/DRILL-*.md | tail -n 10
