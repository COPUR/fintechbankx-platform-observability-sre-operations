#!/usr/bin/env python3
"""Routing test for the Alertmanager config in deploy/values/kube-prometheus-stack.yaml.

Extracts alertmanager.config (or takes --config), runs `amtool check-config` and,
for every case in scripts/validate/testdata/alertmanager-routes.yaml,
`amtool config routes test` with the case's labels; fails when the resolved
receivers differ from the expected list. Also fails when a receiver reads an
endpoint from anywhere but the mounted alertmanager-receivers secret, or sets
an inline url, api_url, routing_key or service_key (endpoints are operator-filled
secrets, never committed).

Inhibition: for every entry of `inhibit_cases` in the same file, starts a
throw-away Alertmanager (the `alertmanager` binary, 0.27.0 in CI) with the
config, posts the case's alerts as firing and reads GET /api/v2/alerts, where
Alertmanager evaluates its inhibit_rules for each alert (status.inhibitedBy);
fails when an alert's inhibited state differs from the case's `inhibited`.
amtool cannot test inhibition. --skip-inhibit skips these cases (validate-all
passes it only on a local run without the binary, FBX_SKIP_MISSING_TOOLS=1).

usage: alertmanager_routes_test.py [--values FILE | --config FILE] [--cases FILE] [--amtool amtool]
                                   [--alertmanager alertmanager | --skip-inhibit]
"""
import argparse
import datetime
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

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


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http(url, body=None, timeout=5):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp) if resp.headers.get("Content-Type", "").startswith("application/json") else None


def inhibited_state(base, n):
    """{alert index: inhibited?} for the alerts posted with label fbx_inhibit_case_alert."""
    out = {}
    for a in http(f"{base}/api/v2/alerts") or []:
        idx = a["labels"].get("fbx_inhibit_case_alert")
        if idx is not None and int(idx) < n:
            out[int(idx)] = bool(a["status"].get("inhibitedBy"))
    return out


def run_inhibit_case(binary, cfg_path, case, settle=1.0, timeout=15.0):
    """None when Alertmanager inhibits exactly the alerts the case expects, else a failure line."""
    work = tempfile.mkdtemp(prefix="fbx-am-")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log = open(os.path.join(work, "alertmanager.log"), "w")
    proc = subprocess.Popen([binary, f"--config.file={cfg_path}", f"--storage.path={work}",
                             f"--web.listen-address=127.0.0.1:{port}", "--cluster.listen-address=",
                             "--log.level=warn"], stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + timeout
        while True:
            try:
                http(f"{base}/-/ready")
                break
            except OSError:
                if proc.poll() is not None or time.time() > deadline:
                    log.flush()
                    return f"{case['name']}: alertmanager did not start\n    " + open(log.name).read().strip()
                time.sleep(0.1)
        now = datetime.datetime.now(datetime.timezone.utc)
        alerts = case["alerts"]
        # The extra label only tells the posted alerts apart; no inhibit rule's
        # equal list names it, so it does not change the outcome.
        http(f"{base}/api/v2/alerts", [
            {"labels": {**a["labels"], "fbx_inhibit_case_alert": str(i)},
             "startsAt": now.isoformat(), "endsAt": (now + datetime.timedelta(hours=1)).isoformat()}
            for i, a in enumerate(alerts)])
        want = {i: bool(a["inhibited"]) for i, a in enumerate(alerts)}
        got, stable_since = None, None
        while time.time() < deadline:
            got = inhibited_state(base, len(alerts))
            if got == want:
                stable_since = stable_since or time.time()
                if time.time() - stable_since >= settle:
                    return None
            else:
                stable_since = None
            time.sleep(0.1)
        lines = [f"{case['name']}:"]
        for i, a in enumerate(alerts):
            lines.append(f"    {a['labels'].get('alertname')} {a['labels']}: inhibited {got.get(i) if got else None}, "
                         f"want {want[i]}")
        return "\n".join(lines)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--values", default=os.path.join(ROOT, "deploy/values/kube-prometheus-stack.yaml"))
    ap.add_argument("--config")
    ap.add_argument("--cases", default=os.path.join(ROOT, "scripts/validate/testdata/alertmanager-routes.yaml"))
    ap.add_argument("--amtool", default="amtool")
    ap.add_argument("--alertmanager", default="alertmanager")
    ap.add_argument("--skip-inhibit", action="store_true")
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
    data = yaml.safe_load(open(args.cases))
    cases = data["cases"]
    inhibit_cases = data.get("inhibit_cases") or []
    for case in cases:
        labels = [f"{k}={v}" for k, v in case["labels"].items()]
        res = subprocess.run([args.amtool, "config", "routes", "test", f"--config.file={cfg_path}", *labels],
                             capture_output=True, text=True)
        got = [r for r in res.stdout.strip().split(",") if r]
        if res.returncode != 0 or got != case["receivers"]:
            failures.append(f"{case['name']}: {' '.join(labels)}\n    got  {got} {res.stderr.strip()}\n    want {case['receivers']}")
    if args.skip_inhibit:
        inhibit_note = f"{len(inhibit_cases)} inhibition cases SKIPPED (--skip-inhibit)"
    else:
        if shutil.which(args.alertmanager) is None and not os.path.exists(args.alertmanager):
            failures.append(f"{args.alertmanager} not found: the {len(inhibit_cases)} inhibition cases cannot run")
        else:
            failures += [f for f in (run_inhibit_case(args.alertmanager, cfg_path, c) for c in inhibit_cases) if f]
        inhibit_note = f"{len(inhibit_cases)} inhibition cases"
    if failures:
        print(f"alertmanager-routes: FAILED {len(failures)} (of {len(cases)} routing cases and {inhibit_note})")
        for f in failures:
            print("  " + f)
        sys.exit(1)
    print(f"alertmanager-routes: OK {len(cases)} routing cases, {inhibit_note}, "
          f"{len(cfg.get('receivers') or [])} receivers read endpoints from {SECRET_DIR}")


if __name__ == "__main__":
    main()
