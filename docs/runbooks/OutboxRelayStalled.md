# OutboxRelayStalled

Severity: critical. Source rule: see `prometheus/rules/` (search for `alert: OutboxRelayStalled`).

## Meaning

The outbox backlog has not reached zero for 20 minutes and has not shrunk over the last 15.

## Impact

Events are not published; other contexts act on stale state (for example a disbursed loan not visible to payments).

## Diagnose

1. As OutboxBacklogGrowing.
2. Check that exactly one replica holds the relay advisory lock (logs) and that it is not stuck on a poison event (same event id retried).

## Mitigate

- Restart the replica holding the lock (`kubectl delete pod`) to release the advisory lock.
- Poison event: follow the service's DLQ/outbox runbook; do not delete outbox rows without the owning squad.

## Escalate

Owning squad immediately; event-streaming squad if MSK is involved.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
