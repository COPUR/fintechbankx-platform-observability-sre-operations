#!/usr/bin/env python3
"""Telemetry redaction test for the rendered OTel Collector configs.

Takes the agent and gateway collector configs as rendered by the charts
(validate-all.sh charts writes them to build/validate/charts-<env>/*.relay.yaml),
keeps only their privacy processors (types attributes, transform, redaction) in
pipeline order, runs them in one otelcol-contrib on loopback and sends the
synthetic spans, logs and metrics in scripts/validate/testdata/otel-privacy/. Three paths
are checked against expected.json:

  agent    fixtures -> agent privacy processors          (normal path)
  gateway  fixtures -> gateway privacy processors        (apps that bypass the agent)
  chain    agent output -> gateway privacy processors    (masking is idempotent)

Span names, span attributes, span event names and attributes, log bodies, log
attributes, metric datapoint attributes and, where expected.json lists them,
resource attributes, instrumentation scope (name, version, attributes), span
trace state, span status message and span links are compared.

It also fails when
  - the agent and gateway define a privacy processor of the same name with
    different settings (the two copies must not drift);
  - an attribute key that attributes/privacy deletes (an explicit key, or every
    key a delete pattern of literals and (a|b) groups spells out) has no fixture
    attribute in both the spans and the logs;
  - with --mutants: removing any single rule (one attributes action, one OTTL
    statement) from the agent's privacy processors leaves the output equal to
    expected.json, i.e. a rule no fixture depends on. All mutants run in the
    same collector process, one receiver each.

  otel_privacy_test.py --agent AGENT.yaml --gateway GATEWAY.yaml [--workdir DIR]
                       [--otelcol otelcol-contrib] [--fixtures DIR] [--mutants]

Never sends anything off the machine: every receiver binds 127.0.0.1.
"""
import argparse
import copy
import itertools
import json
import os
import re
import shutil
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
SIGNALS = {"traces": "spans.json", "logs": "logs.json", "metrics": "metrics.json"}
PATHS = ("agent", "gateway", "chain")


def free_ports(n):
    """n distinct free loopback ports (sockets held open until all are chosen)."""
    socks = []
    try:
        for _ in range(n):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            socks.append(s)
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


def free_port():
    return free_ports(1)[0]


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


def scope_of(scoped):
    sc = scoped.get("scope") or {}
    return {"name": sc.get("name", ""), "version": sc.get("version", ""), "attributes": attrs(sc.get("attributes"))}


def links_of(span):
    return [{"traceId": ln.get("traceId", ""), "spanId": ln.get("spanId", ""), "traceState": ln.get("traceState", ""),
             "attributes": attrs(ln.get("attributes"))} for ln in span.get("links") or []]


def collect(lines):
    spans, logs, metrics = {}, {}, {}
    for line in lines:
        doc = json.loads(line)
        for rs in doc.get("resourceSpans") or []:
            res = attrs((rs.get("resource") or {}).get("attributes"))
            for ss in rs.get("scopeSpans") or []:
                for s in ss.get("spans") or []:
                    spans[s["spanId"]] = {"name": s["name"], "attributes": attrs(s.get("attributes")), "resource": res,
                                          "scope": scope_of(ss), "trace_state": s.get("traceState", ""),
                                          "status_message": (s.get("status") or {}).get("message", ""),
                                          "links": links_of(s),
                                          "events": {e["name"]: attrs(e.get("attributes")) for e in s.get("events") or []}}
        for rl in doc.get("resourceLogs") or []:
            res = attrs((rl.get("resource") or {}).get("attributes"))
            for sl in rl.get("scopeLogs") or []:
                for r in sl.get("logRecords") or []:
                    a = attrs(r.get("attributes"))
                    logs[a.get("fbx.test.case", "?")] = {"body": any_value(r.get("body") or {}), "attributes": a,
                                                         "resource": res, "scope": scope_of(sl)}
        for rm in doc.get("resourceMetrics") or []:
            res = attrs((rm.get("resource") or {}).get("attributes"))
            for sm in rm.get("scopeMetrics") or []:
                for m in sm.get("metrics") or []:
                    dps = (m.get("gauge") or m.get("sum") or {}).get("dataPoints") or [{}]
                    metrics[m["name"]] = {"attributes": attrs(dps[0].get("attributes")), "resource": res}
    return spans, logs, metrics


def compare_attrs(where, got_val, exp_val, failures):
    checks = 0
    for ak in sorted(set(exp_val) | set(got_val)):
        checks += 1
        if ak not in got_val:
            failures.append(f"{where} attribute {ak}: missing, want {exp_val[ak]!r}")
        elif ak not in exp_val:
            failures.append(f"{where} attribute {ak}: should be deleted, got {got_val[ak]!r}")
        elif got_val[ak] != exp_val[ak]:
            failures.append(f"{where} attribute {ak}:\n    got  {got_val[ak]!r}\n    want {exp_val[ak]!r}")
    return checks


def compare(path, kind, got, want, failures):
    checks = 0
    for key, exp in want.items():
        if key not in got:
            failures.append(f"[{path}] {kind} {key}: missing from collector output")
            continue
        for field, exp_val in exp.items():
            got_val = got[key][field]
            if field in ("attributes", "resource"):
                where = f"[{path}] {kind} {key}" + (" resource" if field == "resource" else "")
                checks += compare_attrs(where, got_val, exp_val, failures)
            elif field == "events":
                for ev in sorted(set(exp_val) | set(got_val)):
                    if ev not in got_val or ev not in exp_val:
                        checks += 1
                        failures.append(f"[{path}] {kind} {key} event {ev}: {'missing' if ev not in got_val else 'unexpected'}")
                        continue
                    checks += compare_attrs(f"[{path}] {kind} {key} event {ev}", got_val[ev], exp_val[ev], failures)
            elif field == "scope":
                for part in ("name", "version"):
                    checks += 1
                    if got_val[part] != exp_val.get(part, ""):
                        failures.append(f"[{path}] {kind} {key} scope {part}:\n    got  {got_val[part]!r}\n"
                                        f"    want {exp_val.get(part, '')!r}")
                checks += compare_attrs(f"[{path}] {kind} {key} scope", got_val["attributes"],
                                        exp_val.get("attributes") or {}, failures)
            else:
                checks += 1
                if got_val != exp_val:
                    failures.append(f"[{path}] {kind} {key} {field}:\n    got  {got_val!r}\n    want {exp_val!r}")
    return checks


def expand_key_pattern(pattern):
    """Every key a delete pattern spells out, if it is built only from literals,
    escaped dots, (a|b) groups and optional (a|b)? groups between ^ and $, with an
    optional leading (?i); otherwise None."""
    m = re.fullmatch(r"(?:\(\?i\))?\^(.*)\$", pattern)
    if not m:
        return None
    body = m.group(1)
    tokens = re.findall(r"\([A-Za-z0-9_|\\.-]*\)\??|(?:\\\.|[A-Za-z0-9_-])+", body)
    if "".join(tokens) != body:
        return None
    parts = []
    for tok in tokens:
        if tok.startswith("("):
            optional = tok.endswith("?")
            alts = tok[1:-2 if optional else -1].split("|") + ([""] if optional else [])
        else:
            alts = [tok]
        parts.append([a.replace("\\.", ".") for a in alts])
    keys = ["".join(c) for c in itertools.product(*parts)]
    return keys if all(re.fullmatch(pattern, k) for k in keys) else None


def fixture_keys(fixtures):
    """Attribute keys in the span fixture (span and event attributes) and the log fixture."""
    spans = json.load(open(os.path.join(fixtures, SIGNALS["traces"])))
    logs = json.load(open(os.path.join(fixtures, SIGNALS["logs"])))
    span_keys, log_keys = set(), set()
    for rs in spans.get("resourceSpans") or []:
        for ss in rs.get("scopeSpans") or []:
            for s in ss.get("spans") or []:
                span_keys |= {kv["key"] for kv in s.get("attributes") or []}
    for rl in logs.get("resourceLogs") or []:
        for sl in rl.get("scopeLogs") or []:
            for r in sl.get("logRecords") or []:
                log_keys |= {kv["key"] for kv in r.get("attributes") or []}
    return span_keys, log_keys


def deleted_key_coverage(agent, fixtures, failures):
    """Every key attributes/privacy deletes is present in the span and log fixtures."""
    span_keys, log_keys = fixture_keys(fixtures)
    checks = 0
    seen = set()
    for sig in SIGNALS:
        for name, settings in privacy_processors(agent, sig):
            if not name.startswith("attributes") or name in seen:
                continue
            seen.add(name)
            for action in settings.get("actions") or []:
                if action.get("action") != "delete":
                    continue
                if "key" in action:
                    keys, label = [action["key"]], action["key"]
                else:
                    label = action.get("pattern")
                    keys = expand_key_pattern(label)
                    if keys is None:
                        checks += 1
                        if not any(re.fullmatch(label, k) or re.search(label, k) for k in span_keys | log_keys):
                            failures.append(f"[coverage] {name} delete pattern {label}: no fixture attribute matches it")
                        continue
                fold = (lambda x: x.lower()) if label and label.startswith("(?i)") else (lambda x: x)
                for k in keys:
                    for kind, have in (("span", span_keys), ("log", log_keys)):
                        checks += 1
                        if fold(k) not in {fold(h) for h in have}:
                            failures.append(f"[coverage] {name} deletes {k} ({label}): no {kind} fixture attribute {k}")
    return checks


def mutants(agent):
    """(label, signal -> [(name, settings)]) with exactly one privacy rule removed."""
    base = {sig: privacy_processors(agent, sig) for sig in SIGNALS}
    names = []
    for sig in SIGNALS:
        for name, _ in base[sig]:
            if name not in names:
                names.append(name)
    settings = {}
    for sig in SIGNALS:
        settings.update(dict(base[sig]))
    out = []
    for name in names:
        cfg = settings[name]
        edits = []
        if name.startswith("attributes"):
            for i, action in enumerate(cfg.get("actions") or []):
                edits.append((f"{name} action {action.get('key') or action.get('pattern')}",
                              lambda c, i=i: c["actions"].pop(i)))
        elif name.startswith("transform"):
            for block in ("trace_statements", "log_statements", "metric_statements"):
                for bi, ctx in enumerate(cfg.get(block) or []):
                    for si, stmt in enumerate(ctx.get("statements") or []):
                        edits.append((f"{name} {ctx.get('context')}: {stmt}",
                                      lambda c, b=block, bi=bi, si=si: c[b][bi]["statements"].pop(si)))
        for label, edit in edits:
            mutated = copy.deepcopy(cfg)
            edit(mutated)
            out.append((label, {sig: [(n, mutated if n == name else s) for n, s in base[sig]] for sig in SIGNALS}))
    return out


def run_mutants(agent, args, want):
    """Runs every single-rule mutant of the agent processors; returns the labels of survivors."""
    workdir = os.path.join(args.workdir, "mutants")
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    ms = mutants(agent)
    health, *mutant_ports = free_ports(len(ms) + 1)
    cfg = {"receivers": {}, "processors": {}, "exporters": {},
           "extensions": {"health_check": {"endpoint": f"127.0.0.1:{health}"}},
           "service": {"extensions": ["health_check"], "pipelines": {},
                       "telemetry": {"metrics": {"level": "none"}, "logs": {"level": "error"}}}}
    ports = []
    for i, (_, procs_by_sig) in enumerate(ms):
        port = mutant_ports[i]
        ports.append(port)
        cfg["receivers"][f"otlp/m{i}"] = {"protocols": {"http": {"endpoint": f"127.0.0.1:{port}"}}}
        for sig in SIGNALS:
            names = []
            for name, settings in procs_by_sig[sig]:
                pname = f"{renamed(name, 'm' + str(i))}"
                cfg["processors"][pname] = settings
                names.append(pname)
            exp = f"file/{sig}_m{i}"
            cfg["exporters"][exp] = {"path": os.path.join(workdir, f"{sig}-m{i}.json")}
            cfg["service"]["pipelines"][f"{sig}/m{i}"] = {"receivers": [f"otlp/m{i}"], "processors": names, "exporters": [exp]}
    cfg_path = os.path.join(workdir, "mutants.yaml")
    with open(cfg_path, "w") as fh:
        yaml.safe_dump(cfg, fh, sort_keys=False)
    log_path = os.path.join(workdir, "otelcol.log")
    with open(log_path, "w") as log:
        proc = subprocess.Popen([args.otelcol, f"--config={cfg_path}"], stdout=log, stderr=subprocess.STDOUT)
    try:
        wait_healthy(health, proc, log_path)
        payloads = {sig: open(os.path.join(args.fixtures, f), "rb").read() for sig, f in SIGNALS.items()}
        for port in ports:
            for sig, payload in payloads.items():
                post(port, sig, payload)
        survivors = []
        for i, (label, _) in enumerate(ms):
            lines = []
            for sig in SIGNALS:
                lines += read_lines(os.path.join(workdir, f"{sig}-m{i}.json"))
            spans, logs, metrics = collect(lines)
            fails = []
            compare("mutant", "span", spans, want["spans"], fails)
            compare("mutant", "log", logs, want["logs"], fails)
            compare("mutant", "metric", metrics, want["metrics"], fails)
            if not fails:
                survivors.append(label)
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
    return len(ms), survivors


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", required=True)
    ap.add_argument("--gateway", required=True)
    ap.add_argument("--workdir", default=os.path.join(ROOT, "build", "validate", "otel-privacy"))
    ap.add_argument("--otelcol", default="otelcol-contrib")
    ap.add_argument("--fixtures", default=FIXTURES)
    ap.add_argument("--mutants", action="store_true",
                    help="also remove each privacy rule in turn and fail if the fixtures still pass")
    args = ap.parse_args()

    # A config read straight from a values file can share one statement list
    # between contexts through a YAML anchor; the JSON round trip gives every
    # context its own copy, as the chart's rendering does, so a mutant removes
    # a rule from one context only.
    agent = json.loads(json.dumps(yaml.safe_load(open(args.agent))))
    gateway = json.loads(json.dumps(yaml.safe_load(open(args.gateway))))
    failures = []

    for sig in SIGNALS:
        a, g = dict(privacy_processors(agent, sig)), dict(privacy_processors(gateway, sig))
        for name in sorted(set(a) & set(g)):
            if a[name] != g[name]:
                failures.append(f"[drift] {name} differs between agent and gateway ({sig} pipeline)")
        print(f"{sig}: agent privacy processors {list(a) or '[]'}; gateway {list(g) or '[]'}")
    coverage = deleted_key_coverage(agent, args.fixtures, failures)

    shutil.rmtree(args.workdir, ignore_errors=True)
    os.makedirs(args.workdir)
    ports = dict(zip(("agent", "gateway", "chain", "health"), free_ports(4)))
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
        spans, logs, metrics = collect([line for line in lines if line.strip()])
        checks += compare(path, "span", spans, want["spans"], failures)
        checks += compare(path, "log", logs, want["logs"], failures)
        checks += compare(path, "metric", metrics, want["metrics"], failures)

    checks += coverage
    mutant_note = ""
    if args.mutants:
        total, survivors = run_mutants(agent, args, want)
        for label in survivors:
            failures.append(f"[mutant] removing this rule changes no expected output (add a fixture): {label}")
        mutant_note = f"; {total - len(survivors)} of {total} single-rule mutants killed"
    if failures:
        print(f"telemetry redaction test FAILED: {len(failures)} of {checks} checks{mutant_note}")
        for f in failures:
            print("  " + f)
        sys.exit(1)
    print(f"telemetry redaction test passed: {checks} checks over {len(PATHS)} paths (agent, gateway, chain){mutant_note}")


if __name__ == "__main__":
    main()
