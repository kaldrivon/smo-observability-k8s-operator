"""3GPP TS 28.532 Fault Supervision MnS consumer (REST solution set).

Reads:   GET {MnSRoot}/FaultSupervisionMnS/{version}/alarms              (map alarmId -> AlarmRecord)
         GET {MnSRoot}/FaultSupervisionMnS/{version}/alarms/alarmCount   (counts per severity)
Writes, only when `fault.subscribe` is on, only for the connector's own subscription:
         POST   {…}/subscriptions          {"consumerReference": <callback>, "filter": …}
         DELETE {…}/subscriptions/{id}
Never: PATCH /alarms (acknowledge, clear), POST /alarms/{id}/comments.
"""
from __future__ import annotations

from typing import Optional

from ...configuration.settings import Settings
from ...models.alarm import Alarm, from_alarm_record
from ...security.http import GuardedClient

INTERFACE = "3gpp-fault-mns"


class FaultMnS:
    INTERFACE = INTERFACE
    CALLBACK = "/notifications/3gpp/fault"

    def __init__(self, settings: Settings, client: GuardedClient):
        self.s = settings
        self.c = client
        self.base = settings.source.mns_base("fault")
        self.subscription_url: Optional[str] = None

    @staticmethod
    def write_patterns(settings: Settings) -> list[tuple[str, str]]:
        """The only non-GET requests this adapter may send (registered with the HTTP guard)."""
        if not settings.fault.subscribe or not settings.source.mns_root_for("fault"):
            return []
        import re as _re
        import httpx as _httpx
        base = _re.escape(_httpx.URL(settings.source.mns_base("fault")).path.rstrip("/") + "/subscriptions")
        return [("POST", base), ("DELETE", base + r"/[^/]+")]

    async def alarms(self) -> list[Alarm]:
        r = await self.c.get(f"{self.base}/alarms")
        r.raise_for_status()
        body = r.json()
        if isinstance(body, list):          # tolerate a list form; the OpenAPI defines a map keyed by alarmId
            items = [(x.get("alarmId"), x) for x in body if isinstance(x, dict)]
        elif isinstance(body, dict):
            items = list(body.items())
        else:
            raise ValueError("alarm list is neither a JSON object nor an array")
        return [from_alarm_record(self.s.source.id, k, v) for k, v in items if k is not None and isinstance(v, dict)]

    async def alarm_count(self) -> dict[str, int]:
        r = await self.c.get(f"{self.base}/alarms/alarmCount")
        r.raise_for_status()
        b = r.json()
        out = {}
        for sev in ("critical", "major", "minor", "warning", "indeterminate", "cleared"):
            v = b.get(f"{sev}Count")
            if isinstance(v, int):
                out[sev.upper()] = v
        return out

    CORE_TYPES = ["notifyNewAlarm", "notifyChangedAlarm", "notifyClearedAlarm", "notifyAckStateChanged"]
    OPTIONAL_TYPES = ["notifyAlarmListRebuilt"]

    async def subscribe(self, secret: str) -> str:
        """Subscribe with the core alarm notifications plus notifyAlarmListRebuilt. A producer that answers 400 to a
        type it does not offer gets a second request with the core types only (`self.notification_types` says which
        were accepted)."""
        cb = str(self.s.fault.callback_base_url).rstrip("/") + f"{self.CALLBACK}/{secret}"
        for types in (self.CORE_TYPES + self.OPTIONAL_TYPES, self.CORE_TYPES):
            r = await self.c.request("POST", f"{self.base}/subscriptions",
                                     json={"consumerReference": cb, "timeTick": 60,
                                           "filter": {"notificationTypes": types}})
            if r.status_code != 400:
                break
        self.notification_types = types
        r.raise_for_status()
        loc = r.headers.get("location")
        sid = (r.json() or {}).get("id") if r.content else None
        if loc:
            self.subscription_url = loc if loc.startswith("http") else str(r.url.copy_with(path=loc, query=None))
        elif sid:
            self.subscription_url = f"{self.base}/subscriptions/{sid}"
        else:
            raise ValueError("subscription created without Location header or id")
        return self.subscription_url

    def owns(self, url: str) -> bool:
        """True for a subscription URL of this service (used to clean up after a crash)."""
        return url.startswith(self.base + "/subscriptions/")

    async def unsubscribe(self) -> None:
        if not self.subscription_url:
            return
        r = await self.c.request("DELETE", self.subscription_url)
        if r.status_code not in (200, 204, 404):
            r.raise_for_status()
        self.subscription_url = None
