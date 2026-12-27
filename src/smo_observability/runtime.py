"""The running connector: owns the HTTP client, the adapters, the state stores and the collection loops.

Execution model: one asyncio event loop. Each enabled domain has its own loop task (fault reconciliation,
inventory, PM files, intents), so a slow or failing interface never blocks the others. Requests to the producer
share one semaphore (`source.max_concurrency`). Failures back off exponentially with jitter. Only the leader
replica runs loops and its own subscription; a standby serves health and self-monitoring metrics only.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from contextlib import suppress
from collections import OrderedDict
from typing import Awaitable, Callable, Optional

import httpx
from prometheus_client import CollectorRegistry

from .adapters.threegpp.alarmlist import AlarmListMnS
from .adapters.threegpp.fault import FaultMnS
from .adapters.oran.r1_dme import INTERFACE as R1_IF, R1Dme, kind_of
from .adapters.ves import receiver as ves
from .models.alarm import from_alarm_record
from .collection.sftp_files import INTERFACE as SFTP_IF, SftpFiles
from .adapters.snmp.mapping import interpret as snmp_interpret
from .adapters.snmp.receiver import INTERFACE as SNMP_IF, SnmpReceiver
from .adapters.threegpp.filedata import INTERFACE as FILE_IF, FileDataReporting
from .adapters.threegpp.intent import INTERFACE as INTENT_IF, IntentReports, IntentStatus
from .adapters.threegpp.provisioning import INTERFACE as PROV_IF, ProvMnS
from .adapters.threegpp import streaming as stream_mns
from .adapters.tmforum.tmf639 import INTERFACE as TMF639_IF, Tmf639
from .adapters.tmforum.tmf642 import Tmf642Alarms
from .collection import pm_xml
from .collection.backoff import Backoff
from .configuration.settings import Settings
from .discovery.capabilities import Capability, discover
from .discovery.capabilities import TRANSIENT, _classify as classify
from .events.sink import EventSink
from .metrics.exporter import Instruments, StateCollector
from .models.alarm import Alarm
from .models.state import InventoryStore, ManagedElement, PmStore
from .reconciliation.alarm_store import AlarmStore, repeated_ids
from .security import certs
from .security.http import GuardedClient, is_tls_error, management_addresses
from .statefiles import StateWriter

log = logging.getLogger(__name__)
REDISCOVER_S = 3600
MNS_PROBED = ("3gpp-fault-mns", "3gpp-alarm-list", "3gpp-file-data-reporting-mns")   # probed MnS interfaces on ProvMnS's host
SUBSCRIPTION_REFUSED_RETRY_S = 900   # a refused subscription (401/403) is tried again after 15 minutes
R1_VES_SEEN_MAX = 20000    # VES events over R1 remembered so a repeated one-time answer is used once
INVENTORY_WAKE_S = 60      # an alarm from an unknown NF reads the inventory early, at most this often
SNMP_SNAPSHOT_S = 300    # the SNMP alarm journal is folded into a snapshot this often (or at SNMP_JOURNAL_MAX lines)
SNMP_JOURNAL_MAX = 5000
COVERAGE_GRACE_S = 180   # an alarm missing from one full interface this long is a producer problem, not timing
RETRY_DISCOVER_S = 60        # while an interface failed in a way that may clear by itself (429, 5xx, unreachable, TLS)


class Runtime:
    def __init__(self, settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None,
                 events: Optional[EventSink] = None):
        self.settings = settings
        s = settings
        self.started = time.time()
        self.registry = CollectorRegistry()
        self.m = Instruments(self.registry)
        self.events = events or EventSink(on_emit=lambda r: self.m.events_emitted.labels(r["event"]).inc())
        fault_cls = {Tmf642Alarms.INTERFACE: Tmf642Alarms, AlarmListMnS.INTERFACE: AlarmListMnS}.get(
            s.fault_interface(), FaultMnS)
        self.client = GuardedClient(s.source, fault_cls.write_patterns(s) + FileDataReporting.write_patterns(s)
                                    + R1Dme.write_patterns(s),
                                    transport=transport,
                                    addresses=management_addresses(s.source, s.r1.api_root),
                                    token_extra_hosts=s.pm_files.allowed_file_hosts
                                    if s.pm_files.send_token_to_file_hosts else ())
        self.sem = asyncio.Semaphore(s.source.max_concurrency)
        if fault_cls is Tmf642Alarms:
            self.fault = Tmf642Alarms(s, self.client)
        elif fault_cls is AlarmListMnS:
            self.fault = AlarmListMnS(s, self.client)
        else:
            self.fault = FaultMnS(s, self.client) if s.source.mns_root_for("fault") else None
        self.fault_if = fault_cls.INTERFACE
        self.prov = ProvMnS(s, self.client) if s.source.mns_root_for("provisioning") else None
        self.files = FileDataReporting(s, self.client) if s.source.mns_root_for("file_data_reporting") else None
        self.sftp = (SftpFiles(s.pm_files.sftp, s.pm_files.max_file_bytes, s.pm_files.lookback_s)
                     if s.pm_files.sftp.enabled else None)
        self.tmf639 = Tmf639(s, self.client) if s.source.tmf639_base else None
        self.intent_reader = IntentReports(self.prov) if self.prov else None
        # no notifications for the main store when it is polled: the alarm list, or no subscription of our own
        self.alarms = AlarmStore(s.source.id, self._on_alarm,
                                 polled=s.fault_interface() == "3gpp-alarm-list" or not s.fault.subscribe)
        self.ves_alarms = AlarmStore(f"{s.source.id}-ves", self._on_alarm)
        self.r1 = R1Dme(s, self.client) if s.r1.enabled else None
        self.r1_alarms = AlarmStore(f"{s.source.id}-r1", self._on_alarm, polled=True)
        # SNMP: notifications only (no list to read), so the active set is kept across restarts in state_dir
        self.snmp = SnmpReceiver(s.snmp, self.on_snmp, self.on_snmp_refused) if s.snmp.enabled else None
        self.snmp_alarms = AlarmStore(f"{s.source.id}-snmp", self._on_alarm)
        self.writer = StateWriter()                      # state files are written off the event loop
        self._snmp_journal_lines = 0
        self._snmp_snapshot_at = time.time()
        self._snmp_last = 0.0
        self._snmp_warned: set[tuple] = set()
        if self.snmp:
            self._load_snmp_alarms()       # (uses self.writer: created before)
        self._r1_alarm_types: set[str] = set()
        self._r1_warned: set[str] = set()
        self._data_problems: dict[tuple, tuple] = {}     # (store, problem) -> alarm IDs last reported
        self.callback_sources: dict[str, int] = {}       # sender address -> requests (at most 20 addresses)
        self._refused_senders: set[str] = set()
        self._missing_since: dict[tuple, float] = {}      # ((alarm_id, nf), store lacking it) -> first seen
        self.missing_on_interface: list[tuple] = []       # the same, lasting COVERAGE_GRACE_S or more
        self._mono = time.monotonic
        self._r1_ves_seen: OrderedDict[tuple, None] = OrderedDict()   # VES events already used (one-time answers repeat)
        self.pm = PmStore(s.cardinality, s.stale_after_s, s.pm_late_window_s)
        self.inventory = InventoryStore()
        self.intents: dict[str, IntentStatus] = {}
        self.alarm_count_reported: dict[str, int] = {}
        self.capabilities: dict[str, Capability] = {}
        self.processed_files: dict[str, float] = self._load_processed()   # kept across restarts: read once
        self.callback_secret = secrets.token_urlsafe(32)
        self.files_secret = secrets.token_urlsafe(32)
        self.stream_secret = self._stream_secret() if s.streaming.enabled else None
        self.stream_connections: dict[str, stream_mns.Connection] = {}
        self.failures: dict[str, tuple[str, str]] = {}    # interface -> (status, detail) of the last failed collection
        self.stream_memory = stream_mns.StreamMemory()
        self._file_lock = asyncio.Lock()
        self.leader = s.coordination.mode == "single"
        self.ready = False
        self._reconcile_now = asyncio.Event()
        self._inventory_now = asyncio.Event()             # an alarm named a network function the inventory lacks
        self._inventory_woken = -1e9                     # (monotonic time can be below a minute after boot)
        self._nf_looked_up: dict[str, float] = {}         # unknown NF -> when it last woke the inventory read
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self.registry.register(StateCollector(self))
        self.m.leader.set(1 if self.leader else 0)

    # ------------------------------------------------------------------ helpers
    def alarm_stores(self) -> list[AlarmStore]:
        return ([self.alarms] + ([self.ves_alarms] if self.settings.ves.accept_fault else [])
                + ([self.r1_alarms] if self.r1 else []) + ([self.snmp_alarms] if self.snmp else []))

    def _on_alarm(self, kind: str, a: Alarm, reason: str) -> None:
        self.m.alarm_events.labels(a.source, kind, reason).inc()
        if reason == "reconciled":
            self.m.reconcile_changes.labels(a.source, kind).inc()
        if reason != "initial_sync":
            if kind == "cleared" and reason in ("notification", "polled") and a.raised and a.cleared:
                self.m.time_to_clear.labels(a.source).observe(max(0.0, (a.cleared - a.raised).total_seconds()))
            if kind == "acknowledged" and a.raised and a.ack_time:
                self.m.time_to_ack.labels(a.source).observe(max(0.0, (a.ack_time - a.raised).total_seconds()))
        self.events.emit(f"alarm.{kind}", reason=reason, **a.event_fields())
        if kind == "new":
            self._wake_inventory_for(a.nf)
        if kind in ("new", "changed") and reason != "initial_sync":
            st = next((x for x in self.alarm_stores() if x.source == a.source), None)
            if st is not None and not st.polled:
                self._check_alarm_data(st)               # polled stores are checked once per read

    def _wake_inventory_for(self, nf: str) -> None:
        """An alarm from a network function the inventory does not know yet (just integrated): read the inventory
        now instead of at the next inventory interval. At most once a minute, and once a minute per NF."""
        if not nf or not self.settings.inventory.enabled or not hasattr(self, "inventory"):   # (restored SNMP alarms)
            return
        els = self.inventory.elements
        if nf in els:
            return
        now = self._mono()
        if now - self._nf_looked_up.get(nf, -1e9) < INVENTORY_WAKE_S or now - self._inventory_woken < INVENTORY_WAKE_S:
            return
        self._nf_looked_up[nf] = now
        if len(self._nf_looked_up) > 1000:
            self._nf_looked_up.clear()
        # the alarm may name the element around or inside the one the inventory lists (MeContext / ManagedElement)
        if any(dn.startswith(nf + ",") or nf.startswith(dn + ",") for dn in els):
            return
        self._inventory_woken = now
        self._inventory_now.set()

    def full_scope_stores(self) -> list[AlarmStore]:
        """Stores that hold every active alarm of the system, once read: the Fault Supervision MnS and TMF642
        stores, the alarm list when fault.alarm_list_covers_all says so, and R1 alarm records."""
        out = []
        if self.fault and self.alarms.last_sync and (self.fault_if != AlarmListMnS.INTERFACE
                                                     or self.settings.fault.alarm_list_covers_all):
            out.append(self.alarms)
        if self.r1 and self._r1_alarm_types and self.r1_alarms.last_sync:
            out.append(self.r1_alarms)
        return out

    def _check_coverage(self) -> None:
        """An alarm that one interface holding every alarm has, and another lacks, for COVERAGE_GRACE_S or more
        (longer than a read period, so a clear or raise not yet read elsewhere does not count): reported once as
        missing_on_interface. Nothing is added or removed."""
        stores = self.full_scope_stores()
        now, current = self._mono(), set()
        if len(stores) > 1:
            held = {st.source: {(a.alarm_id, a.nf) for a in st.active.values()} for st in stores}
            for key in set().union(*held.values()):
                for src, keys in held.items():
                    if key not in keys:
                        current.add((key, src))
        self._missing_since = {c: self._missing_since.get(c, now) for c in current}
        lasting = sorted(c for c, t0 in self._missing_since.items() if now - t0 >= COVERAGE_GRACE_S)
        new = [c for c in lasting if c not in self.missing_on_interface]
        self.missing_on_interface = lasting
        by_store: dict[str, list[str]] = {}
        for (aid, _nf), src in new:
            by_store.setdefault(src, []).append(aid)
        for src, ids in by_store.items():
            self.events.emit("source.alarm_data_problem", level="warning", source=self.settings.source.id,
                             problem="missing_on_interface", missing_from=src,
                             alarm_ids=", ".join(sorted(ids)[:20]),
                             detail="active on another interface that holds every alarm, missing from this one "
                                    f"for {COVERAGE_GRACE_S} s or more")

    def _check_alarm_data(self, st: AlarmStore) -> None:
        """Report what the producer got wrong in its alarm data, once per new finding (the alarms stay listed:
        nothing is merged within one interface)."""
        found = {"repeated_alarm_id": tuple(sorted(st.repeated_ids)),
                 "same_fault_several_ids": tuple(tuple(g) for g in st.same_fault_groups())}
        for problem, ids in found.items():
            key = (st.source, problem)
            if ids and self._data_problems.get(key) != ids:
                detail = ("alarm ID listed more than once in one answer" if problem == "repeated_alarm_id" else
                          "one fault (same object, type, probable cause and specific problem) active under "
                          "several alarm IDs")
                self.events.emit("source.alarm_data_problem", level="warning", source=st.source, problem=problem,
                                 alarm_ids="; ".join(" + ".join(i) if isinstance(i, tuple) else i for i in ids[:20]),
                                 detail=detail)
            self._data_problems[key] = ids

    def _ok(self, iface: str) -> None:
        self.failures.pop(iface, None)
        c = self.capabilities.get(iface)
        if c is not None and c.status == "pending" and iface == SFTP_IF:
            self.capabilities[iface] = Capability(c.interface, c.standard, c.url, "supported", "", c.checked)
            self.m.interface_supported.labels(self.settings.source.id, iface).set(1)   # confirmed by a read
        self.m.interface_up.labels(self.settings.source.id, iface).set(1)
        self.m.interface_last_success.labels(self.settings.source.id, iface).set(time.time())

    def _fail(self, iface: str, e: Exception) -> None:
        src = self.settings.source.id
        self.m.interface_up.labels(src, iface).set(0)
        reason = "tls_error" if is_tls_error(e) else type(e).__name__
        if isinstance(e, httpx.HTTPStatusError):
            reason = f"http_{e.response.status_code}"
            if e.response.status_code in (401, 403):
                self.m.auth_failures.labels(src, iface).inc()
        self.m.collection_failures.labels(src, iface, reason).inc()
        self.failures[iface] = classify(e)           # shown in /capabilities until the next success
        self.events.emit("collection.failed", level="warning", source=src, interface=iface, reason=reason,
                         detail=str(e)[:300])

    def supported(self, iface: str) -> bool:
        c = self.capabilities.get(iface)
        return c is not None and c.status in ("supported", "pending")

    async def _timed(self, iface: str, fn: Callable[[], Awaitable]) -> object:
        async with self.sem:
            with self.m.collection_duration.labels(self.settings.source.id, iface).time():
                return await fn()

    # ------------------------------------------------------------------ discovery
    async def rediscover(self) -> dict[str, Capability]:
        caps = await discover(self.settings, self.client)
        # ProvMnS has no probe of its own and shares the MnS host with Fault and file data reporting: when those
        # could not be reached at all, neither can ProvMnS, whatever an earlier read found.
        mns_down = [c for k, c in caps.items() if k in MNS_PROBED and c.url]
        mns_down = mns_down[0] if mns_down and all(c.status in TRANSIENT | {"tls_error"} for c in mns_down) else None
        for k, c in caps.items():
            prev = self.capabilities.get(k)
            if k == PROV_IF and mns_down is not None and c.url:
                c = Capability(PROV_IF, c.standard, c.url, mns_down.status, mns_down.detail, c.checked)
            elif k == PROV_IF and prev is not None and prev.status in ("supported", "not_offered", "unauthorized"):
                c = prev                                              # keep what the reads found
            elif k == SFTP_IF and c.status == "pending" and prev is not None and prev.status == "supported":
                c = prev                                              # a read already confirmed it
            caps[k] = c
            self.m.interface_supported.labels(self.settings.source.id, k).set(
                1 if c.status in ("supported", "listening") else 0)
            self.m.interface_configured.labels(self.settings.source.id, k).set(0 if c.status == "not_configured" else 1)
            if c.status in TRANSIENT | {"tls_error", "unauthorized"}:
                self.m.interface_up.labels(self.settings.source.id, k).set(0)     # discovery could not reach it
            elif c.status == "supported" and c.url and k not in self.failures:
                # the probe answered: reachable now. Without this an interface the connector does not collect
                # from (TMF642 while the Fault MnS is the alarm interface) kept the 0 of an earlier failed probe
                self.m.interface_up.labels(self.settings.source.id, k).set(1)
            if prev is None or prev.status != c.status:
                self.events.emit("capability.discovered", source=self.settings.source.id, interface=k,
                                 standard=c.standard, status=c.status, detail=c.detail)
        self.capabilities = caps
        return caps

    # ------------------------------------------------------------------ collection cycles (one pass each)
    async def sync_alarms(self) -> dict:
        alarms = await self._timed(self.fault_if, self.fault.alarms)
        res = self.alarms.reconcile(alarms)
        self._check_alarm_data(self.alarms)
        self._check_coverage()
        with suppress(Exception):
            self.alarm_count_reported = await self._timed(self.fault_if, self.fault.alarm_count)
        self._ok(self.fault_if)
        return res

    async def sync_inventory(self) -> int:
        s = self.settings
        found: dict[str, ManagedElement] = {}
        list_failed = False                                 # the network function list could not be read this cycle
        if self.tmf639 and self.supported(TMF639_IF):
            try:
                for r in await self._timed(TMF639_IF, self.tmf639.logical_resources):
                    if not r.dn:
                        continue
                    found[r.dn] = ManagedElement(dn=r.dn, name=r.name, nf_type=r.nf_type, vendor=r.vendor,
                                                 sw_version=r.sw_version, operational_state=r.operational_state,
                                                 administrative_state=r.administrative_state, site=r.place,
                                                 origin="tmf639", latitude=r.latitude, longitude=r.longitude)
                self._ok(TMF639_IF)
            except Exception as e:  # noqa: BLE001
                self._fail(TMF639_IF, e)
                list_failed = True
        elif self.tmf639 and self.capabilities.get(TMF639_IF) and \
                self.capabilities[TMF639_IF].status in TRANSIENT | {"tls_error"}:
            list_failed = True                              # discovery found the list unreachable: not read now
        enumerated: set[str] = set()
        if self.prov:
            for cdn in s.inventory.container_dns:
                try:
                    mes = await self._timed(PROV_IF, lambda cdn=cdn: self.prov.managed_elements(cdn))
                    for dn, attrs in mes.items():
                        e = found.setdefault(dn, ManagedElement(dn=dn, name=dn.rsplit("=", 1)[-1], origin="provmns"))
                        e.attributes = {**(e.attributes or {}), **attrs}
                        enumerated.add(dn)
                    self._ok(PROV_IF)
                except Exception as ex:  # noqa: BLE001
                    self._fail(PROV_IF, ex)
                    list_failed = True
        if list_failed:
            # Keep the network functions we already know instead of reporting them all as removed; their
            # attributes are still read below, so a source that is down shows ProvMnS as unreachable too.
            for dn, known in self.inventory.elements.items():
                found.setdefault(dn, known)
        for dn in s.inventory.dns:
            found.setdefault(dn, ManagedElement(dn=dn, name=dn.rsplit("=", 1)[-1], origin="config"))
        if self.prov and found and self.capabilities.get(PROV_IF, Capability("", "", None, "pending")).status != "not_offered":
            ok = 0
            for dn, e in found.items():
                if dn in enumerated:                        # attributes came with the scoped read
                    a = e.attributes or {}
                    e.operational_state = str(a.get("operationalState") or e.operational_state)
                    e.administrative_state = str(a.get("administrativeState") or e.administrative_state)
                    e.vendor = e.vendor or str(a.get("vendorName") or "")
                    e.sw_version = e.sw_version or str(a.get("swVersion") or "")
                    ok += 1
                    continue
                try:
                    attrs = await self._timed(PROV_IF, lambda dn=dn: self.prov.attributes(dn))
                    e.attributes = attrs
                    e.operational_state = str(attrs.get("operationalState") or e.operational_state)
                    e.administrative_state = str(attrs.get("administrativeState") or e.administrative_state)
                    e.vendor = e.vendor or str(attrs.get("vendorName") or "")
                    e.sw_version = e.sw_version or str(attrs.get("swVersion") or "")
                    ok += 1
                except Exception as ex:  # noqa: BLE001
                    if isinstance(ex, httpx.HTTPStatusError) and ex.response.status_code in (404, 405, 501) and ok == 0:
                        self.capabilities[PROV_IF] = Capability(PROV_IF, "3GPP TS 28.532 Provisioning MnS",
                                                                self.prov.base, "not_offered",
                                                                f"HTTP {ex.response.status_code}")
                    self._fail(PROV_IF, ex)
            if ok:
                self.capabilities[PROV_IF] = Capability(PROV_IF, "3GPP TS 28.532 Provisioning MnS", self.prov.base,
                                                        "supported")
                self.m.interface_supported.labels(s.source.id, PROV_IF).set(1)
                self._ok(PROV_IF)
        if list_failed and not found:
            return 0                                        # nothing known and nothing read: leave the inventory as it is
        last_sync = self.inventory.last_sync
        added, removed = self.inventory.replace(list(found.values()))
        if list_failed:
            self.inventory.last_sync = last_sync            # the list was not read: its age keeps growing
        for dn in added:
            e = self.inventory.elements[dn]
            self.events.emit("inventory.added", source=s.source.id, nf=dn, name=e.name, nf_type=e.nf_type, origin=e.origin)
        for dn in removed:
            self.events.emit("inventory.removed", source=s.source.id, nf=dn)
        return len(found)

    async def sync_pm_files(self) -> int:
        infos = await self._timed(FILE_IF, self.files.list_files)
        self._ok(FILE_IF)
        done = 0
        for info in sorted(infos, key=lambda f: str(f.get("fileReadyTime") or "")):
            if await self.process_file(info, via="list"):
                done += 1
        self._prune_and_save_processed()
        return done

    async def sync_sftp_files(self) -> int:
        """New measurement files in the SFTP directory (read only). A file is read once (name, time and size)."""
        src = self.settings.source.id
        done = 0
        async for rf, data in self.sftp.list_and_fetch(set(self.processed_files)):
            if isinstance(data, ValueError):
                self.m.pm_files.labels(src, "invalid").inc()
                self.events.emit("pm.file_invalid", level="warning", source=src, file=rf.name, reason=str(data)[:300],
                                 via="sftp")
                self.processed_files[rf.key] = time.time()
                continue
            if isinstance(data, Exception):
                raise data
            try:
                parsed = pm_xml.parse(data)
            except (ValueError, SyntaxError) as e:
                self.m.pm_files.labels(src, "invalid").inc()
                self.m.pm_parse_failures.labels(src, SFTP_IF).inc()
                self.events.emit("pm.file_invalid", level="warning", source=src, file=rf.name, reason=str(e)[:300],
                                 via="sftp")
                self.processed_files[rf.key] = time.time()
                continue
            kept = self.pm.add(parsed.samples, via="sftp")
            self.m.pm_files.labels(src, "parsed").inc()
            self.events.emit("pm.file_processed", source=src, file=rf.name, samples=len(parsed.samples), kept=kept,
                             sender=parsed.sender, begin=parsed.begin, end=parsed.end, via="sftp")
            self.processed_files[rf.key] = time.time()
            done += 1
        self._ok(SFTP_IF)
        self._prune_and_save_processed()
        return done

    @staticmethod
    def _ves_key(ev: dict) -> Optional[tuple]:
        h = ev.get("commonEventHeader") if isinstance(ev, dict) else None
        if not isinstance(h, dict) or not h.get("eventId"):
            return None
        return (h.get("domain"), h.get("sourceName"), h.get("eventId"), h.get("sequence"), h.get("lastEpochMicrosec"))

    async def sync_r1(self) -> int:
        """One data request per configured DME type (O-RAN R1 DME). Items in a standard format are used."""
        src = self.settings.source.id
        types = await self._timed(R1_IF, self.r1.discover)
        alarms, alarm_answers, n, ves_faults = [], 0, 0, []
        repeated: dict[str, int] = {}                     # alarm IDs listed more than once in one answer
        for tid in self.settings.r1.dme_type_ids:
            if tid not in types or not self.r1.offers_one_time_pull(tid):
                if tid not in self._r1_warned:
                    self._r1_warned.add(tid)
                    self.events.emit("r1.type_not_available", level="warning", source=src, dme_type=tid,
                                     reason="not offered" if tid not in types else "no one-time HTTP pull delivery")
                continue
            items = await self._timed(R1_IF, lambda tid=tid: self.r1.request(tid))
            kinds: dict[str, int] = {}
            answer_ids: list = []
            for it in items:
                k = kind_of(it)
                kinds[k] = kinds.get(k, 0) + 1
                if k == "alarm_record":
                    alarms.append(from_alarm_record(self.r1_alarms.source, it["alarmId"], it))
                    answer_ids.append(alarms[-1])
                elif k == "ves_event":
                    ev = it.get("event") if isinstance(it.get("event"), dict) else it
                    key = self._ves_key(ev)
                    if key is not None:
                        if key in self._r1_ves_seen:          # the same event in an earlier answer: used once only
                            kinds[k] -= 1
                            kinds["already_seen"] = kinds.get("already_seen", 0) + 1
                            continue
                        self._r1_ves_seen[key] = None
                        while len(self._r1_ves_seen) > R1_VES_SEEN_MAX:
                            self._r1_ves_seen.popitem(last=False)
                    try:
                        samples = ves.measurement_samples(ev)
                        if samples:
                            self.pm.add(samples, via="r1")
                        elif (fa := ves.fault_alarm(self.r1_alarms.source, ev)):
                            nt, a = fa
                            ves_faults.append((nt, {"alarmId": a.alarm_id, "notificationType": nt,
                                                       "eventTime": a.changed.isoformat() if a.changed else None,
                                                       "objectInstance": a.object_instance,
                                                       "perceivedSeverity": a.severity,
                                                       "probableCause": a.probable_cause,
                                                       "specificProblem": a.specific_problem,
                                                       "alarmType": a.alarm_type}))
                    except ves.VesError:
                        kinds["unrecognized"] = kinds.get("unrecognized", 0) + 1
            for aid, c in repeated_ids(answer_ids).items():
                repeated[aid] = max(repeated.get(aid, 0), c)
            for k, c in kinds.items():
                if c:
                    self.m.r1_items.labels(src, tid, k).inc(c)
            if kinds.get("alarm_record"):
                self._r1_alarm_types.add(tid)
            if tid in self._r1_alarm_types:
                alarm_answers += 1
            if kinds.get("unrecognized") and f"unrecognized:{tid}" not in self._r1_warned:
                self._r1_warned.add(f"unrecognized:{tid}")
                self.events.emit("r1.items_unrecognized", level="warning", source=src, dme_type=tid,
                                 items=kinds["unrecognized"],
                                 reason="items are not TS 28.111 alarm records or VES events")
            n += len(items)
        if alarm_answers:
            self.r1_alarms.reconcile(alarms, repeated)     # a data request returns the whole active set
            self._check_alarm_data(self.r1_alarms)
            self._check_coverage()
        else:                                              # VES faults only when no alarm-record type answers
            for nt, body in ves_faults:
                self.r1_alarms.notify(nt, body)
        self._ok(R1_IF)
        return n

    async def process_file(self, info: dict, via: str = "list") -> bool:
        """Fetch and parse one announced or listed file once. True when its samples were stored."""
        src = self.settings.source.id
        loc = info["fileLocation"]
        async with self._file_lock:
            if loc in self.processed_files:
                return False
            job = str(info.get("jobId") or "")
            if self.settings.pm_files.job_ids and job not in self.settings.pm_files.job_ids:
                self.m.pm_files.labels(src, "other_job").inc()      # pm_files.job_ids: not one of the jobs to read
                self.processed_files[loc] = time.time()
                self._save_processed()
                return False
            try:
                data = await self._timed(FILE_IF, lambda: self.files.fetch(info))
                parsed = pm_xml.parse(data)
                # each producing job counts as its own delivery: the same value in two jobs' files is a repeat from
                # another source, not the producer sending one file's value twice
                kept = self.pm.add(parsed.samples, via=f"file:{job}" if job else "file")
                self.m.pm_files.labels(src, "parsed").inc()
                self.events.emit("pm.file_processed", source=src, file=loc.rsplit("/", 1)[-1], samples=len(parsed.samples),
                                 kept=kept, sender=parsed.sender, begin=parsed.begin, end=parsed.end, via=via,
                                 job=job or None)
                ok = True
            except PermissionError as e:
                self.m.pm_files.labels(src, "skipped_foreign_host").inc()
                self.events.emit("pm.file_skipped", level="warning", source=src, reason=str(e))
                ok = False
            except (ValueError, SyntaxError) as e:
                self.m.pm_files.labels(src, "invalid").inc()
                self.m.pm_parse_failures.labels(src, FILE_IF).inc()
                self.events.emit("pm.file_invalid", level="warning", source=src, file=loc.rsplit("/", 1)[-1],
                                 reason=str(e)[:300])
                ok = False
            except Exception as e:  # noqa: BLE001 - try again at the next listing
                self._fail(FILE_IF, e)
                return False
            self.processed_files[loc] = time.time()
            self._save_processed()
            return ok

    def on_file_ready(self, infos: list[dict]) -> None:
        """notifyFileReady: fetch each announced file now, in the background (the HTTP answer does not wait)."""
        for info in infos:
            t = asyncio.create_task(self.process_file(info, via="notification"))
            self._tasks.append(t)
            t.add_done_callback(lambda task: task in self._tasks and self._tasks.remove(task))

    # ------------------------------------------------------------------ streaming (TS 28.532), consumer side
    def _stream_secret(self) -> str:
        s = self.settings.streaming
        f = s.path_token_file or (self.settings.state_dir / f"stream-target-{self.settings.source.id}.secret")
        if f.exists():
            v = f.read_text(encoding="utf-8").strip()
            if len(v) >= 16:
                return v
        if s.path_token_file:
            raise ValueError(f"streaming.path_token_file {f} is missing, empty or shorter than 16 characters")
        f.parent.mkdir(parents=True, exist_ok=True)
        v = secrets.token_urlsafe(32)
        f.write_text(v + "\n", encoding="utf-8")
        f.chmod(0o600)
        return v

    def stream_target(self) -> Optional[str]:
        """The value for reportingCtrl.streamTarget of a PerfMetricJob that streams to this connector."""
        if not self.stream_secret or not self.settings.fault.callback_base_url:
            return None
        return (str(self.settings.fault.callback_base_url).rstrip("/") + f"/streaming/{self.stream_secret}"
                + stream_mns.SERVICE_PATH)

    async def sync_intents(self) -> int:
        n = 0
        for dn in self.settings.intent.report_dns:
            try:
                st = await self._timed(INTENT_IF, lambda dn=dn: self.intent_reader.read(dn))
                prev = self.intents.get(dn)
                self.intents[dn] = st
                if prev is None or prev.status != st.status:
                    self.events.emit("intent.status", source=self.settings.source.id, intent=st.intent,
                                     report=dn, status=st.status, not_fulfilled_state=st.not_fulfilled_state)
                n += 1
                self._ok(INTENT_IF)
            except Exception as e:  # noqa: BLE001
                self._fail(INTENT_IF, e)
        return n

    # ------------------------------------------------------------------ loops
    async def _loop(self, name: str, iface: str, interval_s: float, fn: Callable[[], Awaitable],
                    wake: Optional[asyncio.Event] = None) -> None:
        bo = Backoff()
        while not self._stop.is_set():
            delay = interval_s
            if self.leader and (iface not in self.capabilities or self.supported(iface)):
                try:
                    await fn()
                    bo.reset()
                    self.ready = True
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    self._fail(iface, e)
                    self.m.retries.labels(self.settings.source.id, iface).inc()
                    delay = min(interval_s, bo.next_delay())
            waiters = [asyncio.ensure_future(self._stop.wait())]
            if wake is not None:
                waiters.append(asyncio.ensure_future(wake.wait()))
            done, pending = await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
            if wake is not None and wake.is_set():
                wake.clear()

    # ------------------------------------------------------------------ SNMP fault notifications
    def on_snmp(self, sender: str, varbinds: list) -> None:
        from datetime import datetime, timezone
        src = self.settings.source.id
        it = snmp_interpret(varbinds, self.settings.snmp.mapping, datetime.now(timezone.utc))
        self._snmp_last = time.time()
        self._ok(SNMP_IF)
        if it.kind == "unmapped":
            self.m.snmp_notifications.labels(src, "unmapped").inc()
            if (it.trap_oid,) not in self._snmp_warned and len(self._snmp_warned) < 200:
                self._snmp_warned.add((it.trap_oid,))
                # the OIDs (not the values) are what a mapping needs; shown once per notification type
                self.events.emit("snmp.notification_unmapped", level="warning", source=src, sender=sender,
                                 trap_oid=it.trap_oid, varbind_oids=it.varbind_oids[:40])
            return
        if it.kind == "heartbeat":
            self.m.snmp_notifications.labels(src, "heartbeat").inc()
            return
        if it.kind == "raise":
            self.snmp_alarms.notify("notifyNewAlarm", it.body)
            self.m.snmp_notifications.labels(src, "raised").inc()
        else:
            self.snmp_alarms.notify("notifyClearedAlarm", it.body)
            self.m.snmp_notifications.labels(src, "cleared").inc()
        self._journal_snmp_alarm(str(it.body.get("alarmId")))

    def note_refused_sender(self, sender: str) -> None:
        """A callback, stream or VES request from outside server.callback_allowed_sources: one event per address."""
        if sender not in self._refused_senders and len(self._refused_senders) < 200:
            self._refused_senders.add(sender)
            self.events.emit("callback.sender_refused", level="warning", source=self.settings.source.id,
                             sender=sender, reason="not in server.callback_allowed_sources")

    def on_snmp_refused(self, sender: str, reason: str) -> None:
        src = self.settings.source.id
        self.m.snmp_notifications.labels(src, "refused").inc()
        if (sender, reason) not in self._snmp_warned and len(self._snmp_warned) < 200:
            self._snmp_warned.add((sender, reason))
            self.events.emit("snmp.notification_refused", level="warning", source=src, sender=sender, reason=reason)

    async def _snmp_watch(self) -> None:
        """With heartbeat_timeout_s: the interface is down when nothing arrived for that long."""
        limit = self.settings.snmp.heartbeat_timeout_s
        while not self._stop.is_set():
            if self._snmp_last and time.time() - self._snmp_last > limit:
                self._fail(SNMP_IF, TimeoutError(f"no SNMP notification for {limit} s"))
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=min(30, limit))

    def _snmp_file(self):
        d = self.settings.state_dir
        return d / f"snmp-alarms-{self.settings.source.id}.json" if d else None

    def _snmp_journal(self):
        d = self.settings.state_dir
        return d / f"snmp-alarms-{self.settings.source.id}.journal" if d else None

    @staticmethod
    def _snmp_record(a) -> dict:
        return {"perceivedSeverity": a.severity, "objectInstance": a.object_instance, "alarmType": a.alarm_type,
                "probableCause": a.probable_cause, "specificProblem": a.specific_problem,
                "additionalText": a.additional_text, "alarmRaisedTime": a.raised.isoformat() if a.raised else None,
                "ackState": a.ack_state}

    def _load_snmp_alarms(self) -> None:
        """The snapshot, then the journal of changes made after it (each line: one raise or clear)."""
        import json
        f, j = self._snmp_file(), self._snmp_journal()
        if f is None:
            return
        records: dict = {}
        try:
            if f.exists():
                records = json.loads(f.read_text())
            if j is not None and j.exists():
                for line in j.read_text().splitlines():
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue                  # a line cut short by a crash: the ones before it count
                    if e.get("op") == "raise" and isinstance(e.get("r"), dict):
                        records[str(e["id"])] = e["r"]
                    elif e.get("op") == "clear":
                        records.pop(str(e.get("id")), None)
            alarms = [from_alarm_record(self.snmp_alarms.source, aid, r) for aid, r in records.items()]
        except (OSError, ValueError, AttributeError):
            return
        self.snmp_alarms.reconcile(alarms)              # reason initial_sync: restored, not new
        self._snapshot_snmp_alarms()                     # fold the journal in

    def _journal_snmp_alarm(self, aid: str) -> None:
        """One line per change (its size does not grow with the number of alarms); a snapshot now and then."""
        import json
        j = self._snmp_journal()
        if j is None:
            return
        a = self.snmp_alarms.active.get(aid)
        e = {"op": "raise", "id": aid, "r": self._snmp_record(a)} if a is not None else {"op": "clear", "id": aid}
        self.writer.append(j, json.dumps(e) + "\n")
        self._snmp_journal_lines += 1
        if self._snmp_journal_lines >= SNMP_JOURNAL_MAX or time.time() - self._snmp_snapshot_at >= SNMP_SNAPSHOT_S:
            self._snapshot_snmp_alarms()

    def _snapshot_snmp_alarms(self) -> None:
        """All active SNMP alarms into the snapshot, then an empty journal (in that order, in the background)."""
        import json
        f, j = self._snmp_file(), self._snmp_journal()
        if f is None:
            return
        out = {a.alarm_id: self._snmp_record(a) for a in self.snmp_alarms.active.values()}
        self.writer.replace(f, json.dumps(out))
        if j is not None:
            self.writer.replace(j, "")
        self._snmp_journal_lines = 0
        self._snmp_snapshot_at = time.time()

    # ------------------------------------------------------------------ files already read (kept across restarts)
    def _processed_file(self):
        d = self.settings.state_dir
        return d / f"processed-files-{self.settings.source.id}.json" if d else None

    def _load_processed(self) -> dict[str, float]:
        import json
        f = self._processed_file()
        if f is None or not f.exists():
            return {}
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            return {}                         # unreadable: read again (worse than nothing only by duplicates)
        cutoff = time.time() - 2 * self.settings.pm_files.lookback_s
        return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and v >= cutoff} \
            if isinstance(data, dict) else {}

    def _save_processed(self) -> None:
        """In the background; not persisted (disk error): a restart reads the look-back window again."""
        import json
        f = self._processed_file()
        if f is None:
            return
        self.writer.replace(f, json.dumps(self.processed_files))

    def _prune_and_save_processed(self) -> None:
        cutoff = time.time() - 2 * self.settings.pm_files.lookback_s
        for k in [k for k, t in self.processed_files.items() if t < cutoff]:
            del self.processed_files[k]
        self._save_processed()

    # ------------------------------------------------------------------ own-subscription record (crash recovery)
    def _sub_file(self, kind: str = ""):
        d = self.settings.state_dir
        suffix = f"-{kind}" if kind else ""
        return d / f"subscription{suffix}-{self.settings.source.id}.json" if d else None

    def _remember_subscription(self, url: Optional[str], kind: str = "") -> None:
        f = self._sub_file(kind)
        if f is None:
            return
        import json
        f.parent.mkdir(parents=True, exist_ok=True)
        if url:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"url": url, "created": time.time()}))
            tmp.replace(f)
        elif f.exists():
            f.unlink()

    async def cleanup_orphan_subscription(self) -> Optional[str]:
        """Delete the subscription a previous process created and could not delete (crash, kill, node loss)."""
        import json
        f = self._sub_file()
        if f is None or not f.exists() or not self.fault:
            return None
        try:
            url = json.loads(f.read_text()).get("url")
        except ValueError:
            url = None
        if url and self.fault.owns(url):
            self.fault.subscription_url = url
            await self.drop_subscription()
            return url
        self._remember_subscription(None)
        return None

    def _subscription_failed(self, iface: str, e: Exception, bo: Backoff) -> float:
        """A subscription that could not be created is a subscription problem, not an interface failure: polling
        keeps running and decides smo_interface_up. A refusal (401/403) usually means the token may read but not
        subscribe; it is retried rarely and not counted as an authentication failure."""
        src = self.settings.source.id
        self.m.subscription_active.labels(src, iface).set(0)
        code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
        if code in (401, 403):
            self.events.emit("subscription.refused", level="warning", source=src, interface=iface, http_status=code,
                             hint="the token may read but not subscribe: give it subscription rights, or turn the "
                                  "subscription off; alarms and files are still collected by polling")
            return SUBSCRIPTION_REFUSED_RETRY_S
        status, detail = classify(e)
        self.events.emit("subscription.failed", level="warning", source=src, interface=iface, reason=status,
                         detail=detail)
        return bo.next_delay()

    async def _subscription_loop(self) -> None:
        bo = Backoff()
        src = self.settings.source.id
        if self.leader:
            with suppress(Exception):
                await self.cleanup_orphan_subscription()
        while not self._stop.is_set():
            delay = 60.0
            if self.leader and self.fault and self.supported(self.fault_if) and not self.fault.subscription_url:
                try:
                    url = await self.fault.subscribe(self.callback_secret)
                    self._remember_subscription(url)
                    self.m.subscription_active.labels(src, self.fault_if).set(1)
                    self.events.emit("subscription.created", source=src, interface=self.fault_if, subscription=url,
                                     notification_types=getattr(self.fault, "notification_types", None))
                    self._reconcile_now.set()            # close the gap between the last poll and the subscription
                    bo.reset()
                except Exception as e:  # noqa: BLE001
                    delay = self._subscription_failed(self.fault_if, e, bo)
            elif not self.leader and self.fault and self.fault.subscription_url:
                await self.drop_subscription()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=delay)

    async def _file_subscription_loop(self) -> None:
        """Own notifyFileReady subscription (TS 28.532 file data reporting). Listing stays as the safety net."""
        import json
        bo = Backoff()
        src = self.settings.source.id
        if self.leader:                                   # orphan from a crashed process: delete it first
            with suppress(Exception):
                f = self._sub_file("files")
                if f is not None and f.exists():
                    url = json.loads(f.read_text()).get("url")
                    if url and self.files.owns(url):
                        self.files.subscription_url = url
                        await self.drop_file_subscription()
                    self._remember_subscription(None, "files")
        while not self._stop.is_set():
            delay = 60.0
            if self.leader and self.supported(FILE_IF) and not self.files.subscription_url:
                try:
                    url = await self.files.subscribe(self.files_secret)
                    self._remember_subscription(url, "files")
                    self.m.subscription_active.labels(src, FILE_IF).set(1)
                    self.events.emit("subscription.created", source=src, interface=FILE_IF, subscription=url,
                                     notification_types=["notifyFileReady"])
                    bo.reset()
                except Exception as e:  # noqa: BLE001
                    delay = self._subscription_failed(FILE_IF, e, bo)
            elif not self.leader and self.files.subscription_url:
                await self.drop_file_subscription()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=delay)

    async def drop_file_subscription(self) -> None:
        if self.files and self.files.subscription_url:
            url = self.files.subscription_url
            try:
                await self.files.unsubscribe()
                self._remember_subscription(None, "files")
                self.events.emit("subscription.deleted", source=self.settings.source.id, interface=FILE_IF,
                                 subscription=url)
            except Exception as e:  # noqa: BLE001
                self.events.emit("subscription.delete_failed", level="warning", source=self.settings.source.id,
                                 subscription=url, reason=str(e)[:200])
            self.m.subscription_active.labels(self.settings.source.id, FILE_IF).set(0)

    async def _housekeeping(self) -> None:
        while not self._stop.is_set():
            self.pm.expire()
            for name, f in (("client", self.settings.source.client_cert_file),
                            ("server", self.settings.server.tls_cert_file)):
                t = certs.not_after(f)
                if t:
                    self.m.cert_expiry.labels(name).set(t)
            if self.leader:
                with suppress(Exception):
                    await self.rediscover()
            # a TLS error is checked again soon too: a server restarting mid-handshake looks like one. A real
            # certificate change keeps failing, so the status (and the charm's Blocked) stays until it is trusted.
            again = any(c.status in TRANSIENT | {"tls_error"} for c in self.capabilities.values())
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=RETRY_DISCOVER_S if again else REDISCOVER_S)

    async def drop_subscription(self) -> None:
        if self.fault and self.fault.subscription_url:
            url = self.fault.subscription_url
            try:
                await self.fault.unsubscribe()
                self._remember_subscription(None)
                self.events.emit("subscription.deleted", source=self.settings.source.id, interface=self.fault_if,
                                 subscription=url)
            except Exception as e:  # noqa: BLE001
                self.events.emit("subscription.delete_failed", level="warning", source=self.settings.source.id,
                                 subscription=url, reason=str(e)[:200])
            self.m.subscription_active.labels(self.settings.source.id, self.fault_if).set(0)

    def set_leader(self, leader: bool) -> None:
        self.leader = leader
        self.m.leader.set(1 if leader else 0)
        self.events.emit("leadership.changed", leader=leader)
        if leader:
            self._reconcile_now.set()

    def request_reconcile(self) -> None:
        self._reconcile_now.set()

    async def start(self) -> None:
        s = self.settings
        self.events.emit("connector.starting", source=s.source.id, mode=s.coordination.mode)
        if self.leader:
            with suppress(Exception):
                await self.rediscover()
        t = self._tasks
        t.append(asyncio.create_task(self._housekeeping(), name="housekeeping"))
        if self.fault and s.fault.enabled:
            t.append(asyncio.create_task(self._loop("fault", self.fault_if, s.fault.poll_interval_s, self.sync_alarms,
                                                    self._reconcile_now), name="fault"))
            if s.fault.subscribe and self.fault_if != AlarmListMnS.INTERFACE:     # the alarm list is polled
                t.append(asyncio.create_task(self._subscription_loop(), name="fault-subscription"))
        if s.inventory.enabled and (self.tmf639 or s.inventory.dns):
            t.append(asyncio.create_task(self._loop("inventory", "inventory", s.inventory.interval_s,
                                                    self.sync_inventory, self._inventory_now), name="inventory"))
        if self.r1:
            t.append(asyncio.create_task(self._loop("r1", R1_IF, s.r1.interval_s, self.sync_r1), name="r1"))
        if self.sftp:
            t.append(asyncio.create_task(self._loop("pm-sftp", SFTP_IF, s.pm_files.sftp.interval_s,
                                                    self.sync_sftp_files), name="pm-sftp"))
        if self.files and s.pm_files.enabled:
            t.append(asyncio.create_task(self._loop("pm", FILE_IF, s.pm_files.interval_s, self.sync_pm_files), name="pm"))
            if s.pm_files.subscribe:
                t.append(asyncio.create_task(self._file_subscription_loop(), name="pm-subscription"))
        if s.streaming.enabled:
            self.m.stream_connections.labels(s.source.id).set(0)      # shown as 0 before the first connection
            for r in ("info", "data"):
                self.m.stream_units.labels(s.source.id, r)
            self.events.emit("streaming.ready", source=s.source.id, stream_target_path="/streaming/<secret>"
                             + stream_mns.SERVICE_PATH)
        if self.intent_reader and s.intent.enabled and s.intent.report_dns:
            t.append(asyncio.create_task(self._loop("intent", INTENT_IF, s.intent.interval_s, self.sync_intents),
                                         name="intent"))
        if self.snmp:
            try:
                self.snmp.start()
                self.events.emit("snmp.listening", source=s.source.id, port=s.snmp.port,
                                 v3=bool(s.snmp.v3_user), v2c=bool(s.snmp.v2c_community_file))
            except OSError as e:
                self._fail(SNMP_IF, e)
                self.events.emit("snmp.listen_failed", level="error", source=s.source.id, port=s.snmp.port,
                                 reason=str(e))
            if s.snmp.heartbeat_timeout_s:
                t.append(asyncio.create_task(self._snmp_watch(), name="snmp-watch"))
        if not self.leader:
            self.ready = True

    async def stop(self) -> None:
        self.events.emit("connector.stopping", source=self.settings.source.id)
        self._stop.set()
        if self.snmp:
            with suppress(Exception):
                self.snmp.stop()
        await self.drop_subscription()
        await self.drop_file_subscription()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with suppress(asyncio.CancelledError, Exception):
                await task
        if self.snmp:
            self._snapshot_snmp_alarms()
        await asyncio.to_thread(self.writer.close)       # everything requested is on disk before exit
        await self.client.aclose()
