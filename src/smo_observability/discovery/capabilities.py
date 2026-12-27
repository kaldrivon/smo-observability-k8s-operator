"""Capability discovery: which configured standardized interfaces the source actually offers.

Each probe is one GET. Result per interface: supported | not_offered (404, 405, 501) | unauthorized (401, 403) |
unreachable (connection / TLS error) | invalid (answer is not the standard's shape) | not_configured.
Discovery decides which collection loops run; it is repeated every hour, every minute while an interface
failed in a way that may clear by itself (rate limited, unavailable, unreachable), and when an action asks for it.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Optional

import httpx

from ..configuration.settings import Settings
from ..security.http import GuardedClient, is_tls_error


@dataclass
class Capability:
    interface: str
    standard: str
    url: Optional[str]
    status: str
    detail: str = ""
    checked: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


# statuses that may clear by themselves: discovery runs again soon instead of after REDISCOVER_S
TRANSIENT = frozenset({"rate_limited", "unavailable", "unreachable", "error"})
MAX_RETRY_AFTER_S = 10


def _classify(e: Exception) -> tuple[str, str]:
    if isinstance(e, httpx.HTTPStatusError):
        c = e.response.status_code
        if c in (401, 403):
            return "unauthorized", f"HTTP {c}"
        if c in (404, 405, 501):
            return "not_offered", f"HTTP {c}"
        if c == 429:
            ra = e.response.headers.get("retry-after", "")
            return "rate_limited", "HTTP 429 too many requests" + (f", retry after {ra} s" if ra.isdigit() else "")
        if c in (502, 503, 504):
            return "unavailable", f"HTTP {c}"
        return "error", f"HTTP {c}"
    if type(e).__name__ == "HostKeyMismatch":
        return "host_key_mismatch", str(e)[:200]
    if type(e).__name__ in ("PermissionDenied",):                      # asyncssh: login refused
        return "unauthorized", "login refused"
    if is_tls_error(e):
        return "tls_error", "certificate or TLS negotiation failed: check ca_file and the host name in the URL"
    if isinstance(e, (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, OSError, TimeoutError)) or \
            type(e).__name__ in ("ConnectionLost", "DisconnectError"):
        return "unreachable", type(e).__name__
    if isinstance(e, ValueError):
        return "invalid", str(e)[:200]
    return "error", type(e).__name__


async def discover(s: Settings, c: GuardedClient) -> dict[str, Capability]:
    now = datetime.now(timezone.utc).isoformat()
    out: dict[str, Capability] = {}

    async def probe(name: str, std: str, url: Optional[str], check, params=None):
        if not url:
            out[name] = Capability(name, std, None, "not_configured", checked=now)
            return
        try:
            r = await c.get(url, params=params)
            if r.status_code == 429:                    # rate limited: honour a short Retry-After once
                ra = r.headers.get("retry-after", "")
                await asyncio.sleep(min(int(ra), MAX_RETRY_AFTER_S) if ra.isdigit() else 2)
                r = await c.get(url, params=params)
            r.raise_for_status()
            check(r.json())
            out[name] = Capability(name, std, url, "supported", checked=now)
        except Exception as e:  # noqa: BLE001 - classified
            st, d = _classify(e)
            out[name] = Capability(name, std, url, st, d, now)

    def need_counts(b):
        if not isinstance(b, dict) or not any(k.endswith("Count") for k in b):
            raise ValueError("alarmCount answer has no <severity>Count members")

    def need_list(b):
        if not isinstance(b, list):
            raise ValueError("expected a JSON array")

    def need_alarm_list(b):
        from ..adapters.threegpp.alarmlist import records_of
        records_of(b)

    src = s.source
    probes = []
    if src.mns_root_for("fault"):
        probes.append(probe("3gpp-fault-mns", "3GPP TS 28.532 Fault Supervision MnS",
                    f"{src.mns_base('fault')}/alarms/alarmCount" if s.fault.enabled else None, need_counts))
    else:
        out["3gpp-fault-mns"] = Capability("3gpp-fault-mns", "3GPP TS 28.532", None, "not_configured", checked=now)
    if src.mns_root_for("file_data_reporting"):
        probes.append(probe("3gpp-file-data-reporting-mns", "3GPP TS 28.532 file data reporting MnS",
                    f"{src.mns_base('file_data_reporting')}/files" if s.pm_files.enabled else None, need_list,
                    params={"fileDataType": "Performance"}))
    else:
        out["3gpp-file-data-reporting-mns"] = Capability("3gpp-file-data-reporting-mns", "3GPP TS 28.532", None,
                                                         "not_configured", checked=now)
    if src.mns_root_for("provisioning") and s.fault.alarm_list_dn and s.fault.enabled:
        from ..adapters.threegpp.alarmlist import alarm_list_dn
        from ..adapters.threegpp.provisioning import dn_path
        probes.append(probe("3gpp-alarm-list", "3GPP TS 28.111 alarm list (Provisioning MnS)",
                            f"{src.mns_base('provisioning')}/{dn_path(alarm_list_dn(s.fault.alarm_list_dn))}",
                            need_alarm_list))
    else:
        out["3gpp-alarm-list"] = Capability("3gpp-alarm-list", "3GPP TS 28.111 alarm list", None, "not_configured",
                                            checked=now)
    probes.append(probe("tmf642-alarm-management", "TM Forum TMF642 v4",
                f"{str(src.tmf642_base).rstrip('/')}/alarm" if src.tmf642_base and s.fault.enabled else None,
                need_list, params={"limit": 1}))
    probes.append(probe("tmf639-resource-inventory", "TM Forum TMF639 v4",
                f"{str(src.tmf639_base).rstrip('/')}/resource" if src.tmf639_base and s.inventory.use_tmf639 else None,
                need_list, params={"limit": 1}))
    if s.r1.enabled:
        probes.append(probe("r1-dme", "O-RAN R1 data management and exposure (R1AP)",
                            f"{str(s.r1.api_root).rstrip('/')}/data-discovery/v2/dme-types", need_list))
    else:
        out["r1-dme"] = Capability("r1-dme", "O-RAN R1 data management and exposure", None, "not_configured",
                                   checked=now)
    # All probes at once: a source that drops packets costs one timeout, not one per interface (the process must
    # answer its health check within seconds of starting).
    await asyncio.gather(*probes)
    order = ["3gpp-fault-mns", "3gpp-alarm-list", "3gpp-file-data-reporting-mns", "tmf642-alarm-management",
             "tmf639-resource-inventory"]
    out = {k: out[k] for k in order if k in out} | {k: v for k, v in out.items() if k not in order}
    # ProvMnS needs a DN to probe; its status is set by the first inventory / intent read.
    out["3gpp-prov-mns"] = Capability("3gpp-prov-mns", "3GPP TS 28.532 Provisioning MnS",
                                      src.mns_base("provisioning") if src.mns_root_for("provisioning") else None,
                                      "pending" if src.mns_root_for("provisioning") else "not_configured",
                                      "checked on first read", now)
    out["sftp-pm-files"] = Capability("sftp-pm-files", "3GPP TS 32.435 measurement files over SFTP",
                                      f"sftp://{s.pm_files.sftp.host}:{s.pm_files.sftp.port}/{s.pm_files.sftp.directory}"
                                      if s.pm_files.sftp.enabled else None,
                                      "pending" if s.pm_files.sftp.enabled else "not_configured", "checked on first read",
                                      now)
    out["ves-event-listener"] = Capability("ves-event-listener", "ONAP VES 7.x (receiver)", "/eventListener/v7",
                                           "listening" if s.ves.enabled else "not_configured", checked=now)
    out["snmp-fm-notifications"] = Capability("snmp-fm-notifications", "SNMP fault notifications (IETF RFC 3877, "
                                              "or a mapping of the agent's MIB)",
                                              f"udp://{s.snmp.host}:{s.snmp.port}" if s.snmp.enabled else None,
                                              "listening" if s.snmp.enabled else "not_configured", checked=now)
    return out
