#!/usr/bin/env bash
# Install the pinned validation toolchain from upstream GitHub releases into $1
# (default ./build/tools/bin). Used by .github/workflows/observability-validation.yml.
set -euo pipefail
BIN="${1:-build/tools/bin}"
mkdir -p "${BIN}"
BIN="$(cd "${BIN}" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT

PROMETHEUS_VERSION=2.54.1
ALERTMANAGER_VERSION=0.27.0
SLOTH_VERSION=0.11.0
YACE_VERSION=0.61.2
OTELCOL_VERSION=0.111.0
LOKI_VERSION=3.1.1
TEMPO_VERSION=2.6.0
HELMFILE_VERSION=0.169.1
KUSTOMIZE_VERSION=5.4.3
KUBECONFORM_VERSION=0.6.7

gh_dl() { curl -sSfL --retry 3 -o "$2" "https://github.com/$1"; }

echo "promtool ${PROMETHEUS_VERSION}"
f="prometheus-${PROMETHEUS_VERSION}.linux-amd64.tar.gz"
gh_dl "prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/${f}" "${TMP}/${f}"
gh_dl "prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/sha256sums.txt" "${TMP}/prom.sha256"
(cd "${TMP}" && grep " ${f}\$" prom.sha256 | sha256sum -c -)
tar -xzf "${TMP}/${f}" -C "${TMP}" "prometheus-${PROMETHEUS_VERSION}.linux-amd64/promtool"
install "${TMP}/prometheus-${PROMETHEUS_VERSION}.linux-amd64/promtool" "${BIN}/promtool"

echo "amtool and alertmanager ${ALERTMANAGER_VERSION}"
f="alertmanager-${ALERTMANAGER_VERSION}.linux-amd64.tar.gz"
gh_dl "prometheus/alertmanager/releases/download/v${ALERTMANAGER_VERSION}/${f}" "${TMP}/${f}"
gh_dl "prometheus/alertmanager/releases/download/v${ALERTMANAGER_VERSION}/sha256sums.txt" "${TMP}/am.sha256"
(cd "${TMP}" && grep " ${f}\$" am.sha256 | sha256sum -c -)
tar -xzf "${TMP}/${f}" -C "${TMP}" "alertmanager-${ALERTMANAGER_VERSION}.linux-amd64/amtool" \
  "alertmanager-${ALERTMANAGER_VERSION}.linux-amd64/alertmanager"
install "${TMP}/alertmanager-${ALERTMANAGER_VERSION}.linux-amd64/amtool" "${BIN}/amtool"
# alertmanager runs the inhibition cases (scripts/validate/alertmanager_routes_test.py)
install "${TMP}/alertmanager-${ALERTMANAGER_VERSION}.linux-amd64/alertmanager" "${BIN}/alertmanager"

echo "sloth ${SLOTH_VERSION}"
gh_dl "slok/sloth/releases/download/v${SLOTH_VERSION}/sloth-linux-amd64" "${TMP}/sloth"
install "${TMP}/sloth" "${BIN}/sloth"

echo "yace ${YACE_VERSION}"
f="yet-another-cloudwatch-exporter_${YACE_VERSION}_Linux_x86_64.tar.gz"
gh_dl "prometheus-community/yet-another-cloudwatch-exporter/releases/download/v${YACE_VERSION}/${f}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" yace
install "${TMP}/yace" "${BIN}/yace"

echo "otelcol-contrib ${OTELCOL_VERSION}"
f="otelcol-contrib_${OTELCOL_VERSION}_linux_amd64.tar.gz"
gh_dl "open-telemetry/opentelemetry-collector-releases/releases/download/v${OTELCOL_VERSION}/${f}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" otelcol-contrib
install "${TMP}/otelcol-contrib" "${BIN}/otelcol-contrib"

echo "loki ${LOKI_VERSION}"
gh_dl "grafana/loki/releases/download/v${LOKI_VERSION}/loki-linux-amd64.zip" "${TMP}/loki.zip"
python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("loki-linux-amd64", sys.argv[2])' "${TMP}/loki.zip" "${TMP}"
install "${TMP}/loki-linux-amd64" "${BIN}/loki"

echo "tempo ${TEMPO_VERSION}"
f="tempo_${TEMPO_VERSION}_linux_amd64.tar.gz"
gh_dl "grafana/tempo/releases/download/v${TEMPO_VERSION}/${f}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" tempo
install "${TMP}/tempo" "${BIN}/tempo"

echo "helmfile ${HELMFILE_VERSION}"
f="helmfile_${HELMFILE_VERSION}_linux_amd64.tar.gz"
gh_dl "helmfile/helmfile/releases/download/v${HELMFILE_VERSION}/${f}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" helmfile
install "${TMP}/helmfile" "${BIN}/helmfile"

echo "kustomize ${KUSTOMIZE_VERSION}"
f="kustomize_v${KUSTOMIZE_VERSION}_linux_amd64.tar.gz"
gh_dl "kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/${f}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" kustomize
install "${TMP}/kustomize" "${BIN}/kustomize"

echo "kubeconform ${KUBECONFORM_VERSION}"
f="kubeconform-linux-amd64.tar.gz"
gh_dl "yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/${f}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" kubeconform
install "${TMP}/kubeconform" "${BIN}/kubeconform"

echo "tools installed in ${BIN}"
