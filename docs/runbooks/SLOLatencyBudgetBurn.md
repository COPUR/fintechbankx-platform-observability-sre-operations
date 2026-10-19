# SLOLatencyBudgetBurn

Severity: critical (page) / warning (ticket), same windows as availability. Source rule: see `prometheus/rules/` (search for `alert: SLOLatencyBudgetBurn`).

## Meaning

More than 1% of requests are slower than the SLO threshold (an existing Micrometer histogram bucket, about 500ms or 1s depending on the service; see `slo/<service_id>.yaml`).

## Impact

Callers time out (loan-lifecycle calls customer with a 2s read timeout); user journeys degrade.

## Diagnose

1. *Service RED* dashboard: p99 per route; *JVM* row for GC and heap; *DB pool* row for pending connections.
2. Slowest routes: `histogram_quantile(0.99, sum by (le, uri) (rate(http_server_requests_seconds_bucket{service_id="<id>"}[5m])))`.
3. Tempo: search `{ resource.service.name = "<id>" && duration > 1s }` and inspect the slow span (DB, HTTP client, Kafka send).
4. Aurora: `AuroraCpuHigh`, `AuroraReplicaLagHigh`; Performance Insights for the cluster.

## Mitigate

- Scale out if CPU-bound (HPA max reached? raise `autoscaling.maxReplicas` in the service chart).
- DB-bound: check slow queries and missing indexes; raise the pool only if Aurora has headroom.
- Roll back a recent release that changed the hot path.

## Escalate

Owning squad on-call; DBA/platform data on-call for Aurora saturation.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
