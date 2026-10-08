# OutboxEventsParked

Severity: warning (owning squad). Source rule: see `prometheus/rules/` (search for `alert: OutboxEventsParked`).

## Meaning

`outbox_parked_events_total` of a service (label `service_id`) increased in the last 15 minutes for one
exception class (label `exception`): the outbox relay gave up on at least one event and moved it out of the
send loop. Any parked event alerts, including the first one of a counter that did not exist before. Label
`squad` is the service's `squad` metric tag, or its namespace when the series has none.

## Impact

A parked event is never published on its own. Every consumer of that event type (projections, sagas,
open-finance views) misses it until the squad replays or discards it; the relay keeps sending later events, so
OutboxRelayStalled does not fire and consumers may see events out of order.

## Diagnose

1. `sum by (exception) (increase(outbox_parked_events_total{service_id="<service_id>"}[1h]))`: how many, which
   exception classes?
2. The service's logs for the parked event id(s) and the exception (record too large, serialization, schema or
   authorization errors are the usual causes).
3. `outbox_send_failures_total` for the same `exception` (OutboxSendFailures): did the relay retry before parking?
4. The topic configuration and ACLs in the event-streaming repository for record-size or authorization causes.

## Mitigate

- The owning squad fixes the cause (payload size, schema, ACL) and replays the parked events with the service's
  outbox/DLQ procedure, or records a decision to discard them.
- Do not delete or edit outbox rows without the owning squad.

## Escalate

Owning squad (label `squad`); event-streaming squad for topic, schema-registry or ACL causes.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
