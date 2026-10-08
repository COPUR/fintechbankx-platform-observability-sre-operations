# ServiceAllInstancesDown

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: ServiceAllInstancesDown`).

## Meaning

Every scraped pod of the service reports `up == 0`.

## Impact

The bounded context is unavailable; upstream callers fail or queue work.

## Diagnose

1. `kubectl -n <namespace> get deploy,rs,pod -l fintechbankx.io/service-id=<id>`.
2. `kubectl -n <namespace> logs deploy/<sa> -c <sa> --previous` for start-up failures (Flyway, secrets, OIDC issuer).
3. ExternalSecret status: `kubectl -n <namespace> get externalsecret`.
4. If pods are Running and Ready, the problem is scraping, not the service: see ServiceInstanceScrapeFailing.

## Mitigate

- Roll back the last release.
- Restore the missing secret or dependency (Aurora endpoint, Keycloak).

## Escalate

Owning squad on-call immediately; incident commander for customer-facing contexts (lending, payments).

Record what you did and the evidence (queries, timestamps) in the incident ticket.
