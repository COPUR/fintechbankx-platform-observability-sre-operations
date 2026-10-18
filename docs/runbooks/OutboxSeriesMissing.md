# OutboxSeriesMissing

Severity: warning (corebanking squad). Source rule: see `prometheus/rules/` (search for `alert: OutboxSeriesMissing`).

## Meaning

The accounts ledger (`svc-acc-accounts-ledger`) has been scraped and up for an hour, but exports no
`outbox_oldest_pending_age_seconds`. The ledger registers its outbox gauges only while its relay runs, which needs
`OUTBOX_RELAY_ENABLED: "true"` in its Helm values (chart default `"false"`). So the relay is off, or the gauges are
not registered.

## Impact

Every account event the ledger writes stays in its outbox table and never reaches Kafka. Consumers (payments,
lending) work on stale balances. No other outbox alert can fire for the ledger while the series is missing
(OutboxRelayStalled explains why).

## Diagnose

1. Check the deployed value: `kubectl -n corebanking get deploy -o yaml | grep -A1 OUTBOX_RELAY_ENABLED`.
2. Check the metrics endpoint of one pod for `outbox_` series.
3. If the value is `"true"` and the series is still missing, the ledger did not register the gauges: read its
   startup log and raise it with the corebanking squad.

## Mitigate

Set `OUTBOX_RELAY_ENABLED: "true"` in that environment's ledger values and roll the deployment. The relay then
publishes the waiting events in order; OutboxRelayStalled pages if the oldest one is already older than 15 minutes.

## Escalate

Corebanking squad (ledger owner); the consumers' squads (payments, lending) when balances are reported stale.
