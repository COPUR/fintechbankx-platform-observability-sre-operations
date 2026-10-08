# AuroraCpuHigh

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: AuroraCpuHigh`).

## Meaning

CloudWatch `CPUUtilization` (maximum) of an Aurora cluster instance above 80% for 15 minutes (via YACE).

## Impact

Query latency rises; services burn latency budget.

## Diagnose

1. Performance Insights top SQL for the cluster.
2. Which service owns the schema: cluster identifiers follow the service slug (`db_<ctx>_<cap>`).

## Mitigate

- Kill runaway queries with the owning squad; scale the instance class or add a reader for read traffic (IaC change).

## Escalate

Data platform on-call and the owning squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
