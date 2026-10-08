# KafkaProducerErrors

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: KafkaProducerErrors`).

## Meaning

The service's Kafka producer reports record send errors.

## Impact

With the outbox pattern events are retried, so expect OutboxBacklogGrowing next.

## Diagnose

1. Service logs for the producer exception (authorization, `NOT_ENOUGH_REPLICAS`, timeouts).
2. MSK alerts; IAM policy from terraform-modules `msk-client-access` for the service role.

## Mitigate

- Authorization failures: fix the topic-scoped IAM policy (IaC repo).
- `NOT_ENOUGH_REPLICAS`: MSK broker problem, see MskUnderReplicatedPartitions.

## Escalate

Owning squad; event-streaming squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
