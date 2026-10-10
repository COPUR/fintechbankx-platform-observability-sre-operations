# KeycloakServiceAccountAdminEventOutOfScope

Severity: critical, except `change=representation`, which is **warning** until the profile-only customer adapter
is released (below). Routing: label `team=security` goes to the platform squad (stand-in until a security on-call
receiver is named: `platform-pager` for critical, `platform-tickets` for both) and label `squad=customer` copies the
customer squad (`customer-pager` / `customer-tickets`); the SRE receivers are the backstop (receivers in the
[runbooks README](README.md#routing-proposed)). Source rule: Loki ruler,
`deploy/kustomize/base/loki-rules/identity-admin-events.yaml` (LogQL over the Keycloak event log).

## Meaning

A service account of realm `fintechbankx` performed a Keycloak admin-API change other than the identity link's
profile update. In that realm only `svc-cus-profile-kyc` holds admin permissions (FGAP v2 `view-members` and
`manage-members` on group `/customers`), and its one sanctioned change is `UPDATE` on a `USER` at `users/<id>`
whose representation holds only the profile: `username`, `email`, `firstName`, `lastName`, `emailVerified` and
`attributes` (the identity link sets `customer_id`). Keycloak 26 nulls e-mail and names on an attributes-only
`PUT`, so the customer service writes the profile back unchanged with the new attribute. Label `change`:

- `operation`: any other operation, resource or path, for example `ACTION USER` (reset-password,
  execute-actions-email, logout), `DELETE USER` (also `users/<id>/credentials/<id>`), `UPDATE USER` on a path below
  the user (`users/<id>/credentials/...`), `CREATE USER` on `users/<id>/federated-identity/...`,
  `CREATE GROUP_MEMBERSHIP`, role mappings (`*_ROLE_MAPPING`), and anything outside the `/customers` members:
  groups (including `/customers` itself), clients, the realm. Keycloak logs admin events only for operations it
  allowed, so a user outside `/customers` cannot appear as an allowed `USER` update; FGAP is the control there.
- `disable`: a user update whose representation sets `"enabled": false`.
- `credentials`: a user update whose representation carries `credentials` (and does not disable).
- `representation`: any other user update whose representation has a top-level key outside the profile:
  `"enabled": true` (re-enabling a locked user), `requiredActions` (even empty), `federatedIdentities`,
  `realmRoles`, `groups`, `totp`, `id`, or the whole GET representation written back; also a profile value the rule
  cannot read (a string with a quote or backslash, an attribute value with braces other than a masked token), so an
  unusual value fails closed.

The policy is mirrored in `scripts/validate/keycloak_events_check.py` (`classify`); its self-test checks every
fixture in `scripts/validate/testdata/keycloak-admin-events.yaml` against it, and `loki_rules_test.py` runs the
LogQL on the same fixtures.

### Residual risk: e-mail and name changes (Proposed acceptance, customer squad)

An `UPDATE USER` through `svc-cus-profile-kyc` that changes `email`, `firstName`, `lastName`, `username` or
`emailVerified` does **not** alert. The event shows the values written, not the values before (and the collector
masks names and e-mail to `{name}` and `{email}`), so the rule cannot tell "written back unchanged" from
"changed". The customer service is the system of record for customer contact data, so the proposal is that the
customer squad owns this risk: a compromised `svc-cus-profile-kyc` credential could redirect a customer's e-mail
(and with it e-mail-based recovery) without this alert. Routing is unchanged: platform receivers (security
stand-in) with the customer squad copied.

**This acceptance is Proposed, not in force,** until the customer squad and security sign it, as an ADR or a risk
entry in fintechbankx-governance-architecture-enablement-adr-runbooks. Neither compensating control exists yet;
the identity follow-ups that would remove or reduce the risk are recorded in the identity repository
(`docs/identity/REALM_AS_CODE.md`, "Residual risk"): an identity-owned identity-link service that only sets
`customer_id`, so the customer service no longer needs `manage-members`; or a second factor on credential reset
for customer users.

### `change=representation` is a ticket until the profile-only customer adapter ships

`KeycloakIdentityDirectoryAdapter.linkCustomer` in fintechbankx-customer-profile-kyc GETs the user and, at the
time of writing, PUTs the whole representation back (`id`, `enabled`, `requiredActions`, `access`, ... besides the
profile), which matches `representation` on **every** identity link. Until the adapter that PUTs only `username`,
`email`, `firstName`, `lastName`, `emailVerified` and `attributes` (copied from the GET, plus `customer_id`) is
released, `change=representation` is labelled `severity: warning`: a ticket to `platform-tickets` and
`customer-tickets`, no pager. Work the tickets; do not silence the alert. The change that follows that release sets
it back to critical (removes the `severity: warning` override in the rule and the `severity_by_change` entry in
`scripts/validate/testdata/keycloak-admin-events.yaml`). The fixture "the body the profile-only customer adapter
sends" is the body that adapter must send; it does not alert.

**`disable`, `credentials` and `representation` are inactive until the identity Keycloak logs representations.**
They need, in the identity repository's Keycloak CR (`deploy/kustomize/base/keycloak.yaml`), the options
`spi-events-listener--jboss-logging--include-representation=true`, `log-console-output=json` and
`spi-events-listener--jboss-logging--success-level=info`. The include-representation option is on the identity
branch (not merged at the time of writing). Without it, those changes look like the allowed update and do not
alert; only the `operation` branch works. The three options are pinned in this repository as a contract,
`scripts/validate/contracts/identity-keycloak-event-logging.yaml` (identity commit recorded in its annotations),
which `scripts/validate/keycloak_events_check.py --contract` checks on every validate-all run. Check the identity
CR itself with `scripts/validate/keycloak_events_check.py --keycloak-cr <identity-repo>/deploy/kustomize/base/keycloak.yaml`
(validate-all runs it when `FBX_IDENTITY_KEYCLOAK_CR` is set; it also fails when the CR and the contract
disagree). On the identity side, `scripts/validation/test/keycloak-cr.test.mjs` in the identity repository
(`npm test`) is the guard on their removal: it fails when `include-representation` is no longer `true` or the
jboss-logging success and error levels change (`info`, `warn`). It is on the same identity branch, not merged at
the time of writing; `log-console-output=json` is checked only by the contract here.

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

The security on-call leads (until it has its own receiver, the platform squad paged by the `team=security` route
brings it in); the customer squad (paged by `squad=customer`)
and the identity squad join immediately. The `credentials`, `disable` and `DELETE` cases are treated as a possible
account takeover.

Record what you did and the evidence (queries, timestamps) in the incident ticket.
