# OutboxEventsParked

Severity: warning (owning squad). Source rule: see `prometheus/rules/` (search for `alert: OutboxEventsParked`).

## Meaning

`outbox_parked_events_total` of a service (label `service_id`) increased in the last 15 minutes for one
exception class (label `exception`: the simple class name of the send error, or `OperatorPark` when an operator
parked the event): at least one event was moved out of the send loop. Any parked event alerts, including the
first one of a counter that did not exist before, and operator parks too (confirm the park was intended). Label
`squad` is the service's `squad` metric tag, or its namespace when the series has none.

Two metrics, one per question:

| Metric | Type | Answers |
| --- | --- | --- |
| `outbox_parked_events_total{exception}` | counter | How many events were parked, when, and why (this alert). |
| `outbox_parked_rows` | gauge | How many rows are parked right now (the former gauge `outbox.parked.events`, renamed). |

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
5. What is still parked: `max by (service_id) (outbox_parked_rows{service_id="<service_id>"})` (use `max`, not
   `sum`, when every replica reports the table-wide count; `sum` would multiply it by the replica count). The counter only grows; the gauge drops when rows are replayed or
   discarded. Gauge above 0 = parked rows remain; gauge back to the value before the alert = this incident's rows
   are handled. A gauge that stays above 0 for days with no new parks is backlog the squad decided not to replay;
   it should be recorded in the squad's ticket, not left unexplained.

## Mitigate

- The owning squad fixes the cause (payload size, schema, ACL) and replays the parked events with the service's
  outbox/DLQ procedure, or records a decision to discard them.
- Do not delete or edit outbox rows without the owning squad.

## Escalate

Owning squad (label `squad`); event-streaming squad for topic, schema-registry or ACL causes.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
