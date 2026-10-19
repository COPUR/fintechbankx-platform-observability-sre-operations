# HikariPoolPendingConnections

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: HikariPoolPendingConnections`).

## Meaning

Threads wait for a JDBC connection for 5 minutes (migrated from the monolith rule of the same name).

## Impact

Requests queue; HikariConnectionTimeouts follow if it persists (connection-timeout is 3s).

## Diagnose

1. *Service RED* dashboard DB pool row: active vs max, pending.
2. Aurora load: `AuroraCpuHigh`, Performance Insights top SQL.
3. Long transactions holding connections (outbox relay batch, schedulers).

## Mitigate

- Scale the service out only if Aurora has connection and CPU headroom.
- Raise `DB_POOL_MAX` in the service chart within the Aurora `max_connections` budget per service.

## Escalate

Owning squad; data platform on-call if Aurora is saturated.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
