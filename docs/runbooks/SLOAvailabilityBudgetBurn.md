# SLOAvailabilityBudgetBurn

Severity: critical (page: 14.4x over 1h+5m or 6x over 6h+30m) / warning (ticket: 3x over 1d+2h or 1x over 3d+6h). Source rule: see `prometheus/rules/` (search for `alert: SLOAvailabilityBudgetBurn`).

## Meaning

The share of non-actuator requests answered with 5xx is consuming the 30-day 99.9% error budget faster than the burn-rate threshold.

## Impact

Customers or calling contexts see failed requests. At 14.4x the whole monthly budget is gone in about two days.

## Diagnose

1. Open the *FinTechBankX / SLO burn* dashboard (uid `fbx-slo-burn`) and the *Service RED* dashboard (uid `fbx-service-red`) for the `service_id` in the alert.
2. Find the failing routes: `topk(5, sum by (uri, status) (rate(http_server_requests_seconds_count{service_id="<id>",status=~"5.."}[5m])))`.
3. Check recent rollouts: `kubectl -n <namespace> rollout history deploy/<sa>` and the service repo's release notes.
4. Check dependencies: Hikari timeouts, outbox stalls, Aurora/MSK alerts firing at the same time; traces with `status=error` in Tempo for the service.

## Mitigate

- Recent deploy correlates: roll back (`kubectl -n <namespace> rollout undo deploy/<sa>` or revert the Helm release).
- Dependency down: follow that dependency's runbook; shed load or open the circuit breaker if the service provides one.
- Ticket only: open a backlog item for the owning squad with the failing routes and the budget remaining.

## Escalate

Owning squad on-call (label `owner`). Page the incident commander if more than one service burns at once.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
