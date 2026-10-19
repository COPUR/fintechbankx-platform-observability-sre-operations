# KafkaUnderReplicatedPartitions

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: KafkaUnderReplicatedPartitions`).

## Meaning

A Strimzi (non-AWS) Kafka cluster reports under-replicated partitions (migrated monolith rule).

## Impact

With min.insync.replicas=2, a further broker loss blocks producers using acks=all.

## Diagnose

1. `kubectl -n kafka get kafka,kafkanodepool,pod`.
2. Broker logs for disk or network errors.

## Mitigate

- Restore the failed broker pod/volume; do not lower min.insync.replicas.

## Escalate

Event-streaming squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
