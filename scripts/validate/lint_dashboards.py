#!/usr/bin/env python3
"""Lint provisioned Grafana dashboards (deploy/kustomize/base/grafana-dashboards/*.json).

Checks: valid JSON, unique non-empty uid (<= 40 chars), title, no numeric "id",
unique panel ids, every datasource reference uses one of the provisioned UIDs
(prometheus, loki, tempo, alertmanager) or a template variable, and every
dashboard file is listed in the kustomize configMapGenerator.

  --emit-promql FILE  also write every Prometheus panel query (template variables
                      replaced by sample values) as recording rules to FILE, so
                      CI can parse them with `promtool check rules`.
"""
import glob
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DIR = os.path.join(ROOT, "deploy", "kustomize", "base", "grafana-dashboards")
KUSTOMIZATION = os.path.join(ROOT, "deploy", "kustomize", "base", "kustomization.yaml")
UIDS = {"prometheus", "loki", "tempo", "alertmanager", "-- Grafana --", "grafana"}


def walk(node, path, errors, ctx):
    if isinstance(node, dict):
        ds = node.get("datasource")
        if isinstance(ds, dict):
            uid = ds.get("uid")
            if uid is not None and uid not in UIDS and not str(uid).startswith("$"):
                errors.append(f"{ctx}: datasource uid '{uid}' at {path} is not provisioned")
        elif isinstance(ds, str) and ds and not ds.startswith("$"):
            errors.append(f"{ctx}: datasource referenced by name '{ds}' at {path}; use {{type, uid}}")
        for k, v in node.items():
            walk(v, f"{path}.{k}", errors, ctx)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            walk(v, f"{path}[{i}]", errors, ctx)


def panels(d):
    for p in d.get("panels", []):
        yield p
        yield from p.get("panels", [])


def promql(d):
    for p in panels(d):
        ds = p.get("datasource") or {}
        if ds.get("type") != "prometheus":
            continue
        for t in p.get("targets", []):
            expr = t.get("expr")
            if expr:
                for var, val in (("$service_id", "svc-sample"), ("$namespace", "sample"),
                                 ("$service", "svc-sample"), ("$slo", "requests-availability")):
                    expr = expr.replace(var, val)
                yield p.get("title", "?"), expr


def main():
    errors, uids = [], {}
    emit = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--emit-promql" else None
    rules = []
    files = sorted(glob.glob(os.path.join(DIR, "*.json")))
    kust = open(KUSTOMIZATION, encoding="utf-8").read()
    for f in files:
        name = os.path.basename(f)
        try:
            d = json.load(open(f, encoding="utf-8"))
        except json.JSONDecodeError as e:
            errors.append(f"{name}: invalid JSON: {e}")
            continue
        uid = d.get("uid")
        if not uid or len(uid) > 40:
            errors.append(f"{name}: uid missing or longer than 40 characters")
        elif uid in uids:
            errors.append(f"{name}: uid {uid} duplicates {uids[uid]}")
        else:
            uids[uid] = name
        if not d.get("title"):
            errors.append(f"{name}: title missing")
        if isinstance(d.get("id"), int):
            errors.append(f"{name}: remove numeric id (provisioning assigns it)")
        ids = [p.get("id") for p in panels(d)]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            errors.append(f"{name}: duplicate panel ids {sorted(dup)}")
        walk(d, "$", errors, name)
        for i, (title, expr) in enumerate(promql(d)):
            rules.append({"record": f"dashboard:{d.get('uid', 'x').replace('-', '_')}:q{i}", "expr": expr})
        if f"grafana-dashboards/{name}" not in kust:
            errors.append(f"{name}: not listed in deploy/kustomize/base/kustomization.yaml")
    if emit:
        with open(emit, "w", encoding="utf-8") as fh:
            json.dump({"groups": [{"name": "dashboard-queries", "rules": rules}]}, fh, indent=1)
    for e in errors:
        print("ERROR " + e)
    print(f"linted {len(files)} dashboards")
    return 1 if errors or not files else 0


if __name__ == "__main__":
    sys.exit(main())
