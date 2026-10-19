# JvmGcTimeHigh

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: JvmGcTimeHigh`).

## Meaning

The pod spends more than 10% of wall-clock time in GC pauses.

## Impact

Throughput drop and latency spikes.

## Diagnose

1. Heap utilisation on the same pod (usually JvmHeapSaturationHigh fires too).
2. `rate(jvm_gc_pause_seconds_count{pod="<pod>"}[5m])` by `cause`.

## Mitigate

- Same as JvmHeapSaturationHigh; consider a larger heap or fewer in-memory batches.

## Escalate

Owning squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
