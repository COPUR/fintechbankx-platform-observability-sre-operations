# AuroraReplicaLagHigh

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: AuroraReplicaLagHigh`).

## Meaning

`AuroraReplicaLag` above 1000 ms for 15 minutes.

## Impact

Reads from reader endpoints are stale; failover target is behind.

## Diagnose

1. Write burst on the writer (batch jobs, migrations).
2. Reader instance class smaller than the writer.

## Mitigate

- Pause batch work; route consistency-sensitive reads to the writer.

## Escalate

Data platform on-call.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
