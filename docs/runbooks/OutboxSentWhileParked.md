# OutboxSentWhileParked

Severity: warning (owning squad). Source rule: see `prometheus/rules/` (search for `alert: OutboxSentWhileParked`).

## Meaning

`outbox_sent_while_parked_total` of a service (label `service_id`) increased in the last 15 minutes: an operator
parked an outbox row while the relay was sending it. The send completed, so Kafka has the event, but the relay
marks only unparked rows published, so the row stays parked. The relay writes `last_error`
"sent while parked: delivered to Kafka at <time>; replay it, do not discard it" on the row and logs an error with
the event id. Any increase alerts, including the first one of a counter that did not exist before (the counter
appears on the first such send). Label `squad` is the service's `squad` metric tag, or its namespace when the
series has none.

Only the accounts ledger (`svc-acc-accounts-ledger`, squad corebanking) exports this counter so far; any relay that
exports it is covered.

## Impact

- Consumers already have the event. The parked row still holds back the account's later events (the ledger keeps
  each account's events in order), so OutboxEventsParked has fired for the park, and OutboxRelayStalled fires once
  the held-back rows are older than 900 s.
- The row must never be discarded: a discard would record in `outbox_discard_audit` that a delivered event was
  never published. The ledger's database refuses a discard request on such a row, and the relay skips a request
  made before the note was written (that request then raises OutboxDiscardPending).

## Diagnose

1. The service's logs: "Outbox relay sent event <event id> (<type>) while an operator parked it" names the event
   and ends either "noted in last_error" (the usual case) or "the row was discarded meanwhile".
2. The rows, with a personal operator login (ledger):
   `select event_id, aggregate_id, event_type, park_reason, last_error, discard_requested_at from sc_acc_accounts_ledger.outbox_event where last_error like 'sent while parked%';`
3. The change ticket of the park: why the operator parked it, and whether a discard was planned.

## Mitigate

- Replay the row with the service's outbox procedure (ledger: `docs/RUNBOOK.md`, Outbox, replay statement). The
  relay sends it again in its original place, then the account's later rows; consumers de-duplicate on `eventId`.
  If a discard request is pending on the row, withdraw it in the same statement (`discard_requested_at = null`);
  the replay alone is refused while a request is pending.
- If the park was meant to keep a wrong event from consumers, it is too late for this one: they have it. Correct
  it with the consumers' squads (payments and lending for the ledger) through the service's own correction flow,
  never by a discard.
- If the log said "the row was discarded meanwhile", the audit row for that event id says it was never published,
  although Kafka has it. Record that in the ticket and tell the consumers' squads; the audit row cannot be changed.

## Escalate

Owning squad (label `squad`); the consumers' squads when the park was meant to keep the event from them.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
