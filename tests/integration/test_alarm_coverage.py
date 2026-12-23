"""An alarm held by one interface that holds every alarm but missing from another (R1 alarm records vs the
Fault Supervision MnS or a whole-system alarm list) is reported once it lasts; nothing is added or removed."""
from smo_observability.models.alarm import from_alarm_record
from smo_observability.runtime import COVERAGE_GRACE_S

R1 = {"enabled": True, "api_root": "https://smo.test/r1", "dme_type_ids": ["x:ts28111-alarm-records:1.0.0"]}
REC = {"perceivedSeverity": "MAJOR", "objectInstance": "OCloud=DEMO-OCLOUD,Resource=edge-srv-2",
       "specificProblem": "SYNTHETIC power supply degraded"}


def samples(rt, name):
    from prometheus_client import generate_latest
    out = []
    for fam in rt.registry.collect():
        for s in fam.samples:
            if s.name == name:
                out.append((s.labels, s.value))
    return out


def _clock(rt):
    now = [1000.0]
    rt._mono = lambda: now[0]
    return now


async def test_an_alarm_missing_from_one_full_interface_is_reported_after_the_grace(runtime_factory):
    rt = runtime_factory(r1=R1)
    now = _clock(rt)
    rt._r1_alarm_types.add("x:ts28111-alarm-records:1.0.0")
    rt.alarms.reconcile([from_alarm_record("lab", "1", REC), from_alarm_record("lab", "2", REC | {"specificProblem": "b"})])
    rt.r1_alarms.reconcile([from_alarm_record("lab-r1", "1", REC), from_alarm_record("lab-r1", "3", REC | {"specificProblem": "c"})])
    rt._check_coverage()
    assert rt.missing_on_interface == []                             # could be timing: not yet
    now[0] += COVERAGE_GRACE_S
    rt._check_coverage()
    assert [(k[0], src) for k, src in rt.missing_on_interface] == [("2", "lab-r1"), ("3", "lab")]
    ev = rt.sink.events("source.alarm_data_problem")
    assert {(e["missing_from"], tuple(e["alarm_ids"])) for e in ev} == {("lab-r1", ("2",)), ("lab", ("3",))}
    rt._check_coverage()                                            # reported once
    assert len(rt.sink.events("source.alarm_data_problem")) == 2
    p = {(l["source"], l["problem"]): v for l, v in samples(rt, "smo_alarm_data_problems")}
    assert p[("lab", "missing_on_interface")] == 1 and p[("lab-r1", "missing_on_interface")] == 1
    assert len(samples(rt, "smo_alarm_active_raised_timestamp_seconds")) == 3   # every alarm still listed
    rt.r1_alarms.reconcile([from_alarm_record("lab-r1", "1", REC), from_alarm_record("lab-r1", "2", REC | {"specificProblem": "b"})])
    rt.alarms.reconcile([from_alarm_record("lab", "1", REC), from_alarm_record("lab", "2", REC | {"specificProblem": "b"})])
    rt._check_coverage()
    assert rt.missing_on_interface == []
    await rt.client.aclose()


async def test_a_part_of_the_network_alarm_list_is_not_compared_unless_it_covers_all(runtime_factory):
    for covers, expected in ((False, None), (True, 1)):
        rt = runtime_factory(r1=R1, fault={"interface": "3gpp-alarm-list", "alarm_list_dn": "MiniSMO=1",
                                           "alarm_list_covers_all": covers})
        now = _clock(rt)
        rt._r1_alarm_types.add("x:ts28111-alarm-records:1.0.0")
        rt.alarms.reconcile([])
        rt.r1_alarms.reconcile([from_alarm_record("lab-r1", "1", REC)])
        rt._check_coverage()
        now[0] += COVERAGE_GRACE_S
        rt._check_coverage()
        p = {(l["source"], l["problem"]): v for l, v in samples(rt, "smo_alarm_data_problems")}
        assert p.get(("lab", "missing_on_interface")) == expected
        await rt.client.aclose()
