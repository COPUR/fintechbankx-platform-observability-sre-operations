# MskConsumerGroupLagHigh

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: MskConsumerGroupLagHigh`).

## Meaning

CloudWatch `MaxOffsetLag` for a consumer group/topic above 1000 for 15 minutes.

## Impact

Consumers of that topic are behind.

## Diagnose

1. Map the consumer group to its service (group ids are owned by the consuming service).
2. Compare with the service-side KafkaConsumerLagHigh.

## Mitigate

- As KafkaConsumerLagHigh.

## Escalate

Owning squad of the consumer group.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
