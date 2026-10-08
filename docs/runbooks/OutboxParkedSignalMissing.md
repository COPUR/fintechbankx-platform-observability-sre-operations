# OutboxParkedSignalMissing

Severity: warning (owning squad, ticket). Source rule: see `prometheus/rules/` (search for `alert: OutboxParkedSignalMissing`).

## Meaning

A service reports `outbox_oldest_pending_age_seconds` (it runs a transactional outbox relay) but has exported none
of `outbox_parked_events_total`, `outbox_parked_rows` or `outbox_parked_events` for an hour. OutboxEventsParked
reads those series, so an event parked by this relay would not alert. The counter is registered lazily (first
park), so only the gauges are required; every relay must register one of them at start-up.

## Impact

No direct impact on traffic. A parked event in this service would stay unpublished without a page: consumers
(projections, sagas, open-finance views) silently miss it.

## Diagnose

1. `{__name__=~"outbox_.+", service_id="<service_id>"}`: which outbox series does the service export?
2. The service's outbox configuration (`OutboxConfiguration`): is a parked gauge registered? Was it renamed to a
   name outside the contract above?
3. The PodMonitor scrape of the service (`up{service_id="<service_id>"}`, ServiceInstanceScrapeFailing).

## Mitigate

- The owning squad registers Counter `outbox.parked.events` (tag `exception`) and Gauge `outbox.parked.rows`, as
  the loan, initiation, mandates, request-to-pay, customer, risk and compliance relays do.
- Until it ships, check the service's parked rows by hand after every deploy.

## Escalate

Owning squad (label `squad`); the application architect for the metric contract.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
