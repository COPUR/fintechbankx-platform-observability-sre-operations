# LoanCreditReservationOperatorAttention

Severity: warning. Routing: label `squad` (the loan service's `squad=lending` metric tag, else namespace `lending`)
sends it to `lending-tickets`; the SRE ticket receiver is the backstop. Source rule:
`prometheus/rules/lending-credit-reservations.rules.yml`.

## Meaning

The loan service (`svc-ln-loan-lifecycle`) reports credit reservations with the customer service
(`svc-cus-profile-kyc`, `POST .../credit/reserve` and `.../credit/release`) that it cannot settle on its own and
that need an operator: gauge `loan_credit_reservations_operator` (Micrometer `loan.credit.reservations.operator`)
above zero for one minute, one alert per `reason`:

- `release_exceeds_reservation`: a release asked for more credit than the loan had reserved. This is the only
  reason the loan service exports.
- any other reason the loan service adds later alerts the same way.

A reserve or release the customer service has not confirmed is not an operator reason: the loan service's sweep
keeps retrying it, and rows it cannot settle show in `loan_credit_reservations_pending`
([LoanCreditReservationsPendingTooLong](LoanCreditReservationsPendingTooLong.md)).

The value is the number of reservations (max over the service's pods; the gauge counts rows in the loan database).
The metric is Proposed: the loan service does not export it in a pushed branch yet, so this alert stays silent
until it does. Labels carry no loan, customer or reservation id; find them in the loan database.

## Impact

Customer credit may be held for a loan that was not disbursed, or released twice. The customer's available credit
shown by the customer service is wrong until the reservation is reconciled; a later disbursement can be refused
or over-reserve.

## Diagnose

1. `max by (reason) (loan_credit_reservations_operator{service_id="svc-ln-loan-lifecycle"})`: which reasons, how
   many, since when (Grafana, range query).
2. The loan service's logs for credit-client warnings and errors in that window (messages carry no customer or
   loan ids).
3. The loan database (lending squad, read-only role): the reservation rows behind the reason
   (`credit_reservation_generation`, `pending_compensation`), and the customer service's credit position
   (`GET /api/v1/customers/{id}/credit`) for the same customer.
4. Customer service health: `svc-cus-profile-kyc` availability SLO, its 5xx rate, mesh denials between `lending`
   and `customer`.

## Mitigate

- `release_exceeds_reservation`: do not re-send the release. The lending squad compares the loan's reserved amount
  with the customer service's position and corrects it with the customer squad.
- The gauge falls to zero when the rows are settled through the loan service's reconciliation steps (extraction
  runbook `docs/migration/RUNBOOK-EXTRACT-ln-loan-lifecycle.md` in the loan repository).
- Never edit reservation rows or the customer's credit outside the services' own reconciliation paths.

## Escalate

Lending squad (label `squad`); customer squad for the customer service's credit ledger.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
