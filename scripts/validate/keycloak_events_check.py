#!/usr/bin/env python3
"""Checks that the identity Keycloak CR logs what the admin-event alert reads.

KeycloakServiceAccountAdminEventOutOfScope (deploy/kustomize/base/loki-rules/
identity-admin-events.yaml) reads Keycloak's jboss-logging admin-event lines
from Loki. Its disable, credentials and representation branches only work when
the Keycloak CR in fintechbankx-platform-identity-iam-keycloak-ldap
(deploy/kustomize/base/keycloak.yaml) sets, in spec.additionalOptions:

  log-console-output                                        json
  spi-events-listener--jboss-logging--success-level         info (admin events reach the console)
  spi-events-listener--jboss-logging--include-representation true

Fails when the CR lacks any of them.

It also holds the alert's policy in Python (classify) and checks the Loki
fixtures against it: every case of scripts/validate/testdata/keycloak-admin-events.yaml
must expect what the policy says, and the fixtures must cover every change
that must alert (MUST_COVER) and the allowed profile update. The Loki ruler
test (loki_rules_test.py) then proves the LogQL agrees with the same fixtures.

Policy for an admin event by a fintechbankx-realm actor (only svc-cus-profile-kyc
holds admin permissions, FGAP v2 manage-members on /customers):
  - anything but UPDATE on resource USER at path users/<id>   -> change=operation
    (DELETE, ACTION reset-password / execute-actions-email / logout, credentials paths,
    group membership, role mappings, federated identities, groups, clients, realm)
  - UPDATE USER whose representation sets "enabled": false     -> change=disable
  - UPDATE USER whose representation carries credentials       -> change=credentials
  - UPDATE USER whose representation has any top-level key outside the profile
    (username, email, firstName, lastName, emailVerified, attributes), or a value
    the rule cannot read as such                               -> change=representation
  - UPDATE USER with a profile-only representation, or none    -> no alert
E-mail and name changes through svc-cus-profile-kyc (the profile fields its
linkCustomer PUT carries) are residual risk accepted for now by the project owner
(decision card, 2026-10-10; docs/runbooks/KeycloakServiceAccountAdminEventOutOfScope.md).
Writes of username or emailVerified (and attributes) are silent too, but NOT
accepted: they stay open with the decision card of 2026-10-08.
--self-test fails when a fintechbankx profile-only user update that does not
alert writes username or emailVerified, or attributes together with email,
firstName or lastName, and lacks OPEN_RISK word for word in its fixture name, or
writes none of these, carries email, firstName or lastName and lacks
ACCEPTED_RISK, unless it is one of the WRITE_BACK fixtures named in this script;
when ACCEPTED_RISK marks a fixture that needs OPEN_RISK; when a fixture whose
name has either marker would still pass with that marker dropped; and when the
marked fixtures do not show an e-mail change, a name change, a username write,
an e-mail change marked verified and an attribute write with an e-mail or name
change. An attributes-only write (the identity link's shape) carries no marker.
Everything else above still alerts.

The three options are pinned in this repository as a contract,
scripts/validate/contracts/identity-keycloak-event-logging.yaml (a Keycloak CR
excerpt copied from the identity repository at a recorded commit); --contract
checks it on every run. The cross-repo check (--keycloak-cr) stays optional and
also fails when the identity CR and the contract disagree on these options.

  keycloak_events_check.py --contract      (pinned contract; validate-all runs it always)
  keycloak_events_check.py --keycloak-cr <identity repo>/deploy/kustomize/base/keycloak.yaml
  keycloak_events_check.py --self-test     (CR fixtures in scripts/validate/testdata/keycloak-cr/,
                                            event fixtures in scripts/validate/testdata/keycloak-admin-events.yaml)

validate-all.sh runs --self-test always and the real check when
FBX_IDENTITY_KEYCLOAK_CR points at the identity repo's keycloak.yaml.
"""
import argparse
import glob
import json
import os
import re
import sys

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REQUIRED = {
    "log-console-output": "json",
    "spi-events-listener--jboss-logging--success-level": "info",
    "spi-events-listener--jboss-logging--include-representation": "true",
}


CONTRACT = os.path.join(ROOT, "scripts", "validate", "contracts", "identity-keycloak-event-logging.yaml")
CONTRACT_PIN = ("repository", "path", "commit")


def contract_problems(path=CONTRACT):
    if not os.path.exists(path):
        return [f"{os.path.relpath(path, ROOT)}: pinned Keycloak event-logging contract is missing"]
    out = problems(path)
    with open(path) as fh:
        docs = [d for d in yaml.safe_load_all(fh) if d]
    pin = ((docs[0].get("metadata") or {}).get("annotations") or {}) if docs else {}
    for k in CONTRACT_PIN:
        if not pin.get(f"fintechbankx.io/pinned-from-{k}"):
            out.append(f"{os.path.relpath(path, ROOT)}: annotation fintechbankx.io/pinned-from-{k} is missing")
    return out


def options(path):
    with open(path) as fh:
        cr = next(d for d in yaml.safe_load_all(fh) if d and d.get("kind") == "Keycloak")
    return {o.get("name"): str(o.get("value")).strip().lower()
            for o in (cr.get("spec") or {}).get("additionalOptions") or []}


EVENTS = os.path.join(ROOT, "scripts", "validate", "testdata", "keycloak-admin-events.yaml")
PROFILE_STRINGS = {"username", "email", "firstName", "lastName"}
PROFILE_KEYS = PROFILE_STRINGS | {"emailVerified", "attributes"}
USER_PATH = re.compile(r"users/[^/]+")
FIELD = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
# Values the LogQL allow-list reads: strings without quotes or backslashes,
# attribute values with no braces except masked tokens such as {customer_id}.
PLAIN = re.compile(r'[^"\\]*')
ATTR_VALUE = re.compile(r'(?:[^{}"\\]|\{[a-z_]+\})*')

# Owner decision (decision card, 2026-10-10, option "Accept for now"): an e-mail
# change, and a change of the name fields the linkCustomer PUT carries, through
# svc-cus-profile-kyc does not alert. Fixtures that show such a change carry this
# marker word for word in their names (except WRITE_BACK below); a fixture name
# that mentions residual risk without it (for example the old "proposed residual
# risk") fails.
ACCEPTED_RISK = "accepted residual risk, owner decision card 2026-10-10"
ACCEPTED_MUST_SHOW = {
    "e-mail change": lambda rep: "email" in rep,
    "name change": lambda rep: bool({"firstName", "lastName"} & set(rep)),
}
# Every fintechbankx profile-only user update that does not alert and whose
# representation carries email, firstName or lastName shows the accepted change
# (the rule cannot tell a write-back from a change), so its fixture name carries
# ACCEPTED_RISK, or OPEN_RISK when it also writes username, emailVerified or
# attributes. The only exceptions are these write-back fixtures, named exactly:
# the body the profile-only customer adapter sends, before and after the collector.
WRITE_BACK = (
    "the body the profile-only customer adapter sends (username, firstName, lastName, email, emailVerified, "
    "attributes)",
    "collector output of the body the profile-only customer adapter sends (username, email, firstName, lastName, "
    "emailVerified, attributes; names and e-mail masked)",
)
# Not accepted (decision card, 2026-10-10, covers e-mail and name changes only):
# the allow-list is also silent when svc-cus-profile-kyc writes username,
# emailVerified or attributes, for example a new e-mail with emailVerified true,
# which skips the realm's e-mail verification. These stay open with the decision
# card of 2026-10-08 ("Keycloak permission"). Fixtures that show such a write
# carry this marker word for word in their names instead of ACCEPTED_RISK (except
# WRITE_BACK): every one that writes username or emailVerified, and every one
# that writes attributes together with an e-mail or name change. An
# attributes-only write carries no marker: it is the shape of the sanctioned
# identity link, which the rule cannot tell from a re-pointed customer_id.
OPEN_RISK = "not accepted, open with decision card 2026-10-08"
OPEN_KEYS = {"username", "emailVerified"}
OPEN_MUST_SHOW = {
    "username write": lambda rep: "username" in rep,
    "e-mail change marked verified": lambda rep: "email" in rep and rep.get("emailVerified") is True,
    "attribute write with an e-mail or name change (no username or emailVerified)":
        lambda rep: not OPEN_KEYS & set(rep) and not_accepted_write(rep),
}


def not_accepted_write(rep):
    """A profile-only representation that writes what the decision does not accept:
    username or emailVerified, or attributes together with an e-mail or name change."""
    return bool(OPEN_KEYS & set(rep)) or (
        "attributes" in rep and any(pred(rep) for pred in ACCEPTED_MUST_SHOW.values()))


# Changes that must alert; each needs at least one alerting fixture.
MUST_COVER = {
    "enabled=false": lambda e: (e["rep"] or {}).get("enabled") is False,
    "credentials in the representation": lambda e: "credentials" in (e["rep"] or {}),
    "reset-password path": lambda e: e["path"].endswith("/reset-password"),
    "execute-actions-email path": lambda e: e["path"].endswith("/execute-actions-email"),
    "logout path": lambda e: e["path"].endswith("/logout"),
    "credentials path": lambda e: "/credentials" in e["path"],
    "requiredActions": lambda e: "requiredActions" in (e["rep"] or {}),
    "federated identities": lambda e: "federatedIdentities" in (e["rep"] or {}) or "/federated-identity" in e["path"],
    "group mapping": lambda e: e["resource"] == "GROUP_MEMBERSHIP",
    "role mapping": lambda e: e["resource"].endswith("ROLE_MAPPING"),
    "DELETE": lambda e: e["operation"] == "DELETE",
    "outside /customers users": lambda e: not e["path"].startswith("users/"),
}


def parse_event(logger, message):
    """Fields of a jboss-logging admin event, or None for any other line."""
    if logger != "org.keycloak.events":
        return None
    f = {k: re.sub(r"\\(.)", r"\1", v) for k, v in FIELD.findall(message)}
    if "operationType" not in f:
        return None
    rep = None
    if "representation" in f:
        try:
            rep = json.loads(f["representation"])
        except ValueError:
            rep = {"<unreadable>": f["representation"]}
    return {"realm": f.get("realmName", ""), "operation": f["operationType"], "resource": f.get("resourceType", ""),
            "path": f.get("resourcePath", ""), "rep": rep}


def profile_only(rep):
    if not isinstance(rep, dict) or not rep or set(rep) - PROFILE_KEYS:
        return False
    for k in PROFILE_STRINGS & set(rep):
        if not (rep[k] is None or (isinstance(rep[k], str) and PLAIN.fullmatch(rep[k]))):
            return False
    if "emailVerified" in rep and not isinstance(rep["emailVerified"], bool):
        return False
    attrs = rep.get("attributes", {})
    if not isinstance(attrs, dict):
        return False
    for name, values in attrs.items():
        if not PLAIN.fullmatch(name) or not isinstance(values, list):
            return False
        if not all(isinstance(v, str) and ATTR_VALUE.fullmatch(v) for v in values):
            return False
    return True


def classify(event):
    """(change, operation, resource) the alert raises for a parsed event, or None."""
    if event is None or event["realm"] != "fintechbankx":
        return None
    key = (event["operation"], event["resource"])
    if key != ("UPDATE", "USER") or not USER_PATH.fullmatch(event["path"]):
        return ("operation",) + key
    rep = event["rep"]
    if rep is None:
        return None  # include-representation off: indistinguishable from the allowed update
    if rep.get("enabled") is False:
        return ("disable",) + key
    if "credentials" in rep:
        return ("credentials",) + key
    if not profile_only(rep):
        return ("representation",) + key
    return None


PRIVACY_EXPECTED = os.path.join(ROOT, "scripts", "validate", "testdata", "otel-privacy", "expected.json")
# Clear-text names in the redaction fixtures' input (logs.json); none may survive.
COLLECTOR_CLEAR = ("parity.customer", "Parity", "Customer", "Parita", "parita", "Brien", "brien",
                   "staff.o", "operator")


def collector_messages():
    """Keycloak messages as the collector writes them (redaction test expected output)."""
    with open(PRIVACY_EXPECTED) as fh:
        logs = json.load(fh)["logs"]
    out = {}
    for case, rec in logs.items():
        body = rec["body"]
        if isinstance(body, str) and body.startswith("{") and '"org.keycloak.events"' in body:
            out[case] = json.loads(body)["message"]
        elif isinstance(body, dict) and body.get("loggerName") == "org.keycloak.events":
            out[case] = body["message"]
    return out


def load_event_cases(path=EVENTS):
    with open(path) as fh:
        return yaml.safe_load(fh)["cases"]


def event_fixture_problems(path=EVENTS, cases=None):
    if cases is None:
        cases = load_event_cases(path)
    out = []
    covered = {k: False for k in MUST_COVER}
    allowed_profile = False
    accepted = {k: False for k in ACCEPTED_MUST_SHOW}
    open_shown = {k: False for k in OPEN_MUST_SHOW}
    for c in cases:
        event = parse_event(c["logger"], c["message"])
        want = None if c["expect"] == "none" else (c["expect"]["change"], c["expect"]["operation"], c["expect"]["resource"])
        got = classify(event)
        if got != want:
            out.append(f"event fixture '{c['name']}': expects {want}, the policy says {got}")
        if event and event["realm"] == "fintechbankx" and got:
            for k, pred in MUST_COVER.items():
                covered[k] = covered[k] or pred(event)
        if event and got is None and isinstance(event["rep"], dict) and PROFILE_STRINGS <= set(event["rep"]):
            allowed_profile = True
        silent = bool(want is None and event and event["realm"] == "fintechbankx" and profile_only(event["rep"]))
        open_write = silent and not_accepted_write(event["rep"])
        if (silent and not open_write and any(pred(event["rep"]) for pred in ACCEPTED_MUST_SHOW.values())
                and ACCEPTED_RISK not in c["name"] and c["name"] not in WRITE_BACK):
            out.append(f"event fixture '{c['name']}': shows an e-mail or name change that does not alert without "
                       f"'{ACCEPTED_RISK}' in its name (and is not a WRITE_BACK fixture)")
        if open_write and OPEN_RISK not in c["name"] and c["name"] not in WRITE_BACK:
            out.append(f"event fixture '{c['name']}': writes username or emailVerified, or attributes with an e-mail "
                       f"or name change, and does not alert without '{OPEN_RISK}' in its name (and is not a WRITE_BACK "
                       "fixture)")
        if "residual risk" in c["name"] and ACCEPTED_RISK not in c["name"]:
            out.append(f"event fixture '{c['name']}': mentions residual risk without '{ACCEPTED_RISK}'")
        if ACCEPTED_RISK in c["name"]:
            if not silent or open_write:
                out.append(f"event fixture '{c['name']}': accepted residual risk covers only a profile-only "
                           "user update that does not alert and writes neither username nor emailVerified, nor "
                           "attributes with an e-mail or name change")
            else:
                for k, pred in ACCEPTED_MUST_SHOW.items():
                    accepted[k] = accepted[k] or pred(event["rep"])
        if OPEN_RISK in c["name"]:
            if not open_write:
                out.append(f"event fixture '{c['name']}': '{OPEN_RISK}' marks only a profile-only user update that "
                           "does not alert and writes username or emailVerified, or attributes with an e-mail or name "
                           "change")
            else:
                for k, pred in OPEN_MUST_SHOW.items():
                    open_shown[k] = open_shown[k] or pred(event["rep"])
    names = {c["name"] for c in cases}
    out += [f"event fixtures: WRITE_BACK names '{n}', which no case has" for n in WRITE_BACK if n not in names]
    out += [f"event fixtures: no alerting case covers {k}" for k, ok in covered.items() if not ok]
    # The collector masks names and e-mail in representations; the rule must see
    # the masked lines exactly as the redaction test says the collector writes them.
    messages = {c["message"] for c in cases}
    for case, msg in collector_messages().items():
        if msg not in messages:
            out.append(f"event fixtures: no case carries the collector output of redaction fixture {case} verbatim")
        if any(v in msg for v in COLLECTOR_CLEAR):
            out.append(f"redaction fixture {case}: collector output still shows a name")
    out += [f"event fixtures: no '{ACCEPTED_RISK}' case shows the accepted {k}" for k, ok in accepted.items() if not ok]
    out += [f"event fixtures: no '{OPEN_RISK}' case shows the {k}" for k, ok in open_shown.items() if not ok]
    if not allowed_profile:
        out.append("event fixtures: no case shows the allowed full-profile update (username, email, firstName, lastName)")
    if len(collector_messages()) < 2:
        out.append("redaction fixtures: fewer than two Keycloak admin-event cases in otel-privacy/expected.json")
    return out, len(cases)


def marker_mutant_problems(cases):
    """Each fixture that carries ACCEPTED_RISK or OPEN_RISK must need it: with the
    marker dropped from its name (and nothing else changed) event_fixture_problems
    must fail."""
    out = []
    for marker in (ACCEPTED_RISK, OPEN_RISK):
        for i, c in enumerate(cases):
            if marker not in c["name"]:
                continue
            mutated = [dict(x) for x in cases]
            mutated[i]["name"] = c["name"].replace(f" ({marker})", "").replace(marker, "")
            if not event_fixture_problems(cases=mutated)[0]:
                out.append(f"event fixture '{c['name']}': dropping '{marker}' from its name goes unnoticed")
    return out


def problems(path):
    with open(path) as fh:
        crs = [d for d in yaml.safe_load_all(fh) if d and d.get("kind") == "Keycloak"]
    if len(crs) != 1:
        return [f"{path}: expected one Keycloak CR, found {len(crs)}"]
    opts = {o.get("name"): str(o.get("value")).strip().lower()
            for o in (crs[0].get("spec") or {}).get("additionalOptions") or []}
    out = []
    for name, want in REQUIRED.items():
        if name not in opts:
            out.append(f"{path}: additionalOptions lacks {name}={want}")
        elif opts[name] != want:
            out.append(f"{path}: {name} is {opts[name]!r}, want {want!r}")
    return out


def self_test():
    d = os.path.join(ROOT, "scripts", "validate", "testdata", "keycloak-cr")
    fails = []
    files = sorted(glob.glob(os.path.join(d, "*.yaml")))
    for f in files:
        want_ok = os.path.basename(f) == "ok.yaml"
        got = problems(f)
        if want_ok and got:
            fails.append(f"self-test {os.path.basename(f)}: should pass, got {got}")
        if not want_ok and not got:
            fails.append(f"self-test {os.path.basename(f)}: should fail, passed")
    if len(files) < 2:
        fails.append("fewer than two CR fixtures")
    cases = load_event_cases()
    event_fails, n_events = event_fixture_problems(cases=cases)
    fails += event_fails
    fails += marker_mutant_problems(cases)
    if fails:
        print("keycloak-events: self-test FAILED\n  " + "\n  ".join(fails))
        return 1
    print(f"keycloak-events: self-test OK ({len(files)} CR fixtures; {n_events} admin-event fixtures agree with the "
          f"policy and cover {len(MUST_COVER)} must-alert changes, the allowed profile update and the "
          f"accepted e-mail and name changes; the open username, emailVerified and attribute writes are marked)")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keycloak-cr")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--contract", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.contract:
        got = contract_problems()
        if got:
            print("keycloak-events: contract FAIL\n  " + "\n  ".join(got))
            return 1
        print(f"keycloak-events: contract OK {os.path.relpath(CONTRACT, ROOT)} pins "
              + ", ".join(f"{k}={v}" for k, v in REQUIRED.items()))
        return 0
    if not args.keycloak_cr:
        ap.error("--contract, --keycloak-cr or --self-test is required")
    got = problems(args.keycloak_cr)
    if not got and os.path.exists(CONTRACT):
        pinned, real = options(CONTRACT), options(args.keycloak_cr)
        got = [f"{args.keycloak_cr}: {k} is {real.get(k)!r}, the pinned contract says {pinned.get(k)!r}"
               for k in REQUIRED if real.get(k) != pinned.get(k)]
    if got:
        print("keycloak-events: FAIL (disable, credentials and representation branches of "
              "KeycloakServiceAccountAdminEventOutOfScope would be inactive)\n  " + "\n  ".join(got))
        return 1
    print(f"keycloak-events: OK {args.keycloak_cr} sets {', '.join(f'{k}={v}' for k, v in REQUIRED.items())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
