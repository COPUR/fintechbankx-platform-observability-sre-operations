#!/usr/bin/env python3
"""Unit test for the Loki alerting rules in deploy/kustomize/base/loki-rules/.

Starts a throw-away single-process Loki (the `loki` binary on PATH, 3.1.1 in CI)
with local ruler storage and the OTLP label mapping of deploy/values/loki.yaml,
pushes every fixture line of scripts/validate/testdata/keycloak-admin-events.yaml
over OTLP (as the otel-gateway does) and compares the alerts the ruler raises
with the cases' `expect`. Fails on a missing or an unexpected alert.

usage: loki_rules_test.py [--rules-dir deploy/kustomize/base/loki-rules] [--cases <yaml>] [--timeout 90]
"""
import argparse
import glob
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

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def free_ports(n):
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def otlp_config():
    with open(os.path.join(ROOT, "deploy/values/loki.yaml")) as fh:
        return yaml.safe_load(fh)["loki"]["limits_config"]["otlp_config"]


def loki_config(work, http, grpc):
    return {
        "auth_enabled": False,
        "server": {"http_listen_address": "127.0.0.1", "http_listen_port": http,
                   "grpc_listen_address": "127.0.0.1", "grpc_listen_port": grpc, "log_level": "warn"},
        "common": {"path_prefix": work, "replication_factor": 1, "instance_addr": "127.0.0.1",
                   "ring": {"kvstore": {"store": "inmemory"}},
                   "storage": {"filesystem": {"chunks_directory": f"{work}/chunks",
                                              "rules_directory": f"{work}/rules"}}},
        "schema_config": {"configs": [{"from": "2024-01-01", "store": "tsdb", "object_store": "filesystem",
                                       "schema": "v13", "index": {"prefix": "index_", "period": "24h"}}]},
        "limits_config": {"allow_structured_metadata": True, "otlp_config": otlp_config()},
        "ruler": {"storage": {"type": "local", "local": {"directory": f"{work}/rules"}},
                  "rule_path": f"{work}/scratch", "evaluation_interval": "2s", "poll_interval": "2s",
                  "enable_api": True},
        "analytics": {"reporting_enabled": False},
    }


def http_json(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        raw = r.read()
    return json.loads(raw) if raw.strip() else None


def keycloak_line(i, logger, message):
    # Envelope of Keycloak's JSON console handler (fields as captured).
    return json.dumps({"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "sequence": i,
                       "loggerClassName": "org.jboss.logging.Logger", "loggerName": logger, "level": "INFO",
                       "message": message, "threadName": "executor-thread-1", "threadId": 27, "mdc": {},
                       "ndc": "", "hostName": "keycloak-0", "processName": "java", "processId": 1},
                      separators=(",", ":"))


def otlp_payload(stream, lines):
    now = time.time_ns()
    return {"resourceLogs": [{
        "resource": {"attributes": [{"key": k, "value": {"stringValue": v}} for k, v in stream.items()]},
        "scopeLogs": [{"logRecords": [{"timeUnixNano": str(now + i), "observedTimeUnixNano": str(now + i),
                                        "body": {"stringValue": line}} for i, line in enumerate(lines)]}]}]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules-dir", default=os.path.join(ROOT, "deploy/kustomize/base/loki-rules"))
    ap.add_argument("--cases", default=os.path.join(ROOT, "scripts/validate/testdata/keycloak-admin-events.yaml"))
    ap.add_argument("--timeout", type=int, default=90)
    args = ap.parse_args()
    if not shutil.which("loki"):
        print("loki-rules: FAIL loki binary not on PATH", file=sys.stderr)
        return 1
    rule_files = sorted(glob.glob(os.path.join(args.rules_dir, "*.yaml")))
    if not rule_files:
        print(f"loki-rules: FAIL no rule files in {args.rules_dir}", file=sys.stderr)
        return 1
    with open(args.cases) as fh:
        spec = yaml.safe_load(fh)
    # (change, operation, resource) -> number of matching events in the window;
    # the alert value is that count, so a filter that lets an allowed event
    # through shows up even when it shares labels with an expected alert.
    expected = {}
    for c in spec["cases"]:
        if c["expect"] != "none":
            k = (c["expect"]["change"], c["expect"]["operation"], c["expect"]["resource"])
            expected[k] = expected.get(k, 0) + 1

    work = tempfile.mkdtemp(prefix="loki-rules-")
    proc = None
    try:
        os.makedirs(f"{work}/rules/fake")
        for f in rule_files:
            shutil.copy(f, f"{work}/rules/fake/{os.path.basename(f)}")
        http, grpc = free_ports(2)
        with open(f"{work}/loki.yaml", "w") as fh:
            yaml.safe_dump(loki_config(work, http, grpc), fh)
        log = open(f"{work}/loki.log", "w")
        proc = subprocess.Popen(["loki", f"-config.file={work}/loki.yaml", "-target=all"], stdout=log, stderr=log)
        base = f"http://127.0.0.1:{http}"
        deadline = time.time() + args.timeout
        while True:
            try:
                with urllib.request.urlopen(f"{base}/ready", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            if proc.poll() is not None or time.time() > deadline:
                print(open(f"{work}/loki.log").read()[-3000:], file=sys.stderr)
                print("loki-rules: FAIL Loki did not become ready", file=sys.stderr)
                return 1
            time.sleep(1)

        groups = http_json(f"{base}/prometheus/api/v1/rules")["data"]["groups"]
        loaded = sorted({r["name"] for g in groups for r in g["rules"]})
        if not loaded:
            print("loki-rules: FAIL the ruler loaded no rules", file=sys.stderr)
            return 1

        lines = [keycloak_line(i, c["logger"], c["message"]) for i, c in enumerate(spec["cases"])]
        http_json(f"{base}/otlp/v1/logs", otlp_payload(spec["stream"], lines))

        got = {}
        stable_since = None
        while time.time() < deadline:
            alerts = http_json(f"{base}/prometheus/api/v1/alerts")["data"]["alerts"]
            now_got = {}
            for a in alerts:
                if a["state"] == "firing":
                    k = (a["labels"].get("change"), a["labels"].get("operation"), a["labels"].get("resource"))
                    now_got[k] = now_got.get(k, 0) + round(float(a["value"]))
            if now_got != got:
                got, stable_since = now_got, time.time()
            elif got and time.time() - stable_since > 8:
                break
            time.sleep(1)
        alerts = http_json(f"{base}/prometheus/api/v1/alerts")["data"]["alerts"]

        ok = True
        for e, n in sorted(expected.items()):
            if e not in got:
                ok = False
                print(f"loki-rules: FAIL expected alert change={e[0]} operation={e[1]} resource={e[2]} did not fire",
                      file=sys.stderr)
            elif got[e] != n:
                ok = False
                print(f"loki-rules: FAIL alert change={e[0]} operation={e[1]} resource={e[2]} counts {got[e]} "
                      f"event(s), expected {n}", file=sys.stderr)
        for g, n in sorted(got.items()):
            if g not in expected:
                ok = False
                print(f"loki-rules: FAIL unexpected alert change={g[0]} operation={g[1]} resource={g[2]} ({n} event(s))",
                      file=sys.stderr)
        # severity per change (default critical): change=representation is a
        # ticket until the profile-only customer adapter is released
        severities = spec.get("severity_by_change") or {}
        for a in alerts:
            want_sev = severities.get(a["labels"].get("change"), "critical")
            if a["state"] == "firing" and a["labels"].get("severity") != want_sev:
                ok = False
                print(f"loki-rules: FAIL alert change={a['labels'].get('change')} has severity "
                      f"{a['labels'].get('severity')}, expected {want_sev}", file=sys.stderr)
            missing = [k for k in ("severity", "squad", "service_id") if not a["labels"].get(k)]
            missing += [k for k in ("summary", "runbook_url") if not a["annotations"].get(k)]
            # Alertmanager routes team=security to the security on-call
            if a["labels"].get("team") != "security":
                missing.append("team=security")
            if missing:
                ok = False
                print(f"loki-rules: FAIL alert {a['labels'].get('alertname')} lacks {', '.join(missing)}",
                      file=sys.stderr)
        if not ok:
            return 1
        print(f"loki-rules: OK {len(spec['cases'])} cases, rules {', '.join(loaded)}, "
              f"{len(got)} alert(s) as expected: " + "; ".join(f"{c} {o} {r} x{n}" for (c, o, r), n in sorted(got.items())))
        return 0
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
