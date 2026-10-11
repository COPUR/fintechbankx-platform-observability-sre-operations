# OpenProductsHistoryGuardCheckFailed

Severity: critical (pages the Open Data squad; the SRE pager is the backstop). Source rule:
`prometheus/rules/open-data-products.rules.yml` (search for `alert: OpenProductsHistoryGuardCheckFailed`).

## Meaning

A history-guard check Job of the products catalog (`svc-of-open-products-catalog`, repository
`fintechbankx-openfinance-open-data-products-catalog`) failed in namespace `open-finance`
(`kube_job_status_failed > 0`, or `kube_job_failed{condition="true"}` when the Job failed before any of its pods
failed). The check runs the service image in check mode, calls
`fbx_history_guard.verify()` as the runtime role and exits non-zero unless the answer is `armed, intact`. Two
workloads run it, with `backoffLimit: 0` and `activeDeadlineSeconds: 300`:

| Label `job_name` | Workload | Matched by |
| --- | --- | --- |
| `open-products-catalog-service-history-guard-check-<n>` (or any name for a Job created by hand from the CronJob) | CronJob `open-products-catalog-service-history-guard-check`, every 15 minutes | owner (`kube_job_owner`, `owner_kind="CronJob"`) |
| `open-products-catalog-service-history-guard-gate` | Helm `pre-upgrade` hook (the release gate) | exact name |

Label `reason` comes from kube-state-metrics: `BackoffLimitExceeded` means the check exited non-zero (a `verify()`
answer other than `armed, intact`, or a start-up or connection error); `DeadlineExceeded` means it ran longer than
300 s (usually a database connection that never completed). **No `reason` label** means the Job failed before any
pod failed: the deadline ran out while no pod was running, usually because the pod was never created (a
ResourceQuota or an admission webhook refused it). The check did not run at all.

**A failed check is a release blocker for the environment.** Until the cause is known, the append-only
`product_history` may be unprotected. The alert keeps firing while the failed Job exists, even after a later run
succeeds: the CronJob keeps its last 3 failed Jobs and the gate Job stays until the next upgrade attempt. It
clears when someone deletes the failed Job after the investigation (Mitigate).

Routing: kube-state-metrics series carry no squad, so the rule sets `squad=open-data` and
`service_id=svc-of-open-products-catalog`. Alertmanager sends it to `open-data-pager` and `open-data-tickets`, not
to the `open-finance` namespace squad. The kube-prometheus-stack default `KubeJobFailed` (warning) also fires for
the same Job after 15 minutes; an Alertmanager inhibit rule mutes it while this alert fires for the same
`namespace` and `job_name` (`deploy/values/kube-prometheus-stack.yaml`, tested by the inhibition cases in
`scripts/validate/testdata/alertmanager-routes.yaml`), so the open-finance squad does not get a second ticket.
This alert is the one to act on.

## Impact

- No promotion or upgrade of `open-products-catalog-service` to this environment until the check passes. A failed
  gate Job has already stopped the `helm upgrade` that created it, and nothing was applied.
- If `verify()` reported a broken guard, product history rows could have been changed or removed while the guard
  was off. Published catalogue data may no longer match its recorded history.

## Diagnose

1. Which Job, when, and why: `kubectl -n open-finance get jobs -l app.kubernetes.io/component=history-guard-check`
   and `kubectl -n open-finance describe job <job_name>` (start and completion time, failure condition).
2. The check's answer: `kubectl -n open-finance logs job/<job_name> -c history-guard-check`. Save the output in the
   incident ticket before anything is deleted.
   - `DISARMED`, `CHANGED SINCE ARMED`, `EVENT TRIGGERS MISSING OR DISABLED` or `GUARD STATE NOT APPEND-ONLY`: the
     guard itself is not intact. Go to step 3.
   - A connection, authentication or TLS error, or `reason=DeadlineExceeded`: the check could not ask. Check the
     ExternalSecret `open-products-catalog-service-db` (synced, not expired), the ConfigMap holding the RDS CA
     bundle, namespace egress to Aurora for pods labelled `app.kubernetes.io/component=history-guard-check`, and
     Aurora health (AuroraCpuHigh, AuroraFreeableMemoryLow). The guard state is unknown until a run passes.
   - No `reason` label and no pod to read logs from: `kubectl -n open-finance describe job <job_name>` shows the
     `Failed` condition, and `kubectl -n open-finance get events --field-selector involvedObject.name=<job_name>`
     shows why no pod was created (`FailedCreate`: quota exceeded, or an admission webhook denied it). Fix that
     first; the guard state is unknown until a run passes.
3. Was a break-glass change planned? Look for an approved change ticket and for the annotation
   `fintechbankx.io/history-guard-break-glass` on Deployment `open-products-catalog-service`, which a break-glass
   release (`historyGuardCheck.breakGlassTicket`) sets. During an approved break-glass the CronJob is expected to
   fail between `disarm()` and `arm()`.
4. The guard's own record (DBA, read only): `SELECT fbx_history_guard.verify();` and the latest rows of
   `fbx_history_guard.event` (who disarmed or re-armed, when, with which ticket). Compare with the change ticket.
5. Is the CronJob still scheduling? `kubectl -n open-finance get cronjob open-products-catalog-service-history-guard-check`
   (last schedule and last successful time). A suspended CronJob or a missed schedule does not raise this alert;
   it raises [OpenProductsHistoryGuardCheckNotRunning](OpenProductsHistoryGuardCheckNotRunning.md) (suspended, or no
   successful run for more than 45 minutes). A CronJob that does not exist raises
   [OpenProductsHistoryGuardCheckMissing](OpenProductsHistoryGuardCheckMissing.md).

## Mitigate

- Hold every release of `open-products-catalog-service` to this environment. Do not set
  `historyGuardCheck.breakGlassTicket` to get past the gate without an approved change ticket.
- **Guard not intact, no approved change:** treat it as a security incident. Keep the evidence (Job logs,
  `fbx_history_guard.event` and `fbx_history_guard.armed` rows, the database audit log) before anyone changes the
  guard. The DBA restores it as the cluster admin (the products repository's
  `db/bootstrap/history-guard.sql` and `docs/migration/RUNBOOK-EXTRACT-of-open-products-catalog.md`, section 2.3).
  `arm()` refuses while the guard is armed, and the guard is usually still armed when the answer is not
  `DISARMED` (`verify()` checks the triggers before the arming state), so the step depends on the answer:
  - `EVENT TRIGGERS MISSING OR DISABLED`: do not call `arm()`. If the triggers are disabled, re-enable them with
    plain `ENABLE` (not `ENABLE ALWAYS` or `ENABLE REPLICA`, which `verify()` does not accept):
    `ALTER EVENT TRIGGER fbx_history_guard_ddl ENABLE;` and `ALTER EVENT TRIGGER fbx_history_guard_drop ENABLE;`.
    If one is missing, re-run `db/bootstrap/history-guard.sql`; it refuses only when `verify()` answers
    `armed, intact` or `CHANGED SINCE ARMED`, and it keeps the recorded arming state.
  - `GUARD STATE NOT APPEND-ONLY`: re-run `db/bootstrap/history-guard.sql`, which re-creates the guard-state
    triggers to fire ALWAYS. An `ALTER TABLE` on `fbx_history_guard.armed` or `.event` is refused while the guard is
    armed. While those triggers were off, the guard's own rows could have been rewritten: compare them with the
    audit log.
  - After either of the two, run `SELECT fbx_history_guard.verify();` again. If it now answers
    `CHANGED SINCE ARMED`, something changed while the triggers were off: go on with the next item.
  - `CHANGED SINCE ARMED`: `arm()` and the bootstrap both refuse. Find the change in the audit log and undo it.
    An undo that brings the protected objects back to the recorded state can pass the event trigger (revoking an
    added grant does), and `verify()` answers `armed, intact` again. If the event trigger refuses the undo,
    `SELECT fbx_history_guard.disarm('<ticket>');`, undo, then `SELECT fbx_history_guard.arm('<ticket>');`.
    `arm()` records whatever state it finds as the new baseline: disarm and arm over a change that was not undone
    only when that change is approved under a change ticket and reviewed, never just to clear the alert.
  - `DISARMED`: check the history objects first, because `arm()` records whatever state it finds as the
    baseline. Then `SELECT fbx_history_guard.arm('<ticket>');`, which must return `armed, intact`.
- **Approved break-glass in progress:** finish the sequence in that runbook (disarm, hand back only if needed,
  deploy, arm).
- **The check could not run:** fix the credential, CA bundle, egress or database problem from Diagnose step 2.
- Then run the check once by hand and wait for it to complete:
  `kubectl -n open-finance create job --from=cronjob/open-products-catalog-service-history-guard-check history-guard-manual-<n>`.
  A failure of this Job raises the alert too.
- When a run has completed successfully and the cause is recorded in the incident ticket, clear the alert by deleting
  the failed Jobs: `kubectl -n open-finance delete job <job_name>`. The next `helm upgrade` replaces a failed gate
  Job, or delete it the same way. Do not delete a failed Job before its logs are saved, and do not silence the
  alert for longer than the investigation.

## Escalate

Open Data squad (label `squad=open-data`) immediately. The DBA for the guard state. Security incident process
when the guard was disarmed or changed without an approved change ticket. Until the Open Data squad's receiver
keys are filled in (runbooks README, Routing), the SRE on-call is the first responder.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
