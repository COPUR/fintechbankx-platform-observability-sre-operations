# Runbooks

One page per alert defined in `prometheus/rules/`. Every alert's `runbook_url` points here; `scripts/rules/rules_tool.py check` fails CI when a page is missing.

## Routing (Proposed)

Alertmanager (`alertmanager.config` in `deploy/values/kube-prometheus-stack.yaml`) routes every alert on its
`squad` label, or on its namespace when it has no `squad`:

| Team | Matches | `critical` | `warning` (and `critical`) |
| --- | --- | --- | --- |
| lending, payments, customer, risk, compliance, open-finance, corebanking, platform | `squad="<team>"`, or `squad=""` and `namespace="<team>"` | `<team>-pager` (PagerDuty) | `<team>-tickets` (Slack `#fbx-<team>-alerts`) |
| open-data (Open Data squad: products catalog) | `squad="open-data"` only; its services run in namespace `open-finance`, whose fallback stays with the open-finance squad, so its alerts set `squad` themselves (OpenProductsHistoryGuardCheckFailed, OpenProductsHistoryGuardCheckMissing, OpenProductsHistoryGuardCheckNotRunning) | `open-data-pager` | `open-data-tickets` (Slack `#fbx-open-data-alerts`) |
| security (stand-in) | `team="security"` (KeycloakServiceAccountAdminEventOutOfScope, critical except `change=representation`, warning for now; the customer squad route matches too) | `platform-pager` | `platform-tickets` |
| SRE backstop | every alert, after the routes above | `sre-pager` | `sre-tickets` |

No security on-call receiver is named yet: the `team="security"` route uses the platform squad's receivers until
one is, then gets its own `security-pager` and `security-tickets`. `info` alerts are not sent. The Watchdog goes to the `deadman` receiver only.

**Receiver endpoints are operator-filled.** No endpoint, routing key or webhook URL is committed. Each receiver
reads a file from the Secret `alertmanager-receivers`, which ExternalSecrets syncs from Secrets Manager
`<env>/observability/alertmanager-receivers`. Operators add the JSON keys `<team>-pagerduty-routing-key` and
`<team>-slack-webhook-url` for every team above (plus `pagerduty-routing-key`, `slack-webhook-url` and
`deadman-webhook-url` for SRE). A missing key leaves that receiver failing (`alertmanager_notifications_failed_total`)
while the SRE backstop still gets the alert. Until a squad confirms its receivers, treat the SRE on-call as the
first responder. `scripts/validate/alertmanager_routes_test.py` (run by `validate-all.sh rules`) checks the
routing cases in `scripts/validate/testdata/alertmanager-routes.yaml` with `amtool config routes test`, the
inhibition cases in the same file against a throw-away Alertmanager (`/api/v2/alerts` `status.inhibitedBy`), and fails
on an inline endpoint.

- [AuroraCpuHigh](AuroraCpuHigh.md)
- [AuroraFreeableMemoryLow](AuroraFreeableMemoryLow.md)
- [AuroraReplicaLagHigh](AuroraReplicaLagHigh.md)
- [HikariConnectionTimeouts](HikariConnectionTimeouts.md)
- [HikariPoolPendingConnections](HikariPoolPendingConnections.md)
- [HikariPoolSaturated](HikariPoolSaturated.md)
- [JvmGcTimeHigh](JvmGcTimeHigh.md)
- [JvmHeapSaturationHigh](JvmHeapSaturationHigh.md)
- [KafkaConsumerGroupStuck](KafkaConsumerGroupStuck.md)
- [KafkaConsumerLagHigh](KafkaConsumerLagHigh.md)
- [KafkaProducerErrors](KafkaProducerErrors.md)
- [KafkaUnderReplicatedPartitions](KafkaUnderReplicatedPartitions.md)
- [KeycloakServiceAccountAdminEventOutOfScope](KeycloakServiceAccountAdminEventOutOfScope.md)
- [LoanCreditReservationOperatorAttention](LoanCreditReservationOperatorAttention.md)
- [LoanCreditReservationSignalMissing](LoanCreditReservationSignalMissing.md)
- [LoanCreditReservationsPendingTooLong](LoanCreditReservationsPendingTooLong.md)
- [MeshAuthorizationDenials](MeshAuthorizationDenials.md)
- [MeshMtlsHandshakeFailures](MeshMtlsHandshakeFailures.md)
- [MeshPlaintextTrafficAccepted](MeshPlaintextTrafficAccepted.md)
- [MskConsumerGroupLagHigh](MskConsumerGroupLagHigh.md)
- [MskOfflinePartitions](MskOfflinePartitions.md)
- [MskUnderReplicatedPartitions](MskUnderReplicatedPartitions.md)
- [OpenProductsHistoryGuardCheckFailed](OpenProductsHistoryGuardCheckFailed.md)
- [OpenProductsHistoryGuardCheckMissing](OpenProductsHistoryGuardCheckMissing.md)
- [OpenProductsHistoryGuardCheckNotRunning](OpenProductsHistoryGuardCheckNotRunning.md)
- [OtelCollectorExportFailing](OtelCollectorExportFailing.md)
- [OtelCollectorRefusingData](OtelCollectorRefusingData.md)
- [OutboxBacklogGrowing](OutboxBacklogGrowing.md)
- [OutboxDiscardPending](OutboxDiscardPending.md)
- [OutboxEventsDiscarded](OutboxEventsDiscarded.md)
- [OutboxEventsParked](OutboxEventsParked.md)
- [OutboxParkedSignalMissing](OutboxParkedSignalMissing.md)
- [OutboxRelayStalled](OutboxRelayStalled.md)
- [OutboxSendFailures](OutboxSendFailures.md)
- [OutboxSentWhileParked](OutboxSentWhileParked.md)
- [OutboxSeriesMissing](OutboxSeriesMissing.md)
- [README](README.md)
- [SLOAvailabilityBudgetBurn](SLOAvailabilityBudgetBurn.md)
- [SLOLatencyBudgetBurn](SLOLatencyBudgetBurn.md)
- [ServiceAllInstancesDown](ServiceAllInstancesDown.md)
- [ServiceInstanceScrapeFailing](ServiceInstanceScrapeFailing.md)
