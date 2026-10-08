#!/usr/bin/env python3
"""Routing test for the Alertmanager config in deploy/values/kube-prometheus-stack.yaml.

Extracts alertmanager.config (or takes --config), runs `amtool check-config` and,
for every case in scripts/validate/testdata/alertmanager-routes.yaml,
`amtool config routes test` with the case's labels; fails when the resolved
receivers differ from the expected list. Also fails when a receiver reads an
endpoint from anywhere but the mounted alertmanager-receivers secret, or sets
an inline url, api_url, routing_key or service_key (endpoints are operator-filled
secrets, never committed).

usage: alertmanager_routes_test.py [--values FILE | --config FILE] [--cases FILE] [--amtool amtool]
"""
import argparse
import os
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SECRET_DIR = "/etc/alertmanager/secrets/alertmanager-receivers/"
INLINE = {"url", "api_url", "routing_key", "service_key"}


def secret_failures(cfg):
    out = []
    for r in cfg.get("receivers") or []:
        for kind, items in r.items():
            if not kind.endswith("_configs"):
                continue
            for item in items:
                for k, v in item.items():
                    if k in INLINE:
                        out.append(f"receiver {r['name']} {kind}: inline {k} (use {k}_file from the secret)")
                    if k.endswith("_file") and not str(v).startswith(SECRET_DIR):
                        out.append(f"receiver {r['name']} {kind}: {k} {v} is outside {SECRET_DIR}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--values", default=os.path.join(ROOT, "deploy/values/kube-prometheus-stack.yaml"))
    ap.add_argument("--config")
    ap.add_argument("--cases", default=os.path.join(ROOT, "scripts/validate/testdata/alertmanager-routes.yaml"))
    ap.add_argument("--amtool", default="amtool")
    args = ap.parse_args()
    if args.config:
        cfg_path = args.config
        cfg = yaml.safe_load(open(cfg_path))
    else:
        cfg = yaml.safe_load(open(args.values))["alertmanager"]["config"]
        fd, cfg_path = tempfile.mkstemp(suffix=".yaml")
        with os.fdopen(fd, "w") as fh:
            yaml.safe_dump(cfg, fh)
    subprocess.run([args.amtool, "check-config", cfg_path], check=True, stdout=subprocess.DEVNULL)
    failures = secret_failures(cfg)
    cases = yaml.safe_load(open(args.cases))["cases"]
    for case in cases:
        labels = [f"{k}={v}" for k, v in case["labels"].items()]
        res = subprocess.run([args.amtool, "config", "routes", "test", f"--config.file={cfg_path}", *labels],
                             capture_output=True, text=True)
        got = [r for r in res.stdout.strip().split(",") if r]
        if res.returncode != 0 or got != case["receivers"]:
            failures.append(f"{case['name']}: {' '.join(labels)}\n    got  {got} {res.stderr.strip()}\n    want {case['receivers']}")
    if failures:
        print(f"alertmanager-routes: FAILED {len(failures)} of {len(cases)} cases")
        for f in failures:
            print("  " + f)
        sys.exit(1)
    print(f"alertmanager-routes: OK {len(cases)} cases, {len(cfg.get('receivers') or [])} receivers read endpoints from {SECRET_DIR}")


if __name__ == "__main__":
    main()
