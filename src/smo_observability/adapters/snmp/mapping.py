"""Turn one SNMP notification (its varbinds) into an alarm change, using a mapping from the agent's MIB.

Nothing here knows a vendor. The default mapping is IETF RFC 3877 (ALARM-MIB); an element manager's FM SNMP
northbound interface or a network function's own MIB is described by `snmp.mapping` in the configuration.

The result is a body in the shape of a TS 28.532 alarm notification, so the same alarm store applies it.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ...configuration.settings import SnmpMapping

SNMP_TRAP_OID = "1.3.6.1.6.3.1.1.4.1.0"          # snmpTrapOID.0 (SNMPv2-MIB): which notification this is
SYS_UP_TIME = "1.3.6.1.2.1.1.3.0"


@dataclass
class Interpreted:
    kind: str                          # raise | clear | heartbeat | unmapped
    trap_oid: str
    body: dict = field(default_factory=dict)
    varbind_oids: list[str] = field(default_factory=list)


def _match(oid: str, wanted: Optional[str]) -> bool:
    return bool(wanted) and (oid == wanted or oid.startswith(wanted + "."))


def date_and_time(raw: bytes) -> Optional[datetime]:
    """SNMPv2-TC DateAndTime: 8 bytes (local time, no zone) or 11 bytes (with UTC offset)."""
    if len(raw) not in (8, 11):
        return None
    try:
        year = raw[0] * 256 + raw[1]
        dt = datetime(year, raw[2], raw[3], raw[4], raw[5], raw[6], raw[7] * 100000)
    except ValueError:
        return None
    if len(raw) == 11:
        sign = -1 if chr(raw[8]) == "-" else 1
        tz = timezone(sign * timedelta(hours=raw[9], minutes=raw[10]))
        return dt.replace(tzinfo=tz)
    return dt.replace(tzinfo=timezone.utc)      # no zone given: read as UTC (stated in the docs)


def render(value: Any) -> str:
    """A varbind value as text: OIDs dotted, printable octet strings as text, others in hex."""
    if isinstance(value, (bytes, bytearray)):
        try:
            text = bytes(value).decode("utf-8")
            if text.isprintable():
                return text
        except UnicodeDecodeError:
            pass
        return bytes(value).hex()
    return str(value)


def interpret(varbinds: list[tuple[str, Any]], m: SnmpMapping, received: datetime) -> Interpreted:
    """varbinds: (oid, value) with value already plain Python (str, int, bytes)."""
    trap_oid = ""
    for oid, v in varbinds:
        if oid == SNMP_TRAP_OID:
            trap_oid = str(v)
    oids = [o for o, _ in varbinds if o not in (SNMP_TRAP_OID, SYS_UP_TIME)]
    if trap_oid in m.heartbeat_notifications:
        return Interpreted("heartbeat", trap_oid, varbind_oids=oids)
    if trap_oid in m.clear_notifications:
        kind = "clear"
    elif trap_oid in m.raise_notifications or trap_oid in m.severity_by_notification:
        kind = "raise"
    else:
        return Interpreted("unmapped", trap_oid, varbind_oids=oids)

    f = m.fields
    got: dict[str, Any] = {}
    for oid, v in varbinds:
        for name in ("alarm_id", "managed_object", "severity", "specific_problem", "probable_cause", "event_type",
                     "additional_text", "event_time"):
            if name not in got and _match(oid, getattr(f, name)):
                got[name] = v
    when = date_and_time(bytes(got["event_time"])) if isinstance(got.get("event_time"), (bytes, bytearray)) else None
    when = when or received

    severity = m.severity_by_notification.get(trap_oid)
    if "severity" in got:
        severity = m.severity_values.get(render(got["severity"]), m.severity_values.get(
            render(got["severity"]).lower(), render(got["severity"]).upper()))
    if severity == "CLEARED":
        kind = "clear"
    if kind == "raise" and severity not in ("CRITICAL", "MAJOR", "MINOR", "WARNING", "INDETERMINATE"):
        severity = "INDETERMINATE"

    text = {k: render(got[k]) for k in ("managed_object", "specific_problem", "probable_cause", "event_type",
                                        "additional_text") if k in got}
    if "alarm_id" in got:
        alarm_id = render(got["alarm_id"])
    else:
        key = "|".join(text.get(k, "") for k in m.identity)
        alarm_id = "snmp-" + hashlib.sha256(key.encode()).hexdigest()[:16]
    body = {"alarmId": alarm_id, "eventTime": when.isoformat(), "objectInstance": text.get("managed_object", ""),
            "specificProblem": text.get("specific_problem", ""), "probableCause": text.get("probable_cause", ""),
            "alarmType": text.get("event_type", ""), "additionalText": text.get("additional_text", "")}
    if kind == "raise":
        body["perceivedSeverity"] = severity
        body["alarmRaisedTime"] = when.isoformat()
    else:
        body["alarmClearedTime"] = when.isoformat()
    return Interpreted(kind, trap_oid, body, oids)
