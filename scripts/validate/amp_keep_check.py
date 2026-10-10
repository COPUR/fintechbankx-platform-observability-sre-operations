#!/usr/bin/env python3
"""Fails when AMP remote write would drop a raw series an event-publication
alert reads.

deploy/values/kube-prometheus-stack-amp.yaml.gotmpl keeps only the series its
writeRelabelConfigs regex matches. The outbox, Kafka-client and consumer-group
alerts and the lending credit-reservation alerts must be reproducible from AMP (cross-cluster dashboards, AMP ruler,
incident review after the in-cluster TSDB is gone), so every raw metric those
rules select has to pass the keep regex. Recorded series (name with a colon)
are kept by `.+:.+` and are not checked here.

usage: amp_keep_check.py [--values <gotmpl>] [--rules <dir>]
"""
import argparse
import glob
import os
import re
import sys

import yaml

GROUPS = {"fintechbankx-outbox", "fintechbankx-kafka-clients", "fintechbankx-lending-credit-reservations"}
RULES = {"service_id_consumer_group:kafka_estimated_max_time_lag_seconds:max", "KafkaConsumerGroupStuck"}
WORDS = set("""sum max min avg count group stddev stdvar topk bottomk quantile count_values rate irate increase
delta idelta deriv predict_linear changes resets label_replace label_join histogram_quantile absent absent_over_time
max_over_time min_over_time avg_over_time sum_over_time count_over_time last_over_time quantile_over_time
time vector scalar clamp clamp_min clamp_max abs ceil floor round sort sort_desc offset bool and or unless
by without on ignoring group_left group_right inf nan""".split())
# Names behind {__name__=~"..."} selectors (pending-count gauges per service).
KNOWN_NAMES = {"loan_outbox_pending", "payment_outbox_pending", "customer_outbox_pending", "outbox_pending_events"}


def keep_regex(values_file):
    text = open(values_file).read()
    m = re.search(r'sourceLabels:\s*\[__name__\]\s*\n\s*regex:\s*"([^"]+)"\s*\n\s*action:\s*keep', text)
    if not m:
        raise SystemExit(f"amp-keep: no __name__ keep rule in {values_file}")
    return re.compile(f"^(?:{m.group(1)})$")


def metrics(expr):
    e = re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'', "", expr)
    e = re.sub(r"\{[^}]*\}|\[[^\]]*\]", "", e)
    e = re.sub(r"\b(by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", e)
    found = {t for t in re.findall(r"\b[a-zA-Z_:][a-zA-Z0-9_:]*", e)
             if t.lower() not in WORDS and ":" not in t and not re.fullmatch(r"\d+[smhdwy]?", t)}
    for name_re in re.findall(r'__name__=~"([^"]+)"', expr):
        found |= {n for n in KNOWN_NAMES if re.fullmatch(name_re, n)}
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--values", default="deploy/values/kube-prometheus-stack-amp.yaml.gotmpl")
    ap.add_argument("--rules", default="prometheus/rules")
    args = ap.parse_args()
    keep = keep_regex(args.values)
    needed = {}
    for f in sorted(glob.glob(os.path.join(args.rules, "*.yml"))):
        for g in yaml.safe_load(open(f)).get("groups", []):
            for r in g["rules"]:
                name = r.get("alert") or r.get("record")
                if g["name"] in GROUPS or name in RULES:
                    for m in metrics(r["expr"]):
                        needed.setdefault(m, set()).add(name)
    if not needed:
        print("amp-keep: FAIL no event-publication rules found", file=sys.stderr)
        return 1
    dropped = {m: rs for m, rs in needed.items() if not keep.match(m)}
    for m, rs in sorted(dropped.items()):
        print(f"amp-keep: FAIL {m} (read by {', '.join(sorted(rs))}) is dropped by the AMP keep regex", file=sys.stderr)
    if dropped:
        return 1
    print(f"amp-keep: OK {len(needed)} raw series kept: {', '.join(sorted(needed))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
