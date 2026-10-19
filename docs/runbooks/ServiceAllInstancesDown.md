# ServiceAllInstancesDown

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: ServiceAllInstancesDown`).

## Meaning

kube-state-metrics reports that no pod labelled `fintechbankx.io/service-id=<id>` is Ready for 2 minutes.

## Impact

The bounded context is unavailable; upstream callers fail or queue work.

## Diagnose

1. `kubectl -n <namespace> get deploy,rs,pod -l fintechbankx.io/service-id=<id>`.
2. `kubectl -n <namespace> logs deploy/<sa> -c <sa> --previous` for start-up failures (Flyway, secrets, OIDC issuer).
3. ExternalSecret status: `kubectl -n <namespace> get externalsecret`.
4. Readiness group includes the database: check Aurora alerts and the readiness endpoint (`/actuator/health/readiness` on 8081).

## Mitigate

- Roll back the last release.
- Restore the missing secret or dependency (Aurora endpoint, Keycloak).

## Escalate

Owning squad on-call immediately; incident commander for customer-facing contexts (lending, payments).

Record what you did and the evidence (queries, timestamps) in the incident ticket.
