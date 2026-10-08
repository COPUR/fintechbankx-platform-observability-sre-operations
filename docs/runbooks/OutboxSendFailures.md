# OutboxSendFailures

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: OutboxSendFailures`).

## Meaning

`outbox_send_failures_total` of a service (label `app`) has increased for 10 minutes for one exception class
(label `exception`, simple class name, e.g. `TimeoutException`). Label `squad` is the service's `squad` metric tag, or its namespace.

## Impact

The relay retries, so events are delayed rather than lost while the failures last. If the oldest pending event
keeps ageing, OutboxRelayStalled follows.

## Diagnose

1. `sum by (exception) (rate(outbox_send_failures_total{app="<app>"}[5m]))`: one exception or several?
2. Broker-side (`TimeoutException`, `NotLeaderOrFollowerException`, `NetworkException`): MSK health alerts,
   `aws_kafka_*` series, mesh egress to the brokers.
3. Record-side (`RecordTooLargeException`, `SerializationException`, authorization errors): the service's logs for
   the event id; the topic configuration and ACLs in the event-streaming repository.

## Mitigate

- Broker-side: follow the MSK runbooks; the relay resumes on its own.
- Record-side: the owning squad fixes or parks the event (service DLQ/outbox runbook); do not delete outbox rows
  without them.

## Escalate

Owning squad (label `squad`); event-streaming squad for broker, topic or ACL causes.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
