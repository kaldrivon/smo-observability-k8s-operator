#!/usr/bin/env python3
"""Generate the Kaldrivon SMO Observability Grafana dashboards (JSON) from one definition.

Run:  python3 dashboards/build_dashboards.py      (writes dashboards/*.json; CI checks they are up to date)

Data source variables follow the COS convention (`${prometheusds}`, `${lokids}`), which the grafana_dashboard
charm library binds to the related Prometheus and Loki. Only dashboards whose data the connector actually produces
are generated.
"""
from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).parent
PROM = {"type": "prometheus", "uid": "${prometheusds}"}
LOKI = {"type": "loki", "uid": "${lokids}"}
SEV = [("CRITICAL", "#C4162A"), ("MAJOR", "#FF780A"), ("MINOR", "#F2CC0C"), ("WARNING", "#5794F2"),
       ("INDETERMINATE", "#8E8E8E")]
TAGS = ["kaldrivon", "smo-observability", "telecom"]
UID_PREFIX = "kdv-smo-"
# PM values carry their period end as sample time: "latest" looks back this far (network functions that report daily,
# and values a management system sends up to a delivery interval late: pm-late-window up to 26h), and graphs join
# points up to this gap (ms): longer gaps stay visible (daily points are shown as points)
PM_LATEST = "26h"
PM_SPAN_MS = 3_700_000
TITLES = {
    "01": "Network Operations Overview", "02": "Fault Management", "03": "Alarm Analysis and Trends",
    "04": "Performance", "06": "Network Function Inventory", "08": "Geographic Network Overview", "15": "Intent-Based Service Assurance",
    "19": "Connector Health", "20": "Standards and Interface Availability", "21": "Cross-Domain Service Assurance",
}


class D:
    def __init__(self, num: str, description: str, variables: list[dict], refresh: str = "1m"):
        self.num = num
        self.title = f"Kaldrivon SMO Observability / {num} {TITLES[num]}"
        self.description = description
        self.panels: list[dict] = []
        self.y = 0
        self.x = 0
        self.row_h = 0
        self.variables = variables
        self.refresh = refresh
        self._id = 1

    def _place(self, w: int, h: int) -> dict:
        if self.x + w > 24:
            self.x, self.y = 0, self.y + self.row_h
            self.row_h = 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str):
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append({"type": "row", "title": title, "id": self._next(), "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.y += 1

    def _next(self) -> int:
        self._id += 1
        return self._id

    def panel(self, kind: str, title: str, targets: list[dict], w=6, h=6, description="", unit=None,
              thresholds=None, overrides=None, options=None, field_extra=None, ds=PROM, transformations=None):
        defaults = {"unit": unit} if unit else {}
        if thresholds:
            defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
            defaults["color"] = {"mode": "thresholds"}
        if field_extra:
            defaults.update(field_extra)
        defaults.setdefault("noValue", "No data")
        if kind == "stat":
            # "No data" must not look healthy: the base colour (shown when there is no value) is neutral and the
            # first real colour starts at any number.
            steps = (defaults.get("thresholds") or {}).get("steps") or [{"color": "green", "value": None}]
            if steps[0]["value"] is None:
                # grey, not transparent: a transparent base made "No data" / "none configured" invisible
                steps = [{"color": "#8e8e8e", "value": None}, {**steps[0], "value": -1e300}] + steps[1:]
            defaults["thresholds"] = {"mode": "absolute", "steps": steps}
            defaults.setdefault("color", {"mode": "thresholds"})
            # A tile shows the value now. A range query would let Grafana show the last value of a series that has
            # stopped (connector restarted, source down) as if it were current.
            targets = [{**t, "instant": True, "range": False, "format": "time_series"} for t in targets]
            if options and options.get("graphMode") == "area":
                options = {**options, "graphMode": "none"}
        p = {"type": kind, "title": title, "description": description, "id": self._next(), "datasource": ds,
             "gridPos": self._place(w, h), "targets": [{**t, "datasource": ds, "refId": chr(65 + i)}
                                                        for i, t in enumerate(targets)],
             "fieldConfig": {"defaults": defaults, "overrides": overrides or []}, "options": options or {}}
        if transformations:
            p["transformations"] = transformations
        self.panels.append(p)
        return p

    def dump(self) -> dict:
        links = [{"title": "Kaldrivon SMO Observability", "type": "dashboards", "tags": ["smo-observability"],
                  "asDropdown": True, "includeVars": True, "keepTime": True}]
        return {"uid": f"{UID_PREFIX}{self.num}", "title": self.title, "description": self.description,
                "tags": TAGS, "timezone": "browser", "schemaVersion": 39, "version": 1, "editable": True,
                "graphTooltip": 1, "refresh": self.refresh, "time": {"from": "now-6h", "to": "now"},
                "templating": {"list": self.variables}, "links": links, "panels": self.panels,
                "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                                          "enable": True, "hide": True, "name": "Annotations & Alerts",
                                          "type": "dashboard"}]}}


def var_query(name, label, query, multi=True, include_all=True, ds=PROM):
    return {"name": name, "label": label, "type": "query", "datasource": ds, "query": {"query": query, "refId": name},
            "definition": query, "refresh": 2, "multi": multi, "includeAll": include_all, "allValue": ".*",
            "current": {"selected": True, "text": "All", "value": "$__all"} if include_all else {}, "sort": 1}


def var_ds(name, kind, label):
    return {"name": name, "label": label, "type": "datasource", "query": kind, "hide": 0, "refresh": 1}


DS_VARS = [var_ds("prometheusds", "prometheus", "Prometheus"), var_ds("lokids", "loki", "Loki")]
SOURCE = var_query("source", "Source", "label_values(smo_interface_supported, source)")
NF = var_query("nf", "Network function", 'label_values(smo_managed_element_info{source=~"$source"}, nf)')
NF_TYPE = var_query("nf_type", "NF type", 'label_values(smo_managed_element_info{source=~"$source"}, nf_type)')
# The interfaces (alarm stores) of the selected management systems: "smo" (its alarm interface), "smo-r1", ...
IFACE = var_query("interface", "Read through", 'label_values(smo_alarms_active{source=~"($source)(-.*)?"}, source)')
SEV_VAR = {"name": "severity", "label": "Severity", "type": "custom", "multi": True, "includeAll": True,
           "allValue": ".*", "query": "CRITICAL,MAJOR,MINOR,WARNING,INDETERMINATE",
           "current": {"selected": True, "text": "All", "value": "$__all"},
           "options": []}


def sev_overrides(field_by="severity"):
    return [{"matcher": {"id": "byName", "options": s},
             "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]} for s, c in SEV]


def link(num: str, title: str) -> dict:
    """A data link to another of these dashboards, keeping the time range and the Source selection."""
    return {"title": title, "url": f"/d/{UID_PREFIX}{num}?${{__url_time_range}}&${{source:queryparam}}"}


def q(expr, legend=""):
    return {"expr": expr, "legendFormat": legend, "range": True}


def inst(expr, legend=""):
    return {"expr": expr, "legendFormat": legend, "instant": True, "range": False, "format": "table"}


def inst_series(expr, legend=""):
    """Instant query returned as one series per label set: for bar gauges and pie charts. With format=table they
    receive a single table frame and show only one reduced value (seen in the lab: '0' instead of the per-severity bars)."""
    return {"expr": expr, "legendFormat": legend, "instant": True, "range": False, "format": "time_series"}


def lq(expr):
    return {"expr": expr, "queryType": "range"}


FRESH = [{"color": "green", "value": None}, {"color": "orange", "value": 600}, {"color": "red", "value": 1800}]


# Sources with a connector running now: look-backs over days must not bring back a source whose connector was removed.
RUNNING = 'and on (source) group by (source) (smo_interface_supported{source=~"$source"})'


def freshness_panel(d: D, title: str, metric: str, w=6, extra: str = ""):
    # instant query over the last 7 days: the real age, also after a restart, and "No data" only when nothing came
    d.panel("stat", title, [inst_series(f"time() - max(max_over_time({metric}{{source=~\"$source\"{extra}}}[7d]) {RUNNING})")],
            w=w, h=4, unit="s",
            thresholds=FRESH, description="Seconds since the connector last received this data. Orange after 10 "
            "minutes, red after 30 (example thresholds; set them to your collection intervals).",
            options={"colorMode": "background", "graphMode": "none", "reduceOptions": {"calcs": ["last"]}})


# ---------------------------------------------------------------------------------------------- 01 overview
def overview() -> D:
    d = D("01", "Network-wide summary from standardized interfaces: active alarms (3GPP TS 28.532 Fault "
          "Supervision MnS), managed elements (TM Forum TMF639 / 3GPP ProvMnS), intent fulfilment (TS 28.312) and "
          "the connector's view of interface reachability. Missing data is shown as 'No data', never as healthy.",
          DS_VARS + [SOURCE])
    d.row("Management system")
    d.panel("stat", "Connection", [inst_series('max by (source) (smo_interface_up{source=~"$source"})', "{{source}}")],
            w=12, h=4, field_extra={"mappings": [{"type": "value", "options": {
                "1": {"text": "CONNECTED", "color": "green"},
                "0": {"text": "DOWN: no interface answers", "color": "red"}}}]},
            options={"colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
                     "reduceOptions": {"calcs": ["last"]}},
            description="CONNECTED when at least one standardized interface of the management system answered the "
            "connector's last request. While DOWN, the figures below are the last ones read and do not change; "
            "dashboard 20 shows which interface fails. The tiles on this dashboard show the current value; 'No data' "
            "means the connector has nothing current to report.")
    d.panel("stat", "Last successful contact", [inst_series('time() - max by (source) (max_over_time('
                                                             'smo_interface_last_success_timestamp_seconds'
                                                             '{source=~"$source"}[7d]) ' + RUNNING + ')',
                                                             "{{source}}")],
            w=12, h=4, unit="s", thresholds=FRESH,
            options={"colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
                     "reduceOptions": {"calcs": ["last"]}},
            description="Seconds since any standardized interface of the management system last answered. Orange "
            "after 10 minutes, red after 30 (example thresholds). 'No data': nothing has answered since the connector "
            "last started.")
    d.row("Faults")
    for s, c in SEV[:4]:
        d.panel("stat", f"{s.title()} alarms", [inst_series(f'sum(smo_alarms_active_distinct{{source=~"$source",severity="{s}"}}) or sum(smo_alarms_active{{source=~"$source",severity="{s}"}})')],
                w=6, h=4, thresholds=[{"color": "green", "value": None}, {"color": c, "value": 1}],
                options={"colorMode": "background", "graphMode": "none", "reduceOptions": {"calcs": ["last"]}},
                description=f"Active alarms with perceivedSeverity {s}, as last read. While Connection is DOWN this "
                "is the count from before the connection was lost.")
    d.row("Network")
    d.panel("stat", "Managed elements", [inst_series('count(smo_managed_element_info{source=~"$source"})')], w=6, h=4,
            description="Network functions known from standardized inventory. Click for the list (dashboard 06).",
            field_extra={"links": [link("06", "Network functions")]})
    d.panel("stat", "Operationally disabled", [inst_series('count(smo_managed_element_operational_state{source=~"$source"} == 0) or (count(smo_managed_element_info{source=~"$source"}) * 0)')],
            w=6, h=4, thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
            description="Managed elements whose standardized operational state is disabled. Click for which ones "
            "(dashboard 06, top table).", field_extra={"links": [link("06", "Which network functions are disabled")]})
    d.panel("stat", "Intents not fulfilled", [inst_series('count(smo_intent_fulfilled{source=~"$source"} == 0) or (count(smo_intent_fulfilled{source=~"$source"}) * 0)')],
            w=6, h=4, thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
            field_extra={"noValue": "none configured", "links": [link("15", "Intents and their reports")]},
            description="Intents whose latest TS 28.312 IntentReport says NOT_FULFILLED (only configured reports). "
            "'none configured': the connector is not set up to read intent reports.")
    freshness_panel(d, "Alarm data age", "smo_alarm_last_reconcile_timestamp_seconds")
    d.row("Trends")
    d.panel("timeseries", "Active alarms by severity", [q('sum by (severity) (smo_alarms_active_distinct{source=~"$source"}) or sum by (severity) (smo_alarms_active{source=~"$source"})', "{{severity}}")],
            w=12, h=8, overrides=sev_overrides(), field_extra={"custom": {"stacking": {"mode": "normal"}, "fillOpacity": 30}})
    d.panel("timeseries", "Standardized interface reachability", [q('smo_interface_up{source=~"$source"}', "{{interface}}")],
            w=12, h=8, description="1 = last request succeeded. Reachability from the connector only; not the "
            "producer's internal health.", field_extra={"min": 0, "max": 1, "custom": {"lineInterpolation": "stepAfter"}})
    return d


# ---------------------------------------------------------------------------------------------- 02 fault mgmt
def fault() -> D:
    d = D("02", "Active alarms from the management system (3GPP Fault Supervision MnS or TS 28.111 alarm list, "
          "TMF642, and when turned on R1, VES and SNMP), reconciled by the connector: counts, the list of active "
          "alarms, and their lifecycle from Loki events (alarm.new / changed / acknowledged / cleared). The "
          "connector never acknowledges or clears alarms.",
          DS_VARS + [SOURCE, NF, SEV_VAR, IFACE], refresh="30s")
    d.row("Now")
    d.panel("bargauge", "Active alarms by severity",
            [inst_series('sum by (severity) (smo_alarms_active_distinct{source=~"$source",severity=~"$severity"}) or '
                         'sum by (severity) (smo_alarms_active{source=~"$source",severity=~"$severity"})', "{{severity}}")],
            w=6, h=7, overrides=sev_overrides(), options={"orientation": "horizontal", "displayMode": "basic",
                                                          "reduceOptions": {"calcs": ["last"]}},
            transformations=[{"id": "reduce", "options": {}}] and None)
    d.panel("bargauge", "Unacknowledged alarms by severity",
            [inst_series('sum by (severity) (smo_alarms_unacknowledged_distinct{source=~"$source",severity=~"$severity"}) or '
                         'sum by (severity) (smo_alarms_unacknowledged{source=~"$source",severity=~"$severity"})', "{{severity}}")],
            w=6, h=7, overrides=sev_overrides(), options={"orientation": "horizontal", "displayMode": "basic",
                                                          "reduceOptions": {"calcs": ["last"]}})
    d.panel("stat", "Oldest active alarm", [q('time() - min(smo_alarm_oldest_active_raised_timestamp_seconds{source=~"$source",severity=~"$severity"})')],
            w=6, h=7, unit="s", description="Age of the oldest active alarm in the selection.",
            options={"graphMode": "none", "reduceOptions": {"calcs": ["last"]}})
    d.panel("stat", "Active alarms not in the list",
            [q('sum(smo_alarm_active_not_listed{source=~"$source"}) or vector(0)')], w=6, h=7,
            description="Active alarms left out of the Active alarms list below because the list holds at most "
            "max-alarm-series rows (Juju option, default 1000). They are still counted in the severity bars. "
            "Anything above 0 turns red: raise max-alarm-series to list them all.",
            thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
            options={"graphMode": "none", "reduceOptions": {"calcs": ["last"]}})
    d.row("Active alarms")
    hide = {k: True for k in ("Time", "__name__", "instance", "job", "juju_application", "juju_charm", "juju_model",
                              "juju_model_uuid", "juju_unit")}
    d.panel("table", "Active alarms", [inst('smo_alarm_active_raised_timestamp_seconds{source=~"$source",nf=~"$nf",'
                                            'severity=~"$severity",sources=~"(.*, )?($interface)(, .*)?"} * 1000')],
            w=24, h=12, description="One row per active alarm, most severe first (at most cardinality.max_alarm_series; "
            "smo_alarm_active_not_listed counts the rest). An alarm read through several interfaces (alarm list, R1, "
            "VES, SNMP) is one row; 'Read through' lists them. NF name: from the inventory, when known. Raised: as "
            "the management system gave it. The 'Read through' filter at the top keeps the alarms read through the "
            "chosen interfaces; it applies to this list only, the counts above are for the whole system. Read only: "
            "acknowledge or clear at the management system.",
            transformations=[{"id": "organize", "options": {
                "excludeByName": hide,
                "indexByName": {"severity": 0, "nf_name": 1, "nf": 2, "object": 3, "specific_problem": 4,
                                "probable_cause": 5, "alarm_type": 6, "ack_state": 7, "Value": 8, "alarm_id": 9,
                                "sources": 10, "source": 11},
                "renameByName": {"severity": "Severity", "nf_name": "NF name", "nf": "Network function (DN)",
                                 "object": "Managed object", "specific_problem": "Specific problem",
                                 "probable_cause": "Probable cause", "alarm_type": "Type", "ack_state": "Acknowledged",
                                 "Value": "Raised", "alarm_id": "Alarm ID", "sources": "Read through",
                                 "source": "Source"}}}],
            overrides=[{"matcher": {"id": "byName", "options": "Raised"}, "properties": [
                           {"id": "unit", "value": "dateTimeAsIso"},
                           {"id": "mappings", "value": [{"type": "value", "options": {"0": {"text": "not given"}}}]}]},
                       {"matcher": {"id": "byName", "options": "Severity"}, "properties": [
                           {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                           {"id": "mappings", "value": [{"type": "value", "options": {
                               s: {"text": s, "color": c} for s, c in SEV}}]}]}],
            options={"sortBy": [{"displayName": "Raised", "desc": True}], "footer": {"show": True,
                     "reducer": ["count"], "fields": ["Severity"], "countRows": True}})
    d.row("Alarm intake")
    d.panel("stat", "Interfaces in an alarm storm",
            [inst_series('((sum by (source) (rate(smo_alarm_events_total{source=~"($source)(-.*)?",reason!="initial_sync"}[5m])) * 60) > 5 * (sum by (source) (rate(smo_alarm_events_total{source=~"($source)(-.*)?",reason!="initial_sync"}[6h] offset 5m)) * 60) and (sum by (source) (rate(smo_alarm_events_total{source=~"($source)(-.*)?",reason!="initial_sync"}[5m])) * 60) > 10) or on () label_replace(vector(0), "source", "none", "", "")', "{{source}}")],
            w=6, h=7, unit="none", thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
            description="Each interface in a storm, with its alarm changes per minute now: more than 5 times its usual "
            "rate (the 6 hours before) and above 10 per minute. 'none 0': no storm. smo is the management system's "
            "alarm interface; -r1, -snmp, -ves are those interfaces. A storm in the network, a burst after new network "
            "functions are integrated (on a new installation the usual rate is still near zero), or someone flooding "
            "an interface: every alarm is still kept.",
            options={"textMode": "value_and_name", "graphMode": "none", "colorMode": "background",
                     "reduceOptions": {"calcs": ["last"]}})
    d.panel("timeseries", "Alarm changes per minute, by interface", [q('sum by (source) (rate(smo_alarm_events_total{source=~"($source)(-.*)?",reason!="initial_sync"}[5m])) * 60', "{{source}}")],
            w=18, h=7, description="Raises, changes, acknowledgements and clears per minute through each interface "
            "(smo: the management system's alarm interface; -r1, -snmp, -ves: those interfaces). A restart's first "
            "read is left out.")
    d.row("Alarm data checks")
    d.panel("table", "Problems in the management system's alarm data",
            [inst('min_over_time(smo_alarm_data_problems{source=~"($source)(-.*)?"}[3m])')],
            w=10, h=7, description="Alarms are combined only across interfaces of one system, never within one, "
            "so a fault in the management system's data stays visible. Repeated alarm ID: one answer listed an "
            "alarm ID more than once. Same fault, several IDs: one fault (same object, type, probable cause and "
            "specific problem) is active under more than one alarm ID; all of them are in Active alarms. Missing on "
            "interface: active on one interface that holds every alarm, missing from the one shown for 3 minutes "
            "or more. Interfaces "
            "disagree: an alarm has another severity or acknowledgement on one interface than on another. Values "
            "are the lowest of the last 3 minutes, so a polled interface catching up does not show. 0 everywhere: "
            "nothing found.",
            transformations=[{"id": "organize", "options": {
                "excludeByName": hide,
                "indexByName": {"source": 0, "problem": 1, "Value": 2},
                "renameByName": {"source": "Read through", "problem": "Problem", "Value": "Alarms"}}}],
            overrides=[{"matcher": {"id": "byName", "options": "Problem"}, "properties": [
                           {"id": "mappings", "value": [{"type": "value", "options": {
                               "repeated_alarm_id": {"text": "Repeated alarm ID"},
                               "same_fault_several_ids": {"text": "Same fault, several IDs"},
                               "interfaces_disagree": {"text": "Interfaces disagree"},
                               "missing_on_interface": {"text": "Missing on interface"}}}]}]},
                       {"matcher": {"id": "byName", "options": "Alarms"}, "properties": [
                           {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                           {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                               {"color": "green", "value": None}, {"color": "orange", "value": 1}]}}]}])
    d.panel("logs", "Alarm data problems found (Loki)",
            [lq('{juju_application=~".+"} |= "smo_observability.events" | json | event="source.alarm_data_problem" '
                '| source=~"($source)(-.*)?" | line_format "{{.source}}  {{.problem}}  alarm IDs: {{.alarm_ids}}  {{.missing_from}}  {{.detail}}"')],
            w=14, h=7, ds=LOKI, options={"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"},
            description="Each problem when first found, with the alarm IDs involved, for comparing with the "
            "management system's own alarm list.")
    d.row("Per network function")
    d.panel("table", "Active alarms per network function",
            [inst('count by (nf, severity) (smo_alarm_active_raised_timestamp_seconds{source=~"$source",nf=~"$nf",'
                  'severity=~"$severity"}) or sum by (nf, severity) (smo_alarms_active_by_nf{source=~"$source",'
                  'nf=~"$nf",severity=~"$severity"})')],
            w=12, h=9, transformations=[{"id": "groupingToMatrix", "options": {"columnField": "severity", "rowField": "nf",
                                                                               "valueField": "Value"}}],
            description="Rows: ManagedElement DN. Columns: severity.")
    d.panel("timeseries", "Alarm lifecycle events (per 5 min)",
            [q('sum by (event) (increase(smo_alarm_events_total{source=~"$source",reason!="initial_sync"}[5m]))', "{{event}}")],
            w=12, h=9, field_extra={"custom": {"drawStyle": "bars", "fillOpacity": 60}},
            description="New, changed, acknowledged, cleared, commented. Initial synchronisation after a restart is excluded.")
    d.row("Alarm log (Loki)")
    d.panel("logs", "Alarm lifecycle", [lq('{juju_application=~".+"} |= "smo_observability.events" | json | event=~"alarm\\\\..*" '
                                          '| source=~"$source" | perceivedSeverity=~"$severity|CLEARED" | nf=~"$nf" '
                                          '| line_format "{{.event}}  {{.perceivedSeverity}}  {{.nf}}  {{.specificProblem}}  ({{.reason}})"')],
            w=24, h=10, ds=LOKI, options={"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"},
            description="Structured events written by the connector, forwarded to Loki by Pebble (Juju `logging` relation).")
    cols = ["Time", "event", "reason", "perceivedSeverity", "nf", "objectInstance", "specificProblem", "probableCause",
            "alarmType", "ackState", "additionalText", "source", "alarmId"]
    d.panel("table", "Alarm history (one row per event)",
            [lq('{juju_application=~".+"} |= "smo_observability.events" | json | event=~"alarm[.].*" '
                '| source=~"$source" | perceivedSeverity=~"$severity|CLEARED" | nf=~"$nf"')],
            w=24, h=14, ds=LOKI,
            description="Every raise, change, acknowledgement, comment and clear in the selected time range, as the "
            "connector recorded it (kept as long as Loki keeps logs). reason: notification, polled (read from a list "
            "without notifications), reconciled (a missed notification found by a list read), initial_sync (state "
            "found at a start). Widen the time range for older history.",
            transformations=[{"id": "extractFields", "options": {"source": "labels"}},
                             {"id": "filterFieldsByName", "options": {"include": {"names": cols}}},
                             {"id": "organize", "options": {
                                 "indexByName": {c: i for i, c in enumerate(cols)},
                                 "renameByName": {"event": "Event", "reason": "Reason", "perceivedSeverity": "Severity",
                                                  "nf": "Network function", "objectInstance": "Managed object",
                                                  "specificProblem": "Specific problem",
                                                  "probableCause": "Probable cause", "alarmType": "Type",
                                                  "ackState": "Acknowledged", "additionalText": "Additional text",
                                                  "source": "Source", "alarmId": "Alarm ID"}}}],
            overrides=[{"matcher": {"id": "byName", "options": "Severity"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                {"id": "mappings", "value": [{"type": "value", "options": {
                    **{s: {"text": s, "color": c} for s, c in SEV}, "CLEARED": {"text": "CLEARED", "color": "#73BF69"}}}]}]}],
            options={"sortBy": [{"displayName": "Time", "desc": True}]})
    return d


# ---------------------------------------------------------------------------------------------- 03 alarm analysis
def alarm_analysis() -> D:
    d = D("03", "Alarm statistics computed by the connector. Time to clear / acknowledge use alarms whose raise "
          "time the producer gave; the clear time is the producer's, or, for a polled source (alarm list, no "
          "subscription), the read that found the alarm gone (at most one poll interval late). Reconciliation "
          "corrections show alarms changed while notifications were expected but not received.",
          DS_VARS + [SOURCE])
    d.panel("stat", "Mean time to clear (24 h)", [q('sum(increase(smo_alarm_time_to_clear_seconds_sum{source=~"$source"}[24h])) / '
                                                     'sum(increase(smo_alarm_time_to_clear_seconds_count{source=~"$source"}[24h]))')],
            w=6, h=5, unit="s", options={"graphMode": "none", "reduceOptions": {"calcs": ["last"]}},
            field_extra={"noValue": "no clears in 24 h"})
    d.panel("stat", "Mean time to acknowledge (24 h)", [q('sum(increase(smo_alarm_time_to_acknowledge_seconds_sum{source=~"$source"}[24h])) / '
                                                           'sum(increase(smo_alarm_time_to_acknowledge_seconds_count{source=~"$source"}[24h]))')],
            w=6, h=5, unit="s", options={"graphMode": "none", "reduceOptions": {"calcs": ["last"]}},
            field_extra={"noValue": "no acknowledgements in 24 h"},
            description="Alarms acknowledged at the management system (the connector never acknowledges).")
    d.panel("stat", "New alarms (1 h)", [q('round(sum(increase(smo_alarm_events_total{source=~"$source",event="new",reason!="initial_sync"}[1h])))')],
            w=6, h=5, thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 50}, {"color": "red", "value": 200}],
            description="Storm indicator. 50 / 200 per hour are example thresholds.", options={"colorMode": "background"})
    d.panel("stat", "Reconciliation corrections (24 h)", [q('round(sum(increase(smo_alarm_reconcile_corrections_total{source=~"$source"}[24h])))')],
            w=6, h=5, description="Differences between the notified state and the alarm list, counted only while "
            "notifications are received (a polled source has none). Non-zero means notifications were missed or late.")
    d.panel("timeseries", "Time to clear: p50 / p90", [
        q('histogram_quantile(0.5, sum by (le) (rate(smo_alarm_time_to_clear_seconds_bucket{source=~"$source"}[1h])))', "p50"),
        q('histogram_quantile(0.9, sum by (le) (rate(smo_alarm_time_to_clear_seconds_bucket{source=~"$source"}[1h])))', "p90")],
            w=12, h=8, unit="s", description="Over the last hour at each point (clears are few, so a short window "
            "is mostly empty).")
    d.panel("timeseries", "New and cleared alarms per hour", [
        q('sum(increase(smo_alarm_events_total{source=~"$source",event="new",reason!="initial_sync"}[1h]))', "new"),
        q('sum(increase(smo_alarm_events_total{source=~"$source",event="cleared",reason!="initial_sync"}[1h]))', "cleared")],
            w=12, h=8)
    d.panel("logs", "Most frequent problems (raw events)", [lq('{juju_application=~".+"} |= "smo_observability.events" | json '
                                                                '| event="alarm.new" | source=~"$source" '
                                                                '| line_format "{{.nf}}  {{.specificProblem}}  {{.perceivedSeverity}}"')],
            w=24, h=8, ds=LOKI, description="Use Grafana Explore with `sum by (specificProblem) (count_over_time(...))` for recurrence.")
    return d


# ---------------------------------------------------------------------------------------------- 04 performance
def performance() -> D:
    # the network functions as the measurements name them (they may differ from the inventory's DNs)
    pm_nf = var_query("nf", "Network function", 'label_values(smo_pm_measurement{source=~"$source"}, nf)')
    meas = var_query("measurement", "Measurement", 'label_values(smo_pm_measurement{source=~"$source",nf=~"$nf"}, measurement)')
    obj = var_query("object", "Measured object", 'label_values(smo_pm_measurement{source=~"$source",nf=~"$nf",measurement=~"$measurement"}, object)')
    d = D("04", "Measurements exactly as the producer reported them: 3GPP TS 32.435 files (via the TS 28.532 file "
          "data reporting MnS) and VES measurement events. Values are per granularity period (counters are not "
          "cumulative). Names are the producer's measurement names; they are TS 28.552 / O-RAN names only when the "
          "producer used those. Empty results are not shown as zero.",
          DS_VARS + [SOURCE, pm_nf, meas, obj])
    freshness_panel(d, "Newest PM period", "smo_pm_period_end_timestamp_seconds", w=8, extra=',nf=~"$nf"')
    d.panel("stat", "PM series", [inst_series('count(last_over_time(smo_pm_measurement{source=~"$source",nf=~"$nf",measurement=~"$measurement",object=~"$object"}[{PM_LATEST}]))'.replace("{PM_LATEST}", PM_LATEST))],
            w=8, h=4, thresholds=[{"color": "blue", "value": None}], field_extra={"noValue": "0"},
            description="Measurement series in the selection above. All of them together are bounded by max-pm-series.")
    d.panel("stat", "Suspect values", [q('sum(smo_pm_suspect_values{source=~"$source",nf=~"$nf"})')], w=8, h=4,
            thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
            description="Values the producer flagged <suspect>true</suspect> since the connector started.")
    d.panel("timeseries", "Measurement: $measurement", [q('smo_pm_measurement{source=~"$source",nf=~"$nf",measurement=~"$measurement",object=~"$object"}',
                                            "{{nf}} {{object}}")], w=24, h=10,
            # no point markers: Prometheus repeats each sample at every query step for 5 minutes after it (its
            # lookback), so markers showed a cluster of dots per period instead of one value
            field_extra={"custom": {"lineInterpolation": "stepBefore", "spanNulls": PM_SPAN_MS, "showPoints": "never"}},
            description="One step per NF, measured object and period: each value covers the period that ends at its "
            "time (a value that arrived late is shown at its period). Periods are joined; a gap means no value for "
            "more than an hour.")
    pm_sel = 'smo_pm_measurement{source=~"$source",nf=~"$nf",measurement=~"$measurement",object=~"$object"}'
    d.panel("table", "Latest values", [
        inst('last_over_time(' + pm_sel + '[' + PM_LATEST + '])'),
        # a sample's own time is its period end (also when it arrived late); timestamp() inside the subquery reads it,
        # last_over_time() of the plain metric would give the query time instead. Step 1m < 5m lookback: no gaps.
        inst('1000 * last_over_time(timestamp(' + pm_sel + ')[' + PM_LATEST + ':1m])')],
        w=24, h=9, description="The newest value of each measurement and measured object, with the period it belongs "
        "to: Period start is the period end minus the granularity.",
        transformations=[
            {"id": "merge"},
            {"id": "convertFieldType", "options": {"conversions": [
                {"targetField": "granularity_seconds", "destinationType": "number"}], "fields": {}}},
            {"id": "calculateField", "options": {"mode": "binary", "alias": "granularity_ms", "binary": {
                "left": "granularity_seconds", "operator": "*", "right": "1000"}}},
            {"id": "calculateField", "options": {"mode": "binary", "alias": "Period start", "binary": {
                "left": "Value #B", "operator": "-", "right": "granularity_ms"}}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "__name__": True, "job": True, "instance": True, "juju_charm": True,
                                  "juju_model_uuid": True, "juju_unit": True, "juju_application": True,
                                  "juju_model": True, "granularity_ms": True},
                # organize orders and renames by the names before renaming
                "indexByName": {"Period start": 0, "Value #B": 1, "granularity_seconds": 2, "nf": 3,
                                "measurement": 4, "object": 5, "source": 6, "Value #A": 7},
                "renameByName": {"Value #A": "Value", "Value #B": "Period end"}}}],
        overrides=[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "dateTimeAsIso"}]}
                   for n in ("Period start", "Period end")])
    d.panel("table", "Measurements per network function", [
        inst('time() - max by (nf) (smo_pm_period_end_timestamp_seconds{source=~"$source"})'),
        inst('count by (nf) (last_over_time(smo_pm_measurement{source=~"$source"}[' + PM_LATEST + ']))')],
        w=24, h=8, description="Every network function that reports measurements, with the age of its newest "
        "period. A network function that is missing here sends no measurements to the connector: check that a "
        "measurement job on the management system covers it.",
        transformations=[{"id": "merge"}, {"id": "organize", "options": {"excludeByName": {"Time": True},
                          "renameByName": {"nf": "Network function", "Value #A": "Newest period age",
                                           "Value #B": "Series"}}}],
        overrides=[{"matcher": {"id": "byName", "options": "Newest period age"}, "properties": [{"id": "unit", "value": "s"}]}])
    return d


# ---------------------------------------------------------------------------------------------- 06 inventory
def inventory() -> D:
    d = D("06", "Managed elements from TM Forum TMF639 Resource Inventory (LogicalResource with distinguishedName) "
          "and allowlisted 3GPP ProvMnS attributes (TS 28.622 ManagedElement). Read only.",
          DS_VARS + [SOURCE, NF_TYPE])
    d.panel("table", "Operationally disabled network functions", [
        inst('max by (nf, name, nf_type, site) (smo_managed_element_info{source=~"$source",nf_type=~"$nf_type"} '
             'and on (source, nf) (smo_managed_element_operational_state{source=~"$source"} == 0))')],
        w=24, h=5, description="Network functions whose standardized operational state is disabled. Empty: none.",
        field_extra={"noValue": "none disabled"},
        transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True},
                          "renameByName": {"nf": "DN", "name": "Name", "nf_type": "Type", "site": "Site"}}}])
    d.panel("stat", "Managed elements", [q('count(smo_managed_element_info{source=~"$source",nf_type=~"$nf_type"})')], w=8, h=4)
    d.panel("piechart", "By NF type", [inst_series('count by (nf_type) (smo_managed_element_info{source=~"$source",nf_type=~"$nf_type"})', "{{nf_type}}")],
            w=8, h=8, options={"legend": {"displayMode": "table", "placement": "right"}})
    freshness_panel(d, "Inventory age", "smo_inventory_last_sync_timestamp_seconds", w=8)
    d.panel("table", "Managed elements", [
        inst('max by (nf, name, nf_type, vendor, sw_version, site) (smo_managed_element_info{source=~"$source",nf_type=~"$nf_type"})'),
        inst('max by (nf) (smo_managed_element_operational_state{source=~"$source"})')],
        w=24, h=12, transformations=[{"id": "merge"}, {"id": "organize", "options": {
            "excludeByName": {"Time": True, "Value #A": True},
            "renameByName": {"Value #B": "Operational state", "nf": "DN", "name": "Name", "nf_type": "Type",
                             "vendor": "Vendor", "sw_version": "Software", "site": "Site"}}}],
        overrides=[{"matcher": {"id": "byName", "options": "Operational state"}, "properties": [
            {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "ENABLED", "color": "green"},
                                                                       "0": {"text": "DISABLED", "color": "red"}}}]},
            {"id": "custom.cellOptions", "value": {"type": "color-background"}}]}])
    return d


# ---------------------------------------------------------------------------------------------- 08 geography
def geography() -> D:
    d = D("08", "Managed elements on a map, from the WGS 84 point the producer gives in TMF639 `place` (TMF675 "
          "GeographicLocation). Colour: active critical + major alarms on that NF. NFs without coordinates are listed "
          "below the map, not placed anywhere. Needs a base-map tile source reachable from the Grafana server.",
          DS_VARS + [SOURCE])
    geo_tf = [{"id": "joinByField", "options": {"byField": "nf", "mode": "outer"}},
              {"id": "convertFieldType", "options": {"conversions": [
                  {"targetField": "latitude", "destinationType": "number"},
                  {"targetField": "longitude", "destinationType": "number"}], "fields": {}}},
              {"id": "filterByValue", "options": {"type": "include", "match": "all", "filters": [
                  {"fieldName": "latitude", "config": {"id": "isNotNull", "options": {}}}]}},
              {"id": "organize", "options": {"excludeByName": {"Time": True, "Time 1": True, "Time 2": True,
                                                                "Value #A": True},
                                             "renameByName": {"Value #B": "critical+major"}}}]
    d.panel("geomap", "Network functions", [
        inst('max by (nf, name, latitude, longitude) (smo_managed_element_location{source=~"$source"})'),
        # 0 for NFs without critical/major alarms: a marker whose colour value is missing is drawn without a dot
        inst('sum by (nf) (smo_alarms_active_by_nf{source=~"$source",severity=~"CRITICAL|MAJOR"}) '
             'or on(nf) (0 * max by (nf) (smo_managed_element_location{source=~"$source"}))')],
        w=24, h=14, transformations=geo_tf,
        thresholds=[{"color": "green", "value": None}, {"color": "#FF780A", "value": 1}, {"color": "#C4162A", "value": 3}],
        options={"view": {"id": "fit", "lat": 0, "lon": 0, "zoom": 2, "padding": 15, "maxZoom": 12},  # one site: no blurry zoom
                 "controls": {"showZoom": True, "mouseWheelZoom": True},
                 "basemap": {"type": "osm-standard", "name": "OpenStreetMap"},
                 "layers": [{"type": "markers", "name": "NFs", "location": {"mode": "coords", "latitude": "latitude",
                                                                            "longitude": "longitude"},
                             "config": {"showLegend": True, "style": {
                                 "size": {"fixed": 12}, "symbol": {"fixed": "img/icons/marker/circle.svg", "mode": "fixed"},
                                 "opacity": 0.9, "color": {"field": "critical+major", "fixed": "green"},
                                 "text": {"field": "name", "mode": "field"},
                                 "textConfig": {"fontSize": 11, "offsetY": -14}}},
                             "tooltip": True}],
                 "tooltip": {"mode": "details"}},
        description="Marker colour: green none, orange 1-2, red 3 or more critical/major alarms (example thresholds). "
                    "NFs at the same site share one dot; zoom in or hover for each name.")
    d.panel("stat", "NFs with coordinates", [q('count(smo_managed_element_location{source=~"$source"}) or vector(0)')], w=12, h=4)
    d.panel("stat", "NFs without coordinates", [q('count(smo_managed_element_info{source=~"$source"} unless on(nf) '
                                                  'smo_managed_element_location) or vector(0)')], w=12, h=4,
            thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
            description="Not placed on the map: the producer gives no point for them.")
    d.panel("table", "Not on the map", [inst('smo_managed_element_info{source=~"$source"} unless on(nf) smo_managed_element_location')],
            w=24, h=7, transformations=[{"id": "organize", "options": {"excludeByName": {
                "Time": True, "Value": True, "__name__": True, "instance": True, "job": True, "juju_application": True,
                "juju_charm": True, "juju_model": True, "juju_model_uuid": True, "juju_unit": True}}}])
    return d


# ---------------------------------------------------------------------------------------------- 15 intents
def intents() -> D:
    d = D("15", "Intent fulfilment as the producer reports it in 3GPP TS 28.312 IntentReports (read over the "
          "Provisioning MnS for the IntentReport DNs configured in the connector). The connector does not evaluate "
          "intents itself.", DS_VARS + [SOURCE])
    d.panel("stat", "Intents fulfilled", [q('count(smo_intent_fulfilled{source=~"$source"} == 1) or vector(0)')], w=8, h=4,
            thresholds=[{"color": "green", "value": None}])
    d.panel("stat", "Intents not fulfilled", [q('count(smo_intent_fulfilled{source=~"$source"} == 0) or vector(0)')], w=8, h=4,
            thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}])
    d.panel("stat", "Targets not fulfilled", [q('count(smo_intent_target_fulfilled{source=~"$source"} == 0) or vector(0)')], w=8, h=4,
            thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}])
    d.panel("state-timeline", "Intent fulfilment over time", [q('smo_intent_fulfilled{source=~"$source"}', "{{intent}}")], w=24, h=8,
            field_extra={"mappings": [{"type": "value", "options": {"1": {"text": "FULFILLED", "color": "green"},
                                                                     "0": {"text": "NOT_FULFILLED", "color": "red"}}}]})
    d.panel("timeseries", "Target achieved values", [q('smo_intent_target_achieved_value{source=~"$source"}', "{{intent}} {{target}}")],
            w=24, h=8, description="targetAchievedValue in the target's own unit (TS 28.312).")
    return d


# ---------------------------------------------------------------------------------------------- 19 connector health
def health() -> D:
    d = D("19", "The connector's own operation. These metrics describe the connector, not the SMO's internal "
          "health.", DS_VARS + [SOURCE], refresh="30s")
    d.panel("stat", "Connector up", [q('max(up{juju_charm=~"(kaldrivon-)?smo-observability-k8s"}) or max(up{job=~".*smo-observability.*"})')],
            w=4, h=4, thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}],
            options={"colorMode": "background"}, field_extra={"mappings": [{"type": "value", "options": {
                "1": {"text": "UP"}, "0": {"text": "DOWN"}}}]})
    d.panel("stat", "Leader replicas", [q("sum(smo_leader)")], w=4, h=4,
            thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}, {"color": "red", "value": 2}],
            description="Exactly 1 expected. 0: nobody collects. 2+: lease problem.", options={"colorMode": "background"})
    d.panel("stat", "Subscription", [q('max(smo_subscription_active{source=~"$source"})')], w=4, h=4,
            field_extra={"mappings": [{"type": "value", "options": {"1": {"text": "ACTIVE", "color": "green"},
                                                                     "0": {"text": "NONE", "color": "orange"}}}]},
            description="The connector's own Fault MnS subscription (only when subscriptions are enabled).")
    d.panel("stat", "Uptime", [q("max(smo_connector_uptime_seconds)")], w=4, h=4, unit="s")
    d.panel("stat", "Auth failures (1 h)", [q('sum(increase(smo_authentication_failures_total{source=~"$source"}[1h])) or vector(0)')],
            w=4, h=4, thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}], options={"colorMode": "background"})
    d.panel("stat", "Certificate expiry", [q("min(smo_certificate_expiry_timestamp_seconds) - time()")], w=4, h=4, unit="s",
            thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 86400 * 7}, {"color": "green", "value": 86400 * 30}])
    d.panel("timeseries", "Collection duration p95", [
        q('histogram_quantile(0.95, sum by (le, interface) (rate(smo_collection_duration_seconds_bucket{source=~"$source"}[$__rate_interval])))', "{{interface}}")],
            w=12, h=8, unit="s")
    d.panel("timeseries", "Collection failures (per 5 min)", [
        q('sum by (interface, reason) (increase(smo_collection_failures_total{source=~"$source"}[5m]))', "{{interface}} {{reason}}")],
            w=12, h=8, field_extra={"custom": {"drawStyle": "bars"}})
    d.panel("timeseries", "Notifications by result (per 5 min)", [
        q('sum by (interface, result) (increase(smo_notifications_received_total{source=~"$source"}[5m]))', "{{interface}} {{result}}")],
            w=12, h=8, field_extra={"custom": {"drawStyle": "bars"}})
    d.panel("timeseries", "PM series and drops", [q('sum(smo_pm_series{source=~"$source"})', "series"),
                                                   q('sum(smo_pm_series_dropped{source=~"$source"})', "dropped (cumulative)"),
                                                   q('sum(smo_pm_values_unavailable{source=~"$source"})', "empty values (cumulative)")],
            w=12, h=8)
    d.panel("logs", "Connector warnings", [lq('{juju_application=~".+"} |= "smo_observability" | json | level=~"warning|error"')],
            w=24, h=9, ds=LOKI)
    return d


# ---------------------------------------------------------------------------------------------- 20 standards
def standards() -> D:
    d = D("20", "Which standardized interfaces the source offers (capability discovery) and whether the connector "
          "can reach them now. 'Supported' means the interface answered in the standard's shape; it does not mean "
          "certified conformance.", DS_VARS + [SOURCE])
    # Offered: 1 YES, 0 NO, 2 NOT USED (the connector is not set up for it: says nothing about the source)
    d.panel("table", "Interface status", [inst('(max by (interface) (smo_interface_supported{source=~"$source"}) + 2 * '
                                               '(1 - max by (interface) (smo_interface_configured{source=~"$source"}))) '
                                               'or max by (interface) (smo_interface_supported{source=~"$source"})'),
                                          inst('max by (interface) (smo_interface_up{source=~"$source"})'),
                                          inst('time() - max by (interface) (max_over_time(smo_interface_last_success_timestamp_seconds{source=~"$source"}[7d]) ' + RUNNING + ')')],
            w=24, h=9, transformations=[{"id": "merge"}, {"id": "organize", "options": {
                "excludeByName": {"Time": True},
                "renameByName": {"interface": "Interface", "Value #A": "Offered", "Value #B": "Reachable",
                                 "Value #C": "Seconds since last success"}}}],
            overrides=[{"matcher": {"id": "byRegexp", "options": "Offered|Reachable"}, "properties": [
                {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "YES", "color": "green"},
                                                                           "0": {"text": "NO", "color": "red"},
                                                                           "2": {"text": "NOT USED", "color": "#808080"}}},
                                             {"type": "special", "options": {"match": "null", "result": {
                                                 "text": "-", "color": "transparent"}}}]},
                {"id": "custom.cellOptions", "value": {"type": "color-background"}}]},
                {"matcher": {"id": "byName", "options": "Seconds since last success"}, "properties": [{"id": "unit", "value": "s"}]}])
    d.panel("text", "Interface reference", [], w=24, h=9, ds=None, options={"mode": "markdown", "content": (
        "| Interface | Specification | Data |\n|---|---|---|\n"
        "| 3gpp-fault-mns | 3GPP TS 28.532 Fault Supervision MnS | Active alarms, notifications |\n"
        "| 3gpp-prov-mns | 3GPP TS 28.532 Provisioning MnS, TS 28.622 NRM | Allowlisted MO attributes, intent reports |\n"
        "| 3gpp-file-data-reporting-mns | 3GPP TS 28.532 + TS 32.435 XML | PM measurement files |\n"
        "| tmf639-resource-inventory | TM Forum TMF639 v4 | Network function list |\n"
        "| tmf642-alarm-management | TM Forum TMF642 v4 | Active alarms, events (alternative alarm source) |\n"
        "| ves-event-listener | ONAP VES 7.x (open-source specification) | Pushed measurements |\n"
        "| 3gpp-intent-report | 3GPP TS 28.312 | Intent fulfilment |\n"
        "| 3gpp-alarm-list | 3GPP TS 28.111 alarm list over the Provisioning MnS (Rel-18 onwards, O-RAN R1 fault "
        "management) | Active alarms (alternative alarm source) |\n"
        "| sftp-pm-files | 3GPP TS 32.435 files read from an SFTP directory | PM measurement files |\n"
        "| r1-dme | O-RAN R1 data management and exposure (R1AP) | Alarm records and VES events in R1 data |\n"
        "| snmp-fm-notifications | SNMP traps and informs: IETF RFC 3877, or a mapping of the sender's MIB | "
        "Alarms (source <id>-snmp) |\n\n"
        "NOT USED: the connector is not set up for that interface (turned off, or an option such as alarm-list-dn "
        "is not set); it says nothing about the management system. NO: the management system does not offer it, "
        "or it cannot be reached right now (then Reachable is NO too); the connector collects through the others. '-' under Reachable: the connector sends no requests to that interface (not configured, or the "
        "management system sends to the connector, as with VES).")})
    d.panel("timeseries", "Reachability history", [q('smo_interface_up{source=~"$source"}', "{{interface}}")], w=24, h=8,
            field_extra={"min": 0, "max": 1, "custom": {"lineInterpolation": "stepAfter"}})
    return d


# ---------------------------------------------------------------------------------------------- 21 cross-domain
def cross_domain() -> D:
    node = var_query("node", "Kubernetes node", "label_values(node_uname_info, nodename)")
    d = D("21", "Time correlation between telecom indicators (from the connector) and infrastructure metrics that "
          "COS already collects (node-exporter, kube-state-metrics; only when those are related to COS). Lines on the "
          "same time axis show coincidence, NOT proven root cause: no identity mapping between NFs and nodes/pods is "
          "asserted by this dashboard. Provisioned only when the charm option `cross-domain-dashboard` is on.",
          DS_VARS + [SOURCE, NF, node])
    d.panel("timeseries", "Active alarms (telecom)", [q('sum by (severity) (smo_alarms_active_distinct{source=~"$source"}) or sum by (severity) (smo_alarms_active{source=~"$source"})', "{{severity}}")],
            w=12, h=7, overrides=sev_overrides())
    d.panel("timeseries", "Node CPU busy (infrastructure)", [q('1 - avg by (nodename) (rate(node_cpu_seconds_total{mode="idle"}[$__rate_interval]) '
                                                              '* on(instance) group_left(nodename) node_uname_info{nodename=~"$node"})', "{{nodename}}")],
            w=12, h=7, unit="percentunit", description="Requires node-exporter metrics in the same Prometheus.")
    d.panel("timeseries", "Selected measurement (telecom)", [q('smo_pm_measurement{source=~"$source",nf=~"$nf"}', "{{nf}} {{measurement}} {{object}}")],
            w=12, h=7, field_extra={"custom": {"lineInterpolation": "stepBefore", "spanNulls": PM_SPAN_MS}},
            description="Narrow with the NF variable; consider a measurement filter in Explore. Points are at each "
            "period's end.")
    d.panel("timeseries", "Node memory available (infrastructure)", [q('node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes '
                                                                      '* on(instance) group_left(nodename) node_uname_info{nodename=~"$node"}', "{{nodename}}")],
            w=12, h=7, unit="percentunit")
    d.panel("timeseries", "Pod restarts (infrastructure)", [q("sum by (namespace) (increase(kube_pod_container_status_restarts_total[15m]))", "{{namespace}}")],
            w=12, h=7, description="Requires kube-state-metrics.")
    d.panel("timeseries", "Standardized interface reachability", [q('smo_interface_up{source=~"$source"}', "{{interface}}")],
            w=12, h=7, field_extra={"min": 0, "max": 1})
    return d


def main() -> None:
    for fn in (overview, fault, alarm_analysis, performance, inventory, geography, intents, health, standards, cross_domain):
        d = fn()
        name = f"{d.num}-{TITLES[d.num].lower().replace(' ', '-')}.json"
        (OUT / name).write_text(json.dumps(d.dump(), indent=2) + "\n")
        print("wrote", name)


if __name__ == "__main__":
    main()
