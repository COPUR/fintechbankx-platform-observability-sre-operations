# OutboxRelayStalled

Severity: critical (pages the owning squad). Source rule: see
`prometheus/rules/` (search for `alert: OutboxRelayStalled`).

## Meaning

`outbox_oldest_pending_age_seconds` of a service (label `service_id`) has been above 900 s for 5 minutes: the
oldest unpublished outbox event is not being sent. One threshold for every relay (loan, payment initiation,
request-to-pay, mandates, bulk, customer, risk, compliance, consent, payee, accounts ledger). The alert
looks at age, not backlog size, so a relay that keeps publishing during a traffic ramp does not trigger it.
Label `squad` is the service's own `squad` metric tag, or its namespace (lending, payments, customer, risk,
compliance, open-finance, corebanking, platform) when the series has none.

**Accounts ledger (`svc-acc-accounts-ledger`, squad corebanking): relay off by default.** The ledger runs its
relay only with `OUTBOX_RELAY_ENABLED: "true"` in its Helm values (chart default `"false"`), and it registers its
outbox gauges only while the relay is on (`accounts.outbox.relay.enabled=true`, ledger change dee26b0). Deployed
without it, the ledger exports no outbox series, so neither this alert nor OutboxParkedSignalMissing fires for it:
every account event it writes stays unpublished. OutboxSeriesMissing (warning, corebanking tickets) fires when
the ledger has been up for an hour without the series. Enable its relay in each environment's values
before deploying the ledger; from then on a stalled relay pages the corebanking squad like any other. Restarting
the ledger does not turn the relay on; only the Helm value does.

**A parked row also keeps this alert firing.** In the loan (`svc-ln-loan-lifecycle`), payment initiation
(`svc-pay-initiation-settlement`), bulk (`svc-pay-bulk-orchestration`) and accounts ledger
(`svc-acc-accounts-ledger`) relays, a parked row (payload error or operator park) holds back the later rows of its
aggregate (loan, payment, bulk file, account) until it is replayed, so the aggregate's events stay in order (the
ledger cites ADR-019 and ADR-021 decision 4). The held-back rows stay pending and count in
`outbox_oldest_pending_age_seconds`, so this alert fires, and keeps firing, for the rows the parked one holds back,
even while the relay publishes every other aggregate. The parked row itself does not count in the age;
OutboxEventsParked reports it.

## Impact

Events are not published; other contexts act on stale state (for example a disbursed loan not visible to payments).

## Diagnose

1. `service_id:outbox_oldest_pending_age_seconds:max{service_id="<service_id>"}` and
   `service_id:outbox_pending_events:max`: is the age still climbing, and is the backlog growing?
   (OutboxBacklogGrowing is suppressed for the service while this alert's condition holds.)
2. `sum by (exception) (increase(outbox_send_failures_total{service_id="<service_id>"}[10m]))`: sends failing
   (see OutboxSendFailures) or not attempted at all? `outbox_parked_events_total`: did the relay give up on
   events (see OutboxEventsParked)?
   Loan, payment initiation, bulk and accounts ledger: `max by (service_id) (outbox_parked_rows{service_id="<service_id>"})`
   above 0 with no recent increase of `outbox_send_failures_total` means parked rows hold back the oldest pending event.
3. Check that exactly one replica holds the relay advisory lock (logs) and that it is not stuck on a poison event (same event id retried).

## Mitigate

- Restart the replica holding the lock (`kubectl delete pod`) to release the advisory lock.
- Held back behind a parked row (loan, payment initiation, bulk, accounts ledger): a restart does not help. The
  owning squad replays the parked row or discards it with the service's outbox procedure (OutboxEventsParked); the
  alert clears once the held-back rows are published.
- Poison event: follow the service's DLQ/outbox runbook; do not delete outbox rows without the owning squad.

## Escalate

Owning squad (label `squad`) immediately; event-streaming squad if MSK is involved.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
