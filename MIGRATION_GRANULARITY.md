# Migration Granularity Notes

- Repository: `fintechbankx-platform-observability-sre`
- Source monorepo: `enterprise-loan-management-system`
- Sync date: `2026-03-15`
- Sync branch: `chore/granular-source-sync-20260313`

## Applied Rules

- dir: `k8s/observability` -> `k8s/observability`
- dir: `scripts/monitoring` -> `scripts/monitoring`
- dir: `scripts/prometheus` -> `scripts/prometheus`
- dir: `scripts/grafana` -> `scripts/grafana`
- dir: `docs/monitoring` -> `docs/monitoring`
- dir: `docs/observability` -> `docs/observability`

## Notes

- This is an extraction seed for bounded-context split migration.
- Follow-up refactoring may be needed to remove residual cross-context coupling.
- Build artifacts and local machine files are excluded by policy.


## Deployable platform pass (2026-10-08, Proposed)

Additional sources from `enterprise-loan-management-system` (branch `master`):

- `monitoring/otel-collector/config.yml` -> privacy processor in `deploy/values/otel-collector-agent.yaml`
- `monitoring/prometheus/rules/open-finance-alerts.yml` -> `prometheus/rules/*` (kept/dropped list in `docs/observability/PLATFORM_OBSERVABILITY.md`)
- `monitoring/grafana/provisioning/datasources/datasources.yml` -> datasource UIDs in `deploy/values/grafana.yaml`
- `monitoring/grafana/dashboards/open-finance-unified-observability.json` -> `deploy/kustomize/base/grafana-dashboards/legacy-open-finance-unified.json`
- `monitoring/alertmanager/alertmanager.yml` -> `alertmanager.config` in `deploy/values/kube-prometheus-stack.yaml`
- `monitoring/tempo/tempo.yml`, `monitoring/loki/loki.yml` -> `deploy/values/tempo*.yaml`, `deploy/values/loki*.yaml` (local disk replaced by S3)
- `monitoring/jmx/kafka.yml` -> rule `KafkaUnderReplicatedPartitions` (Strimzi only)
- `scripts/operations/st039/*` -> `scripts/operations/drills/*`

Removed as superseded or wrong for the split platform: `scripts/prometheus/*` (static monolith scrape config and
rules on series nobody emits), `scripts/grafana/*` (dashboard on series nobody emits; provisioning with inline
credentials fields), `scripts/monitoring/setup-dashboards.sh` (API upload conflicts with read-only provisioning),
`k8s/observability/service-mesh-observability.yaml` (Jaeger and Fluentd stack, namespace `banking-system`, and an
Istio Telemetry that copied customer and transaction identifiers into metric labels).
