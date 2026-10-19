# LoanCreditReservationSignalMissing

Severity: warning. Routing: label `squad` (the loan service's `squad=lending` metric tag, else namespace `lending`)
sends it to `lending-tickets`; the SRE ticket receiver is the backstop. Source rule:
`prometheus/rules/lending-credit-reservations.rules.yml` (mirrors OutboxParkedSignalMissing).

## Meaning

The loan lifecycle service (`service_id="svc-ln-loan-lifecycle"`) exports `outbox_oldest_pending_age_seconds`, so
it is up and scraped, but has exported neither `loan_credit_reservations_pending` nor
`loan_credit_reservations_operator` for an hour. LoanCreditReservationOperatorAttention and
LoanCreditReservationsPendingTooLong read those gauges, so a stuck or unsettled credit reservation would not alert.
Both gauges must be registered at start-up (Micrometer `Gauge.builder`, not lazily on the first reservation).

The gauges are Proposed: until the loan service release that adds them, this alert is expected and stays open as
a lending ticket. Do not silence it; it closes by itself when the release exports either gauge.

## Impact

No direct impact on traffic. Customer credit held or released wrongly would go unnoticed until a customer or a
reconciliation finds it.

## Diagnose

1. `{__name__=~"loan_credit_.+|outbox_.+", service_id="svc-ln-loan-lifecycle"}`: which series does the service
   export? A different name means the rule or the service has to change, not the alert.
2. The loan service release notes and its metrics configuration: are the gauges registered, and under which names?
3. All pods or some: an old image during a rollout without the gauges does not raise this alert as long as one pod
   exports them.

## Mitigate

- Gauges renamed: the lending squad restores the agreed names, or changes this repository's rules in the same
  release train (rules, promtool tests, AMP keep list).
- Gauges never added: the lending squad schedules them; the alert stays open as the reminder.

## Escalate

Lending squad (label `squad`). Observability squad if the series exist but are dropped by the scrape config.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
