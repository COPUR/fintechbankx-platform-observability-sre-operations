# ServiceInstanceScrapeFailing

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: ServiceInstanceScrapeFailing`).

## Meaning

A service pod exposes no application metrics for 5 minutes. Service pods are scraped through Istio merged metrics: Prometheus reads the sidecar agent on port 15020 (`/stats/prometheus`), and the agent fetches the app's `/actuator/prometheus` on 8081 from the rewritten `prometheus.io/*` annotations. The alert fires when that target is down, or when it is up but carries no Micrometer series (`process_uptime_seconds`).

## Impact

Blind spot for that pod; often the app is crash-looping, still starting, or its scrape annotations are wrong.

## Diagnose

1. `kubectl -n <namespace> get pod <pod> -o wide` and `kubectl -n <namespace> describe pod <pod>`.
2. Prometheus UI, *Status > Targets*, pool `podMonitor/observability/fintechbankx-services`: read the scrape error.
3. From the sidecar: `kubectl -n <namespace> exec <pod> -c istio-proxy -- curl -s localhost:15020/stats/prometheus | grep -c process_uptime_seconds` (0 means the agent could not read the app).
4. Check the pod annotations `prometheus.io/port: "8081"` and `prometheus.io/path: /actuator/prometheus` (the service chart sets them; Istio rewrites them to 15020).

## Mitigate

- Crash loop or start-up failure: follow the service's own runbook; roll back if a release caused it.
- Missing or wrong annotations: fix the service chart (owning squad).

## Escalate

Owning squad for app failures; mesh squad if metrics merging is disabled (`meshConfig.enablePrometheusMerge`).

Record what you did and the evidence (queries, timestamps) in the incident ticket.
