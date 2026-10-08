# HikariPoolSaturated

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: HikariPoolSaturated`).

## Meaning

More than 90% of the pool's connections are in use for 10 minutes.

## Impact

Little headroom; pending connections and timeouts are next.

## Diagnose

1. As HikariPoolPendingConnections.

## Mitigate

- As HikariPoolPendingConnections.

## Escalate

Owning squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
