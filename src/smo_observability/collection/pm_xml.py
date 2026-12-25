"""3GPP TS 32.435 measurement collection file (XML) parser.

Parsing uses defusedxml (no external entities, no entity expansion bombs). Both encodings of measurement results
are accepted:
  * <measTypes>a b c</measTypes> + <measResults>1 2 3</measResults>        (space-separated lists)
  * <measType p="1">a</measType> + <r p="1">1</r>                           (positional)
An empty or non-numeric result ("", "NIL" and similar) is a missing value, never zero. <suspect>true</suspect>
marks the object's values as suspect; they are kept and flagged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from defusedxml import ElementTree as ET

from ..models.alarm import parse_time

_DUR = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


@dataclass(frozen=True)
class PmSample:
    managed_element: str          # managedElement localDn (prefixed with dnPrefix when given)
    meas_info_id: str
    measurement: str
    meas_obj: str                 # measObjLdn
    value: Optional[float]        # None = not available
    granularity_s: Optional[int]
    end_time: Optional[datetime]
    suspect: bool


@dataclass
class PmFile:
    sender: str
    vendor: str
    begin: Optional[datetime]
    end: Optional[datetime]
    samples: list[PmSample]


def duration_s(v: Optional[str]) -> Optional[int]:
    m = _DUR.match(v or "")
    if not m or not any(m.groups()):
        return None
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + s


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _child(el, name):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _element(me_dn: str, obj: str) -> str:
    """The network function a value belongs to, named as alarms and streams name it. When managedElement localDn
    stops at the container (MeContext, TS 32.300) and measObjLdn continues with the ManagedElement RDN, as a full DN
    or relative to localDn, the ManagedElement is part of the name; otherwise localDn as given."""
    if not me_dn or "ManagedElement=" in me_dn:
        return me_dn
    rest = obj[len(me_dn) + 1:] if obj.startswith(me_dn + ",") else obj
    first = rest.split(",", 1)[0].strip()
    return f"{me_dn},{first}" if first.startswith("ManagedElement=") else me_dn


def _num(text: Optional[str]) -> Optional[float]:
    t = (text or "").strip()
    if not t:
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def parse(data: bytes) -> PmFile:
    root = ET.fromstring(data, forbid_dtd=True)
    if _local(root.tag) != "measCollecFile":
        raise ValueError(f"not a TS 32.435 measCollecFile (root element {_local(root.tag)})")
    hdr = _child(root, "fileHeader")
    if hdr is None:
        raise ValueError("measCollecFile without fileHeader")
    prefix = hdr.get("dnPrefix") or ""
    sender_el = _child(hdr, "fileSender")
    mc = _child(hdr, "measCollec")
    ftr = _child(root, "fileFooter")
    fmc = _child(ftr, "measCollec") if ftr is not None else None
    out = PmFile(sender=(sender_el.get("localDn") if sender_el is not None else "") or "",
                 vendor=hdr.get("vendorName") or "", begin=parse_time(mc.get("beginTime")) if mc is not None else None,
                 end=parse_time(fmc.get("endTime")) if fmc is not None else None, samples=[])
    for md in _children(root, "measData"):
        me = _child(md, "managedElement")
        ldn = (me.get("localDn") if me is not None else "") or out.sender
        me_dn = f"{prefix},{ldn}" if prefix and ldn and not ldn.startswith(prefix) else ldn
        for mi in _children(md, "measInfo"):
            mid = mi.get("measInfoId") or ""
            gp = _child(mi, "granPeriod")
            gran = duration_s(gp.get("duration")) if gp is not None else None
            end = parse_time(gp.get("endTime")) if gp is not None else None
            types_el = _child(mi, "measTypes")
            if types_el is not None:
                names = (types_el.text or "").split()
                pos = {i + 1: n for i, n in enumerate(names)}
            else:
                pos = {int(t.get("p")): (t.text or "").strip() for t in _children(mi, "measType")
                       if (t.get("p") or "").isdigit()}
            for mv in _children(mi, "measValue"):
                obj = mv.get("measObjLdn") or ""
                if prefix and obj and not obj.startswith(prefix):
                    obj = f"{prefix},{obj}"           # measObjLdn is a local DN below dnPrefix
                sus = (_child(mv, "suspect") is not None and (_child(mv, "suspect").text or "").strip().lower() == "true")
                res = _child(mv, "measResults")
                if res is not None:
                    vals = {i + 1: _num(x) for i, x in enumerate((res.text or "").split())}
                else:
                    vals = {int(r.get("p")): _num(r.text) for r in _children(mv, "r") if (r.get("p") or "").isdigit()}
                for p, name in pos.items():
                    if not name:
                        continue
                    out.samples.append(PmSample(_element(me_dn, obj), mid, name, obj, vals.get(p), gran, end, sus))
    return out
