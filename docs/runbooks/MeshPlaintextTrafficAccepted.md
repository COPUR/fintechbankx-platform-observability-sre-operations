# MeshPlaintextTrafficAccepted

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: MeshPlaintextTrafficAccepted`).

## Meaning

A workload received requests whose `connection_security_policy` is not `mutual_tls`, despite mesh-wide STRICT mTLS.

## Impact

Security control breach: unauthenticated in-cluster traffic reaches a service.

## Diagnose

1. `istioctl x describe pod <pod> -n <namespace>` for the effective PeerAuthentication.
2. `kubectl get peerauthentication -A` for any policy other than the mesh default; `kubectl get destinationrule -A` for `tls.mode: DISABLE`.
3. Source: `source_workload` / `source_principal` labels of `istio_requests_total`.

## Mitigate

- Remove the weakening policy (mesh repo owns PeerAuthentication).
- Treat as a security incident if the source is unknown.

## Escalate

Mesh/security squad immediately; security incident process.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
