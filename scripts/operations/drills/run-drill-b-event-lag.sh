#!/usr/bin/env bash
set -euo pipefail
# Ported from the monolith (scripts/operations/st039). Synthetic fault injection with an
# Istio VirtualService against a target service; needs kubectl access and a "sleep"
# client pod in NAMESPACE. Writes a markdown evidence file; it does not judge SLOs:
# attach the fbx-slo-burn dashboard and alert history for the drill window.

NAMESPACE="${NAMESPACE:-lending}"
TARGET_HOST="${TARGET_HOST:-loan-lifecycle-service.lending.svc.cluster.local}"
# Default probe: the unauthenticated readiness endpoint on the management port.
TARGET_PORT="${TARGET_PORT:-8081}"
DRILL_ENVIRONMENT="${DRILL_ENVIRONMENT:-unspecified}"
SLEEP_DEPLOYMENT="${SLEEP_DEPLOYMENT:-sleep}"
SLEEP_CONTAINER="${SLEEP_CONTAINER:-sleep}"
TARGET_URL="${TARGET_URL:-http://${TARGET_HOST}:${TARGET_PORT}/actuator/health/readiness}"
OUTPUT_DIR="${OUTPUT_DIR:-docs/operations/evidence/drills}"
DRILL_ID="B_EVENT_LAG"
TIMESTAMP="$(date -u +"%Y%m%dT%H%M%SZ")"
EVIDENCE_FILE="${OUTPUT_DIR}/DRILL-B-${TIMESTAMP}.md"
FAULT_NAME="fbx-drill-b-lag-fault"
FAULT_FILE="$(mktemp)"

log() { echo "[drill-drill-b] $*"; }
err() { echo "[drill-drill-b][error] $*" >&2; }

require_cmd() {
  local cmd="$1"
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    err "Missing required command: ${cmd}"
    exit 1
  fi
}

cleanup() {
  kubectl delete virtualservice "${FAULT_NAME}" -n "${NAMESPACE}" --ignore-not-found >/dev/null 2>&1 || true
  rm -f "${FAULT_FILE}"
}
trap cleanup EXIT

require_cmd kubectl
require_cmd awk
require_cmd sort
require_cmd mkdir

mkdir -p "${OUTPUT_DIR}"

probe_parallel() {
  local request_count="$1"
  local max_time="$2"
  kubectl exec "deploy/${SLEEP_DEPLOYMENT}" -n "${NAMESPACE}" -c "${SLEEP_CONTAINER}" -- \
    sh -c "for i in \$(seq 1 ${request_count}); do (curl -s -o /dev/null -w '%{http_code} %{time_total}\n' --max-time ${max_time} '${TARGET_URL}' || echo '000 ${max_time}') & done; wait"
}

summarize_probe_file() {
  local input_file="$1"
  local prefix="$2"
  local total success failure avg p95 lagged
  total="$(wc -l < "${input_file}" | tr -d ' ')"
  success="$(awk '$1 ~ /^2[0-9][0-9]$/ {ok++} END {print ok+0}' "${input_file}")"
  failure="$((total-success))"
  avg="$(awk '{sum+=$2} END {if (NR>0) printf "%.3f", sum/NR; else print "0.000"}' "${input_file}")"
  p95="$(awk '{print $2}' "${input_file}" | sort -n | awk '{a[NR]=$1} END {if (NR==0) {print "0.000"} else {idx=int((NR*95+99)/100); if (idx<1) idx=1; if (idx>NR) idx=NR; printf "%.3f", a[idx]}}')"
  lagged="$(awk '$2 >= 1.000 {n++} END {print n+0}' "${input_file}")"

  eval "${prefix}_total='${total}'"
  eval "${prefix}_success='${success}'"
  eval "${prefix}_failure='${failure}'"
  eval "${prefix}_avg='${avg}'"
  eval "${prefix}_p95='${p95}'"
  eval "${prefix}_lagged='${lagged}'"
}

create_lag_fault_policy() {
  cat > "${FAULT_FILE}" <<EOF
apiVersion: networking.istio.io/v1beta1
kind: VirtualService
metadata:
  name: ${FAULT_NAME}
  namespace: ${NAMESPACE}
spec:
  hosts:
  - ${TARGET_HOST}
  gateways:
  - mesh
  http:
  - fault:
      delay:
        fixedDelay: 1800ms
        percentage:
          value: 100
    route:
    - destination:
        host: ${TARGET_HOST}
        port:
          number: ${TARGET_PORT}
EOF
}

START_TS="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
START_EPOCH="$(date +%s)"

log "Capturing baseline throughput probe"
BASELINE_RAW="$(mktemp)"
probe_parallel 30 5 > "${BASELINE_RAW}"
summarize_probe_file "${BASELINE_RAW}" baseline

log "Applying lag fault policy"
create_lag_fault_policy
kubectl apply -f "${FAULT_FILE}" >/dev/null
sleep 3

INJECTED_RAW="$(mktemp)"
probe_parallel 60 5 > "${INJECTED_RAW}"
summarize_probe_file "${INJECTED_RAW}" injected

log "Removing lag fault and validating recovery"
kubectl delete -f "${FAULT_FILE}" >/dev/null
RECOVERY_RAW="$(mktemp)"
probe_parallel 30 5 > "${RECOVERY_RAW}"
summarize_probe_file "${RECOVERY_RAW}" recovery

END_TS="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
END_EPOCH="$(date +%s)"
DURATION_SEC="$((END_EPOCH-START_EPOCH))"

cat > "${EVIDENCE_FILE}" <<EOF
# Resilience drill evidence

- Evidence ID: \`DRILL-EVID-${TIMESTAMP}-B\`
- Drill: \`${DRILL_ID}\`
- Environment: \`${DRILL_ENVIRONMENT}\`
- Start (UTC): \`${START_TS}\`
- End (UTC): \`${END_TS}\`
- Duration (seconds): \`${DURATION_SEC}\`

## Objective

Validate lag detection and recovery using a synthetic delayed dependency path representing event-stream lag effects.

## Execution Summary

| Phase | Requests | Success | Failure | Avg Latency (s) | p95 Latency (s) | Requests >=1s |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | ${baseline_total} | ${baseline_success} | ${baseline_failure} | ${baseline_avg} | ${baseline_p95} | ${baseline_lagged} |
| Injected Lag | ${injected_total} | ${injected_success} | ${injected_failure} | ${injected_avg} | ${injected_p95} | ${injected_lagged} |
| Recovery | ${recovery_total} | ${recovery_success} | ${recovery_failure} | ${recovery_avg} | ${recovery_p95} | ${recovery_lagged} |

## Containment Assessment

- Lag signal increase observed under fault: \`$( [ "${injected_lagged}" -gt "${baseline_lagged}" ] && echo "Yes" || echo "No" )\`
- Uncontrolled failure cascade observed: \`not measured by this script; confirm from SLO burn and ServiceAllInstancesDown alerts\`
- Recovery to near-baseline latency observed: \`$(awk -v rec="${recovery_avg}" -v base="${baseline_avg}" 'BEGIN {if (rec <= (base*1.5)) print "Yes"; else print "No"}')\`

## Notes

- This is a local synthetic lag simulation, not a full Kafka consumer lag drill.
- Production validation must use real event topic lag injection and consumer throttling in staging/prod-dr.
EOF

rm -f "${BASELINE_RAW}" "${INJECTED_RAW}" "${RECOVERY_RAW}"

log "Drill B evidence created: ${EVIDENCE_FILE}"
