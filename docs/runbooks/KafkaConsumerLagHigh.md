# KafkaConsumerLagHigh

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: KafkaConsumerLagHigh`).

## Meaning

A service consumer (Micrometer `kafka_consumer_fetch_manager_records_lag_max`) is more than 1000 records behind for 10 minutes.

## Impact

Delayed reactions to other contexts' events.

## Diagnose

1. *Kafka & outbox* dashboard: lag per client id, consumption rate.
2. Consumer errors or retries in the service logs; DLQ topic growth (`evt.<ctx>.<aggregate>.dlq.v<major>`).
3. Partition count vs replica count (consumers beyond the partition count sit idle).

## Mitigate

- Scale the consumer up to the partition count.
- Fix the failing handler; poison messages go to the DLQ, not into a retry loop.

## Escalate

Owning squad.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
