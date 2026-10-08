# JvmHeapSaturationHigh

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: JvmHeapSaturationHigh`).

## Meaning

Heap used is above 90% of the maximum heap for 10 minutes on one pod.

## Impact

Long GC pauses, latency SLO burn, OOMKill and restart.

## Diagnose

1. *Service RED* dashboard JVM row: heap by pool, GC pause rate.
2. `kubectl -n <namespace> top pod <pod>`; container restarts with reason `OOMKilled`.
3. Compare across pods: a single pod suggests a hot key or a stuck batch; all pods suggest a leak or undersized heap.

## Mitigate

- Restart the single affected pod (`kubectl delete pod`; the PDB keeps capacity).
- Raise the memory request/limit in the service chart if the working set grew legitimately.
- Capture a heap dump before restarting if it recurs (ask the owning squad).

## Escalate

Owning squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
