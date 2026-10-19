# OutboxBacklogGrowing

Severity: warning. Source rule: see `prometheus/rules/` (search for `alert: OutboxBacklogGrowing`).

## Meaning

More than 100 domain events sit in the service's transactional outbox and the backlog grew over the last 10 minutes.
Not raised while the same service's oldest pending event is older than 900 s: OutboxRelayStalled pages then
instead, so a stalled relay raises one alert, not two.

## Impact

Downstream contexts see events late (eventual consistency window grows).

## Diagnose

1. *Kafka & outbox* dashboard (uid `fbx-kafka-outbox`): backlog per service, producer errors.
2. Service logs for the outbox relay (`OutboxRelay`) and Kafka producer errors.
3. MSK health: MskOfflinePartitions / MskUnderReplicatedPartitions; IAM auth errors after a role change.

## Mitigate

- Kafka unreachable: fix MSK/IAM first; the relay drains automatically.
- Relay disabled by config (`OUTBOX_RELAY_ENABLED=false`) by mistake: re-enable via the service chart.

## Escalate

Owning squad; event-streaming squad for MSK issues.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
