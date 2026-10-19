# MskUnderReplicatedPartitions

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: MskUnderReplicatedPartitions`).

## Meaning

Amazon MSK reports under-replicated partitions for 15 minutes (requires PER_BROKER enhanced monitoring).

## Impact

Durability reduced; another broker loss can block `acks=all` producers.

## Diagnose

1. Broker CPU, disk (`KafkaDataLogsDiskUsed`), network; MSK maintenance or patching window.

## Mitigate

- Usually self-heals after maintenance; expand storage if disk is full (IaC).

## Escalate

Event-streaming squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
