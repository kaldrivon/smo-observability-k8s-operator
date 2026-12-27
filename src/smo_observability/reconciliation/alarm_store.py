"""Active-alarm state per source, fed by full-list reconciliation and by notifications.

Rules (delivery is at-least-once from the producer, so everything here is idempotent):
  * A notification is identified by (alarmId, notificationType, eventTime); a repeat is counted as duplicate and
    ignored.
  * An update older than what the store already holds for that alarm (by the producer's own times) is counted as
    out-of-order and ignored, except a clear, which always wins: a cleared alarm is not raised again by a late
    notifyNewAlarm carrying an older time.
  * A full list (GET /alarms) is the truth for "what is active now". Alarms the store holds but the list lacks were
    cleared while we were not listening: they are cleared with reason `reconciled`. Alarms the list has but the
    store lacks are added with reason `reconciled`.
  * A polled store (no notifications: the TS 28.111 alarm list, R1 alarm records, or no subscription) learns every
    change from the list, so those changes have reason `polled`, not `reconciled` (they are not corrections). A
    clear takes the producer's alarmClearedTime when the list still carries the cleared record, else the read time.
  * The store never changes anything at the producer.
  * Nothing the producer sends twice is hidden. Repeated notifications are counted (duplicate). An alarm ID listed
    more than once in one answer is recorded in `repeated_ids`, and one fault active under several alarm IDs
    (same object, type, probable cause and specific problem) is reported by `same_fault_groups()`; both stay
    visible as producer problems. Alarms are only ever combined across interfaces of one system, never within one.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from ..models.alarm import Alarm, parse_time
from ..models.probable_cause import NO_CAUSE, cause_key

Listener = Callable[[str, Alarm, str], None]      # (lifecycle event, alarm, reason)


def repeated_ids(alarms: Iterable[Alarm]) -> dict[str, int]:
    """Alarm IDs that appear more than once in one answer of the producer, with how often."""
    return {aid: n for aid, n in Counter(a.alarm_id for a in alarms).items() if n > 1}


def fault_key(a: Alarm) -> Optional[tuple]:
    """What identifies one fault (ITU-T X.733 / 3GPP TS 28.111: object, alarm type, probable cause, specific
    problem). None when the alarm carries too little to tell (no object, or neither cause nor problem)."""
    cause = cause_key(a.probable_cause)
    if not a.object_instance or (cause == NO_CAUSE and not a.specific_problem):
        return None
    # one cause in any spelling (Annex B name, X.733 camelCase, British or American) is one cause
    return (a.object_instance, a.alarm_type, cause, a.specific_problem)


class _ActiveAlarms(dict):
    """alarmId -> Alarm, with an index of faults kept up to date on every change, so finding one fault under
    several alarm IDs costs as much as there are such faults, not as much as there are alarms."""

    def __init__(self) -> None:
        super().__init__()
        self.by_fault: dict[tuple, set[str]] = {}
        self.multi: set[tuple] = set()                  # faults active under more than one alarm ID

    def _unindex(self, aid: str) -> None:
        old = dict.get(self, aid)
        k = fault_key(old) if old is not None else None
        if k is not None and k in self.by_fault:
            ids = self.by_fault[k]
            ids.discard(aid)
            if len(ids) < 2:
                self.multi.discard(k)
            if not ids:
                del self.by_fault[k]

    def __setitem__(self, aid: str, a: Alarm) -> None:
        self._unindex(aid)
        super().__setitem__(aid, a)
        k = fault_key(a)
        if k is not None:
            ids = self.by_fault.setdefault(k, set())
            ids.add(aid)
            if len(ids) > 1:
                self.multi.add(k)

    def __delitem__(self, aid: str) -> None:
        self._unindex(aid)
        super().__delitem__(aid)

    _MISSING = object()

    def pop(self, aid, default=_MISSING):
        if aid in self:
            self._unindex(aid)
            return super().pop(aid)
        if default is self._MISSING:
            raise KeyError(aid)
        return default

    def clear(self) -> None:
        super().clear()
        self.by_fault.clear()
        self.multi.clear()


class AlarmStore:
    DEDUP_MAX = 20000
    TOMBSTONE_MAX = 20000

    def __init__(self, source: str, listener: Optional[Listener] = None, clock=None, polled: bool = False):
        self.source = source
        self.polled = polled
        self.active: dict[str, Alarm] = _ActiveAlarms()
        self._seen: "OrderedDict[tuple, None]" = OrderedDict()
        self._cleared: "OrderedDict[str, datetime]" = OrderedDict()   # alarmId -> clear time (tombstones)
        self._listener = listener
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.stats = {"duplicate": 0, "late": 0, "out_of_order": 0, "accepted": 0, "invalid": 0}
        self._cleared_by: dict[str, str] = {}        # alarmId -> "notification" | "reconciled" (bounded with tombstones)
        self.last_sync: Optional[datetime] = None
        self.repeated_ids: dict[str, int] = {}       # alarm IDs listed more than once in the last full answer

    # ----------------------------------------------------------------- helpers
    def _fire(self, kind: str, a: Alarm, reason: str) -> None:
        if self._listener:
            self._listener(kind, a, reason)

    def _tombstone(self, alarm_id: str, when: datetime, via: str = "notification") -> None:
        self._cleared[alarm_id] = when
        self._cleared_by[alarm_id] = via
        self._cleared.move_to_end(alarm_id)
        while len(self._cleared) > self.TOMBSTONE_MAX:
            old, _ = self._cleared.popitem(last=False)
            self._cleared_by.pop(old, None)

    def _dedup(self, key: tuple) -> bool:
        if key in self._seen:
            return True
        self._seen[key] = None
        while len(self._seen) > self.DEDUP_MAX:
            self._seen.popitem(last=False)
        return False

    # ----------------------------------------------------------------- full list
    def same_fault_groups(self) -> list[list[str]]:
        """Active alarms of this store that are the same fault under different alarm IDs (sorted IDs per group)."""
        act = self.active
        return sorted(sorted(act.by_fault[k]) for k in act.multi)

    def reconcile(self, alarms: Iterable[Alarm], repeated: Optional[dict[str, int]] = None) -> dict:
        """Apply a full list. `repeated`: alarm IDs listed more than once, when the caller read several answers
        (counted per answer); else counted in `alarms`."""
        now = self._clock()
        reason = "initial_sync" if self.last_sync is None else ("polled" if self.polled else "reconciled")
        alarms = list(alarms)
        self.repeated_ids = dict(repeated) if repeated is not None else repeated_ids(alarms)
        current = {a.alarm_id: a for a in alarms if a.active}
        cleared_in_list = {a.alarm_id: a for a in alarms if not a.active and a.cleared}
        out = {"new": 0, "changed": 0, "cleared": 0}
        for aid in list(self.active):
            if aid not in current:
                old = self.active.pop(aid)
                listed = cleared_in_list.get(aid)
                old.severity, old.cleared = "CLEARED", old.cleared or (listed.cleared if listed else None) or now
                self._tombstone(aid, old.cleared, "reconciled")
                out["cleared"] += 1
                self._fire("cleared", old, reason)
        for aid, a in current.items():
            old = self.active.get(aid)
            if old is None:
                self._cleared.pop(aid, None)            # the producer says it is active: trust the list
                self.active[aid] = a
                out["new"] += 1
                self._fire("new", a, reason)
            elif (old.severity, old.ack_state, old.specific_problem) != (a.severity, a.ack_state, a.specific_problem):
                acked_now = old.ack_state != "ACKNOWLEDGED" and a.ack_state == "ACKNOWLEDGED"
                self.active[aid] = a
                out["changed"] += 1
                self._fire("acknowledged" if acked_now else "changed", a, reason)
            else:
                self.active[aid] = a                    # refresh times, no event
        self.last_sync = now
        return out

    # ----------------------------------------------------------------- notifications
    def notify(self, ntype: str, body: dict) -> str:
        """Apply one TS 28.532 alarm notification. Returns accepted | duplicate | out_of_order | invalid."""
        aid = body.get("alarmId")
        if aid is None or ntype not in ("notifyNewAlarm", "notifyChangedAlarm", "notifyClearedAlarm",
                                        "notifyAckStateChanged", "notifyComments", "notifyChangedAlarmGeneral"):
            self.stats["invalid"] += 1
            return "invalid"
        aid = str(aid)
        etime = parse_time(body.get("eventTime")) or self._clock()
        if self._dedup((aid, ntype, body.get("eventTime"), body.get("notificationId"))):
            self.stats["duplicate"] += 1
            return "duplicate"
        cur = self.active.get(aid)
        if ntype == "notifyComments":
            self.stats["accepted"] += 1
            if cur:
                self._fire("commented", cur, "notification")
            return "accepted"
        if ntype == "notifyClearedAlarm":
            if cur is None:
                if aid in self._cleared:
                    # the list read already applied this clear: the notification is late, not a repeat
                    kind = "late" if self._cleared_by.get(aid) == "reconciled" else "duplicate"
                    self._cleared_by[aid] = "notification"
                    self.stats[kind] += 1
                    return kind
                cur = self._from_body(aid, body, etime)
                cur.raised = parse_time(body.get("alarmRaisedTime"))     # unknown: no time to clear from a guess
            cur.severity = "CLEARED"
            cur.cleared = parse_time(body.get("alarmClearedTime")) or etime
            self.active.pop(aid, None)
            self._tombstone(aid, cur.cleared)
            self.stats["accepted"] += 1
            self._fire("cleared", cur, "notification")
            return "accepted"
        if ntype in ("notifyNewAlarm", "notifyChangedAlarm") and \
                str(body.get("perceivedSeverity") or "").upper() == "CLEARED":
            # A raise or change that already says CLEARED is never an active alarm (seen when a producer builds the
            # body from current state after the alarm cleared). It counts as the clear, or as stale if we have one.
            if aid in self._cleared:
                self.stats["out_of_order"] += 1
                return "out_of_order"
            return self.notify("notifyClearedAlarm", {**body, "notificationId": None})
        if aid in self._cleared and etime <= self._cleared[aid]:
            self.stats["out_of_order"] += 1          # late raise/change of an alarm we already saw cleared
            return "out_of_order"
        if cur is not None and etime < cur.version_time:
            self.stats["out_of_order"] += 1
            return "out_of_order"
        if ntype == "notifyAckStateChanged":
            if cur is None:
                self.stats["out_of_order"] += 1      # ack for an alarm we do not know yet; next reconcile adds it
                return "out_of_order"
            was = cur.ack_state
            cur.ack_state = str(body.get("ackState") or cur.ack_state).upper()
            cur.ack_time = etime
            self.stats["accepted"] += 1
            self._fire("acknowledged" if cur.ack_state == "ACKNOWLEDGED" and was != "ACKNOWLEDGED" else "changed",
                       cur, "notification")
            return "accepted"
        a = self._from_body(aid, body, etime, cur)
        if cur is not None and ntype in ("notifyNewAlarm", "notifyChangedAlarm") and cur.origin == "poll" and \
                (cur.severity, cur.specific_problem) == (a.severity, a.specific_problem):
            self.stats["late"] += 1                  # the list read already applied this raise or change
            return "late"
        self.active[aid] = a
        self._cleared.pop(aid, None)
        self.stats["accepted"] += 1
        self._fire("new" if cur is None else "changed", a, "notification")
        return "accepted"

    def _from_body(self, aid: str, b: dict, etime: datetime, cur: Optional[Alarm] = None) -> Alarm:
        sev = str(b.get("perceivedSeverity") or (cur.severity if cur else "INDETERMINATE")).upper()
        oi = str(b.get("objectInstance") or (cur.object_instance if cur else "") or _oi_from_href(b.get("href")))
        return Alarm(source=self.source, alarm_id=aid, object_instance=oi, severity=sev,
                     alarm_type=str(b.get("alarmType") or (cur.alarm_type if cur else "")),
                     probable_cause=str(b.get("probableCause") or (cur.probable_cause if cur else "")),
                     specific_problem=str(b.get("specificProblem") or (cur.specific_problem if cur else "")),
                     additional_text=str(b.get("additionalText") or (cur.additional_text if cur else "")),
                     raised=cur.raised if cur else parse_time(b.get("alarmRaisedTime")) or etime,
                     changed=etime, ack_state=cur.ack_state if cur else "UNACKNOWLEDGED",
                     ack_time=cur.ack_time if cur else None, origin="notification")


def _oi_from_href(href) -> str:
    """objectInstance from a NotificationHeader href when the href is a ProvMnS URI of the managed object
    (…/ProvMnS/<version>/SubNetwork=1/ManagedElement=2 → SubNetwork=1,ManagedElement=2). Producers that put the alarm
    resource URI there (as MiniSMO 0.7.1 does) give no DN; the alarm then waits for the next reconcile, which the
    fault adapter triggers at once."""
    if not isinstance(href, str) or "/ProvMnS/" not in href:
        return ""
    tail = href.split("/ProvMnS/", 1)[1].split("?", 1)[0].strip("/").split("/")[1:]
    return ",".join(p for p in tail if "=" in p)
