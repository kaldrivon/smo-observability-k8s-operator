"""3GPP TS 28.532 file data reporting MnS consumer: list PM files, fetch them.

GET {MnSRoot}/fileDataReportingMnS/{version}/files?fileDataType=Performance&beginTime=..&endTime=..
→ list of FileInfo {fileLocation, fileSize, fileReadyTime, fileExpirationTime, fileCompression, fileFormat,
  fileDataType}. Each fileLocation is fetched with GET (same TLS and token) when it is on the same host as the
MnSRoot; other hosts are skipped (the connector does not follow file locations to arbitrary servers).

Writes, only when `pm_files.subscribe` is on, only for the connector's own subscription:
  POST   {…}/subscriptions          {"consumerReference": <callback>}      -> notifyFileReady (fileInfoList)
  DELETE {…}/subscriptions/{id}
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from ...configuration.settings import Settings
from ...security.http import GuardedClient

INTERFACE = "3gpp-file-data-reporting-mns"


class FileDataReporting:
    INTERFACE = INTERFACE
    CALLBACK = "/notifications/3gpp/files"

    def __init__(self, settings: Settings, client: GuardedClient):
        self.s = settings
        self.c = client
        self.root = httpx.URL(str(settings.source.mns_root_for("file_data_reporting")))
        self.base = settings.source.mns_base("file_data_reporting")
        self.subscription_url: Optional[str] = None

    @staticmethod
    def write_patterns(settings: Settings) -> list[tuple[str, str]]:
        """The only non-GET requests this adapter may send (registered with the HTTP guard)."""
        if not settings.pm_files.subscribe or not settings.source.mns_root_for("file_data_reporting"):
            return []
        base = re.escape(httpx.URL(settings.source.mns_base("file_data_reporting")).path.rstrip("/") + "/subscriptions")
        return [("POST", base), ("DELETE", base + r"/[^/]+")]

    async def subscribe(self, secret: str) -> str:
        cb = str(self.s.fault.callback_base_url).rstrip("/") + f"{self.CALLBACK}/{secret}"
        r = await self.c.request("POST", f"{self.base}/subscriptions", json={"consumerReference": cb})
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
        return url.startswith(self.base + "/subscriptions/")

    async def unsubscribe(self) -> None:
        if not self.subscription_url:
            return
        r = await self.c.request("DELETE", self.subscription_url)
        if r.status_code not in (200, 204, 404):
            r.raise_for_status()
        self.subscription_url = None

    @staticmethod
    def ready_files(body: dict) -> list[dict]:
        """FileInfo entries of a notifyFileReady that carry performance data (TS 28.532 fileInfoList)."""
        if not isinstance(body, dict) or body.get("notificationType") != "notifyFileReady":
            return []
        out = []
        for f in body.get("fileInfoList") or []:
            if isinstance(f, dict) and f.get("fileLocation") and \
                    str(f.get("fileDataType") or "Performance") == "Performance":
                out.append(f)
        return out

    async def list_files(self, since: datetime | None = None) -> list[dict]:
        now = datetime.now(timezone.utc)
        begin = since or now - timedelta(seconds=self.s.pm_files.lookback_s)
        r = await self.c.get(f"{self.base}/files", params={"fileDataType": "Performance",
                                                           "beginTime": begin.isoformat(), "endTime": now.isoformat()})
        r.raise_for_status()
        body = r.json()
        return [f for f in (body if isinstance(body, list) else []) if isinstance(f, dict) and f.get("fileLocation")]

    def same_origin(self, url: str) -> bool:
        u = httpx.URL(url)
        if u.scheme != "https":
            return False
        return (u.host, u.port) == (self.root.host, self.root.port) or u.host in self.s.pm_files.allowed_file_hosts

    def resolve(self, url: str) -> str:
        u = httpx.URL(url)
        if u.host in self.s.pm_files.rewrite_file_hosts:
            return str(u.copy_with(scheme=self.root.scheme, host=self.root.host, port=self.root.port))
        return url

    async def fetch(self, info: dict) -> bytes:
        url = self.resolve(info["fileLocation"])
        if not self.same_origin(url):
            raise PermissionError(f"file location on another host is not followed: {httpx.URL(url).host}")
        size = info.get("fileSize")
        if isinstance(size, int) and size > self.s.pm_files.max_file_bytes:
            raise ValueError(f"file larger than pm_files.max_file_bytes ({size} bytes)")
        try:                                       # stops reading at the limit: a huge answer cannot fill memory
            r, content = await self.c.get_bounded(url, self.s.pm_files.max_file_bytes,
                                                  headers={"Accept": "application/xml, */*"})
        except ValueError:
            raise ValueError("file larger than pm_files.max_file_bytes") from None
        r.raise_for_status()
        if (info.get("fileCompression") or "No").lower() not in ("no", "none", ""):
            import gzip
            import io
            with gzip.GzipFile(fileobj=io.BytesIO(content)) as g:      # bounded: no decompression bomb
                data = g.read(self.s.pm_files.max_file_bytes + 1)
            if len(data) > self.s.pm_files.max_file_bytes:
                raise ValueError("decompressed file larger than pm_files.max_file_bytes")
            return data
        return content
