#!/usr/bin/env python3
"""Telemetry redaction test for the rendered OTel Collector configs.

Takes the agent and gateway collector configs as rendered by the charts
(validate-all.sh charts writes them to build/validate/charts-<env>/*.relay.yaml),
keeps only their privacy processors (types attributes, transform, redaction) in
pipeline order, runs them in one otelcol-contrib on loopback and sends the
synthetic spans and logs in scripts/validate/testdata/otel-privacy/. Three paths
are checked against expected.json:

  agent    fixtures -> agent privacy processors          (normal path)
  gateway  fixtures -> gateway privacy processors        (apps that bypass the agent)
  chain    agent output -> gateway privacy processors    (masking is idempotent)

It also fails when the agent and gateway define a privacy processor of the same
name with different settings (the two copies must not drift).

  otel_privacy_test.py --agent AGENT.yaml --gateway GATEWAY.yaml [--workdir DIR]
                       [--otelcol otelcol-contrib] [--fixtures DIR]

Never sends anything off the machine: every receiver binds 127.0.0.1.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FIXTURES = os.path.join(ROOT, "scripts", "validate", "testdata", "otel-privacy")
PRIVACY_TYPES = {"attributes", "transform", "redaction"}
SIGNALS = {"traces": "spans.json", "logs": "logs.json"}
PATHS = ("agent", "gateway", "chain")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def privacy_processors(cfg, signal_name):
    """(name, settings) of the privacy processors in the signal's pipeline, in order."""
    out = []
    for name in cfg["service"]["pipelines"][signal_name].get("processors") or []:
        if name.split("/", 1)[0] in PRIVACY_TYPES:
            out.append((name, (cfg.get("processors") or {}).get(name) or {}))
    return out


def renamed(name, tier):
    kind, _, rest = name.partition("/")
    return f"{kind}/{rest or 'default'}_{tier}"


def build_config(agent, gateway, workdir, ports):
    tiers = {"agent": agent, "gateway": gateway, "chain": gateway}
    cfg = {"receivers": {}, "processors": {}, "exporters": {},
           "extensions": {"health_check": {"endpoint": f"127.0.0.1:{ports['health']}"}},
           "service": {"extensions": ["health_check"], "pipelines": {},
                       "telemetry": {"metrics": {"level": "none"}, "logs": {"level": "warn"}}}}
    for path, src in tiers.items():
        cfg["receivers"][f"otlp/{path}"] = {"protocols": {"http": {"endpoint": f"127.0.0.1:{ports[path]}"}}}
        tier = "agent" if path == "agent" else "gateway"
        for sig in SIGNALS:
            procs = []
            for name, settings in privacy_processors(src, sig):
                cfg["processors"][renamed(name, tier)] = settings
                procs.append(renamed(name, tier))
            exp = f"file/{sig}_{path}"
            cfg["exporters"][exp] = {"path": os.path.join(workdir, f"{sig}-{path}.json")}
            cfg["service"]["pipelines"][f"{sig}/{path}"] = {
                "receivers": [f"otlp/{path}"], "processors": procs, "exporters": [exp]}
    return cfg


def post(port, sig, payload):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/{sig}", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        if r.status != 200:
            raise RuntimeError(f"POST /v1/{sig} on {port}: HTTP {r.status}")


def wait_healthy(port, proc, log_path, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            sys.exit(f"otelcol-contrib exited with {proc.returncode}:\n{open(log_path).read()}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
                if r.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        time.sleep(0.3)
    sys.exit(f"otelcol-contrib not healthy after {timeout}s:\n{open(log_path).read()}")


def read_lines(path, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            time.sleep(0.2)
            return [line for line in open(path).read().splitlines() if line.strip()]
        time.sleep(0.2)
    return []


def any_value(v):
    if "stringValue" in v:
        return v["stringValue"]
    if "intValue" in v:
        return int(v["intValue"])
    if "boolValue" in v:
        return v["boolValue"]
    if "doubleValue" in v:
        return v["doubleValue"]
    if "kvlistValue" in v:
        return {kv["key"]: any_value(kv.get("value") or {}) for kv in v["kvlistValue"].get("values") or []}
    if "arrayValue" in v:
        return [any_value(x) for x in v["arrayValue"].get("values") or []]
    return None


def attrs(items):
    return {kv["key"]: any_value(kv.get("value") or {}) for kv in items or []}


def collect(lines):
    spans, logs = {}, {}
    for line in lines:
        doc = json.loads(line)
        for rs in doc.get("resourceSpans") or []:
            for ss in rs.get("scopeSpans") or []:
                for s in ss.get("spans") or []:
                    spans[s["spanId"]] = {"name": s["name"], "attributes": attrs(s.get("attributes"))}
        for rl in doc.get("resourceLogs") or []:
            for sl in rl.get("scopeLogs") or []:
                for r in sl.get("logRecords") or []:
                    a = attrs(r.get("attributes"))
                    logs[a.get("fbx.test.case", "?")] = {"body": any_value(r.get("body") or {}), "attributes": a}
    return spans, logs


def compare(path, kind, got, want, failures):
    checks = 0
    for key, exp in want.items():
        if key not in got:
            failures.append(f"[{path}] {kind} {key}: missing from collector output")
            continue
        for field, exp_val in exp.items():
            got_val = got[key][field]
            if field == "attributes":
                for ak in sorted(set(exp_val) | set(got_val)):
                    checks += 1
                    if ak not in got_val:
                        failures.append(f"[{path}] {kind} {key} attribute {ak}: missing, want {exp_val[ak]!r}")
                    elif ak not in exp_val:
                        failures.append(f"[{path}] {kind} {key} attribute {ak}: should be deleted, got {got_val[ak]!r}")
                    elif got_val[ak] != exp_val[ak]:
                        failures.append(f"[{path}] {kind} {key} attribute {ak}:\n    got  {got_val[ak]!r}\n    want {exp_val[ak]!r}")
            else:
                checks += 1
                if got_val != exp_val:
                    failures.append(f"[{path}] {kind} {key} {field}:\n    got  {got_val!r}\n    want {exp_val!r}")
    return checks


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", required=True)
    ap.add_argument("--gateway", required=True)
    ap.add_argument("--workdir", default=os.path.join(ROOT, "build", "validate", "otel-privacy"))
    ap.add_argument("--otelcol", default="otelcol-contrib")
    ap.add_argument("--fixtures", default=FIXTURES)
    args = ap.parse_args()

    agent = yaml.safe_load(open(args.agent))
    gateway = yaml.safe_load(open(args.gateway))
    failures = []

    for sig in SIGNALS:
        a, g = dict(privacy_processors(agent, sig)), dict(privacy_processors(gateway, sig))
        for name in sorted(set(a) & set(g)):
            if a[name] != g[name]:
                failures.append(f"[drift] {name} differs between agent and gateway ({sig} pipeline)")
        print(f"{sig}: agent privacy processors {list(a) or '[]'}; gateway {list(g) or '[]'}")

    os.makedirs(args.workdir, exist_ok=True)
    for f in os.listdir(args.workdir):
        os.remove(os.path.join(args.workdir, f))
    ports = {k: free_port() for k in ("agent", "gateway", "chain", "health")}
    cfg_path = os.path.join(args.workdir, "privacy-test.yaml")
    with open(cfg_path, "w") as fh:
        yaml.safe_dump(build_config(agent, gateway, args.workdir, ports), fh, sort_keys=False)

    log_path = os.path.join(args.workdir, "otelcol.log")
    with open(log_path, "w") as log:
        proc = subprocess.Popen([args.otelcol, f"--config={cfg_path}"], stdout=log, stderr=subprocess.STDOUT)
    try:
        wait_healthy(ports["health"], proc, log_path)
        for sig, fixture in SIGNALS.items():
            payload = open(os.path.join(args.fixtures, fixture), "rb").read()
            post(ports["agent"], sig, payload)
            post(ports["gateway"], sig, payload)
        for sig in SIGNALS:
            lines = read_lines(os.path.join(args.workdir, f"{sig}-agent.json"))
            if not lines:
                failures.append(f"[agent] no {sig} written by the file exporter")
            for line in lines:
                post(ports["chain"], sig, line.encode())
        for sig in SIGNALS:
            read_lines(os.path.join(args.workdir, f"{sig}-chain.json"))
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()

    want = json.load(open(os.path.join(args.fixtures, "expected.json")))
    checks = 0
    for path in PATHS:
        lines = []
        for sig in SIGNALS:
            p = os.path.join(args.workdir, f"{sig}-{path}.json")
            lines += open(p).read().splitlines() if os.path.exists(p) else []
        spans, logs = collect([line for line in lines if line.strip()])
        checks += compare(path, "span", spans, want["spans"], failures)
        checks += compare(path, "log", logs, want["logs"], failures)

    if failures:
        print(f"telemetry redaction test FAILED: {len(failures)} of {checks} checks")
        for f in failures:
            print("  " + f)
        sys.exit(1)
    print(f"telemetry redaction test passed: {checks} checks over {len(PATHS)} paths (agent, gateway, chain)")


if __name__ == "__main__":
    main()
