# OutboxRelayStalled

Severity: critical (pages the owning squad). Source rule: see
`prometheus/rules/` (search for `alert: OutboxRelayStalled`).

## Meaning

`outbox_oldest_pending_age_seconds` of a service (label `service_id`) has been above 900 s for 5 minutes: the
oldest unpublished outbox event is not being sent. One threshold for every relay (loan, payment initiation,
request-to-pay, mandates, bulk, customer, risk, compliance, consent, payee). The alert
looks at age, not backlog size, so a relay that keeps publishing during a traffic ramp does not trigger it.
Label `squad` is the service's own `squad` metric tag, or its namespace (lending, payments, customer, risk,
compliance, open-finance, platform) when the series has none.

## Impact

Events are not published; other contexts act on stale state (for example a disbursed loan not visible to payments).

## Diagnose

1. `service_id:outbox_oldest_pending_age_seconds:max{service_id="<service_id>"}` and
   `service_id:outbox_pending_events:max`: is the age still climbing, and is the backlog growing?
   (OutboxBacklogGrowing is suppressed for the service while this alert's condition holds.)
2. `sum by (exception) (increase(outbox_send_failures_total{service_id="<service_id>"}[10m]))`: sends failing
   (see OutboxSendFailures) or not attempted at all? `outbox_parked_events_total`: did the relay give up on
   events (see OutboxEventsParked)?
3. Check that exactly one replica holds the relay advisory lock (logs) and that it is not stuck on a poison event (same event id retried).

## Mitigate

- Restart the replica holding the lock (`kubectl delete pod`) to release the advisory lock.
- Poison event: follow the service's DLQ/outbox runbook; do not delete outbox rows without the owning squad.

## Escalate

Owning squad (label `squad`) immediately; event-streaming squad if MSK is involved.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
