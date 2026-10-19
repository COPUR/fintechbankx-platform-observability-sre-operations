# LoanCreditReservationsPendingTooLong

Severity: warning. Routing: label `squad` (the loan service's `squad=lending` metric tag, else namespace `lending`)
sends it to `lending-tickets`; the SRE ticket receiver is the backstop. Source rule:
`prometheus/rules/lending-credit-reservations.rules.yml`.

## Meaning

Gauge `loan_credit_reservations_pending` (Micrometer `loan.credit.reservations.pending`) of the loan service
(`svc-ln-loan-lifecycle`) stayed above zero at every evaluation for 10 minutes: credit reservations or releases
with the customer service (`svc-cus-profile-kyc`) are still waiting for an answer. It need not be the same
reservation the whole time; one evaluation at zero restarts the clock. The value is the current count (max over
the pods). The metric is Proposed: the loan service does not export it in a pushed branch yet.

## Impact

Disbursements or repayments that depend on those reservations are delayed. Rows the loan service's sweep cannot
settle (the customer service never confirmed the reserve or release) stay in this gauge; they do not move to
LoanCreditReservationOperatorAttention, whose only reason is `release_exceeds_reservation`. While the count does
not drain, the customer's available credit shown by the customer service may be wrong.

## Diagnose

1. `max(loan_credit_reservations_pending{service_id="svc-ln-loan-lifecycle"})` over the last hour: steady, growing,
   or a slow drain?
2. Customer service: `svc-cus-profile-kyc` availability and latency SLOs, 5xx and timeouts on
   `/api/v1/customers/*/credit/*`, mesh authorization denials between `lending` and `customer`.
3. Loan service: HikariCP and JVM alerts, its logs for credit-client timeouts.

## Mitigate

- Customer service down or slow: follow its runbooks; pending reservations settle once it answers.
- Loan service stuck while the customer service is healthy: lending squad; restarting the pods is safe only if the
  loan service's runbook says reservations resume from the database.

## Escalate

Lending squad (label `squad`); customer squad when the customer service is the cause.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
