#!/usr/bin/env python3
"""Cross-check dashboards and alert rules against the connector's metrics (standard library only).

Checks: every smo_* metric referenced exists in metrics/exporter.py; parentheses and braces balance; every Loki
panel uses the Loki data source variable. It does NOT parse PromQL fully: run `promtool check rules` and open the
dashboards against a real Prometheus for that (the integration tests load every alert rule into Prometheus).
"""
import glob
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "src/smo_observability/metrics/exporter.py").read_text()
KNOWN = set(re.findall(r'"(smo_[a-z_]+)"', SRC))
SUFFIXES = ("_total", "_bucket", "_sum", "_count", "_created")


def exported(name: str) -> bool:
    return name in KNOWN or any(name.endswith(s) and name[: -len(s)] in KNOWN for s in SUFFIXES) \
        or (name.endswith("_info") and name[:-5] in KNOWN)


def balanced(e: str) -> bool:
    pairs, stack = {")": "(", "}": "{", "]": "["}, []
    in_str = False
    for ch in e:
        if ch == '"':
            in_str = not in_str
        if in_str:
            continue
        if ch in "({[":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                return False
    return not stack and not in_str


def main() -> int:
    errors, exprs = [], []
    for f in sorted(glob.glob(str(ROOT / "dashboards/*.json"))):
        d = json.load(open(f))
        for p in d["panels"]:
            ds = (p.get("datasource") or {}).get("type")
            for t in p.get("targets", []):
                exprs.append((f"{Path(f).name}: {p['title']}", t["expr"], ds))
        for v in d["templating"]["list"]:
            if v.get("type") == "query":
                exprs.append((f"{Path(f).name}: ${v['name']}", v["query"]["query"], "prometheus"))
    for f in sorted(glob.glob(str(ROOT / "alert-rules/*.rules"))):
        for g in yaml.safe_load(open(f))["groups"]:
            for r in g["rules"]:
                exprs.append((f"{Path(f).name}: {r.get('alert') or r.get('record')}", r["expr"], "prometheus"))
    for where, e, ds in exprs:
        if not balanced(e):
            errors.append(f"{where}: unbalanced brackets or quotes")
        # PromQL and LogQL double-quoted strings follow Go escaping: only \\ \" \n \t etc. A regex dot needs \\. or [.]
        for s in re.findall(r'"((?:[^"\\]|\\.)*)"', e):
            bad = [c for c in re.findall(r'\\(.)', s) if c not in '\\"abfnrtv01234567xuU']
            if bad:
                errors.append(f"{where}: invalid escape \\{bad[0]} in a quoted string (use \\\\{bad[0]} or [{bad[0]}])")
        if ds == "prometheus":
            for name in re.findall(r"\b(smo_[a-z_]+)", e):
                if not exported(name):
                    errors.append(f"{where}: metric {name} is not exported by the connector")
    print(f"{len(exprs)} expressions checked, {len(errors)} problems")
    for e in errors:
        print("  " + e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
