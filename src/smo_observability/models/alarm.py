"""Normalized alarm: the connector's internal form, independent of the interface the alarm came from.

Field names follow 3GPP AlarmRecord (TS 28.532) so the mapping from the Fault Supervision MnS is one-to-one; other
adapters (TMF642, the VES fault domain) map into the same model.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

SEVERITIES = ("CRITICAL", "MAJOR", "MINOR", "WARNING", "INDETERMINATE", "CLEARED")


def parse_time(v) -> Optional[datetime]:
    """RFC 3339 / ISO 8601 date-time to an aware UTC datetime; None when absent or unparsable."""
    if not v or not isinstance(v, str):
        return None
    s = v.strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def managed_element(dn: str) -> str:
    """The DN up to and including the ManagedElement RDN; without one, up to the MeContext RDN (the TS 32.300
    container for one element, used in place of ManagedElement by many systems); without either, up to the first RDN
    below the SubNetworks (the top object of whatever the system names there, for example an O-Cloud with its
    resources below it); else the whole DN. No vendor's class names are assumed.

    This is the `nf` label: it is bounded by the number of managed elements, unlike full object DNs."""
    parts = [p.strip() for p in (dn or "").split(",") if p.strip()]
    for key in ("ManagedElement=", "MeContext="):
        for i, p in enumerate(parts):
            if p.startswith(key):
                return ",".join(parts[: i + 1])
    for i, p in enumerate(parts):
        if not p.startswith("SubNetwork="):
            return ",".join(parts[: i + 1])
    return ",".join(parts) or "unknown"


def display_name(nf: str) -> str:
    """A readable name for an `nf` the inventory does not know: the value of its last RDN that is not only a number
    (Cloud=EDGE-1 → EDGE-1; SubNetwork=A,MeContext=DU-7,ManagedElement=1 → DU-7), or the whole DN when every value
    is a number (System=1 stays System=1)."""
    for rdn in reversed([p.strip() for p in (nf or "").split(",") if p.strip()]):
        value = rdn.split("=", 1)[-1].strip()
        if value and not value.isdigit():
            return value
    return nf


SHORTENED = " [shortened]"
TEXT_LIMITS = {"object_instance": 2048, "alarm_type": 256, "probable_cause": 256, "specific_problem": 4096,
               "additional_text": 4096, "ack_state": 64}


@dataclass
class Alarm:
    source: str
    alarm_id: str
    object_instance: str
    severity: str
    alarm_type: str = ""
    probable_cause: str = ""
    specific_problem: str = ""
    additional_text: str = ""
    raised: Optional[datetime] = None
    changed: Optional[datetime] = None
    cleared: Optional[datetime] = None
    ack_state: str = "UNACKNOWLEDGED"
    ack_time: Optional[datetime] = None
    origin: str = "poll"                  # poll | notification

    def __post_init__(self) -> None:
        # A sender cannot make one alarm arbitrarily large: long texts are shortened (and say so). The alarm ID is
        # never shortened, as that could merge two alarms; the request size limit bounds it.
        for name, limit in TEXT_LIMITS.items():
            v = getattr(self, name)
            if isinstance(v, str) and len(v) > limit:
                setattr(self, name, v[: limit - len(SHORTENED)] + SHORTENED)
    extra: dict = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.severity != "CLEARED"

    @property
    def nf(self) -> str:
        return managed_element(self.object_instance)

    @property
    def version_time(self) -> datetime:
        """The newest producer time on the record; used to reject out-of-order updates."""
        ts = [t for t in (self.changed, self.cleared, self.ack_time, self.raised) if t]
        return max(ts) if ts else datetime.min.replace(tzinfo=timezone.utc)

    def event_fields(self) -> dict:
        def iso(d):
            return d.isoformat() if d else None
        return {"source": self.source, "alarmId": self.alarm_id, "objectInstance": self.object_instance,
                "nf": self.nf, "perceivedSeverity": self.severity, "alarmType": self.alarm_type,
                "probableCause": self.probable_cause, "specificProblem": self.specific_problem,
                "additionalText": self.additional_text[:1000], "alarmRaisedTime": iso(self.raised),
                "alarmChangedTime": iso(self.changed), "alarmClearedTime": iso(self.cleared),
                "ackState": self.ack_state, "ackTime": iso(self.ack_time)}


def from_alarm_record(source: str, alarm_id: str, r: dict) -> Alarm:
    """TS 28.532 AlarmRecord (FaultMnS GET /alarms value) to Alarm."""
    sev = str(r.get("perceivedSeverity") or "INDETERMINATE").upper()
    if sev not in SEVERITIES:
        sev = "INDETERMINATE"
    return Alarm(source=source, alarm_id=str(alarm_id), object_instance=str(r.get("objectInstance") or ""),
                 severity=sev, alarm_type=str(r.get("alarmType") or ""), probable_cause=str(r.get("probableCause") or ""),
                 specific_problem=str(r.get("specificProblem") or ""), additional_text=str(r.get("additionalText") or ""),
                 raised=parse_time(r.get("alarmRaisedTime")), changed=parse_time(r.get("alarmChangedTime")),
                 cleared=parse_time(r.get("alarmClearedTime")),
                 ack_state=str(r.get("ackState") or "UNACKNOWLEDGED").upper(), ack_time=parse_time(r.get("ackTime")))
