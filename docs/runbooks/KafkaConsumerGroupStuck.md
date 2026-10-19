# KafkaConsumerGroupStuck

Severity: critical (pages the owning squad). Source rule: see `prometheus/rules/` (search for
`alert: KafkaConsumerGroupStuck`).

## Meaning

CloudWatch `EstimatedMaxTimeLag` (YACE, `aws_kafka_estimated_max_time_lag_maximum`) of a consumer group
`cg.<service id>.<purpose>.v<n>` has been above 900 s for 5 minutes on one topic. Consumers retry transient
errors (for example a database error) without limit, so a single record can block its partition while the offset
lag stays small; that is why this alert uses time lag. It covers every consuming service, including the
consume-only open-finance services (retail, corporate, metadata). Label `squad` is the service's `squad` metric tag, else
the namespace it runs in; it is empty when the service exposes no metrics.

## Impact

Records behind the blocked one are not processed: projections, read models and downstream reactions of that
service are stale.

## Diagnose

1. `aws_kafka_max_offset_lag_maximum` for the same group and topic: small and steady (one blocked partition) or
   growing (consumer down or too slow, see MskConsumerGroupLagHigh)?
2. The service's logs: the same offset/record retried, and the exception (database, downstream call, validation).
3. `up{service_id="<service id>"}` and pod status: is the consumer running at all?

## Mitigate

- Transient cause (database failover, network): fix the dependency; the retry then succeeds on its own.
- Poison record: the owning squad decides (fix forward, or skip/park through the service's DLQ runbook). Do not
  reset consumer group offsets without them.

## Escalate

Owning squad (label `squad`, or by service id) immediately; event-streaming squad if MSK is involved.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
