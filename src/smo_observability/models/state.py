"""In-memory state the exporter reads: PM values, inventory, intents. Bounded by configuration.

PM values are exported at the time of their granularity period (its end), not at arrival time: a value that comes
late for an earlier period (a network function that delivers in batches) lands at that period in Prometheus. Each
series shows one value per scrape, so values that arrive together are exposed one after the other, each for a few
scrapes (`expose_s`), oldest first.

Nothing here is persisted. After a restart the state is rebuilt from the producer (alarm list, inventory reads,
the PM files still listed in the lookback window).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from ..collection.pm_xml import PmSample
from ..configuration.settings import CardinalityConfig


@dataclass
class PmPoint:
    value: float
    end_time: Optional[datetime]
    suspect: bool
    seen: float


def _relative(obj: str, me: str) -> str:
    """measObjLdn relative to its managed element (shorter, bounded label)."""
    if obj == me or not obj:
        return ""
    if obj.startswith(me + ","):
        return obj[len(me) + 1:]
    return obj


REMEMBERED_PERIODS = 2000    # per series at most (5-minute periods over a 7-day window): periods already received


class PmStore:
    def __init__(self, card: CardinalityConfig, max_age_s: int, late_window_s: int = 0):
        self.card = card
        self.max_age_s = max_age_s
        self.late_window_s = late_window_s
        self.too_late = 0                      # values older than late_window_s: Prometheus would not store them
        self.points: dict[tuple[str, str, str, int], PmPoint] = {}          # newest period of each series
        self.queue: dict[tuple, list[tuple[float, float]]] = {}             # (period end, value) not yet shown
        self.shown: dict[tuple, list] = {}                                  # [period end, value, shown since]
        self.received: dict[tuple, dict[float, tuple[float, set]]] = {}     # period end -> (value, interfaces)
        self.repeated: dict[str, int] = {}     # "same_interface" / "other_interface" -> values sent again
        self.dropped_series = 0
        self.filtered = 0
        self.unavailable = 0
        self.last_end: dict[str, datetime] = {}
        self.suspect: dict[str, int] = {}

    def _allowed(self, name: str) -> bool:
        al = self.card.measurement_allowlist
        if not al:
            return True
        return any(name == a or (a.endswith("*") and name.startswith(a[:-1])) for a in al)

    def add(self, samples: list[PmSample], via: str = "") -> int:
        """Store values at their period. A value for a period this series already has is not stored again; it is
        counted in `repeated`: from the same interface (the producer sent it twice) or from another one (file and
        stream both carry it; files of two different jobs count as two sources, `via` "file:<jobId>")."""
        kept = 0
        now = time.time()
        for s in samples:
            if not self._allowed(s.measurement):
                self.filtered += 1
                continue
            if s.value is None:
                self.unavailable += 1          # missing is missing: no series, never a zero
                continue
            obj = _relative(s.meas_obj, s.managed_element)
            if not self.card.pm_per_object and obj:
                self.filtered += 1             # per-object off: only NF-level objects; no invented aggregation
                continue
            key = (s.managed_element, s.measurement, obj, s.granularity_s or 0)
            cur = self.points.get(key)
            if cur is None and len(self.points) >= self.card.max_pm_series:
                self.dropped_series += 1
                continue
            ts = s.end_time.timestamp() if s.end_time else now
            if self.late_window_s and now - ts > self.late_window_s:
                self.too_late += 1             # outside Prometheus' out-of-order window: it would drop it
                continue
            got = self.received.setdefault(key, {})
            if ts in got:
                vias = got[ts][1]
                kind = "same_interface" if via in vias else "other_interface"
                vias.add(via)
                self.repeated[kind] = self.repeated.get(kind, 0) + 1
                continue
            got[ts] = (s.value, {via})
            limit = now - self.late_window_s if self.late_window_s else -1e18
            if len(got) > REMEMBERED_PERIODS or min(got) < limit:
                for old in [t for t in got if t < limit] or [min(got)]:
                    del got[old]               # older than the window: such a value is refused above anyway
            q = self.queue.setdefault(key, [])
            q.append((ts, s.value))
            q.sort()
            if cur is None or not (cur.end_time and s.end_time and s.end_time < cur.end_time):
                self.points[key] = PmPoint(s.value, s.end_time, s.suspect, now)
            else:
                cur.seen = now                 # a late value for an earlier period: the series is alive
            if s.end_time and (s.managed_element not in self.last_end or s.end_time > self.last_end[s.managed_element]):
                self.last_end[s.managed_element] = s.end_time
            if s.suspect:
                self.suspect[s.managed_element] = self.suspect.get(s.managed_element, 0) + 1
            kept += 1
        return kept

    def exposed(self, now_mono: float, expose_s: float):
        """(key, value, period end) to export now: each series' oldest value not yet shown long enough. A value
        stays until it has been shown `expose_s` (a few scrapes) and a later one waits; the newest one stays."""
        for key in list(self.points):
            cur = self.shown.get(key)
            q = self.queue.get(key)
            if q and (cur is None or now_mono - cur[2] >= expose_s):
                ts, v = q.pop(0)
                cur = self.shown[key] = [ts, v, now_mono]
            if cur is not None:
                yield key, cur[1], cur[0]

    def expire(self) -> int:
        """Remove values not refreshed within max(3 granularity periods, max_age_s)."""
        now = time.time()
        gone = [k for k, p in self.points.items() if now - p.seen > max(3 * k[3], self.max_age_s)]
        for k in gone:
            del self.points[k]
            for d in (self.queue, self.shown, self.received):
                d.pop(k, None)
        return len(gone)


@dataclass
class ManagedElement:
    dn: str
    name: str
    nf_type: str = ""
    vendor: str = ""
    sw_version: str = ""
    operational_state: str = ""
    administrative_state: str = ""
    site: str = ""
    origin: str = ""
    attributes: Optional[dict] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class InventoryStore:
    def __init__(self):
        self.elements: dict[str, ManagedElement] = {}
        self.last_sync: Optional[float] = None

    def replace(self, elements: list[ManagedElement]) -> tuple[list[str], list[str]]:
        new = {e.dn: e for e in elements}
        added = sorted(set(new) - set(self.elements))
        removed = sorted(set(self.elements) - set(new))
        self.elements = new
        self.last_sync = time.time()
        return added, removed

    def dn_for_name(self, name: str) -> Optional[str]:
        """The DN of the one managed element with this name, for sources that only give a name (VES sourceName);
        None when no element or several carry it."""
        hits = [e.dn for e in self.elements.values() if e.name == name]
        return hits[0] if len(hits) == 1 else None
