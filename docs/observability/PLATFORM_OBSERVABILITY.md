# FinTechBankX platform observability (Proposed)

Status: **Proposed**. Everything here is validated offline (see "Evidence" at the end); nothing has been
applied to a cluster from this repository. Owner: Observability and SRE Squad (Platform & Enablement Tribe).

## What runs in namespace `observability`

| Component | Release / manifest | Shape |
|---|---|---|
| OTel Collector agent | `otel-collector` (opentelemetry-collector 0.108.0, contrib 0.111.0) | DaemonSet; Service `otel-collector` on 4317 (gRPC) / 4318 (HTTP), `internalTrafficPolicy: Local`; k8s attributes, privacy processors (`attributes/privacy`, `transform/privacy`, see [Telemetry redaction](#telemetry-redaction-proposed)), `/var/log/pods` tailing |
| OTel Collector gateway | `otel-gateway` (same chart) | Deployment 3-9 replicas (HPA), PDB minAvailable 2, zone spread; headless Service; the same privacy processors as the agent (defence in depth); tail sampling; exports to Tempo, Loki (OTLP), Prometheus remote write (AMP SigV4 overlay) |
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
| OTLP to `otel-collector.observability.svc.cluster.local:4317` with `service.name=<service id>` and `k8s.pod.uid` / `k8s.pod.ip` in `OTEL_RESOURCE_ATTRIBUTES` (downward API) | service chart / runtime (**not yet done by the six services with an SLO spec**, the accounts ledger included, see hand-offs) |
| An SLO file `slo/<service id>.yaml` | this repo, one PR per service |

The PodMonitor [`fintechbankx-services`](../../deploy/kustomize/base/monitors/podmonitor-fintechbankx-services.yaml)
selects every pod with the label in any namespace and copies it to the `service_id` label on every series.
Services may also ship their own PodMonitor/PrometheusRule; Prometheus selects them in all namespaces.

## SLOs and alerts

- SLO specs: [`slo/`](../../slo) (Sloth `prometheus/v1`). Each of the six services with an SLO spec has
  `requests-availability` (99.9 %, non-5xx, actuator excluded) and `requests-latency` (99 % under an existing
  Micrometer bucket: 0.536870911 s for lending, payments, customer and the corebanking accounts ledger
  (`svc-acc-accounts-ledger`, namespace `corebanking`); 1.073741824 s for risk and compliance).
- Generated rules: `prometheus/rules/generated/` via `scripts/rules/generate.sh` (Sloth v0.11.0): multi-window
  multi-burn-rate, page = 14.4x (1h and 5m) or 6x (6h and 30m), ticket = 3x (1d and 2h) or 1x (3d and 6h).
- Hand-written rules: [`prometheus/rules/`](../../prometheus/rules): RED recording rules per `service_id`,
  instance health, JVM heap/GC, HikariCP, outbox backlog, relay stall (oldest pending event age) and send failures, Kafka client lag, consumer groups stuck on a partition (MSK time lag) and producer errors,
  Aurora and MSK (YACE), mesh mTLS and authorization, telemetry pipeline.
- Every alert carries `severity`, `summary` and `runbook_url` = `docs/runbooks/<alert>.md`
  ([index](../runbooks/README.md)); `scripts/rules/rules_tool.py check` enforces it.
- PrometheusRule CRs are rendered into `deploy/kustomize/base/prometheus-rules/`; CI fails on drift.
- Outbox and consumer alerts (`OutboxRelayStalled`: oldest pending event older than 900 s for 5 minutes,
  critical, one threshold for every relay; `OutboxSendFailures`: any increase in 10 minutes, per `exception`,
  warning; `OutboxEventsParked`: any parked event in 15 minutes, per `exception`, warning;
  `KafkaConsumerGroupStuck`: MSK `EstimatedMaxTimeLag` of a `cg.*` group above 900 s for 5 minutes) use the
  metrics every relay service emits (`outbox_oldest_pending_age_seconds`,
  `outbox_send_failures_total{exception}`, `outbox_parked_events_total{exception}`; `exception` = simple class
  name, or `OperatorPark` for operator parks; the gauge `outbox_parked_rows`, formerly `outbox.parked.events`, shows
  what is still parked; relays deployed before the counter export only the legacy gauge `outbox_parked_events`, and
  `OutboxEventsParked` falls back to the parked gauges for any service without the counter, while
  `OutboxParkedSignalMissing` warns about a relay that exports none of them), are keyed on `service_id`
  (pod label `fintechbankx.io/service-id`) like the other per-service rules, count the first event of a lazily
  registered counter (a counter is new only with no sample in the preceding hour, so a missed scrape does not
  re-raise old counts), and carry `squad` = the service's own `squad` metric tag, or its namespace when a series has none
  (the scrape config never sets `squad`; `scripts/validate/scrape_labels_check.py` enforces it). Alertmanager routes on `squad` (or on the namespace when an alert
  has no `squad`) to per-squad receivers for lending, payments, customer, risk, compliance, open-finance,
  open-data (label only: its services share namespace `open-finance`), corebanking and platform, paging on `critical` and ticketing `critical|warning` inside each; `team="security"` (the Keycloak
  admin-event alert) goes to the platform squad's receivers as a stand-in until a security on-call receiver is
  named, with the customer squad copied. The SRE pager and ticket receivers stay a backstop for
  every alert. Receiver endpoints are operator-filled secrets (see the runbooks README);
  `scripts/validate/alertmanager_routes_test.py` checks the routing with `amtool config routes test` and the
  inhibit rules against a throw-away Alertmanager. `OutboxBacklogGrowing` is suppressed while the same service's relay is stalled. AMP remote
  write keeps every raw series these alerts read (`scripts/validate/amp_keep_check.py`).
- Lending credit reservations (`prometheus/rules/lending-credit-reservations.rules.yml`, Proposed metrics of the
  loan service, not yet exported by a pushed loan branch): `LoanCreditReservationOperatorAttention` (warning,
  `loan_credit_reservations_operator{reason} > 0` for 1 minute, one alert per `reason`) and
  `LoanCreditReservationsPendingTooLong` (warning, `loan_credit_reservations_pending > 0` for 10 minutes), plus
  `LoanCreditReservationSignalMissing` (warning: the loan lifecycle service exports outbox metrics but neither
  gauge for an hour, like `OutboxParkedSignalMissing`; open until the loan release that adds them). Both
  aggregate by `namespace`, `squad`, `service_id` (and `reason`), so no other tag reaches Alertmanager; Micrometer
  tags on these gauges carry no identifiers. Routed to the lending squad (`squad=lending` tag, else namespace
  `lending`); kept in AMP remote write.
- Products catalog history guard (`prometheus/rules/open-data-products.rules.yml`): `OpenProductsHistoryGuardCheckFailed`
  (critical) fires when kube-state-metrics reports `kube_job_status_failed > 0` (or `kube_job_failed{condition="true"}`
  when the Job failed before any pod failed, such as a deadline reached with no pod created) for a Job in namespace
  `open-finance` that is owned by CronJob `open-products-catalog-service-history-guard-check` (the 15-minute
  `fbx_history_guard.verify()` check; matched by `kube_job_owner`, so hand-run Jobs count too) or is the
  pre-upgrade gate Job `open-products-catalog-service-history-guard-gate`. A failed scheduled check blocks releases
  to that environment, so it pages. It sets `squad=open-data` and `service_id=svc-of-open-products-catalog`
  itself (the series carry no squad, and namespace `open-finance` would reach the open-finance squad), and stays
  firing until the failed Job is deleted after the investigation (runbook). While it fires, an Alertmanager inhibit
  rule mutes the default `KubeJobFailed` for the same `namespace` and `job_name`. Its companion
  `OpenProductsHistoryGuardCheckNotRunning` (critical, same routing and the same release-blocker reasoning) fires
  when that CronJob is suspended (`kube_cronjob_spec_suspend == 1`), has had no successful run for more than 45
  minutes (`kube_cronjob_status_last_successful_time`, three schedules), or was created more than 45 minutes ago
  and never succeeded; label `state` says which. A CronJob that does not exist has no series for either rule, so
  `OpenProductsHistoryGuardCheckMissing` (critical, same routing and reasoning) fires when Deployment
  `open-products-catalog-service` exists in `open-finance` (`kube_deployment_created`) but the CronJob has been
  absent there (`kube_cronjob_created`) for 10 minutes: deleted by hand, or not rendered (`externalSecret.enabled=false`).
  Keyed on the Deployment, it stays silent where the service is not deployed; the 10 minutes cover Helm's order
  (Deployment created first, CronJob deleted first, seconds apart) and kube-state-metrics, scrape and evaluation lag.
  The up to 300 s pre-upgrade gate needs no allowance: `helm install` runs no pre-upgrade hook, and before the
  upgrade that first adds the CronJob the Deployment of the older chart already runs without it, so the alert is
  already firing and clears once the gate passes and the CronJob exists. Without kube-state-metrics all three resolve rather than fire (the default `TargetDown` covers
  a kube-state-metrics target that is down).

- Log-based alerts run in the Loki ruler (backend pods; rules from ConfigMaps labelled `loki_rule`, local ruler
  storage, Alertmanager of kube-prometheus-stack). `KeycloakServiceAccountAdminEventOutOfScope` (critical) fires
  when a service account of realm `fintechbankx` (only `svc-cus-profile-kyc` holds admin permissions) performs any
  Keycloak admin event other than an `UPDATE` on a `USER` at `users/<id>`, a user update that disables the user or
  sets credentials, or a user update whose representation writes anything besides the profile (`username`, `email`,
  `firstName`, `lastName`, `emailVerified`, `attributes`). E-mail and name changes through `svc-cus-profile-kyc`
  are residual risk accepted for now by the project owner (decision card, 2026-10-10; runbook); `username`,
  `emailVerified` and attribute writes are just as silent (the rule cannot tell them apart in the same profile
  PUT) but are **not** accepted and stay open with the 2026-10-08 decision card (runbook); credential
  resets, disable, delete, logout, required actions, role or group changes and anything outside `/customers`
  still alert. Source: the jboss-logging admin-event lines of Keycloak (Keycloak event metrics cover user events
  only, so Prometheus cannot see admin events). `scripts/validate/loki_rules_test.py` runs the rules in a local
  Loki on captured event lines.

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
| `fbx-kafka-outbox` | outbox backlog, oldest pending event age, send failures, producer errors, client and MSK lag, MSK consumer group time lag, MSK broker health, Aurora CPU/connections/replica lag |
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
(`slack-webhook-url`, `pagerduty-routing-key`, `deadman-webhook-url`, and per team `<team>-pagerduty-routing-key`,
`<team>-slack-webhook-url` for lending, payments, customer, risk, compliance, open-finance, open-data, corebanking, platform), `<env>/observability/grafana-db`
(staging, prod; `GF_DATABASE_*`).

## Telemetry redaction (Proposed)

Customer identifiers, UUIDs in paths, e-mail addresses, IBANs, card-like numbers, phone numbers, Emirates ID
numbers, bearer, DPoP and Basic credentials, JWTs, form-encoded secrets, session cookies, API keys and client IP
addresses must not reach Loki or Tempo. Two processors run in the **traces** and **logs** pipelines of the agent
([`otel-collector-agent.yaml`](../../deploy/values/otel-collector-agent.yaml), after `k8sattributes`) and, as
defence in depth for clients that send OTLP to the gateway directly, of the gateway
([`otel-collector-gateway.yaml`](../../deploy/values/otel-collector-gateway.yaml), before `tail_sampling`).
Both files carry identical copies; the redaction test fails if they drift.

1. `attributes/privacy` deletes span and log attributes by key:
   - explicit keys `customer.id`, `customer_id`, `account_id`, `iban`, `payment.id`, `payment_id`;
   - pattern `(?i)^(phone|phone_number|phonenumber|mobile|email|emirates_id|national_identity_number|customerid|accountnumber|account\.id)$`
     (case-insensitive: `phoneNumber`, `customerID` and `accountNumber` match);
   - credential headers, with or without the semconv prefix, pattern
     `(?i)^(http\.request\.header\.|http\.response\.header\.)?(authorization|dpop|cookie|set-cookie|x-api-key|proxy-authorization)$`
     (semconv header attributes are string arrays, which value patterns do not reach; `Authorization` and a bare
     `cookie` log attribute match too).
2. `transform/privacy` (OTTL, `error_mode: ignore`) masks values in place. The **catch-all** patterns run, in this
   order, on every span attribute, the span's trace state (`trace_state`, an incoming `tracestate` header as
   received) and status message (`status.message`, which Micrometer Tracing sets to the exception message), every
   span event name and span event attribute (`context: spanevent`, e.g. `exception.message` and
   `exception.stacktrace`), string log bodies, every value of map log bodies (flattened first, numbers of 12 or more
   digits turned into strings), every log attribute and, in traces and logs, every resource attribute value left
   after the key deletion below and every instrumentation-scope attribute value (`context: scope`; the scope name
   and version are not touched; UUIDs in resource and scope values are kept whole, see Resource attributes below):

| Value | Pattern (OTTL regex) | Replaced by |
|---|---|---|
| Bearer / DPoP token | `(?i)\b(Bearer\|DPoP)\s+[A-Za-z0-9._~+/=-]+` | `Bearer {token}` / `DPoP {token}` |
| Basic credentials | `(?i)\b(Basic)\s+[A-Za-z0-9+/=]{8,}` | `Basic {token}` |
| Form-encoded secret | `(?i)\b(client_secret\|password\|passwd\|secret\|api[_-]?key\|refresh_token\|access_token\|id_token\|code_verifier\|client_assertion)=[^&\s"]+` | `<name>={secret}` |
| Authorization code in a form or query | `(?i)(^\|[?&])(code)=[^&\s"]+` (not `status code=500`) | `code={secret}` |
| Session cookie | `(?i)\b(SESSION\|JSESSIONID\|KEYCLOAK_SESSION\|KEYCLOAK_IDENTITY\|AUTH_SESSION_ID)=[^;\s"]+` | `<name>={cookie}` |
| Cookie / Set-Cookie header line | `(?i)\b(Set-Cookie\|Cookie)(:\s*)[^\r\n"]+` (to the end of the line) | `Cookie: {cookie}` |
| API key header | `(?i)\b(x-api-key)(["']?\s*:\s*["']?)[^\s,;&"']+` | `x-api-key: {secret}` |
| JWT | `eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*` | `{jwt}` |
| E-mail | `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}` | `{email}` |
| Name in a Keycloak admin-event user representation (`username`, `userName`, `firstName`, `lastName`): string bodies containing `org.keycloak.events` (JSON console line, representation quotes `\\\"`) and map bodies with `loggerName` `org.keycloak.events` (quotes `\"`) | `(\\{3}"(?:username\|userName\|firstName\|lastName)\\{3}":\s*\\{3}")(?:[^\\"]\|\\+[^\\"]\|\\{4,}")*(\\{3}")` (map bodies: one backslash, `\\{2,}"` for an escaped quote); a quote inside the value keeps more backslashes than the closing quote, so it does not end the match | key kept, value `{name}` |
| Name in a Keycloak user-event detail (LOGIN, LOGIN_ERROR with the attempted username, UPDATE_PROFILE, IMPERSONATE, ...): jboss-logging `key="value"` details `username`, `first_name`, `last_name` (also `userName`, `firstName`, `lastName`), their `previous_` and `updated_` forms, `identity_provider_identity` and `impersonator` (the staff username on IMPERSONATE); string bodies containing `org.keycloak.events` (JSON console line, quotes `\"`) and map bodies with `loggerName` `org.keycloak.events` (quotes `"`). E-mail details are covered by the e-mail pattern; `auth_method`, `auth_type`, `error`, `impersonator_realm` and the other details stay readable | `(?i)(\b(?:(?:previous_\|updated_)?(?:user_?name\|first_?name\|last_?name)\|identity_provider_identity\|impersonator)=\\")(?:[^\\"]\|\\+[^\\"]\|\\{2,}")*(\\")` (map bodies: `="` and `"` delimiters, `\\.` for an escaped character) | key kept, value `{name}` (`username="{name}"`) |
| Emirates ID | `\b784-?\d{4}-?\d{7}-?\d\b` | `{national_id}` |
| UAE mobile (`+971`, `00971` or `971`) | `(?:\+\|\b00\|\b)971[ -]?5\d(?:[ -]?\d){7}\b` | `{phone}` |
| UAE mobile, local format (`05x xxx xxxx`, any separators) | `\b05\d(?:[ -]?\d){7}\b` | `{phone}` |
| International phone (with `+`) | `\+\d{1,3}[ -]?\d(?:[ -]?\d){6,13}\b` | `{phone}` |
| IBAN-like | `\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b` | `{iban}` |
| IBAN-like, lower or mixed case, no spaces (lengths 16 and 32 skipped: W3C span and trace ids) | `(?i)\b[a-z]{2}\d{2}(?:[a-z0-9]{11}\|[a-z0-9]{13,27}\|[a-z0-9]{29,30})\b` | `{iban}` |
| Card-like number (13-19 digits, first digit 3-6, optional space or dash groups) | `\b[3-6]\d{3}(?:[ -]?\d{4}){2}[ -]?\d{1,7}\b` | `{pan}` |
| Amex, 4-6-5 grouping | `\b3[47]\d{2}[ -]?\d{6}[ -]?\d{5}\b` | `{pan}` |
| Customer id: `CUST-` + 8 hex characters (covers the legacy `CUST-` + 8 digits) | `\bCUST-[0-9A-Fa-f]{8}\b` | `{customer_id}` |

Field-specific rules:

| Value | Pattern | Replaced by | Applied to |
|---|---|---|---|
| Customer id | as above | `{customer_id}` | span name (attributes, URLs included, get the catch-all) |
| UUID (any case) | `(?i)\b<uuid>\b` | `{uuid}` | span name, `url.path`, `http.target`, `url.full`, `http.url` |
| UUID as a path segment | `(?i)/<uuid>\b` | `/{uuid}` | string log bodies |
| Numeric path segment | `/\d+\b` (log body: `/\d{3,}\b`; `url.full` and `http.url` keep the character before the slash so the port survives) | `/{id}` | span name, `url.path`, `http.target`, `url.full`, `http.url`, string log bodies |
| Query string | `\?.*$` (string log bodies: `\?[^"\s]+`, which also removes URL-encoded values such as `%40` and `%2B`) | `?{query}`; `url.query` is set to `{query}` | `http.target`, `url.full`, `http.url`, string log bodies |
| Client address in Envoy JSON access logs | `("x_forwarded_for"\s*:\s*")[^"]*`, `("downstream_remote_address"\s*:\s*")[^"]*` | `{ip}` | string log bodies |
| SQL literals | `'(?:[^']\|'')*'` and `\b\d+(?:\.\d+)?\b` | `'?'` and `?` | `db.statement`, `db.query.text` |

Map log bodies are flattened before the catch-all runs: nested maps become dotted keys
(`request.headers.authorization`) and arrays indexed keys (`items.0`). In otelcol-contrib 0.111.0 `flatten` never
descends into an array: it copies each element as it is, and its optional depth argument only limits how many
levels of maps are merged, so it cannot replace extra passes. Each `flatten(body)` pass therefore opens one more
level of arrays, and the processor runs **six passes**: a value is masked when it sits in maps nested in up to five
levels of arrays, or is itself a string element of a sixth. The structured remittance of an ISO 20022 credit
transfer sits in five nested arrays (`PmtInf`, `CdtTrfTxInf`, `RmtInf.Strd`, `RfrdDocInf`, `LineDtls`); the
`deep-array-map-body` fixture has exactly that shape and needs every pass. Loki shows such bodies with flattened
keys.

Numbers in map bodies: the patterns read strings only, so after flattening every integer of 12 or more digits is
turned into a string. The body is serialised to JSON (`String(body)` into `cache["json"]`), each such integer that
follows a key is quoted (`"card":4111111111111111` becomes `"card":"4111111111111111"`; the regex skips escaped
quotes and the opening quote of a string value, so digits inside strings stay as they are), and the text is parsed
back (`ParseJSON`) only when it then holds a quoted value of 12 or more digits; the catch-all masks them as text
(`4111111111111111` becomes `{pan}`, `784199012345671` `{national_id}`, `971501234567` `{phone}`, and a double
printed with that many digits, `5500000000000004.0`, `{pan}`). Twelve digits is the shortest digits-only value a
pattern masks (a `971` mobile number; a local `05` number cannot be a JSON number), and every integer above 2^53 is
longer, so every integer a float would round is among the quoted ones. `ParseJSON` reads every other number as a
64-bit float: exact up to 2^53, so `200` and `100.5` stay `200` and `100.5` in Loki; an integer of 12 or more digits
that no pattern masks (a 19-digit nanosecond timestamp) stays a string, digit for digit.

Resource attributes: in traces and logs, `context: resource` deletes
`(?i)^(enduser\..+|customer[._]?id|account[._]?(id|number)|iban|email|phone(_?number)?|mobile)$`, and the values of
the remaining resource attributes then get the catch-all patterns, between two UUID statements. Resource values carry
UUIDs: the filelog receiver's container parser sets `k8s.pod.uid` on every pod log record from the log path,
`k8sattributes` adds it wherever it identifies the pod, and an SDK that sets `service.instance.id` uses a random
UUID. The card pattern reads the first three groups of a UUID as a card number when they are all digits and the first
starts with 3 to 6 (`66401168-2036-4418-...` became `{pan}-b855-...` on every record of that pod; about one random v4
UUID in 2,700), and the `971` mobile pattern reads an all-digit last group, or all-digit first two groups, that
start `9715`. So the resource and scope list first rewrites every UUID (`\b<8>-<4>-<4>-<4>-<12>\b` hex digits, any case)
with `_u_` between its groups, which no pattern can match inside, runs the catch-all patterns and then puts the
hyphens back: resource and scope values keep every UUID whole, and a card number next to a UUID is still masked. The
resource and scope contexts in traces and logs run one statement list, shared through the YAML anchor
`&resource_scope_value_masks` in the values files (one anchor on the trace resource, three aliases); the rendered
config has four copies of it. The span event attribute context has its own copy of the catch-all patterns, without
the UUID statements. The test sends a resource carrying the attributes the platform's SDKs and collectors set, with
realistic values (`service.name`, `service.namespace`, `service.version`, `service.instance.id`, `telemetry.sdk.*`,
`k8s.*` names, uids and the pod IP, `container.id` and image, `host.name`, `host.id`, `os.*`, `process.*` with a full
JVM command line, `cloud.*`, `fintechbankx.*`), on a span and on a log record, and asserts that every value comes out
unchanged; its pod uid has the card shape and its instance id a `9715` last group. The probe scopes carry UUIDs of
both shapes, in upper and lower case, next to a card number that must be masked. One real shape would be
over-redacted: a
12-digit AWS account id starting `9715` (in `cloud.account.id`, or in an ECR image name) matches the bare `971`
mobile pattern and becomes `{phone}`. Neither attribute is set in the platform (Spring Boot 3.3 builds the resource
from `service.name`, the SDK's `telemetry.sdk.*` and `management.opentelemetry.resource-attributes`, which no
service sets; the agent's `k8sattributes` extracts no image name), so the rule is not scoped. In the
**metrics** pipelines (agent and gateway), where the gateway's `resource_to_telemetry_conversion` turns resource
attributes into Prometheus labels, `keep_matching_keys` keeps only `service.*`, `deployment.environment[.name]`,
`k8s.*`, `fintechbankx.*`, `telemetry.*`, `host.name`, `cloud.*`, `os.*` and `process.runtime.*`; datapoint
attributes lose the identifier keys above plus `url.path`, `url.full`, `url.query`, `http.target` and `http.url`.

Span links are **dropped**. No OTTL context in 0.111.0 reaches a link's attributes or trace state:
`pkg/ottl/contexts` has resource, scope, span, spanevent, log, metric and datapoint contexts and no link context,
and the span context exposes `links` only as the whole list (the getter returns it; the setter replaces it with
another link list, which no OTTL function builds). Among the other processors of the 0.111.0 contrib
distribution, the redaction processor reads resource, span, log and datapoint attributes only, the attributes and
span processors never read links, and the filter processor's conditions have span and span event contexts only.
`set(links, links)` in `context: span` deletes every link: the setter empties the span's list and then copies the
source, which is that same, now empty, list. A fixture link with a trace state and attributes must come out
removed, so the test fails if a collector upgrade changes that setter. What is lost is the link from a span to
other traces (for example from a batch consumer to the producers of its messages); no platform service creates
links today. The service images run no OpenTelemetry Java agent (`JarLauncher` entrypoint, `JAVA_TOOL_OPTIONS`
without `-javaagent`); they trace with Spring Boot 3.3 Micrometer Tracing and its OpenTelemetry bridge, which adds a
link only when code calls `addLink` (no service does) and records no Kafka spans while Spring Kafka observation is
off (no service enables it). A service that needs links must change this rule first.

`http.route` is never rewritten: it is already a template and is what dashboards and span metrics group by. The
catch-all patterns cannot match a route template, and the test asserts it is unchanged. Correlation ids such as
`x-fapi-interaction-id` stay readable: UUIDs are masked only in span names, URL attributes and, in string log
bodies, only as path segments (`/<uuid>`), never in `key=value` pairs or JSON fields such as `x_request_id`. Outside
resource and scope values the catch-all patterns still over-redact the UUID shapes above (see Pattern limits).

Writing rules: the chart passes `config` through `tpl`, so never use double braces in a statement, and write regex
capture groups as `$${1}` (the collector reads `${...}` as an environment variable and refuses to start). The
statement list anchored as `&resource_scope_value_masks` (trace resource) is also the trace scope, log resource
and log scope list: a change there applies to all four. A change to the catch-all patterns goes into every list
that carries them, that one included, between its two UUID statements.

**Test.** [`scripts/validate/otel_privacy_test.py`](../../scripts/validate/otel_privacy_test.py) runs as part of
`scripts/validate/validate-all.sh charts` for every environment (CI job `obs/manifests`). It takes the agent and
gateway configs **as rendered by the charts**, keeps their `attributes`, `transform` and `redaction` processors in
pipeline order, runs them in otelcol-contrib 0.111.0 on loopback and sends the synthetic spans (with an
`exception` span event, a credential probe, a probe span whose trace state, status message, event names and link
carry the probe values, and a span on a resource with realistic values), logs (string body, map body, nested map
body with arrays of maps, a body five arrays deep, a body with numeric identifiers, Envoy JSON access line,
credential probe, deleted keys in prefixed, bare and mixed-case forms, a record on the realistic resource) and
metrics in [`scripts/validate/testdata/otel-privacy/`](../../scripts/validate/testdata/otel-privacy); the probe
resource and its instrumentation scope carry the probe values too. It compares every span name, span attribute,
span event name and attribute, log body, log attribute, metric datapoint attribute and, for the records that list
them, the resource attributes, instrumentation scope (name, version, attributes), span trace state, status
message and links with `expected.json` on three paths:
agent, gateway direct, and agent output re-sent through the gateway (masking must be idempotent). It also fails
when a key that `attributes/privacy` deletes (explicit, or spelled out by a delete pattern) has no span and log
fixture attribute, and, with `--mutants`, when removing any single rule (one action or one OTTL statement) still
yields the expected output: every rule must be needed by a fixture. Adding a rule means adding a fixture value
and its expected output. The 274 mutants run in one collector process (about three minutes and 0.9 GB per
environment).

**Residual risks (not covered by these processors):**

- **Metrics are masked only by key.** Datapoint attributes lose the identifier keys above and resource attributes
  outside the allow-list are dropped, but datapoint values of other keys are not pattern-masked, and Prometheus
  scrapes service pods directly (no collector in that path). Identifiers in Micrometer tags or Istio telemetry are
  controlled at the source and by review.
- **Map log bodies are opened to a fixed depth.** Maps nested in six or more levels of arrays, and everything in
  them, pass unmasked (six `flatten` passes, see above). Numbers: integers under 12 digits (no pattern masks such a
  value as text either) and doubles with a fraction are not masked; an integer under a key that ends in `:` is not
  quoted, so not masked, and neither are integers in arrays beyond the flatten bound. When a body is re-parsed,
  those unquoted integers come back as doubles (rounded above 2^53) and a bytes value comes back as its base64
  string. If the quoting lands inside a string (only a key or an unopened array element that starts with `:` and
  12 or more digits can cause it), the JSON no longer parses, `error_mode: ignore` skips the re-parse (the
  collector logs it) and that body's numbers stay unmasked. Log bodies that are arrays, numbers or bytes (neither
  strings nor maps) are not masked.
- **Array attribute values are not masked.** OTTL 0.111.0 has no function that edits the elements of an array:
  `replace_pattern` and `replace_all_patterns` read string values only (an array reads as an empty string).
  Re-parsing through JSON as for map bodies works only key by key, and the keys that hold arrays are open-ended
  (`http.request.header.<name>`); doing it on the whole attribute map would turn every integer attribute into a
  double, including `http.response.status_code`, which the gateway's `keep-http-5xx` tail-sampling policy reads
  with `Int()` (0 for a double). Credential header attributes are deleted by key whatever their type. The
  platform's services set no array attributes: their spans come from Micrometer observations, whose key-values
  are strings, and no service code sets span attributes directly.
- **Span links are dropped, not masked** (see above): a service that needs links loses them, and an upgrade that
  changes the `links` setter would let them through unmasked (the test fails first).
- **Not covered by any rule:** span names beyond the customer-id, UUID and numeric-path rules (Micrometer
  Tracing names spans from low-cardinality observation names; an e-mail address put into a name stays), the
  resource and scope `schema_url`, and log `severity_text`.
- Pattern limits: customer ids in any other format are masked only where they form a numeric path segment. UUIDs
  outside URLs and path segments are kept on purpose; in span attributes, span event names and attributes, trace
  state, status message, log attributes and log bodies (not in resource and scope values), a UUID whose first three
  groups are digits starting 3 to 6, or whose 12-digit last group or first two groups are digits starting `9715`, is
  partly masked (`{pan}-b855-...`, `...-{phone}`), about one random v4 UUID in 2,700. In resource and scope values a
  UUID-shaped token is kept whole even when its digits would read as a card number, and a value that already holds a
  UUID written with `_u_` between its groups comes out with hyphens. Phone numbers without a `+` are masked only in
  the UAE mobile formats (`971`, `00971`, local `05x`); other `00` international prefixes are not; national ids only
  in the Emirates ID format. Client IPs are masked only in the two Envoy fields named above. SQL masking covers
  single-quoted strings and numbers, not double-quoted or hex literals.
- Keycloak user events: names are masked only in jboss-logging `key="value"` form (double quotes, the Keycloak 26
  default); a CR that sets another quote character for the jboss-logging listener bypasses the rule. Other
  personal details, for example `previous_`/`updated_` custom user attributes, get only the catch-all patterns;
  `userId` (an id, not a name) and `ipAddress` are kept.
- False positives over-redact rather than leak. There is no Luhn or mod-97 check, so any matching number or
  IBAN-shaped token is masked (any ten-digit number starting `05` is masked as a phone, as would be a 12-digit AWS
  account id starting `9715` in a resource attribute); lowercase IBANs written
  with spaces, or of length 16 or 32, are masked only in upper case; any `?` followed by text in a string log body is treated as a query string.
- `error_mode: ignore` skips a failing statement (the collector logs the error) and lets the record through with
  that statement unapplied.
- This is masking in transit only. Application stdout, pod log files on the node and data already stored in Loki
  and Tempo before the change keep the raw values until their retention expires.

## Resilience drills

[`scripts/operations/drills/`](../../scripts/operations/drills) holds the monolith ST-039 drills (identity
degradation, event lag surrogate, pod/AZ disruption surrogate) re-targeted at `loan-lifecycle-service` by default
(`NAMESPACE`, `TARGET_HOST`, `TARGET_PORT`, `DRILL_ENVIRONMENT`). They inject Istio faults, write evidence under
`docs/operations/evidence/drills/`, and no longer claim "no cascade" on their own: attach the `fbx-slo-burn`
dashboard and alert history for the drill window. None has been run from this repository.

## Known gaps

- Keycloak admin-event alerts: the `disable`, `credentials` and `representation` cases need
  `spi-events-listener--jboss-logging--include-representation=true` on the identity Keycloak (identity
  repository branch; not merged); until then only the operation-based case alerts.
  `scripts/validate/keycloak_events_check.py --contract` checks the pinned options
  (`scripts/validate/contracts/identity-keycloak-event-logging.yaml`) on every run, `--keycloak-cr` the identity CR
  when `FBX_IDENTITY_KEYCLOAK_CR` is set. The `representation` case alerts on every identity
  link until the customer service PUTs only the profile keys (it writes the whole GET representation back today), so
  it is severity warning (tickets, no pager) until that adapter is released and back to critical in the change after. Loki to Alertmanager traffic needs a mesh
  AuthorizationPolicy allowing service account `loki` to reach Alertmanager on 9093 (mesh repository; not
  verified). Keycloak logs ids, not client names, for the actor.
- Names in Keycloak admin-event representations are masked to `{name}` (key kept, so the admin-event alert still
  sees which fields were written); other services' log lines are not touched by that rule (services must not log
  names). Map bodies keep user path UUIDs (the `/{uuid}` rule applies to string bodies only).
- Series names from YACE (`aws_rds_*`, `aws_kafka_*`, `dimension_*` labels) follow YACE conventions but have not
  been compared with a live exporter.
- `MeshMtlsHandshakeFailures` needs Envoy `ssl` stats included by the mesh (`proxyStatsMatcher`).
- `envoy_listener_ssl_connection_error` and Istio standard metric names assume Istio 1.2x defaults.
- Latency SLOs use Micrometer default buckets until services publish SLO buckets.
- `loan_credit_reservations_operator` and `loan_credit_reservations_pending` are not exported by any pushed branch
  of the loan service yet; the two lending alerts stay silent until they are (names as agreed with the lending
  squad), and `LoanCreditReservationSignalMissing` raises a lending ticket an hour after this rule reaches an
  environment, until they are.
- Grafana falls back to per-pod SQLite when `grafana-database` is absent (dev); staging/prod need the database.
- The helmfile path that downloads charts from the chart repositories runs only in CI; it was validated locally
  with the same chart versions unpacked from their GitHub release tarballs.

## Evidence (how to reproduce)

```bash
scripts/ci/install-tools.sh build/tools/bin && export PATH="$PWD/build/tools/bin:$PATH"
scripts/validate/validate-all.sh all     # needs helm 3.16; CHARTS_DIR=<unpacked charts> renders offline
```
