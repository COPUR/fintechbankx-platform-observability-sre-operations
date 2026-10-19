# OpenProductsHistoryGuardCheckNotRunning

Severity: critical (pages the Open Data squad; the SRE pager is the backstop). Source rule:
`prometheus/rules/open-data-products.rules.yml` (search for `alert: OpenProductsHistoryGuardCheckNotRunning`).
Companion of [OpenProductsHistoryGuardCheckFailed](OpenProductsHistoryGuardCheckFailed.md): that alert pages when a
check run fails; this one pages when there is no recent successful run at all.

## Meaning

The CronJob `open-products-catalog-service-history-guard-check` in namespace `open-finance` (the 15-minute
`fbx_history_guard.verify()` check of `svc-of-open-products-catalog`, repository
`fintechbankx-openfinance-open-data-products-catalog`) is not giving a recent answer. Label `state`:

| `state` | Condition (kube-state-metrics) | Typical cause |
| --- | --- | --- |
| `suspended` | `kube_cronjob_spec_suspend == 1`, fires at once | someone set `spec.suspend: true` by hand (the chart sets no `suspend` value) |
| `no_recent_success` | `time() - kube_cronjob_status_last_successful_time > 2700` (more than 45 minutes, three schedules) and not suspended | runs keep failing (`OpenProductsHistoryGuardCheckFailed` fires too), Jobs are not created (quota, admission webhook, a stuck Job under `concurrencyPolicy: Forbid`, a start missed by more than `startingDeadlineSeconds: 300`), or the CronJob controller is not scheduling |
| `never_succeeded` | created more than 45 minutes ago, no `lastSuccessfulTime`, not suspended | a new install whose first runs fail or never start |

The rule sets `squad=open-data` and `service_id=svc-of-open-products-catalog` itself (kube-state-metrics series carry
no squad, and the `open-finance` namespace fallback would reach the open-finance squad).

**Same severity reasoning as the failed check: the 15-minute verify is a release blocker.** Without a recent
successful run nobody knows whether the append-only `product_history` is protected, so the environment is treated
as if the check had failed. The alert clears when the CronJob is not suspended and records a successful run less
than 45 minutes old (`status.lastSuccessfulTime`).

Not covered here: a CronJob that was deleted or never deployed has no series, so this alert cannot see it. While
Deployment `open-products-catalog-service` exists in the namespace, that raises
[OpenProductsHistoryGuardCheckMissing](OpenProductsHistoryGuardCheckMissing.md) after 10 minutes.

## Impact

- No promotion or upgrade of `open-products-catalog-service` to this environment until a check run succeeds.
- A guard that was disarmed or changed in the meantime goes unnoticed while the check does not run.

## Diagnose

1. `kubectl -n open-finance get cronjob open-products-catalog-service-history-guard-check -o wide`: `SUSPEND`,
   `LAST SCHEDULE`, and `kubectl ... -o jsonpath='{.status.lastSuccessfulTime}'`.
2. `state=suspended`: who suspended it and why. `kubectl -n open-finance get cronjob ... -o yaml --show-managed-fields`
   (`managedFields` names the manager and time of the change) and the change ticket. An approved
   break-glass does not suspend the CronJob (it is expected to fail between `disarm()` and `arm()`; see the failed-check
   runbook, Diagnose step 3).
3. `state=no_recent_success` or `never_succeeded`:
   - Is `OpenProductsHistoryGuardCheckFailed` firing too? Then runs execute and fail: work that runbook first; this
     alert clears with the first successful run.
   - No recent Jobs: `kubectl -n open-finance get jobs -l app.kubernetes.io/component=history-guard-check
     --sort-by=.metadata.creationTimestamp` and
     `kubectl -n open-finance get events --field-selector involvedObject.name=open-products-catalog-service-history-guard-check`
     (`FailedCreate`; `JobAlreadyActive` when a previous run is still active). Check the namespace ResourceQuota, admission
     webhooks, and a Job still running that blocks the next one under `concurrencyPolicy: Forbid`.
   - Jobs created but still running or pending: `kubectl -n open-finance describe job <job_name>` and its pod events.

## Mitigate

- Hold every release of `open-products-catalog-service` to this environment until a run succeeds.
- Suspended without an approved change ticket: resume it,
  `kubectl -n open-finance patch cronjob open-products-catalog-service-history-guard-check -p '{"spec":{"suspend":false}}'`,
  then treat the suspended period like a failed check: confirm with the DBA
  (`SELECT fbx_history_guard.verify();`, `fbx_history_guard.event` rows) that the guard stayed armed and intact.
- Not scheduling: fix the quota, webhook or stuck Job from Diagnose step 3.
- Then run the check once by hand and wait for it to complete:
  `kubectl -n open-finance create job --from=cronjob/open-products-catalog-service-history-guard-check history-guard-manual-<n>`.
  A failure pages as `OpenProductsHistoryGuardCheckFailed`; continue in that runbook. This alert clears once the
  CronJob records a successful run; if it stays after the manual run succeeded, it clears with the next scheduled
  success (within 15 minutes).
- Do not silence the alert for longer than the investigation.

## Escalate

Open Data squad (label `squad=open-data`) immediately. The DBA when the check could not run for a long period or was
suspended without an approved change. Security incident process when it was suspended to hide a guard change.
Until the Open Data squad's receiver keys are filled in (runbooks README, Routing), the SRE on-call is the first
responder.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
