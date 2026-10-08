# AuroraFreeableMemoryLow

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: AuroraFreeableMemoryLow`).

## Meaning

`FreeableMemory` (minimum) below 256 MiB for 15 minutes.

## Impact

Risk of swapping and restarts of the Aurora instance.

## Diagnose

1. Connection count (`aws_rds_database_connections_average`); each connection costs memory.
2. Large sorts/hash joins in Performance Insights.

## Mitigate

- Reduce connections (pool sizes), or scale the instance class via IaC.

## Escalate

Data platform on-call.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
