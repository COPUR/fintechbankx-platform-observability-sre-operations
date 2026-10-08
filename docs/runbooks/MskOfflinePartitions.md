# MskOfflinePartitions

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: MskOfflinePartitions`).

## Meaning

Amazon MSK reports offline partitions.

## Impact

Producers and consumers of those partitions are blocked; outboxes back up.

## Diagnose

1. MSK console: broker status, storage, maintenance events.
2. `aws kafka list-nodes --cluster-arn <arn>`.

## Mitigate

- Open an AWS support case at the appropriate severity; MSK manages broker recovery.

## Escalate

Event-streaming squad and incident commander.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
