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

  keycloak_events_check.py --keycloak-cr <identity repo>/deploy/kustomize/base/keycloak.yaml
  keycloak_events_check.py --self-test     (fixtures in scripts/validate/testdata/keycloak-cr/)

validate-all.sh runs --self-test always and the real check when
FBX_IDENTITY_KEYCLOAK_CR points at the identity repo's keycloak.yaml.
"""
import argparse
import glob
import os
import sys

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REQUIRED = {
    "log-console-output": "json",
    "spi-events-listener--jboss-logging--success-level": "info",
    "spi-events-listener--jboss-logging--include-representation": "true",
}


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
    if fails or len(files) < 2:
        print("keycloak-events: self-test FAILED\n  " + "\n  ".join(fails or ["fewer than two fixtures"]))
        return 1
    print(f"keycloak-events: self-test OK ({len(files)} fixtures)")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keycloak-cr")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.keycloak_cr:
        ap.error("--keycloak-cr or --self-test is required")
    got = problems(args.keycloak_cr)
    if got:
        print("keycloak-events: FAIL (disable, credentials and representation branches of "
              "KeycloakServiceAccountAdminEventOutOfScope would be inactive)\n  " + "\n  ".join(got))
        return 1
    print(f"keycloak-events: OK {args.keycloak_cr} sets {', '.join(f'{k}={v}' for k, v in REQUIRED.items())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
