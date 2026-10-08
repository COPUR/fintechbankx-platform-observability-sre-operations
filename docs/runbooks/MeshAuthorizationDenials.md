# MeshAuthorizationDenials

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: MeshAuthorizationDenials`).

## Meaning

A caller principal receives more than one 403 per second from a workload for 10 minutes.

## Impact

A legitimate integration may be blocked by default-deny, or an unauthorised caller is probing.

## Diagnose

1. Envoy RBAC denials show `response_code=403` with empty upstream; app-level 403s also count. Check the sidecar access log for `rbac_access_denied_matched_policy`.
2. Compare the caller with the ALLOW list in the destination namespace's AuthorizationPolicy.

## Mitigate

- Legitimate caller: request the ALLOW rule in the mesh repo (do not loosen the namespace policy).
- Unknown caller: security incident process.

## Escalate

Mesh/security squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
