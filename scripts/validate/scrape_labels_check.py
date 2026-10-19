#!/usr/bin/env python3
"""Fails when a scrape config would overwrite labels services set themselves.

Services tag their metrics with squad (management.metrics.tags); the outbox and
consumer alerts route on it. A target label of the same name (PodMonitor or
ServiceMonitor relabelings, podTargetLabels/targetLabels, or a metric relabeling
writing it) would replace the service's value (or push it to exported_squad).

usage: scrape_labels_check.py <rendered manifests.yaml> [...]
"""
import re
import sys

import yaml

PROTECTED = {"squad"}
MONITORS = {"PodMonitor", "ServiceMonitor"}


def endpoints(spec):
    return (spec.get("podMetricsEndpoints") or []) + (spec.get("endpoints") or [])


def main(paths):
    errors, monitors = [], 0
    for path in paths:
        with open(path) as fh:
            for doc in yaml.safe_load_all(fh):
                if not doc or doc.get("kind") not in MONITORS:
                    continue
                monitors += 1
                name = f"{doc['kind']}/{doc['metadata'].get('namespace', '')}/{doc['metadata']['name']}"
                spec = doc.get("spec") or {}
                for key in ("podTargetLabels", "targetLabels"):
                    for label in spec.get(key) or []:
                        if label.replace(".", "_").replace("/", "_").replace("-", "_") in PROTECTED:
                            errors.append(f"{name}: {key} sets {label}")
                for ep in endpoints(spec):
                    # Scraped labels must not override target identity labels
                    # (app, service_id, namespace) that alerts and routing use.
                    if ep.get("honorLabels"):
                        errors.append(f"{name}: honorLabels true lets a pod override app, service_id and namespace")
                    for kind in ("relabelings", "metricRelabelings"):
                        for r in ep.get(kind) or []:
                            if r.get("targetLabel") in PROTECTED:
                                errors.append(f"{name}: {kind} writes {r['targetLabel']}")
                            if r.get("action") in ("labeldrop", "labelmap") and any(
                                    re.fullmatch(r.get("regex", "(.*)"), p) for p in PROTECTED):
                                errors.append(f"{name}: {kind} {r['action']} touches {', '.join(PROTECTED)}")
    for e in errors:
        print(f"scrape-labels: FAIL {e}", file=sys.stderr)
    if errors:
        return 1
    print(f"scrape-labels: OK ({monitors} monitors; none sets {', '.join(sorted(PROTECTED))})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
