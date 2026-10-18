# OutboxEventsDiscarded

Severity: warning (owning squad). Source rule: see `prometheus/rules/` (search for `alert: OutboxEventsDiscarded`).

## Meaning

`outbox_discarded_events_total` of a service (label `service_id`) increased in the last 15 minutes: the relay
carried out operator discard requests. Each discarded row was parked and never published. For each one the relay
wrote an `outbox_discard_audit` row (a copy of the event, the reason, the database login that requested it and
when), which marks the outbox row published without sending it and releases the aggregate's later rows. Any
discard alerts, including the first one of a counter that did not exist before; `$value` is how many in the last
15 minutes. Label `squad` is the service's `squad` metric tag, or its namespace when the series has none.

This alert is a notification, not a fault: every discard reaches the owning squad, so it can be checked against
an approved change ticket.

Only the accounts ledger (`svc-acc-accounts-ledger`, squad corebanking) exports this counter so far; any relay that
exports it is covered.

## Impact

Consumers never receive these events. For the ledger, a missing Debited or Credited event leaves the payments and
lending squads' view of that account's balance wrong until they reconcile it. The ledger's own state (`account`,
`journal_entry`, `posting_line`) is unchanged, so the ledger's account API still answers correctly. A discard
cannot be undone: a published row is final.

## Diagnose

1. The discards, with a personal operator login (ledger):
   `select event_id, aggregate_id, event_type, park_reason, discard_reason, requested_by, requested_at, discarded_at from sc_acc_accounts_ledger.outbox_discard_audit where discarded_at > now() - interval '1 hour' order by discarded_at desc;`
2. For each row:
   - a change ticket matches `discard_reason`, and it records the consumers' squads' agreement;
   - `requested_by` is a personal operator login (`op_<name>`), not a shared login (db-import, migration or master
     user).
3. The service's logs: "Outbox relay discarded <n> parked event(s) at an operator's request".

## Mitigate

- Approved ticket and a personal login: link the alert to the ticket. Nothing else to do.
- No approved ticket, or a shared login in `requested_by`: treat it as a security incident. Keep the audit rows
  and the database's own log (pgaudit, connection logging), which name the session; have the consumers' squads
  reconcile the affected accounts against the ledger's API.
- Do not delete or edit outbox or audit rows. The database refuses it for personal operator logins only: the schema
  owner (migration login) and the master user can rewrite or delete `outbox_discard_audit` rows, `requested_by`
  included, and the service's runtime login can delete a discarded outbox row. So when a shared login is suspected,
  first copy the audit rows (the query above) and the database's log for that time out of the database, into the
  incident ticket, before anyone else uses those logins.

## Escalate

Owning squad (label `squad`); the consumers' squads (payments, lending for the ledger); the platform squad (security
stand-in) when the discard has no approved ticket or came from a shared login. The alert carries `team: security`, so
the platform squad gets every discard as a ticket too.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
