"""probableCause in any spelling: TS 28.111 Annex B names (THRESHOLD_CROSSED), X.733 camelCase (thresholdCrossed),
British and American spellings, no cause, vendor strings. The names used here are a few of the standard's
enumeration, patched in so the tests do not depend on the generated list."""
import pytest

import smo_observability.models.probable_cause as pc
from smo_observability.models.alarm import from_alarm_record
from smo_observability.reconciliation.alarm_store import fault_key

from test_snmp import free_port, samples

NAMES = ("THRESHOLD_CROSSED", "OUT_OF_MEMORY", "UNAUTHORISED_ACCESS_ATTEMPT", "TIMING_PROBLEM")


@pytest.fixture(autouse=True)
def annex_b(monkeypatch):
    monkeypatch.setattr(pc, "_BY_KEY", {pc._fold(n): n for n in NAMES})


def test_one_cause_in_every_spelling():
    for raw in ("THRESHOLD_CROSSED", "thresholdCrossed", "threshold crossed", " ThresholdCrossed "):
        assert pc.cause_key(raw) == pc.cause_label(raw) == "THRESHOLD_CROSSED"
    assert pc.cause_label("unauthorizedAccessAttempt") == "UNAUTHORISED_ACCESS_ATTEMPT"   # American spelling
    assert pc.cause_label("unauthorisedAccessAttempt") == "UNAUTHORISED_ACCESS_ATTEMPT"


def test_no_cause_is_indeterminate():
    for raw in (None, "", "unspecified", "INDETERMINATE", "indeterminate"):
        assert pc.cause_key(raw) == pc.cause_label(raw) == "INDETERMINATE"


def test_vendor_causes_pass_unchanged():
    assert pc.cause_label("acmeFanTrayDegraded") == "acmeFanTrayDegraded"
    assert pc.cause_label(1027) == "1027" and pc.cause_key(1027) == "1027" != pc.cause_key(1028)
    assert pc.cause_key("acmeFanTrayDegraded") != pc.cause_key("THRESHOLD_CROSSED")      # a real difference stays


def test_one_fault_whatever_the_spelling():
    rec = {"objectInstance": "SubNetwork=1,ManagedElement=a", "alarmType": "QUALITY_OF_SERVICE_ALARM",
           "specificProblem": "SYNTHETIC load", "perceivedSeverity": "MAJOR"}
    a = from_alarm_record("lab", "1", {**rec, "probableCause": "thresholdCrossed"})
    b = from_alarm_record("lab", "2", {**rec, "probableCause": "THRESHOLD_CROSSED"})
    c = from_alarm_record("lab", "3", {**rec, "probableCause": "OUT_OF_MEMORY"})
    assert fault_key(a) == fault_key(b) != fault_key(c)
    # no cause and no problem: too little to tell
    assert fault_key(from_alarm_record("lab", "4", {"objectInstance": "x", "probableCause": "unspecified"})) is None


async def test_fault_mns_and_tmf642_spellings_are_one_alarm_and_one_label(runtime_factory):
    """The same alarm through the Fault MnS (THRESHOLD_CROSSED) and TMF642 (thresholdCrossed): one row with both
    interfaces, the Annex B name as label whichever interface reported last, no disagreement."""
    rt = runtime_factory(snmp={"enabled": True, "port": free_port(), "host": "127.0.0.1",
                               "v2c_community_file": "/tmp/unused"})
    rec = {"perceivedSeverity": "MAJOR", "objectInstance": "SubNetwork=DEMO,MeContext=O-DU",
           "specificProblem": "SYNTHETIC PRB load", "alarmRaisedTime": "2026-12-27T10:00:00Z"}
    rt.alarms.reconcile([from_alarm_record("lab", "77", {**rec, "probableCause": "THRESHOLD_CROSSED"})])
    rt.snmp_alarms.reconcile([from_alarm_record("lab-snmp", "77", {**rec, "probableCause": "thresholdCrossed"})])
    listed = samples(rt, "smo_alarm_active_raised_timestamp_seconds")
    assert len(listed) == 1 and listed[0][0]["sources"] == "lab, lab-snmp"
    assert listed[0][0]["probable_cause"] == "THRESHOLD_CROSSED"
    p = {(l["source"], l["problem"]): v for l, v in samples(rt, "smo_alarm_data_problems")}
    assert p[("lab", "interfaces_disagree")] == 0
    await rt.client.aclose()


async def test_spelling_change_at_an_smo_restart_changes_nothing(runtime_factory):
    """An SMO moves from thresholdCrossed to THRESHOLD_CROSSED while alarms are active: the same alarms, no clear
    and raise, no 'changed' event, the label stays the same."""
    rt = runtime_factory()
    seen = []
    rt.events.emit = lambda name, **kw: seen.append(name)
    rec = {"perceivedSeverity": "MINOR", "objectInstance": "SubNetwork=DEMO,MeContext=O-RU",
           "specificProblem": "SYNTHETIC memory", "alarmRaisedTime": "2026-12-27T10:00:00Z"}
    rt.alarms.reconcile([from_alarm_record("lab", "5", {**rec, "probableCause": "outOfMemory"}),
                         from_alarm_record("lab", "6", {**rec, "probableCause": "unspecified"})])
    before = samples(rt, "smo_alarm_active_raised_timestamp_seconds")
    seen.clear()
    out = rt.alarms.reconcile([from_alarm_record("lab", "5", {**rec, "probableCause": "OUT_OF_MEMORY"}),
                               from_alarm_record("lab", "6", {**rec, "probableCause": "INDETERMINATE"})])
    assert out == {"new": 0, "changed": 0, "cleared": 0} and not [n for n in seen if n.startswith("alarm.")]
    after = samples(rt, "smo_alarm_active_raised_timestamp_seconds")
    assert sorted(l["probable_cause"] for l, _ in before) == sorted(l["probable_cause"] for l, _ in after) \
        == ["INDETERMINATE", "OUT_OF_MEMORY"]
    await rt.client.aclose()


def test_generated_list_is_the_standards_206_names(monkeypatch):
    """The list generated from 3GPP's TS28111_FaultNrm.yaml (Tag_Rel18_SA113): 206 names, no two alike once
    spelling is ignored, and the enumeration's own spelling kept in the label."""
    from smo_observability.models.probable_causes_annex_b import ANNEX_B_NAMES
    monkeypatch.setattr(pc, "_BY_KEY", {pc._fold(n): n for n in ANNEX_B_NAMES})
    assert len(ANNEX_B_NAMES) == 206 and len({pc._fold(n) for n in ANNEX_B_NAMES}) == 206
    assert pc.cause_label("lossOfSignal") == "LOSS_OF_SIGNAL"
    assert pc.cause_label("synchronisationSourceMismatch") == "SYNCHRONIZATION_SOURCE_MISMATCH"   # its spelling
    assert pc.cause_label("unauthorizedAccessAttempt") == "UNAUTHORISED_ACCESS_ATTEMPT"
