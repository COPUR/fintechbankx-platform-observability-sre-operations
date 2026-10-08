# ServiceInstanceScrapeFailing

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: ServiceInstanceScrapeFailing`).

## Meaning

Prometheus could not scrape `/actuator/prometheus` on the management port (8081) of one pod for 5 minutes.

## Impact

Blind spot for that pod; often the pod is crash-looping or not ready.

## Diagnose

1. `kubectl -n <namespace> get pod <pod> -o wide` and `kubectl -n <namespace> describe pod <pod>`.
2. Prometheus UI, *Status > Targets*, pool `podMonitor/observability/fintechbankx-services`: read the scrape error.
3. `connection reset` or `403`: the namespace AuthorizationPolicy lacks an ALLOW for `cluster.local/ns/observability/sa/prometheus` on port 8081, or the pod has no sidecar.
4. `x509`/TLS errors: the Prometheus sidecar did not write certificates to `/etc/prom-certs` (check the `istio-proxy` container in the Prometheus pod).

## Mitigate

- Crash loop: follow the service's own runbook; roll back if a release caused it.
- Authorization: hand the missing ALLOW rule to the mesh repo (fintechbankx-platform-mesh-security-service-mesh).

## Escalate

Owning squad for app failures; mesh squad for authorization/mTLS errors.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
