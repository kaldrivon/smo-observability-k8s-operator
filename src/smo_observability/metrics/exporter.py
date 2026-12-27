"""Prometheus metrics: connector self-monitoring instruments plus a collector that renders current state.

Label policy (cardinality): `source`, `severity`, `interface`, `nf` (ManagedElement DN, bounded by the number of
NFs), `measurement`, `object` (measured object relative to its NF, only with pm_per_object), `nf_type`. Never as
labels: alarm identifiers, notification identifiers, timestamps, free text, full object DNs of alarms.
"""
from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING, Iterable

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info, disable_created_metrics
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector

from .. import __version__
from ..models.alarm import SEVERITIES, display_name
from ..models.probable_cause import cause_label

if TYPE_CHECKING:
    from ..runtime import Runtime

disable_created_metrics()          # no *_created series: they double the series count and are not used

ACTIVE_SEVERITIES = [s for s in SEVERITIES if s != "CLEARED"]
TTC_BUCKETS = (60, 300, 900, 1800, 3600, 4 * 3600, 12 * 3600, 86400, 3 * 86400, 7 * 86400)


class Instruments:
    def __init__(self, registry: CollectorRegistry):
        r = registry
        self.info = Info("smo_connector", "Connector build information", registry=r)
        self.info.info({"version": __version__})
        self.interface_up = Gauge("smo_interface_up", "1 when the last request to this standardized interface "
                                  "succeeded, 0 when it failed. Describes reachability from the connector only.",
                                  ["source", "interface"], registry=r)
        self.interface_last_success = Gauge("smo_interface_last_success_timestamp_seconds",
                                            "Unix time of the last successful collection", ["source", "interface"],
                                            registry=r)
        self.interface_supported = Gauge("smo_interface_supported", "Capability discovery result: 1 supported, "
                                         "0 not offered or not reachable", ["source", "interface"], registry=r)
        self.interface_configured = Gauge("smo_interface_configured", "1 when the connector is set up to use the "
                                          "interface, 0 when it is turned off or not configured (then "
                                          "smo_interface_supported says nothing about the source)",
                                          ["source", "interface"], registry=r)
        self.collection_duration = Histogram("smo_collection_duration_seconds", "Duration of one collection cycle",
                                             ["source", "interface"], registry=r,
                                             buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60))
        self.collection_failures = Counter("smo_collection_failures_total", "Failed collection cycles",
                                           ["source", "interface", "reason"], registry=r)
        self.retries = Counter("smo_collection_retries_total", "Retries after a failed request",
                               ["source", "interface"], registry=r)
        self.auth_failures = Counter("smo_authentication_failures_total", "HTTP 401/403 answers from the producer",
                                     ["source", "interface"], registry=r)
        self.notifications = Counter("smo_notifications_received_total", "Notifications received, by result "
                                     "(accepted, duplicate, out_of_order, invalid, rejected, too_large)",
                                     ["source", "interface", "result"], registry=r)
        self.subscription_active = Gauge("smo_subscription_active", "1 while the connector's own subscription exists",
                                         ["source", "interface"], registry=r)
        self.alarm_events = Counter("smo_alarm_events_total", "Alarm lifecycle events seen by the connector",
                                    ["source", "event", "reason"], registry=r)
        self.time_to_clear = Histogram("smo_alarm_time_to_clear_seconds", "Raised-to-cleared time: from "
                                       "notifications, or from list reads when the source is polled (then the "
                                       "clear time is the producer's or the read's)", ["source"], registry=r,
                                       buckets=TTC_BUCKETS)
        self.time_to_ack = Histogram("smo_alarm_time_to_acknowledge_seconds", "Raised-to-acknowledged time",
                                     ["source"], registry=r, buckets=TTC_BUCKETS)
        self.reconcile_changes = Counter("smo_alarm_reconcile_corrections_total", "Differences found by full-list "
                                         "reconciliation while notifications are received (missed notifications); "
                                         "a polled source has none",
                                         ["source", "kind"], registry=r)
        self.pm_files = Counter("smo_pm_files_total", "PM files handled, by result", ["source", "result"], registry=r)
        self.r1_items = Counter("smo_r1_items_total", "Items received over O-RAN R1 data requests, by DME type and "
                                "kind (alarm_record, ves_event, already_seen, unrecognized)", ["source", "dme_type", "kind"],
                                registry=r)
        self.snmp_notifications = Counter("smo_snmp_notifications_total", "SNMP notifications received, by result "
                                          "(raised, cleared, heartbeat, unmapped, refused)", ["source", "result"],
                                          registry=r)
        self.pm_parse_failures = Counter("smo_pm_parse_failures_total", "PM documents that could not be parsed",
                                         ["source", "interface"], registry=r)
        self.stream_connections = Gauge("smo_stream_connections", "Open TS 28.532 streaming connections from the "
                                        "producer", ["source"], registry=r)
        self.stream_units = Counter("smo_stream_units_total", "Performance data stream units received, by result "
                                    "(info, data, unknown_stream, invalid)", ["source", "result"], registry=r)
        self.events_emitted = Counter("smo_events_emitted_total", "Structured events written", ["event"], registry=r)
        self.leader = Gauge("smo_leader", "1 when this replica runs collection and subscriptions", registry=r)
        self.cert_expiry = Gauge("smo_certificate_expiry_timestamp_seconds", "notAfter of certificates the "
                                 "connector uses", ["certificate"], registry=r)


def _last_change(a) -> float:
    t = a.changed or a.raised
    return t.timestamp() if t else 0.0


class StateCollector(Collector):
    """Renders the current state at scrape time (no per-scrape network I/O)."""

    def __init__(self, rt: "Runtime"):
        self.rt = rt

    def collect(self) -> Iterable:
        rt = self.rt
        src = rt.settings.source.id
        now = time.time()
        up = GaugeMetricFamily("smo_connector_uptime_seconds", "Seconds since the connector started", labels=[])
        up.add_metric([], now - rt.started)
        yield up
        if not rt.leader:
            return            # a standby exports no network state: no duplicate series during failover

        # ---- alarms
        active = GaugeMetricFamily("smo_alarms_active", "Active alarms held by the connector", labels=["source", "severity"])
        unack = GaugeMetricFamily("smo_alarms_unacknowledged", "Active unacknowledged alarms", labels=["source", "severity"])
        oldest = GaugeMetricFamily("smo_alarm_oldest_active_raised_timestamp_seconds",
                                   "Raise time of the oldest active alarm", labels=["source", "severity"])
        by_nf = GaugeMetricFamily("smo_alarms_active_by_nf", "Active alarms per managed element",
                                  labels=["source", "nf", "severity"])
        sync = GaugeMetricFamily("smo_alarm_last_reconcile_timestamp_seconds", "Last successful full alarm-list sync",
                                 labels=["source"])
        for store in rt.alarm_stores():
            if not store.last_sync and not store.active:
                continue      # alarm list not read yet (e.g. just started while the source is down): no counts, not zeros
            counts = {s: 0 for s in ACTIVE_SEVERITIES}
            un = {s: 0 for s in ACTIVE_SEVERITIES}
            old: dict[str, float] = {}
            nfc: dict[tuple[str, str], int] = {}
            for a in store.active.values():
                counts[a.severity] = counts.get(a.severity, 0) + 1
                if a.ack_state != "ACKNOWLEDGED":
                    un[a.severity] = un.get(a.severity, 0) + 1
                if a.raised:
                    t = a.raised.timestamp()
                    old[a.severity] = min(old.get(a.severity, t), t)
                nfc[(a.nf, a.severity)] = nfc.get((a.nf, a.severity), 0) + 1
            for s in ACTIVE_SEVERITIES:
                active.add_metric([store.source, s], counts.get(s, 0))
                unack.add_metric([store.source, s], un.get(s, 0))
                if s in old:
                    oldest.add_metric([store.source, s], old[s])
            if rt.settings.fault.nf_label:
                for (nf, s), n in nfc.items():
                    by_nf.add_metric([store.source, nf, s], n)
            if store.last_sync:
                sync.add_metric([store.source], store.last_sync.timestamp())
        yield from (active, unack, oldest, by_nf, sync)
        yield from self._alarm_list(rt)
        reported = GaugeMetricFamily("smo_alarm_count_reported", "Alarm counts as the producer reports them "
                                     "(FaultMnS alarmCount), for cross-checking", labels=["source", "severity"])
        for s, n in (rt.alarm_count_reported or {}).items():
            reported.add_metric([src, s], n)
        yield reported

        # ---- performance
        pm = GaugeMetricFamily("smo_pm_measurement", "Value of a standardized measurement for one granularity "
                               "period (TS 32.435 / VES), at the period's end time (sample timestamp); counters are "
                               "per-period values, not cumulative",
                               labels=["source", "nf", "measurement", "object", "granularity_seconds"])
        for (nf, meas, obj, gran), v, ts in rt.pm.exposed(time.monotonic(), 2.5 * rt.settings.scrape_interval_s):
            pm.add_metric([src, nf, meas, obj, str(gran)], v, timestamp=ts)
        yield pm
        rep = CounterMetricFamily("smo_pm_values_repeated", "PM values received again for a period the series "
                                  "already had, not stored twice: from the same interface (the producer sent it "
                                  "again) or from another one (file and stream both carry it, or two jobs' files)", labels=["source", "kind"])
        for kind in ("same_interface", "other_interface"):
            rep.add_metric([src, kind], rt.pm.repeated.get(kind, 0))
        yield rep
        late = CounterMetricFamily("smo_pm_values_too_late", "PM values whose period ended longer ago than "
                                   "pm_late_window_s: not exported (Prometheus' out-of-order window would refuse "
                                   "them)", labels=["source"])
        late.add_metric([src], rt.pm.too_late)
        yield late
        pend = GaugeMetricFamily("smo_pm_period_end_timestamp_seconds", "End of the newest granularity period "
                                 "received per managed element", labels=["source", "nf"])
        for nf, t in rt.pm.last_end.items():
            pend.add_metric([src, nf], t.timestamp())
        yield pend
        sus = GaugeMetricFamily("smo_pm_suspect_values", "Values flagged suspect by the producer (cumulative since "
                                "start)", labels=["source", "nf"])
        for nf, n in rt.pm.suspect.items():
            sus.add_metric([src, nf], n)
        yield sus
        series = GaugeMetricFamily("smo_pm_series", "PM series currently exported", labels=["source"])
        series.add_metric([src], len(rt.pm.points))
        yield series
        dropped = GaugeMetricFamily("smo_pm_series_dropped", "Samples refused because max_pm_series was reached "
                                    "(cumulative)", labels=["source"])
        dropped.add_metric([src], rt.pm.dropped_series)
        yield dropped
        unav = GaugeMetricFamily("smo_pm_values_unavailable", "Measurement results the producer left empty "
                                 "(cumulative; not exported as zero)", labels=["source"])
        unav.add_metric([src], rt.pm.unavailable)
        yield unav
        filt = GaugeMetricFamily("smo_pm_values_filtered", "Measurement values left out on purpose: not in "
                                 "measurement-allowlist, or per-object values with pm-per-object off (cumulative)",
                                 labels=["source"])
        filt.add_metric([src], rt.pm.filtered)
        yield filt

        # ---- inventory
        info = GaugeMetricFamily("smo_managed_element_info", "Managed elements known from standardized inventory",
                                 labels=["source", "nf", "name", "nf_type", "vendor", "sw_version", "site"])
        ops = GaugeMetricFamily("smo_managed_element_operational_state", "1 enabled, 0 disabled (absent: unknown)",
                                labels=["source", "nf"])
        for e in rt.inventory.elements.values():
            info.add_metric([src, e.dn, e.name, e.nf_type, e.vendor, e.sw_version, e.site], 1)
            st = (e.operational_state or "").lower()
            if st in ("enable", "enabled"):
                ops.add_metric([src, e.dn], 1)
            elif st in ("disable", "disabled"):
                ops.add_metric([src, e.dn], 0)
        loc = GaugeMetricFamily("smo_managed_element_location", "WGS 84 position of a managed element from standardized "
                                "inventory (TMF639 place / TMF675 GeographicLocation); value 1", labels=["source", "nf", "name",
                                                                                                          "latitude", "longitude"])
        for e in rt.inventory.elements.values():
            if e.latitude is not None and e.longitude is not None:
                loc.add_metric([src, e.dn, e.name, f"{e.latitude:.6f}", f"{e.longitude:.6f}"], 1)
        yield info
        yield ops
        yield loc
        if rt.inventory.last_sync:
            inv = GaugeMetricFamily("smo_inventory_last_sync_timestamp_seconds", "Last inventory sync", labels=["source"])
            inv.add_metric([src], rt.inventory.last_sync)
            yield inv

        # ---- intents
        fi = GaugeMetricFamily("smo_intent_fulfilled", "1 FULFILLED, 0 NOT_FULFILLED (absent: no report)",
                               labels=["source", "intent"])
        ti = GaugeMetricFamily("smo_intent_target_fulfilled", "1 FULFILLED, 0 NOT_FULFILLED",
                               labels=["source", "intent", "expectation", "target"])
        tv = GaugeMetricFamily("smo_intent_target_achieved_value", "targetAchievedValue as reported",
                               labels=["source", "intent", "expectation", "target"])
        for st in rt.intents.values():
            if st.status in ("FULFILLED", "NOT_FULFILLED"):
                fi.add_metric([src, st.intent], 1 if st.status == "FULFILLED" else 0)
            for t in st.targets:
                if t.status in ("FULFILLED", "NOT_FULFILLED"):
                    ti.add_metric([src, st.intent, t.expectation, t.target], 1 if t.status == "FULFILLED" else 0)
                if t.achieved is not None:
                    tv.add_metric([src, st.intent, t.expectation, t.target], t.achieved)
        yield from (fi, ti, tv)

    @staticmethod
    def _alarm_list(rt) -> Iterable:
        """The active alarms of this management system, each once: an alarm read through several interfaces (the
        alarm list and R1 alarm records, say) is one row with all its sources, matched by alarm ID and network
        function. One series per alarm (bounded; value: raise time, 0 if unknown), and distinct counts."""
        system = rt.settings.source.id
        rank = {"CRITICAL": 0, "MAJOR": 1, "MINOR": 2, "WARNING": 3, "INDETERMINATE": 4}
        merged: dict[tuple, tuple] = {}            # (alarm_id, nf) -> (alarm, sources)
        states: dict[tuple, set] = {}              # (alarm_id, nf) -> the states the interfaces report
        stores = rt.alarm_stores()
        for st in stores:                          # one store holds an alarm ID once: only interfaces are combined
            for a in st.active.values():
                key = (a.alarm_id, a.nf)
                states.setdefault(key, set()).add((a.severity, a.ack_state))
                cur = merged.get(key)
                if cur is None:
                    merged[key] = (a, [st.source])
                else:
                    merged[key] = (max(cur[0], a, key=_last_change), cur[1] + [st.source])  # the newest state
        problems = GaugeMetricFamily("smo_alarm_data_problems", "Problems in the management system's alarm data "
                                     "(nothing is hidden): repeated_alarm_id = alarm IDs listed more than once in "
                                     "one answer; same_fault_several_ids = extra alarm IDs for a fault already active "
                                     "(same object, type, probable cause, specific problem); interfaces_disagree = "
                                     "alarms whose severity or acknowledgement differs between interfaces (briefly "
                                     "normal while a polled interface catches up); missing_on_interface = alarms "
                                     "active on one interface that holds every alarm and missing from another for "
                                     "3 minutes or more (source: the interface lacking them)", labels=["source", "problem"])
        for st in stores:
            if st.active or st.last_sync:
                problems.add_metric([st.source, "repeated_alarm_id"], len(st.repeated_ids))
                problems.add_metric([st.source, "same_fault_several_ids"],
                                    sum(len(g) - 1 for g in st.same_fault_groups()))
        if any(st.active or st.last_sync for st in stores):
            problems.add_metric([system, "interfaces_disagree"], sum(1 for v in states.values() if len(v) > 1))
        full = rt.full_scope_stores()
        if len(full) > 1:
            for st in full:
                problems.add_metric([st.source, "missing_on_interface"],
                                    sum(1 for _k, src in rt.missing_on_interface if src == st.source))
        yield problems
        counts = GaugeMetricFamily("smo_alarms_active_distinct", "Active alarms of the management system, each "
                                   "counted once over all interfaces it was read through", labels=["source", "severity"])
        unack = GaugeMetricFamily("smo_alarms_unacknowledged_distinct", "Active unacknowledged alarms, each counted "
                                  "once over all interfaces", labels=["source", "severity"])
        if any(st.active or st.last_sync for st in stores):
            c = {s: 0 for s in rank}
            u = {s: 0 for s in rank}
            for a, _ in merged.values():
                c[a.severity] = c.get(a.severity, 0) + 1
                if a.ack_state != "ACKNOWLEDGED":
                    u[a.severity] = u.get(a.severity, 0) + 1
            for s in rank:
                counts.add_metric([system, s], c[s])
                unack.add_metric([system, s], u[s])
        yield from (counts, unack)
        limit = rt.settings.cardinality.max_alarm_series
        if not limit:
            return
        info = GaugeMetricFamily("smo_alarm_active_raised_timestamp_seconds", "One active alarm (labels describe it; "
                                 "value: raise time, 0 when not known; probable_cause: the TS 28.111 Annex B name, "
                                 "INDETERMINATE for none, other causes unchanged). At most cardinality.max_alarm_series",
                                 labels=["source", "sources", "alarm_id", "nf", "nf_name", "object", "severity",
                                         "specific_problem", "probable_cause", "alarm_type", "ack_state"])
        dropped = GaugeMetricFamily("smo_alarm_active_not_listed", "Active alarms left out of "
                                    "smo_alarm_active_raised_timestamp_seconds (over cardinality.max_alarm_series)",
                                    labels=["source"])
        rows = sorted(merged.values(), key=lambda r: (rank.get(r[0].severity, 9),
                                                      -(r[0].raised.timestamp() if r[0].raised else 0)))
        names = {dn: e.name for dn, e in rt.inventory.elements.items()}

        def nf_name(nf: str) -> str:
            """The inventory's name for the NF: the element with this DN, else the one element directly inside it
            (the alarm stops at MeContext, the inventory lists the ManagedElement), else the nearest element around
            it (the other way round); never a DN."""
            n = names.get(nf)
            if not n:
                inside = [v for dn, v in names.items() if dn.startswith(nf + ",") and "," not in dn[len(nf) + 1:]]
                n = inside[0] if len(inside) == 1 else ""
            if not n:      # the alarm names the ManagedElement inside the element the inventory lists (MeContext)
                around = sorted((dn for dn in names if nf.startswith(dn + ",")), key=len)
                n = names[around[-1]] if around else ""
            return n if n and "=" not in n else display_name(nf)

        def cut(v) -> str:
            """Label values stay under 200 characters. A longer one keeps its start, a visible marker and a short
            hash of the whole value, so two long values never become the same row."""
            v = str(v or "")
            if len(v) <= 200:
                return v
            return v[:170] + " [shortened " + hashlib.sha256(v.encode()).hexdigest()[:12] + "]"
        for a, srcs in rows[:limit]:
            info.add_metric([system, ", ".join(sorted(set(srcs))), cut(a.alarm_id), cut(a.nf), cut(nf_name(a.nf)),
                             cut(a.object_instance), a.severity, cut(a.specific_problem), cut(cause_label(a.probable_cause)),
                             cut(a.alarm_type), cut(a.ack_state)],
                            a.raised.timestamp() if a.raised else 0)
        if any(st.active or st.last_sync for st in stores):
            dropped.add_metric([system], max(0, len(rows) - limit))
        yield from (info, dropped)
