#!/usr/bin/env bash
# Local and CI validation for the observability repo. Never applies anything.
#
#   scripts/validate/validate-all.sh [rules|dashboards|manifests|charts|all]
#
# Tools (CI installs pinned versions; locally put them on PATH):
#   promtool 2.54.1, amtool and alertmanager 0.27.0, sloth 0.11.0, yace 0.61.2, otelcol-contrib 0.111.0,
#   loki 3.1.1, tempo 2.6.0,
#   helm 3.16, helmfile 0.169.1, kustomize 5.x, kubeconform 0.6.x, python3 + PyYAML.
# A missing sloth, loki, tempo, otelcol-contrib or alertmanager fails the run. On a local run
# only, FBX_SKIP_MISSING_TOOLS=1 skips those steps instead (ignored when CI=true).
# charts: renders the helmfile per environment, validates the collector, Loki and
# Tempo configs and runs the telemetry redaction test (scripts/validate/otel_privacy_test.py,
# with --mutants: every privacy rule must be needed by a fixture) on the rendered
# agent and gateway collector configs. Set CHARTS_DIR to a directory
# holding the unpacked charts (kube-prometheus-stack/, loki/, ...) to render
# offline with `helm template` instead of fetching from the chart repositories.
# The Grafana SSO check (scripts/validate/grafana_oauth_check.py) compares the
# rendered [auth.generic_oauth] with client svc-obs-grafana; set
# FBX_IDENTITY_REALM to the identity repo's realm/fintechbankx-realm.json to
# check against the realm itself instead of the pinned contract. Set
# FBX_IDENTITY_KEYCLOAK_CR to the identity repo's deploy/kustomize/base/keycloak.yaml
# to check that Keycloak logs admin-event representations
# (scripts/validate/keycloak_events_check.py); without it the pinned contract
# scripts/validate/contracts/identity-keycloak-event-logging.yaml is checked.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${ROOT}"
OUT="${OUT:-${ROOT}/build/validate}"
K8S_VERSION="${K8S_VERSION:-1.30.0}"
mkdir -p "${OUT}"
step() { echo; echo "==> $*"; }
have() { command -v "$1" >/dev/null 2>&1; }
# need <tool> <what>: true when the tool is on PATH. A missing tool fails the run
# unless FBX_SKIP_MISSING_TOOLS=1 is set on a local run (never honoured when
# CI=true): then the step is skipped with a message.
need() {
  have "$1" && return 0
  if [ "${FBX_SKIP_MISSING_TOOLS:-}" = "1" ] && [ "${CI:-}" != "true" ]; then
    echo "SKIPPED (FBX_SKIP_MISSING_TOOLS=1): $1 not on PATH, $2 not run"
    return 1
  fi
  echo "$1 not on PATH: $2 cannot run (install it, or set FBX_SKIP_MISSING_TOOLS=1 for a local run)" >&2
  exit 1
}

KUBECONFORM_ARGS=(-strict -summary -kubernetes-version "${K8S_VERSION}"
  -schema-location default
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json')

rules() {
  step "promtool check rules"
  promtool check rules prometheus/rules/*.rules.yml prometheus/rules/generated/*.rules.yml
  step "promtool test rules"
  promtool test rules prometheus/tests/*.test.yml
  step "AMP remote write keeps every event-publication alert input"
  python3 scripts/validate/amp_keep_check.py
  if need loki "the Loki rule test"; then
    step "Loki alerting rules on Keycloak admin-event fixtures (local Loki)"
    python3 scripts/validate/loki_rules_test.py
  fi
  step "identity Keycloak CR logs what the admin-event alert reads"
  python3 scripts/validate/keycloak_events_check.py --self-test
  python3 scripts/validate/keycloak_events_check.py --contract
  if [ -n "${FBX_IDENTITY_KEYCLOAK_CR:-}" ]; then
    python3 scripts/validate/keycloak_events_check.py --keycloak-cr "${FBX_IDENTITY_KEYCLOAK_CR}"
  else
    echo "FBX_IDENTITY_KEYCLOAK_CR not set: pinned contract checked, identity Keycloak CR not (set it to the identity repo's deploy/kustomize/base/keycloak.yaml)"
  fi
  if [ -n "${SLOTH:-}" ] || need sloth "the SLO regeneration drift check"; then
    step "SLO rules up to date with slo/*.yaml (sloth)"
    scripts/rules/generate.sh
    git diff --exit-code -- prometheus/rules/generated deploy/kustomize/base/prometheus-rules
  fi
  step "alert metadata, runbooks and rendered PrometheusRule CRs"
  python3 scripts/rules/rules_tool.py check
  step "platform failure mode and business continuity review & audit trail (PLT-769 / PLT-776)"
  FBX_AUDIT_EXPORT_PATH="${OUT}/continuity-audit-trail.json" python3 scripts/validate/failure_mode_continuity_check.py
  python3 scripts/validate/failure_mode_continuity_check.py --verify-audit-trail "${OUT}/continuity-audit-trail.json"
  step "platform observability requirements traceability audit (PLT-780)"
  python3 scripts/validate/observability_traceability_check.py
  step "platform service objective ownership and recovery documentation audit (PLT-798)"
  python3 scripts/validate/service_slo_ownership_check.py
  step "amtool check-config, routing cases and inhibition cases (alertmanager.config from kube-prometheus-stack values)"
  python3 -c 'import sys,yaml; v=yaml.safe_load(open("deploy/values/kube-prometheus-stack.yaml")); yaml.safe_dump(v["alertmanager"]["config"], sys.stdout)' > "${OUT}/alertmanager.yaml"
  if need alertmanager "the Alertmanager inhibition cases"; then
    python3 scripts/validate/alertmanager_routes_test.py --config "${OUT}/alertmanager.yaml"
  else
    python3 scripts/validate/alertmanager_routes_test.py --config "${OUT}/alertmanager.yaml" --skip-inhibit
  fi
}

dashboards() {
  step "Grafana dashboard lint"
  python3 scripts/validate/lint_dashboards.py --emit-promql "${OUT}/dashboard-queries.json"
  step "dashboard PromQL parses"
  promtool check rules "${OUT}/dashboard-queries.json"
}

manifests() {
  step "YACE config"
  yace verify-config --config.file deploy/kustomize/base/yace/config.yml
  for env in dev staging prod; do
    step "kustomize build + kubeconform (${env})"
    kustomize build "deploy/kustomize/overlays/${env}/prereqs" > "${OUT}/prereqs-${env}.yaml"
    kustomize build "deploy/kustomize/overlays/${env}" > "${OUT}/platform-${env}.yaml"
    kubeconform "${KUBECONFORM_ARGS[@]}" "${OUT}/prereqs-${env}.yaml" "${OUT}/platform-${env}.yaml"
    step "scrape configs keep the services' own squad label (${env})"
    python3 scripts/validate/scrape_labels_check.py "${OUT}/platform-${env}.yaml"
  done
}

charts() {
  export FBX_AWS_ACCOUNT_ID="${FBX_AWS_ACCOUNT_ID:-111122223333}"
  export FBX_EKS_CLUSTER_NAME="${FBX_EKS_CLUSTER_NAME:-fbx-validate}"
  export FBX_IDENTITY_HOST="${FBX_IDENTITY_HOST:-identity.example.invalid}"
  export FBX_AMP_WORKSPACE_ID="${FBX_AMP_WORKSPACE_ID:-ws-validate}"
  # Without a cluster, charts cannot discover API versions; declare the target ones.
  HELM_CAPS=(--kube-version "${K8S_VERSION}" --api-versions policy/v1/PodDisruptionBudget
    --api-versions autoscaling/v2/HorizontalPodAutoscaler --api-versions monitoring.coreos.com/v1)
  declare -A chart=([kube-prometheus-stack]=kube-prometheus-stack [loki]=loki [tempo]=tempo-distributed
    [otel-gateway]=opentelemetry-collector [otel-collector]=opentelemetry-collector [grafana]=grafana)
  for env in dev staging prod; do
    step "render charts (${env})"
    rm -rf "${OUT:?}/charts-${env}"; mkdir -p "${OUT}/charts-${env}"
    if [ -n "${CHARTS_DIR:-}" ]; then
      helmfile -f deploy/helmfile.yaml.gotmpl -e "${env}" write-values --skip-deps \
        --output-file-template "${OUT}/values-${env}/{{ .Release.Name }}.yaml" >/dev/null
      for r in "${!chart[@]}"; do
        helm template "${r}" "${CHARTS_DIR}/${chart[$r]}" -n observability "${HELM_CAPS[@]}" \
          -f "${OUT}/values-${env}/${r}.yaml" > "${OUT}/charts-${env}/${r}.yaml"
      done
    else
      helmfile -f deploy/helmfile.yaml.gotmpl -e "${env}" template --skip-tests --args "${HELM_CAPS[*]}" \
        --output-dir "${OUT}/charts-${env}" --output-dir-template '{{ .OutputDir }}/{{ .Release.Name }}' >/dev/null
    fi
    step "kubeconform rendered charts (${env})"
    find "${OUT}/charts-${env}" -name '*.yaml' -print0 | grep -zv 'relay.yaml$' | xargs -0 kubeconform "${KUBECONFORM_ARGS[@]}"
    step "Grafana SSO: requested scopes and role claim match client svc-obs-grafana (${env})"
    grafana_rendered="${OUT}/charts-${env}/grafana"
    [ -e "${grafana_rendered}" ] || grafana_rendered="${grafana_rendered}.yaml"
    python3 scripts/validate/grafana_oauth_check.py --chart "${grafana_rendered}"
    if need otelcol-contrib "collector config validation and the telemetry redaction test"; then
      step "otelcol-contrib validate (${env})"
      python3 - "${OUT}/charts-${env}" <<'PY'
import glob, os, sys, yaml
root = sys.argv[1]
for f in glob.glob(os.path.join(root, "**", "*.yaml"), recursive=True):
    for d in yaml.safe_load_all(open(f)):
        if d and d.get("kind") == "ConfigMap" and "relay" in (d.get("data") or {}) \
                and d["metadata"]["name"].startswith("otel-"):
            # file_storage needs its hostPath directory; point it at a scratch dir for validation.
            scratch = os.path.join(root, "otelcol-storage")
            os.makedirs(scratch, exist_ok=True)
            cfg = d["data"]["relay"].replace("/var/lib/otelcol", scratch)
            open(os.path.join(root, d["metadata"]["name"] + ".relay.yaml"), "w").write(cfg)
PY
      for cfg in "${OUT}/charts-${env}"/otel-*.relay.yaml; do
        # sigv4auth resolves AWS credentials at start-up; give it inert static
        # values so validation never reaches for EC2 instance metadata.
        AWS_ACCESS_KEY_ID=validate AWS_SECRET_ACCESS_KEY=validate AWS_REGION=me-central-1 AWS_EC2_METADATA_DISABLED=true \
          MY_POD_IP=127.0.0.1 K8S_NODE_NAME=validate K8S_CLUSTER_NAME=validate otelcol-contrib validate --config="${cfg}"
        echo "valid: $(basename "${cfg}")"
      done
      step "telemetry redaction test: synthetic spans and logs through the privacy processors (${env})"
      python3 scripts/validate/otel_privacy_test.py \
        --agent "${OUT}/charts-${env}/otel-collector-agent.relay.yaml" \
        --gateway "${OUT}/charts-${env}/otel-gateway.relay.yaml" \
        --workdir "${OUT}/otel-privacy-${env}" --mutants
    fi
    python3 - "${OUT}/charts-${env}" <<'PY'
import glob, os, sys, yaml
root = sys.argv[1]
for f in glob.glob(os.path.join(root, "**", "*.yaml"), recursive=True):
    for d in yaml.safe_load_all(open(f)):
        data = (d or {}).get("data") or {}
        if d and d.get("kind") == "ConfigMap":
            if d["metadata"]["name"] == "loki" and "config.yaml" in data:
                open(os.path.join(root, "loki.config"), "w").write(data["config.yaml"])
            if d["metadata"]["name"] == "tempo-config" and "tempo.yaml" in data:
                open(os.path.join(root, "tempo.config"), "w").write(data["tempo.yaml"])
PY
    if need loki "Loki config verification"; then
      step "loki -verify-config (${env})"
      loki -config.file="${OUT}/charts-${env}/loki.config" -target=write -verify-config
    fi
    if need tempo "Tempo config verification"; then
      step "tempo -config.verify (${env})"
      tempo -config.file="${OUT}/charts-${env}/tempo.config" -config.verify=true
    fi
  done
}

case "${1:-all}" in
  rules) rules ;;
  dashboards) dashboards ;;
  manifests) manifests ;;
  charts) charts ;;
  all) rules; dashboards; manifests; charts ;;
  *) echo "unknown target $1" >&2; exit 2 ;;
esac
echo; echo "validation '${1:-all}' passed"
