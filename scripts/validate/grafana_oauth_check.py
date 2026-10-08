#!/usr/bin/env python3
"""Checks Grafana's generic OAuth settings against its Keycloak client.

Reads the [auth.generic_oauth] section of the rendered grafana.ini (ConfigMap
`grafana`, key grafana.ini) and fails when
  - Grafana requests a scope the client svc-obs-grafana is not given (Keycloak
    answers such an authorization request with invalid_scope, so nobody can
    log in), or
  - role_attribute_path does not read the claim the client emits for realm
    roles, or names a realm role that is not in the client's scope mapping
    (fullScopeAllowed is false, so such a role never reaches the token).

With --realm (or FBX_IDENTITY_REALM in validate-all.sh) the expectations come
from the identity repo's realm/fintechbankx-realm.json. Without it, the pinned
contract below is used; it mirrors client svc-obs-grafana in
fintechbankx-platform-identity-iam-keycloak-ldap (realm at 85854d2): default
client scopes basic, web-origins, acr, profile and email, no optional scopes,
no `roles` scope; realm roles come from the client's own mapper
realm-roles-userinfo as claim realm_access.roles (ID token, access token and
userinfo); scope mapping admin and auditor.

usage: grafana_oauth_check.py --chart <rendered grafana.yaml or dir> [--realm <realm.json>]
"""
import argparse
import configparser
import glob
import json
import os
import re
import sys

import yaml

CONTRACT = {
    "client_id": "svc-obs-grafana",
    # `openid` is not a Keycloak client scope; it is always accepted.
    "scopes": {"openid", "basic", "web-origins", "acr", "profile", "email"},
    "role_claims": {"realm_access.roles"},
    "roles": {"admin", "auditor"},
}
ROLE_MAPPERS = {"oidc-usermodel-realm-role-mapper"}


def rendered_ini(path):
    files = [path] if os.path.isfile(path) else glob.glob(os.path.join(path, "**", "*.yaml"), recursive=True)
    for f in files:
        with open(f) as fh:
            for doc in yaml.safe_load_all(fh):
                if doc and doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == "grafana" \
                        and "grafana.ini" in (doc.get("data") or {}):
                    return doc["data"]["grafana.ini"], f
    raise SystemExit(f"grafana-oauth: no ConfigMap grafana with grafana.ini under {path}")


def from_realm(realm_file, client_id):
    with open(realm_file) as fh:
        realm = json.load(fh)
    client = next((c for c in realm.get("clients", []) if c.get("clientId") == client_id), None)
    if client is None:
        raise SystemExit(f"grafana-oauth: client {client_id} not in {realm_file}")
    scope_names = set(client.get("defaultClientScopes", realm.get("defaultDefaultClientScopes", [])))
    scope_names |= set(client.get("optionalClientScopes", realm.get("defaultOptionalClientScopes", [])))
    mappers = list(client.get("protocolMappers", []))
    for s in realm.get("clientScopes", []):
        if s.get("name") in scope_names:
            mappers += s.get("protocolMappers", [])
    claims = set()
    for m in mappers:
        cfg = m.get("config", {})
        if m.get("protocolMapper") in ROLE_MAPPERS and \
                (cfg.get("id.token.claim") == "true" or cfg.get("userinfo.token.claim") == "true"):
            claims.add(cfg.get("claim.name"))
    roles = set()
    if client.get("fullScopeAllowed", True):
        roles = {r["name"] for r in realm.get("roles", {}).get("realm", [])}
    for sm in realm.get("scopeMappings", []):
        if sm.get("client") == client_id:
            roles |= set(sm.get("roles", []))
    return {"client_id": client_id, "scopes": {"openid"} | scope_names, "role_claims": claims, "roles": roles}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chart", required=True)
    ap.add_argument("--realm", default=os.environ.get("FBX_IDENTITY_REALM") or None)
    args = ap.parse_args()

    text, source = rendered_ini(args.chart)
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    ini.read_string(text)
    if not ini.has_section("auth.generic_oauth"):
        raise SystemExit(f"grafana-oauth: {source} has no [auth.generic_oauth]")
    oauth = ini["auth.generic_oauth"]
    client_id = oauth.get("client_id", "").strip()
    expected = from_realm(args.realm, client_id) if args.realm else CONTRACT
    origin = args.realm or "pinned contract (identity 85854d2)"

    errors = []
    if client_id != expected["client_id"]:
        errors.append(f"client_id {client_id!r}, expected {expected['client_id']!r}")
    requested = [s for s in re.split(r"[\s,]+", oauth.get("scopes", "").strip()) if s]
    if "openid" not in requested:
        errors.append("scopes must include openid")
    extra = [s for s in requested if s not in expected["scopes"]]
    if extra:
        errors.append(f"scopes {' '.join(extra)} are not client scopes of {client_id} "
                      f"(allowed: {' '.join(sorted(expected['scopes']))}); Keycloak rejects the login with invalid_scope")
    path = oauth.get("role_attribute_path", "")
    claims_used = set(re.findall(r"([A-Za-z_][\w.]*)\[\*\]", path))
    if not claims_used:
        errors.append("role_attribute_path reads no list claim")
    missing = claims_used - expected["role_claims"]
    if missing:
        errors.append(f"role_attribute_path reads {', '.join(sorted(missing))}, but {client_id} emits "
                      f"roles only as {', '.join(sorted(expected['role_claims'])) or 'nothing'}")
    unmapped = set(re.findall(r"'([^']+)'\)", path)) - expected["roles"]
    if unmapped:
        errors.append(f"role_attribute_path checks role(s) {', '.join(sorted(unmapped))} that {client_id} "
                      f"cannot receive (scope mapping: {', '.join(sorted(expected['roles']))})")
    if oauth.get("role_attribute_strict", "").strip().lower() != "true":
        errors.append("role_attribute_strict must be true (no role -> no login)")

    if errors:
        for e in errors:
            print(f"grafana-oauth: FAIL {source}: {e}", file=sys.stderr)
        return 1
    print(f"grafana-oauth: OK {source}: scopes '{' '.join(requested)}', roles from "
          f"{', '.join(sorted(claims_used))} (checked against {origin})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
