# OpenProductsHistoryGuardCheckMissing

Severity: critical (pages the Open Data squad; the SRE pager is the backstop). Source rule:
`prometheus/rules/open-data-products.rules.yml` (search for `alert: OpenProductsHistoryGuardCheckMissing`).
Companion of [OpenProductsHistoryGuardCheckFailed](OpenProductsHistoryGuardCheckFailed.md) (a check run failed) and
[OpenProductsHistoryGuardCheckNotRunning](OpenProductsHistoryGuardCheckNotRunning.md) (the CronJob exists but has no
recent successful run): this one pages when the CronJob does not exist at all, which the other two cannot see.

## Meaning

Deployment `open-products-catalog-service` (`svc-of-open-products-catalog`, repository
`fintechbankx-openfinance-open-data-products-catalog`) exists in namespace `open-finance`, but the CronJob
`open-products-catalog-service-history-guard-check` (the 15-minute `fbx_history_guard.verify()` check) has not
existed there for 10 minutes. kube-state-metrics reports `kube_deployment_created` for the Deployment and no
`kube_cronjob_created` for the CronJob in the same namespace. Labels `deployment` and `cronjob` name the two objects.

| Typical cause | How to tell (Diagnose step 2) |
| --- | --- |
| The CronJob was deleted by hand | the release manifest (`helm get manifest`) still lists it |
| The release was rendered without it: the chart renders the CronJob and the pre-upgrade gate only with `externalSecret.enabled` (default `true`) | `externalSecret.enabled: false` in the release values, no CronJob in the manifest |
| The Deployment does not come from a chart version with the history-guard check (an older chart, or applied without Helm) | no CronJob and no `open-products-catalog-service-history-guard-gate` hook in the manifest, or no release |
| The first upgrade that adds the CronJob failed at its pre-upgrade gate, so nothing was applied | `OpenProductsHistoryGuardCheckFailed` fires for `job_name=open-products-catalog-service-history-guard-gate` |

The 10 minutes (`for: 10m`) cover a normal release: Helm creates a Deployment before a CronJob on install and
deletes the CronJob first on uninstall (seconds apart), then the kube-state-metrics watch and the 30 s scrape and
evaluation intervals. The pre-upgrade gate Job (up to 300 s) needs no allowance: `helm install` runs no pre-upgrade
hook, and before the upgrade that first adds the CronJob the Deployment of the older chart already runs without it
(the older-chart cause above), so the alert is already firing during that upgrade and clears once the gate passes
and the CronJob is created. If the gate fails, the CronJob is not created and the alert keeps firing (last cause
above).

The rule sets `squad=open-data` and `service_id=svc-of-open-products-catalog` itself (kube-state-metrics series carry
no squad, and the `open-finance` namespace fallback would reach the open-finance squad).

**Same severity reasoning as the failed check: the 15-minute verify is a release blocker.** Without the CronJob
nothing checks between releases whether the append-only `product_history` is protected, so the environment is
treated as if the check had failed. The alert clears when the CronJob exists again (or the Deployment is gone).

Not covered:

- Products not deployed in `open-finance` (no Deployment): nothing to check, no alert. The rule reads the Deployment,
  not a bare `absent()`, so clusters without the service stay silent.
- A copy of the service in another namespace: like the two other history-guard alerts, the rule is scoped to
  `open-finance` (the chart's default namespace and the platform contract for `svc-of-*` services).
- kube-state-metrics down: every `kube_*` series ends, so this alert (like the other two) resolves instead of
  firing. The default `TargetDown` (warning, SRE tickets) fires when the kube-state-metrics target has been down for
  10 minutes; nothing fires when kube-state-metrics is gone from service discovery altogether.

## Impact

- No promotion or upgrade of `open-products-catalog-service` to this environment until the CronJob exists again and
  a run succeeds. The only upgrade allowed is the one that restores the CronJob (Mitigate).
- A guard that is disarmed or changed in the meantime goes unnoticed until the next release's pre-upgrade gate, and
  when `externalSecret.enabled` is `false` there is no gate either.

## Diagnose

1. Is it really gone? `kubectl -n open-finance get cronjob open-products-catalog-service-history-guard-check`.
   - `NotFound`: go on with step 2.
   - It exists: kube-state-metrics is not reporting it (the history-guard alerts are blind until it does). Check
     `KubeStateMetricsListErrors`, the kube-state-metrics logs and its RBAC for `cronjobs`, and that
     `kube_cronjob_created{namespace="open-finance"}` returns series in Prometheus.
2. What the release says: `helm -n open-finance list` (release name, chart version, status), then
   `helm -n open-finance get manifest <release> | grep -n -A2 'kind: CronJob'`,
   `helm -n open-finance get values <release> --all | grep -A1 '^externalSecret'` and
   `helm -n open-finance history <release>`. Compare with the causes in the table above.
3. Deleted by hand: who and when. The cluster audit log (EKS control-plane audit logging) for a `delete` of
   `cronjobs` `open-products-catalog-service-history-guard-check`, and the change ticket.
4. A failed gate: work [OpenProductsHistoryGuardCheckFailed](OpenProductsHistoryGuardCheckFailed.md) first; the failed
   check stopped the upgrade that would have created the CronJob.

## Mitigate

- Hold every release of `open-products-catalog-service` to this environment except the one that restores the
  CronJob.
- Deleted by hand: run a `helm upgrade` of the release with the chart version and values that are deployed (the
  environment's normal deployment, nothing new). Helm re-creates resources of the release that are missing from
  the cluster. The pre-upgrade gate runs first; if it fails, continue in the failed-check runbook.
- `externalSecret.enabled: false`: restore the chart default (`true`) in the environment's values and deploy the same
  chart version. The chart renders the CronJob, the gate and the database credentials only then.
- Older chart or no Helm release: deploy the service with its chart at a version that has
  `templates/history-guard-check.yaml`.
- Treat the time without the CronJob like a failed check. Once it exists, run the check once by hand and wait for it
  to complete:
  `kubectl -n open-finance create job --from=cronjob/open-products-catalog-service-history-guard-check history-guard-manual-<n>`,
  and confirm with the DBA (`SELECT fbx_history_guard.verify();`, `fbx_history_guard.event` rows since the CronJob
  disappeared) that the guard stayed armed and intact.
- This alert clears at the first evaluation after kube-state-metrics reports the CronJob. From then on the other two
  alerts watch it: a failed run raises `OpenProductsHistoryGuardCheckFailed`, and a re-created CronJob has no
  `lastSuccessfulTime` until a run succeeds, so `OpenProductsHistoryGuardCheckNotRunning` (`never_succeeded`) fires if
  none succeeds within 45 minutes.
- Do not silence the alert for longer than the investigation.

## Escalate

Open Data squad (label `squad=open-data`) immediately. The DBA to confirm the guard state for the time without the
check. Security incident process when the CronJob was deleted without an approved change, or to hide a guard
change. Until the Open Data squad's receiver keys are filled in (runbooks README, Routing), the SRE on-call is the
first responder.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
