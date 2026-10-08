# OtelCollectorExportFailing

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: OtelCollectorExportFailing`).

## Meaning

An OpenTelemetry collector exporter fails to send spans, metric points or log records.

## Impact

Telemetry gaps in Tempo, Loki or Prometheus/AMP.

## Diagnose

1. Collector logs: `kubectl -n observability logs ds/otel-collector` or `deploy/otel-gateway`.
2. Backend health: `tempo-distributor`, `loki-gateway`, Prometheus remote-write receiver or AMP (SigV4/IRSA errors).

## Mitigate

- Restore the backend; the collector retries from its queue until it is full.

## Escalate

Observability squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
