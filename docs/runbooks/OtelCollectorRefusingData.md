# OtelCollectorRefusingData

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: OtelCollectorRefusingData`).

## Meaning

A collector receiver refuses data, normally because the memory limiter is engaged.

## Impact

Applications drop telemetry at source.

## Diagnose

1. Collector memory vs limits; tail-sampling `num_traces` on the gateway.
2. Sudden span volume increase from one service.

## Mitigate

- Scale the gateway (HPA max) or raise memory limits; reduce span volume at the source.

## Escalate

Observability squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
