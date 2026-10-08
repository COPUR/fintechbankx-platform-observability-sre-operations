# KeycloakServiceAccountAdminEventOutOfScope

Severity: critical (pages; owning squad customer, security on-call informed). Source rule: Loki ruler,
`deploy/kustomize/base/loki-rules/identity-admin-events.yaml` (LogQL over the Keycloak event log).

## Meaning

A service account of realm `fintechbankx` performed a Keycloak admin-API change other than a plain user update.
In that realm only `svc-cus-profile-kyc` holds admin permissions (FGAP v2 `view-members` and `manage-members` on
group `/customers`), and its one sanctioned change is `UPDATE` on a `USER` (the identity link sets
`customer_id`). Label `change`:

- `operation`: any other operation or resource, for example `ACTION USER` (password reset, execute-actions
  email, logout), `DELETE USER`, `CREATE GROUP_MEMBERSHIP`, role mappings.
- `disable`: a user update whose representation sets `"enabled": false`.
- `credentials`: a user update whose representation carries `credentials`.

`disable` and `credentials` need the Keycloak option
`spi-events-listener--jboss-logging--include-representation=true` (identity repository, Keycloak CR); without it
those changes look like the allowed update and do not alert.

Labels `actor_client` (internal client id) and `actor_user` (service-account user id) come from the event; Keycloak
logs ids, not names.

## Impact

Customer accounts may have been locked out, taken over (credential reset) or removed by a service credential.
Treat as a possible compromise of the `svc-cus-profile-kyc` client credential until shown otherwise.

## Diagnose

1. Grafana Explore, Loki:
   `{k8s_namespace_name="identity", fintechbankx_service_id="svc-idn-keycloak-ldap"} |= "operationType" |= "fintechbankx"`
   for the events around the alert, or the alert expression from the rule file without `> 0` (the target user path is masked to `users/{uuid}` by the collector).
2. Map `actor_user` to a client: the user event `type="CLIENT_LOGIN"` with the same `userId` names the client
   (`clientId="svc-cus-profile-kyc"`).
3. The full admin event with the target user id: Keycloak admin console, realm `fintechbankx`, Events, Admin events
   (stored because `adminEventsEnabled` and `adminEventsDetailsEnabled` are on), filtered by time and operation.
4. The customer-profile-kyc service: did a release add a call to the Keycloak admin API? Its access logs for the
   time window.

## Mitigate

- Not an expected release change: rotate the `svc-cus-profile-kyc` client secret (identity squad, Secrets
  Manager `<env>/customer-profile-kyc-service/oidc-client`) and revoke its sessions; restore affected users with
  the identity squad.
- Expected change: the customer squad asks the identity squad to widen the admin permission with a reviewed
  change; the alert stays until the rule is updated through review.

## Escalate

Customer squad (label `squad`) and the identity squad immediately; security on-call for any `credentials`,
`disable` or `DELETE` case.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
