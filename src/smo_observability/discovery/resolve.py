"""Start-up resolution of `source.url` and `fault.interface: auto`.

With only the system's address configured, the connector fills in the standard locations (settings.STANDARD_PATHS)
and asks each one once, read-only, whether it is offered. Locations that were filled in and answer "not offered"
(HTTP 404/405/501) are dropped, so no loop keeps polling an interface the system does not have. Locations given
explicitly are never dropped. `fault.interface: auto` becomes the 3GPP Fault MnS when the system offers it, else
the TS 28.111 alarm list (when fault.alarm_list_dn is set and the system offers it), else TMF642 when that is
offered.

When the system cannot be reached yet (or TLS fails), nothing is dropped and `auto` follows the static rule
(Settings.fault_interface); the capability metrics then show what is wrong.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import httpx

from ..configuration.settings import Settings
from ..security.http import GuardedClient, management_addresses
from .capabilities import discover

PRESENT = ("supported", "unauthorized")         # the interface exists (unauthorized: the token may not read it)


@dataclass
class Resolution:
    settings: Settings
    dropped: list[str] = field(default_factory=list)
    fault_interface: str = ""
    complete: bool = True
    statuses: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"dropped": self.dropped, "fault_interface": self.fault_interface, "complete": self.complete,
                "statuses": self.statuses}


async def resolve(s: Settings, transport: Optional[httpx.AsyncBaseTransport] = None) -> Resolution:
    derived = s.source.derived
    if not derived and s.fault.interface != "auto":
        return Resolution(s, fault_interface=s.fault_interface())
    client = GuardedClient(s.source, (), transport=transport,            # GET only
                           addresses=management_addresses(s.source, s.r1.api_root))
    try:
        caps = await discover(s, client)
    finally:
        await client.aclose()
    st = {k: c.status for k, c in caps.items()}
    probed = [v for k, v in st.items() if k in ("3gpp-fault-mns", "3gpp-alarm-list", "3gpp-file-data-reporting-mns",
                                                 "tmf642-alarm-management", "tmf639-resource-inventory")]
    complete = not any(v in ("unreachable", "tls_error") for v in probed)
    drop: dict = {}
    if complete:
        # only the services found below the filled-in mns_root decide about it; one with its own root does not
        below = {"fault": "3gpp-fault-mns", "provisioning": "3gpp-alarm-list",
                 "file_data_reporting": "3gpp-file-data-reporting-mns"}
        mns = [st.get(cap) for kind, cap in below.items() if not getattr(s.source.mns_roots, kind)]
        mns = [v for v in mns if v and v != "not_configured"]
        if "mns_root" in derived and mns and all(v == "not_offered" for v in mns):
            drop["mns_root"] = None
        if "tmf642_base" in derived and st.get("tmf642-alarm-management") == "not_offered":
            drop["tmf642_base"] = None
        if "tmf639_base" in derived and st.get("tmf639-resource-inventory") == "not_offered":
            drop["tmf639_base"] = None
        remaining = {f for f in ("mns_root", "tmf639_base", "tmf642_base") if getattr(s.source, f)} - set(drop)
        remaining |= {k for k in ("fault", "provisioning", "file_data_reporting") if getattr(s.source.mns_roots, k)}
        if not remaining:
            drop = {}                                                   # nothing offered: keep all, report it
    src = s.source.model_copy(update=drop) if drop else s.source
    fault = s.fault
    if s.fault.interface == "auto":
        if st.get("3gpp-fault-mns") in PRESENT and src.mns_root_for("fault"):
            chosen = "3gpp-fault-mns"
        elif st.get("3gpp-alarm-list") in PRESENT and src.mns_root_for("provisioning") and s.fault.alarm_list_dn:
            chosen = "3gpp-alarm-list"
        elif st.get("tmf642-alarm-management") in PRESENT and src.tmf642_base:
            chosen = "tmf642-alarm-management"
        else:
            chosen = None
        if chosen:
            fault = s.fault.model_copy(update={"interface": chosen})
    out = s.model_copy(update={"source": src, "fault": fault})
    return Resolution(out, sorted(drop), out.fault_interface(), complete, st)
