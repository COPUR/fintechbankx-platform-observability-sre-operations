# OutboxRelayStalled

Severity: warning after 5 minutes, critical (pages the owning squad) after 15 minutes. Source rule: see
`prometheus/rules/` (search for `alert: OutboxRelayStalled`).

## Meaning

`outbox_oldest_pending_age_seconds` of a service (label `app`, the service account) has been above 300 s
(warning) or 900 s (critical) for 5 minutes: the oldest unpublished outbox event is not being sent. The alert
looks at age, not backlog size, so a relay that keeps publishing during a traffic ramp does not trigger it.
Label `squad` is the service's own `squad` metric tag, or its namespace (lending, payments, customer, risk,
compliance, open-finance, platform) when the series has none.

## Impact

Events are not published; other contexts act on stale state (for example a disbursed loan not visible to payments).

## Diagnose

1. `app:outbox_oldest_pending_age_seconds:max{app="<app>"}` and `service_id:outbox_pending_events:max`: is the
   age still climbing, and is the backlog growing?
2. `rate(outbox_send_failures_total{app="<app>"}[5m])` by `exception`: sends failing (see OutboxSendFailures)
   or not attempted at all?
3. Check that exactly one replica holds the relay advisory lock (logs) and that it is not stuck on a poison event (same event id retried).

## Mitigate

- Restart the replica holding the lock (`kubectl delete pod`) to release the advisory lock.
- Poison event: follow the service's DLQ/outbox runbook; do not delete outbox rows without the owning squad.

## Escalate

Owning squad (label `squad`) immediately; event-streaming squad if MSK is involved.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
