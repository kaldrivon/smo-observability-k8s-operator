"""Read SNMP MIB modules (SMIv1 and SMIv2 text) and draft an `snmp.mapping` from them.

Offline and dependency-free: only what a mapping needs is parsed: OID assignments, OBJECT-TYPE (with SYNTAX),
NOTIFICATION-TYPE (with OBJECTS) and SMIv1 TRAP-TYPE (ENTERPRISE, VARIABLES; its SNMPv2 OID per RFC 3584 3.1).
Names are resolved across every module given, plus the SNMPv2-SMI roots built in here. Nothing is fetched.

The draft is a proposal from the MIB's own names and syntaxes (no vendor is known here): a person reviews it
before it is used. What could not be decided is left out and said in comments.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# SNMPv2-SMI (RFC 2578) and SNMPv2-MIB (RFC 3418) roots, so MIBs resolve without those files.
ROOTS = {
    "ccitt": "0", "iso": "1", "joint-iso-ccitt": "2", "org": "1.3", "dod": "1.3.6", "internet": "1.3.6.1",
    "directory": "1.3.6.1.1", "mgmt": "1.3.6.1.2", "mib-2": "1.3.6.1.2.1", "transmission": "1.3.6.1.2.1.10",
    "experimental": "1.3.6.1.3", "private": "1.3.6.1.4", "enterprises": "1.3.6.1.4.1", "security": "1.3.6.1.5",
    "snmpV2": "1.3.6.1.6", "snmpDomains": "1.3.6.1.6.1", "snmpProxys": "1.3.6.1.6.2", "snmpModules": "1.3.6.1.6.3",
    "snmpMIB": "1.3.6.1.6.3.1", "snmpMIBObjects": "1.3.6.1.6.3.1.1", "snmpTraps": "1.3.6.1.6.3.1.1.5",
    "system": "1.3.6.1.2.1.1", "zeroDotZero": "0.0",
}
MACROS = ("OBJECT IDENTIFIER", "MODULE-IDENTITY", "OBJECT-IDENTITY", "OBJECT-TYPE", "NOTIFICATION-TYPE",
          "TRAP-TYPE", "OBJECT-GROUP", "NOTIFICATION-GROUP", "MODULE-COMPLIANCE", "AGENT-CAPABILITIES")
_DEF = re.compile(r"(?<![\w-])([a-z][\w-]*)\s+(" + "|".join(m.replace(" ", r"\s+") for m in MACROS) +
                  r")\b(.*?)::=\s*(\{[^}]*\}|\d+)", re.S)
_MODULE = re.compile(r"([A-Z][\w-]*)\s+(?:\{[^}]*\}\s+)?DEFINITIONS\s*(?:[A-Z\s]*TAGS\s*)?::=\s*BEGIN(.*?)\bEND\b", re.S)


@dataclass
class Definition:
    module: str
    name: str
    macro: str
    parent: list[str]
    syntax: str = ""
    objects: list[str] = field(default_factory=list)
    enterprise: str = ""
    enums: dict[str, str] = field(default_factory=dict)          # INTEGER { label(n) }: "n" -> label
    oid: Optional[str] = None


@dataclass
class Mib:
    defs: dict[str, Definition] = field(default_factory=dict)     # "MODULE::name" and name (first one wins)
    modules: list[str] = field(default_factory=list)
    imports: dict[str, list[str]] = field(default_factory=dict)   # module -> modules it imports from
    unresolved: list[str] = field(default_factory=list)

    def get(self, name: str, module: str = "") -> Optional[Definition]:
        return self.defs.get(f"{module}::{name}") or self.defs.get(name)

    def notifications(self) -> list[Definition]:
        return [d for k, d in self.defs.items() if "::" in k and d.macro in ("NOTIFICATION-TYPE", "TRAP-TYPE")]


def strip(text: str) -> str:
    """Remove comments (-- to end of line or the next --) and the content of quoted strings."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = text.find('"', i + 1)
            j = n if j < 0 else j
            out.append('""')
            i = j + 1
        elif text.startswith("--", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            nxt = text.find("--", i + 2, end)
            i = end if nxt < 0 else nxt + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _oid_parts(body: str) -> list[str]:
    """`{ parent 3 }`, `{ iso org(3) dod(6) 1 }` → ['parent', '3'] / ['iso', '3', '6', '1']."""
    parts = []
    for tok in re.findall(r"[\w-]+\(\d+\)|[\w-]+", body.strip("{} \n\t")):
        m = re.fullmatch(r"[\w-]+\((\d+)\)", tok)
        parts.append(m.group(1) if m else tok)
    return parts


def parse(texts: list[str]) -> Mib:
    mib = Mib()
    for text in texts:
        clean = strip(text)
        for mm in _MODULE.finditer(clean):
            module, body = mm.group(1), mm.group(2)
            mib.modules.append(module)
            imp = re.search(r"\bIMPORTS\b(.*?);", body, re.S)
            mib.imports[module] = re.findall(r"\bFROM\s+([A-Z][\w-]*)", imp.group(1)) if imp else []
            for dm in _DEF.finditer(body):
                name, macro, inner, value = dm.group(1), re.sub(r"\s+", " ", dm.group(2)), dm.group(3), dm.group(4)
                d = Definition(module, name, macro, [])
                if macro == "TRAP-TYPE":
                    ent = re.search(r"\bENTERPRISE\s+([\w-]+)", inner)
                    d.enterprise = ent.group(1) if ent else ""
                    d.parent = [d.enterprise, "0", value.strip()] if ent else []
                    var = re.search(r"\bVARIABLES\s*\{([^}]*)\}", inner)
                    d.objects = re.findall(r"[\w-]+", var.group(1)) if var else []
                else:
                    d.parent = _oid_parts(value)
                    syn = re.search(r"\bSYNTAX\s+([\w-]+(?:\s+OF\s+[\w-]+)?)", inner)
                    d.syntax = syn.group(1) if syn else ""
                    en = re.search(r"\bSYNTAX\s+INTEGER\s*\{([^}]*)\}", inner)
                    if en:
                        d.enums = {n: lbl for lbl, n in re.findall(r"([\w-]+)\s*\(\s*(-?\d+)\s*\)", en.group(1))}
                    obj = re.search(r"\bOBJECTS\s*\{([^}]*)\}", inner)
                    d.objects = re.findall(r"[\w-]+", obj.group(1)) if obj and macro == "NOTIFICATION-TYPE" else []
                mib.defs[f"{module}::{name}"] = d
                mib.defs.setdefault(name, d)
    for key, d in list(mib.defs.items()):
        if "::" in key:
            _resolve(mib, d, set())
            if d.oid is None:
                mib.unresolved.append(key)
    return mib


def _resolve(mib: Mib, d: Definition, seen: set) -> Optional[str]:
    if d.oid is not None or not d.parent:
        return d.oid
    if id(d) in seen:
        return None
    seen.add(id(d))
    head, rest = d.parent[0], d.parent[1:]
    if head.isdigit():
        base = head
    elif head in ROOTS:
        base = ROOTS[head]
    else:
        p = mib.get(head, d.module)
        base = _resolve(mib, p, seen) if p else None
    if base is None or not all(x.isdigit() for x in rest):
        return None
    d.oid = ".".join([base] + rest)
    return d.oid


# ------------------------------------------------------------------------------------------- draft mapping
def _words(name: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).lower()


SEVERITY_WORDS = {"critical": "CRITICAL", "major": "MAJOR", "minor": "MINOR", "warning": "WARNING",
                  "indeterminate": "INDETERMINATE"}
FIELD_RULES = [   # (field, name words, syntaxes): first match wins, in this order of precedence
    ("severity", ("severity",), ("ItuPerceivedSeverity",)),
    ("event_time", ("event time", "date and time", "alarm time", "time stamp", "timestamp"), ("DateAndTime",)),
    ("alarm_id", ("alarm id", "alarm identifier", "notification id", "alarm index"), ()),
    ("specific_problem", ("specific problem",), ()),
    ("probable_cause", ("probable cause",), ("ItuProbableCause", "IANAItuProbableCause")),
    ("event_type", ("event type", "alarm type"), ("IANAItuEventType",)),
    ("additional_text", ("additional text", "additional info", "description", "text"), ()),
    ("managed_object", ("managed object", "resource id", "object instance", "resource", "source", "dn", "mo"), ()),
]


def classify(name: str) -> tuple[str, Optional[str]]:
    """(raise | clear | heartbeat | other, severity) from a notification's name."""
    w = _words(name)
    if re.search(r"\bclear", w) or "cleared" in w:
        return "clear", None
    if "heartbeat" in w or "heart beat" in w or "keepalive" in w or "keep alive" in w:
        return "heartbeat", None
    for word, sev in SEVERITY_WORDS.items():
        if re.search(rf"\b{word}\b", w):
            return "raise", sev
    if re.search(r"\b(alarm|fault|raise|raised|new|active|alert)\b", w) and not re.search(
            r"\b(rebuilt|resync|sync|changed list|list)\b", w):
        return "raise", None
    return "other", None


def _field_for(d: Definition) -> Optional[str]:
    w = " " + _words(d.name) + " "
    for fld, words, syntaxes in FIELD_RULES:
        if d.syntax in syntaxes or any(f" {x} " in w or w.rstrip().endswith(" " + x) for x in words):
            return fld
    return None


def draft(mib: Mib) -> tuple[dict, list[str]]:
    """A proposed mapping and comment lines explaining it (for a person to review)."""
    raise_n, clear_n, beat_n, by_sev, other = [], [], [], {}, []
    used_objects: list[Definition] = []
    notes: list[str] = []
    for n in sorted(mib.notifications(), key=lambda d: (d.oid or "", d.name)):
        if not n.oid:
            continue
        kind, sev = classify(n.name)
        label = f"{n.module}::{n.name}"
        if kind == "clear":
            clear_n.append((n.oid, label))
        elif kind == "heartbeat":
            beat_n.append((n.oid, label))
        elif kind == "raise" and sev:
            by_sev[n.oid] = (sev, label)
        elif kind == "raise":
            raise_n.append((n.oid, label))
        else:
            other.append((n.oid, label))
            continue
        for o in n.objects:
            d = mib.get(o, n.module)
            if d and d.oid and d not in used_objects:
                used_objects.append(d)
            elif not d or not d.oid:
                notes.append(f"{label}: object {o} not found or not resolved (MIB missing?)")
    fields: dict[str, tuple[str, str]] = {}
    for d in used_objects:
        f = _field_for(d)
        if f and f not in fields:
            fields[f] = (d.oid, f"{d.module}::{d.name}" + (f" ({d.syntax})" if d.syntax else ""))
    mapping = {
        "raise_notifications": [o for o, _ in raise_n],
        "clear_notifications": [o for o, _ in clear_n],
        "heartbeat_notifications": [o for o, _ in beat_n],
        "severity_by_notification": {o: s for o, (s, _) in by_sev.items()},
        "fields": {k: v for k, (v, _) in fields.items()},
    }
    sev = next((d for d in used_objects if d.oid == fields.get("severity", ("", ""))[0]), None)
    if sev is not None and sev.enums:
        words = dict(SEVERITY_WORDS, cleared="CLEARED", clear="CLEARED")
        values = {n: words[lbl.lower()] for n, lbl in sev.enums.items() if lbl.lower() in words}
        if values:
            mapping["severity_values"] = values
            other_labels = [lbl for lbl in sev.enums.values() if lbl.lower() not in words]
            if other_labels:
                notes.append(f"severity values not mapped: {', '.join(other_labels)}")
    if not fields.get("managed_object"):
        mapping["fields"]["managed_object"] = None
    if not fields.get("specific_problem"):
        mapping["fields"]["specific_problem"] = None
    names = {o: lbl for o, lbl in raise_n + clear_n + beat_n + other}
    names.update({o: lbl for o, (_, lbl) in by_sev.items()})
    names.update({oid: lbl for oid, lbl in fields.values()})
    comments = [f"{o}  {lbl}" for o, lbl in sorted(names.items())]
    if other:
        notes.append("not mapped (decide yourself): " + ", ".join(f"{lbl} {o}" for o, lbl in other))
    if not raise_n and not by_sev:
        notes.append("no raise notification recognised: fill raise_notifications")
    if not clear_n and "severity" not in fields:
        notes.append("no clear notification and no severity varbind recognised: alarms could never clear")
    for f in ("alarm_id", "severity", "managed_object", "specific_problem"):
        if f == "severity" and by_sev:
            continue                                  # one notification per severity
        if f not in fields:
            notes.append(f"fields.{f}: not recognised" + (" (identity is used instead)" if f == "alarm_id" else ""))
    for u in mib.unresolved:
        d = mib.defs[u]
        if d.macro in ("NOTIFICATION-TYPE", "TRAP-TYPE", "OBJECT-TYPE"):
            notes.append(f"{u}: OID not resolved (give the MIB that defines {d.parent[0] if d.parent else '?'})")
    return mapping, comments + ["--"] + notes


def draft_yaml(texts: list[str]) -> str:
    import yaml
    mib = parse(texts)
    mapping, lines = draft(mib)
    sep = lines.index("--")
    names, notes = lines[:sep], lines[sep + 1:]
    head = ["# Draft snmp.mapping from: " + ", ".join(mib.modules),
            "# Proposed from the MIB's names and syntaxes: check every line before using it.",
            "# OIDs used:"] + [f"#   {x}" for x in names]
    if notes:
        head += ["# To check:"] + [f"#   {x}" for x in notes[:60]]
    # raise/clear always written (an absent key would mean the RFC 3877 defaults); unrecognised object and problem
    # fields written as null for the same reason
    m = {k: v for k, v in mapping.items() if v not in ([], {}) or k in ("raise_notifications", "clear_notifications")}
    m["fields"] = {k: v for k, v in mapping["fields"].items() if v or k in ("managed_object", "specific_problem")}
    return "\n".join(head) + "\n" + yaml.safe_dump(m, sort_keys=False, default_flow_style=False)
