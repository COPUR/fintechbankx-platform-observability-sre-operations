#!/usr/bin/env bash
# Install the pinned validation toolchain from upstream GitHub releases into $1
# (default ./build/tools/bin). Used by .github/workflows/observability-validation.yml.
# Linux x86_64 and aarch64 (arm64) runners: each download is the release asset for
# `uname -m` and must match the sha256 pinned below, taken from that release's own
# checksums file. A version bump must update both sums; a mismatch fails the install.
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

# Runner architecture -> asset names and pinned sha256 per asset. Sources (per release):
#   prometheus, alertmanager: sha256sums.txt   sloth: checksums.txt (raw binaries)
#   yace: checksums.txt   otelcol-contrib: opentelemetry-collector-releases_otelcol-contrib_checksums.txt
#   loki, tempo: SHA256SUMS   helmfile: helmfile_<version>_checksums.txt
#   kustomize: checksums.txt   kubeconform: CHECKSUMS
case "$(uname -m)" in
  x86_64)
    ARCH=amd64
    YACE_ARCH=x86_64
    PROMETHEUS_SHA256=31715ef65e8a898d0f97c8c08c03b6b9afe485ac84e1698bcfec90fc6e62924f
    ALERTMANAGER_SHA256=23c3f5a3c73de91dbaec419f3c492bef636deb02680808e5d842e6553aa16074
    SLOTH_SHA256=a28a1e3f35830b362eba5ac5b98635e9ab426cf4448b0dc623ba2aa8c5ad5a52
    YACE_SHA256=6c725906bd11eefdcfa3d7fb51063d5427d7dc34b89909295105c55780c3d335
    OTELCOL_SHA256=bce8ab7431d25529fb8820f0729c8b60b090d0d7e36b9b668aec88698b64439a
    LOKI_SHA256=d7cf60aa461ccb159952742eb26e5576ec03b048ea59bad72e83989aa1554d9e
    TEMPO_SHA256=6b819914a3f0581b2f8100bdbd008795c9465762748a12348d02f2f7a2ddbebc
    HELMFILE_SHA256=c3c18ad2fbc83a5440f09f79a9dfa8df2a288595766655fe79b34dd902ba8c6d
    KUSTOMIZE_SHA256=3669470b454d865c8184d6bce78df05e977c9aea31c30df3c669317d43bcc7a7
    KUBECONFORM_SHA256=95f14e87aa28c09d5941f11bd024c1d02fdc0303ccaa23f61cef67bc92619d73
    ;;
  aarch64)
    ARCH=arm64
    YACE_ARCH=arm64
    PROMETHEUS_SHA256=3d9946ca730f2679bbd63e9d40e559a0ba227a638d237e723af1a99bd7098263
    ALERTMANAGER_SHA256=a754304b682cec61f4bd5cfc029b451a30134554b3a2f21a9c487e12814ff8f3
    SLOTH_SHA256=dedf313ff4f549abe5c2f71575287883fa287b7fb20e7ed10d6de380fda1a93a
    YACE_SHA256=947251eae5f40c7468d24b75fbda83a9c92b0a7c492ae35fadc2051ebefdb289
    OTELCOL_SHA256=67fc192833823dbd4586e10dcfa803ac5c8f82e918785b55fc8684c002e325c5
    LOKI_SHA256=c53b31a7dad2fbd90e467ddba73a8057eb5b9623cd763ff17742ca3d0b999920
    TEMPO_SHA256=c195b76a62282f6b75b22d86a5c805fada16ca7b858ca2dfc9213892e1d27de5
    HELMFILE_SHA256=b95a01c7233f7724ca65614163b7bbdc1958e1679c43f7a1655a6896918ef720
    KUSTOMIZE_SHA256=1b515578b0af12c15d9856720066ce2fe66756d63785b2cbccaf2885beb2381c
    KUBECONFORM_SHA256=dc82f79bb03c5479b1ae5fd4af221e4b5a3111f62bf01a2795d9c5c20fa96644
    ;;
  *)
    echo "no pinned tool builds for architecture $(uname -m) (x86_64 and aarch64 only)" >&2
    exit 1
    ;;
esac

gh_dl() { curl -sSfL --retry 3 -o "$2" "https://github.com/$1"; }
# sha_ok <sha256> <file>: fails the install unless the file has the pinned sha256.
sha_ok() { echo "$1  $2" | sha256sum -c -; }

echo "promtool ${PROMETHEUS_VERSION}"
f="prometheus-${PROMETHEUS_VERSION}.linux-${ARCH}.tar.gz"
gh_dl "prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${PROMETHEUS_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" "prometheus-${PROMETHEUS_VERSION}.linux-${ARCH}/promtool"
install "${TMP}/prometheus-${PROMETHEUS_VERSION}.linux-${ARCH}/promtool" "${BIN}/promtool"

echo "amtool and alertmanager ${ALERTMANAGER_VERSION}"
f="alertmanager-${ALERTMANAGER_VERSION}.linux-${ARCH}.tar.gz"
gh_dl "prometheus/alertmanager/releases/download/v${ALERTMANAGER_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${ALERTMANAGER_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" "alertmanager-${ALERTMANAGER_VERSION}.linux-${ARCH}/amtool" \
  "alertmanager-${ALERTMANAGER_VERSION}.linux-${ARCH}/alertmanager"
install "${TMP}/alertmanager-${ALERTMANAGER_VERSION}.linux-${ARCH}/amtool" "${BIN}/amtool"
# alertmanager runs the inhibition cases (scripts/validate/alertmanager_routes_test.py)
install "${TMP}/alertmanager-${ALERTMANAGER_VERSION}.linux-${ARCH}/alertmanager" "${BIN}/alertmanager"

echo "sloth ${SLOTH_VERSION}"
gh_dl "slok/sloth/releases/download/v${SLOTH_VERSION}/sloth-linux-${ARCH}" "${TMP}/sloth"
sha_ok "${SLOTH_SHA256}" "${TMP}/sloth"
install "${TMP}/sloth" "${BIN}/sloth"

echo "yace ${YACE_VERSION}"
f="yet-another-cloudwatch-exporter_${YACE_VERSION}_Linux_${YACE_ARCH}.tar.gz"
gh_dl "prometheus-community/yet-another-cloudwatch-exporter/releases/download/v${YACE_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${YACE_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" yace
install "${TMP}/yace" "${BIN}/yace"

echo "otelcol-contrib ${OTELCOL_VERSION}"
f="otelcol-contrib_${OTELCOL_VERSION}_linux_${ARCH}.tar.gz"
gh_dl "open-telemetry/opentelemetry-collector-releases/releases/download/v${OTELCOL_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${OTELCOL_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" otelcol-contrib
install "${TMP}/otelcol-contrib" "${BIN}/otelcol-contrib"

echo "loki ${LOKI_VERSION}"
gh_dl "grafana/loki/releases/download/v${LOKI_VERSION}/loki-linux-${ARCH}.zip" "${TMP}/loki.zip"
sha_ok "${LOKI_SHA256}" "${TMP}/loki.zip"
python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract(sys.argv[3], sys.argv[2])' "${TMP}/loki.zip" "${TMP}" "loki-linux-${ARCH}"
install "${TMP}/loki-linux-${ARCH}" "${BIN}/loki"

echo "tempo ${TEMPO_VERSION}"
f="tempo_${TEMPO_VERSION}_linux_${ARCH}.tar.gz"
gh_dl "grafana/tempo/releases/download/v${TEMPO_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${TEMPO_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" tempo
install "${TMP}/tempo" "${BIN}/tempo"

echo "helmfile ${HELMFILE_VERSION}"
f="helmfile_${HELMFILE_VERSION}_linux_${ARCH}.tar.gz"
gh_dl "helmfile/helmfile/releases/download/v${HELMFILE_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${HELMFILE_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" helmfile
install "${TMP}/helmfile" "${BIN}/helmfile"

echo "kustomize ${KUSTOMIZE_VERSION}"
f="kustomize_v${KUSTOMIZE_VERSION}_linux_${ARCH}.tar.gz"
gh_dl "kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${KUSTOMIZE_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" kustomize
install "${TMP}/kustomize" "${BIN}/kustomize"

echo "kubeconform ${KUBECONFORM_VERSION}"
f="kubeconform-linux-${ARCH}.tar.gz"
gh_dl "yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/${f}" "${TMP}/${f}"
sha_ok "${KUBECONFORM_SHA256}" "${TMP}/${f}"
tar -xzf "${TMP}/${f}" -C "${TMP}" kubeconform
install "${TMP}/kubeconform" "${BIN}/kubeconform"

echo "tools installed in ${BIN}"
