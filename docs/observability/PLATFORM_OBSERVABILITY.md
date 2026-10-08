# FinTechBankX platform observability (Proposed)

Status: **Proposed**. Everything here is validated offline (see "Evidence" at the end); nothing has been
applied to a cluster from this repository. Owner: Observability and SRE Squad (Platform & Enablement Tribe).

## What runs in namespace `observability`

| Component | Release / manifest | Shape |
|---|---|---|
| OTel Collector agent | `otel-collector` (opentelemetry-collector 0.108.0, contrib 0.111.0) | DaemonSet; Service `otel-collector` on 4317 (gRPC) / 4318 (HTTP), `internalTrafficPolicy: Local`; k8s attributes, privacy processor, `/var/log/pods` tailing |
| OTel Collector gateway | `otel-gateway` (same chart) | Deployment 3-9 replicas (HPA), PDB minAvailable 2, zone spread; headless Service; tail sampling; exports to Tempo, Loki (OTLP), Prometheus remote write (AMP SigV4 overlay) |
| Prometheus | `kube-prometheus-stack` 65.1.1 (operator v0.77.1, Prometheus v2.54.1) | 2 replicas, hard anti-affinity, zone spread, 15d / 45 GB retention on gp3 (env-specific), remote-write receiver on; AMP remote_write via IRSA as overlay |
| Alertmanager | same release (v0.27.0) | 3 replicas, zone spread, PDB 2; receivers read from mounted secret files |
| Tempo | `tempo` (tempo-distributed 1.18.2, Tempo 2.6.0) | distributor 3, ingester 3 (RF 3, gp3 WAL), querier 2, query-frontend 2, metrics-generator 2 (service graph, span metrics); S3 via IRSA |
| Loki | `loki` (loki 6.16.0, Loki 3.1.1) | SimpleScalable write/read/backend 3 each, RF 3, gateway 2; S3 via IRSA; OTLP ingestion |
| Grafana | `grafana` (grafana 8.5.2, Grafana 11.2.1) | 2 replicas on shared PostgreSQL (staging/prod), Keycloak SSO, provisioned datasources and dashboards |
| YACE | `deploy/kustomize/base/yace` (v0.61.2) | CloudWatch to Prometheus for Aurora PostgreSQL and MSK, discovered by tag `fintechbankx.io/observability=enabled` |

Chart versions live in one place: [`deploy/helmfile.yaml.gotmpl`](../../deploy/helmfile.yaml.gotmpl).

## Deploy order (owning squad's pipeline; never from CI)

1. `kubectl apply -k deploy/kustomize/overlays/<env>/prereqs` (namespace with `istio-injection=enabled`, ExternalSecrets).
2. `FBX_AWS_ACCOUNT_ID=… FBX_EKS_CLUSTER_NAME=… FBX_IDENTITY_HOST=… [FBX_AMP_WORKSPACE_ID=…] helmfile -f deploy/helmfile.yaml.gotmpl -e <env> apply`.
3. `kustomize build deploy/kustomize/overlays/<env> | envsubst '${FBX_AWS_ACCOUNT_ID} ${FBX_EKS_CLUSTER_NAME}' | kubectl apply -f -` (restrict envsubst to these two variables: dashboards and alert templates contain `$` expressions) (monitors, PrometheusRules, dashboards, YACE; needs the CRDs from step 2).

Environment values: [`deploy/environments/`](../../deploy/environments). AMP is off in dev, on in staging and prod.

## Mesh model

The namespace is mesh-injected and the mesh is STRICT mTLS everywhere; nothing here ships a PeerAuthentication
or a DestinationRule.

- **Service pods** are scraped through **Istio merged metrics**: the service chart's `prometheus.io/*`
  annotations (port 8081, `/actuator/prometheus`) are rewritten by the injector, and the sidecar agent serves app
  plus Envoy metrics on port 15020 (`/stats/prometheus`), which is outside mTLS interception. The mesh repo
  authorises SA `observability/prometheus` for it.
- **Observability components** (Grafana, Loki, Tempo, collectors, Alertmanager, YACE) are scraped with the
  Istio-documented certificate approach: the Prometheus sidecar writes its workload certificate to
  `/etc/prom-certs` (`OUTPUT_CERTS`), Prometheus bypasses its sidecar outbound
  (`includeOutboundIPRanges: ""`) and uses scrape class `istio-mtls`. Alertmanager is reached the same way.
- Inbound to Prometheus stays intercepted, so Grafana, Tempo metrics-generator and the OTel gateway reach it over mTLS.
- Not injected (and why): prometheus-operator and its admission jobs (the API server calls the webhook from
  outside the mesh; Jobs never finish with a sidecar), kube-state-metrics (only scraped), node-exporter
  (hostNetwork).

## Onboarding a service (no change needed for charts that follow the contract)

| Requirement | Where it comes from |
|---|---|
| Pod label `fintechbankx.io/service-id: svc-<ctx>-<cap>` | service Helm chart (`podLabels`) |
| Annotations `prometheus.io/scrape: "true"`, `prometheus.io/port: "8081"`, `prometheus.io/path: /actuator/prometheus` | service Helm chart (deployment template) |
| Micrometer `management.metrics.distribution.percentiles-histogram.http.server.requests: true` | service `application.yml` |
| OTLP to `otel-collector.observability.svc.cluster.local:4317` with `service.name=<service id>` and `k8s.pod.uid` / `k8s.pod.ip` in `OTEL_RESOURCE_ATTRIBUTES` (downward API) | service chart / runtime (**not yet done by the five services**, see hand-offs) |
| An SLO file `slo/<service id>.yaml` | this repo, one PR per service |

The PodMonitor [`fintechbankx-services`](../../deploy/kustomize/base/monitors/podmonitor-fintechbankx-services.yaml)
selects every pod with the label in any namespace and copies it to the `service_id` label on every series.
Services may also ship their own PodMonitor/PrometheusRule; Prometheus selects them in all namespaces.

## SLOs and alerts

- SLO specs: [`slo/`](../../slo) (Sloth `prometheus/v1`). Each of the five deployable services has
  `requests-availability` (99.9 %, non-5xx, actuator excluded) and `requests-latency` (99 % under an existing
  Micrometer bucket: 0.536870911 s for lending, payments, customer; 1.073741824 s for risk and compliance).
- Generated rules: `prometheus/rules/generated/` via `scripts/rules/generate.sh` (Sloth v0.11.0): multi-window
  multi-burn-rate, page = 14.4x (1h and 5m) or 6x (6h and 30m), ticket = 3x (1d and 2h) or 1x (3d and 6h).
- Hand-written rules: [`prometheus/rules/`](../../prometheus/rules): RED recording rules per `service_id`,
  instance health, JVM heap/GC, HikariCP, outbox backlog and relay stall, Kafka client lag and producer errors,
  Aurora and MSK (YACE), mesh mTLS and authorization, telemetry pipeline.
- Every alert carries `severity`, `summary` and `runbook_url` = `docs/runbooks/<alert>.md`
  ([index](../runbooks/README.md)); `scripts/rules/rules_tool.py check` enforces it.
- PrometheusRule CRs are rendered into `deploy/kustomize/base/prometheus-rules/`; CI fails on drift.

### Monolith rules: what was kept

| Monolith rule (source) | Here |
|---|---|
| `OpenFinanceProviderDown` (monitoring/prometheus/rules) | `ServiceAllInstancesDown`, `ServiceInstanceScrapeFailing` (per service id) |
| `OpenFinanceApiErrorBudgetBurn` (2 % 5xx over 5m) | replaced by SLO burn alerts |
| `KafkaConsumerLagHigh` (one hard-coded consumer group) | `KafkaConsumerLagHigh` (all services, Micrometer client metric) and `MskConsumerGroupLagHigh` |
| `KafkaUnderReplicatedPartitions` | kept for Strimzi; `MskUnderReplicatedPartitions` / `MskOfflinePartitions` for MSK |
| `HikariPoolPendingConnections` | kept, per service id; plus `HikariPoolSaturated`, `HikariConnectionTimeouts` |
| `PaymentCommandLatencyHigh`, `PaymentCommandsDeadLettered` (`open_finance_payment_execution_*`) | dropped: no extracted service emits these series; the legacy dashboard still shows them |
| `DebeziumSourceLagHigh`, `PostgreSQLLogicalSlotWalRetentionHigh` | dropped: services use a polling outbox relay, not Debezium; outbox alerts replace them |
| `scripts/prometheus/alert-rules.yml` (40 rules on `loan_application_*`, `banking_*`, `fraud_*`, `security_*`, `http_request_duration_seconds`, `database_connection_pool_*`, node CPU/memory/disk) | dropped: nobody emits the business series; node and Kubernetes alerts come from kube-prometheus-stack default rules |

Dashboards: `banking-overview.json` dropped (no emitted series); the open-finance unified dashboard is kept in
folder *Legacy* with its job selector replaced by `service_id=~"svc-of-.*"`.

## Dashboards (Grafana folder *FinTechBankX*)

| UID | Content |
|---|---|
| `fbx-service-red` | RED, latency percentiles, top routes, ready pods/restarts, JVM heap/GC/threads, HikariCP, service logs; variables `namespace`, `service_id` |
| `fbx-kafka-outbox` | outbox backlog, producer errors, client and MSK lag, MSK broker health, Aurora CPU/connections/replica lag |
| `fbx-slo-burn` | 30-day SLI, objective, budget remaining, burn rate per window, firing SLO alerts |
| `fbx-mesh` | Istio traffic, success rate, p99, non-mTLS requests, 403 by caller principal, TLS handshake errors |
| `fbx-legacy-open-finance` | monolith dashboard (folder *Legacy*) |

Datasource UIDs are fixed: `prometheus`, `loki`, `tempo`, `alertmanager`.

## AWS resources this repo expects (created by the IaC repo)

| IRSA role (trust `system:serviceaccount:observability:<sa>`) | SA | Permissions |
|---|---|---|
| `<cluster>-obs-prometheus` | `prometheus` | `aps:RemoteWrite` on the AMP workspace (staging, prod) |
| `<cluster>-obs-otel-gateway` | `otel-gateway` | `aps:RemoteWrite` (when AMP is on) |
| `<cluster>-obs-tempo` | `tempo` | S3 object read/write/list on the traces bucket, KMS use of the bucket key |
| `<cluster>-obs-loki` | `loki` | S3 object read/write/list on the chunks and ruler buckets, KMS use |
| `<cluster>-obs-yace` | `yace` | `cloudwatch:GetMetricData`, `cloudwatch:ListMetrics`, `tag:GetResources` |

Buckets `fintechbankx-<env>-obs-traces`, `fintechbankx-<env>-obs-logs-chunks`, `fintechbankx-<env>-obs-logs-ruler`
(default SSE-KMS, public access blocked); an AMP workspace for staging and prod; tag
`fintechbankx.io/observability=enabled` on Aurora clusters and MSK; MSK enhanced monitoring `PER_BROKER`.

Secrets Manager entries (synced by ExternalSecrets): `<env>/observability/grafana-admin`,
`<env>/observability-grafana/oidc-client` (property `client_secret`), `<env>/observability/alertmanager-receivers`
(`slack-webhook-url`, `pagerduty-routing-key`, `deadman-webhook-url`), `<env>/observability/grafana-db`
(staging, prod; `GF_DATABASE_*`).

## Resilience drills

[`scripts/operations/drills/`](../../scripts/operations/drills) holds the monolith ST-039 drills (identity
degradation, event lag surrogate, pod/AZ disruption surrogate) re-targeted at `loan-lifecycle-service` by default
(`NAMESPACE`, `TARGET_HOST`, `TARGET_PORT`, `DRILL_ENVIRONMENT`). They inject Istio faults, write evidence under
`docs/operations/evidence/drills/`, and no longer claim "no cascade" on their own: attach the `fbx-slo-burn`
dashboard and alert history for the drill window. None has been run from this repository.

## Known gaps

- Series names from YACE (`aws_rds_*`, `aws_kafka_*`, `dimension_*` labels) follow YACE conventions but have not
  been compared with a live exporter.
- `MeshMtlsHandshakeFailures` needs Envoy `ssl` stats included by the mesh (`proxyStatsMatcher`).
- `envoy_listener_ssl_connection_error` and Istio standard metric names assume Istio 1.2x defaults.
- Latency SLOs use Micrometer default buckets until services publish SLO buckets.
- Grafana falls back to per-pod SQLite when `grafana-database` is absent (dev); staging/prod need the database.
- The helmfile path that downloads charts from the chart repositories runs only in CI; it was validated locally
  with the same chart versions unpacked from their GitHub release tarballs.

## Evidence (how to reproduce)

```bash
scripts/ci/install-tools.sh build/tools/bin && export PATH="$PWD/build/tools/bin:$PATH"
scripts/validate/validate-all.sh all     # needs helm 3.16; CHARTS_DIR=<unpacked charts> renders offline
```
