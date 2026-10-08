# MeshMtlsHandshakeFailures

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: MeshMtlsHandshakeFailures`).

## Meaning

Envoy listener TLS handshake errors above 0.1/s on a sidecar for 10 minutes.

## Impact

Some callers cannot connect (usually a non-mesh client or an expired certificate).

## Diagnose

1. `istioctl proxy-config secret <pod> -n <namespace>` for certificate validity.
2. Callers without a sidecar (jobs, pods with injection disabled).
3. Requires the mesh repo to include `ssl` stats in `proxyStatsMatcher`; without it this alert cannot fire.

## Mitigate

- Inject the caller or route it through the ingress gateway; restart pods with stale certificates.

## Escalate

Mesh/security squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
