# HikariConnectionTimeouts

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: HikariConnectionTimeouts`).

## Meaning

At least one request failed to obtain a JDBC connection within the connection timeout in the last 5 minutes.

## Impact

Those requests failed with 5xx.

## Diagnose

1. Pool saturation and Aurora health as in HikariPoolPendingConnections.
2. Aurora failover in progress? Check RDS events for the cluster.
3. Network/security group changes between the node group and Aurora.

## Mitigate

- During an Aurora failover, wait for the writer to come back (usually under 60s) and confirm the alert resolves.
- Otherwise reduce load (scale in non-critical consumers) and fix the root cause.

## Escalate

Owning squad and data platform on-call.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
