# OutboxDiscardPending

Severity: warning (owning squad). Source rule: see `prometheus/rules/` (search for `alert: OutboxDiscardPending`).

## Meaning

`outbox_discard_pending_age_seconds` of a service (label `service_id`) is the age of the oldest operator discard
request the relay has not carried out yet (0 when there is none). Every replica computes it from the table, so the
alert takes `max` per service, not `sum`. The relay normally carries out a request on its next run, within
seconds. The alert fires when the oldest request has waited more than 10 minutes and still does 5 minutes later,
so about 15 minutes after the request. The threshold is above the relay's longest back-off (5 minutes) after send
failures, so a broker outage alone does not raise it (OutboxSendFailures covers that). Label `squad` is the
service's `squad` metric tag, or its namespace when the series has none.

Only the accounts ledger (`svc-acc-accounts-ledger`, squad corebanking) exports this gauge so far, and only while its
relay is on (OutboxRelayStalled explains the relay-off case: no outbox series at all).

## Impact

The row stays parked until the request is carried out or withdrawn, and it holds back its aggregate's later events
(the ledger keeps each account's events in order), so OutboxRelayStalled fires too when the account has later
events waiting. Consumers wait for those events.

## Diagnose

The usual causes, in order:

1. **A session holds the row locked.** The relay skips a row an open transaction has locked and takes it on a later
   run. An operator's transaction left open at the prompt is the typical case. Personal operator logins (Terraform
   module `operator-db-login`) end an idle transaction after `idle_in_transaction_session_timeout` (60 s by
   default), so with them a lock that outlasts it is held on purpose or by a shared login. Find it as the master
   user:
   `select pid, usename, state, xact_start, query from pg_stat_activity where state like 'idle in transaction%' or wait_event_type = 'Lock' order by xact_start;`
2. **The row was sent while parked.** The relay recorded the send on the row (`sent_while_parked_at`) after the
   request was made; the database then refuses carrying out the discard (OutboxSentWhileParked fired for it).
3. **The relay does not run, or a run is stuck.** The service logs show no relay runs; OutboxRelayStalled fires as
   soon as any event waits longer than 900 s. A replica holds the relay lock only during a run (about once a second,
   then it releases it), so finding no holder is normal between runs. A replica that holds it while no run completes
   is stuck inside a run, for example marking a row sent while an operator's open transaction holds that row. Who
   holds it (ledger; the lock key is in the ledger's RUNBOOK):
   `select l.pid, a.client_addr, a.backend_start, a.state, a.wait_event_type from pg_locks l join pg_stat_activity a using (pid) where l.locktype = 'advisory' and l.classid = 6382435 and l.objid = 1601140084 and l.granted;`
   The same holder over several minutes, with no relay run logged, is a stuck run: end the blocking session (cause
   1), or restart the holder's pod (`kubectl -n corebanking delete pod <pod>`), which releases the lock.

The waiting requests, with a personal operator login (ledger):
`select event_id, aggregate_id, park_reason, sent_while_parked_at, discard_requested_at, discard_requested_by from sc_acc_accounts_ledger.outbox_event where discard_requested_at is not null and published_at is null order by discard_requested_at;`

## Mitigate

- Lock held: ask the session's owner to commit or roll back. If they cannot be reached, the DBA ends the session
  with `pg_terminate_backend(<pid>)`; the relay carries out the request on its next run.
- Sent while parked: withdraw the request and replay the row in one statement (the service's outbox procedure;
  ledger: `docs/RUNBOOK.md`, Outbox). Never retry the discard: consumers already have the event.
- Relay not running: follow OutboxRelayStalled.
- Do not delete or edit outbox rows without the owning squad.

## Escalate

Owning squad (label `squad`); the DBA for a session that must be ended.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
