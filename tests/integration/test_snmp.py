"""SNMP fault notifications: mapping rules and real traps over UDP (pysnmp sender on localhost). Synthetic data."""
import asyncio
import socket
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from smo_observability.adapters.snmp.mapping import SNMP_TRAP_OID, date_and_time, interpret
from smo_observability.configuration.settings import SnmpMapping
from conftest import make_settings
from tests.integration.test_runtime_mock_producer import samples

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
ACTIVE, CLEAR = "1.3.6.1.2.1.118.0.2", "1.3.6.1.2.1.118.0.3"
RES, MODEL = "1.3.6.1.2.1.118.1.2.2.1.10", "1.3.6.1.2.1.118.1.2.2.1.13"
ENT = "1.3.6.1.4.1.99999"           # an example enterprise subtree (no real vendor)


def rfc3877(trap, resource="1.3.6.1.2.1.2.2.1.1.7", model="1.3.6.1.2.1.118.1.1.2.1.3.0.1"):
    return [(SNMP_TRAP_OID, trap), (RES + ".1.5", resource), (MODEL + ".1.5", model)]


# ---------------------------------------------------------------- mapping (no network)
def test_rfc3877_raise_and_clear_are_the_same_alarm():
    m = SnmpMapping()
    up = interpret(rfc3877(ACTIVE), m, NOW)
    down = interpret(rfc3877(CLEAR), m, NOW)
    assert up.kind == "raise" and down.kind == "clear"
    assert up.body["alarmId"] == down.body["alarmId"]
    assert up.body["objectInstance"] == "1.3.6.1.2.1.2.2.1.1.7"
    assert up.body["perceivedSeverity"] == "INDETERMINATE"       # RFC 3877 notifications carry no severity


def example_mapping(**over):
    m = {"raise_notifications": [f"{ENT}.2.0.1"], "clear_notifications": [f"{ENT}.2.0.2"],
         "heartbeat_notifications": [f"{ENT}.2.0.9"],
         "fields": {"alarm_id": f"{ENT}.1.1", "managed_object": f"{ENT}.1.2", "severity": f"{ENT}.1.3",
                    "specific_problem": f"{ENT}.1.4", "event_time": f"{ENT}.1.5"}}
    m.update(over)
    return SnmpMapping.model_validate(m)


def test_mapping_with_severity_alarm_id_and_time():
    m = example_mapping()
    t = bytes([0x07, 0xEA, 12, 22, 11, 30, 5, 0, ord("+"), 0, 0])     # 2026-12-22 11:30:05 +00:00
    it = interpret([(SNMP_TRAP_OID, f"{ENT}.2.0.1"), (f"{ENT}.1.1.0", b"A-17"), (f"{ENT}.1.2.0", b"SubNetwork=1,ME=du1"),
                    (f"{ENT}.1.3.0", 4), (f"{ENT}.1.4.0", b"Link down"), (f"{ENT}.1.5.0", t)], m, NOW)
    assert it.kind == "raise"
    assert it.body["alarmId"] == "A-17" and it.body["perceivedSeverity"] == "MAJOR"
    assert it.body["objectInstance"] == "SubNetwork=1,ME=du1" and it.body["specificProblem"] == "Link down"
    assert it.body["eventTime"].startswith("2026-12-22T11:30:05")
    # one notification type for raise and clear: severity cleared (1) makes it a clear
    it = interpret([(SNMP_TRAP_OID, f"{ENT}.2.0.1"), (f"{ENT}.1.1.0", b"A-17"), (f"{ENT}.1.3.0", 1)], m, NOW)
    assert it.kind == "clear"
    assert interpret([(SNMP_TRAP_OID, f"{ENT}.2.0.9")], m, NOW).kind == "heartbeat"
    unmapped = interpret([(SNMP_TRAP_OID, f"{ENT}.2.0.7"), (f"{ENT}.1.9.0", 1)], m, NOW)
    assert unmapped.kind == "unmapped" and unmapped.varbind_oids == [f"{ENT}.1.9.0"]


def test_one_notification_per_severity():
    m = example_mapping(raise_notifications=[], severity_by_notification={f"{ENT}.2.0.3": "critical"},
                        fields={"alarm_id": f"{ENT}.1.1"})
    it = interpret([(SNMP_TRAP_OID, f"{ENT}.2.0.3"), (f"{ENT}.1.1.0", b"X")], m, NOW)
    assert it.kind == "raise" and it.body["perceivedSeverity"] == "CRITICAL"


def test_mapping_is_validated():
    with pytest.raises(ValidationError):
        SnmpMapping.model_validate({"raise_notifications": ["not-an-oid"]})
    with pytest.raises(ValidationError):
        SnmpMapping.model_validate({"raise_notifications": [ACTIVE], "clear_notifications": [ACTIVE]})
    with pytest.raises(ValidationError):
        SnmpMapping.model_validate({"severity_values": {"9": "BAD"}})


def test_date_and_time_without_zone_is_utc():
    assert date_and_time(bytes([0x07, 0xEA, 1, 2, 3, 4, 5, 0])) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert date_and_time(b"short") is None


def test_snmp_alone_needs_no_management_system():
    s = make_settings(source={"id": "ems", "mns_root": None, "tmf639_base": None},
                      snmp={"enabled": True, "v2c_community_file": "/tmp/x"})
    assert s.snmp.enabled and not s.source.has_management_system
    with pytest.raises(ValidationError):
        make_settings(snmp={"enabled": True})                       # no credentials


# ---------------------------------------------------------------- real traps over UDP
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def snmp_files(tmp_path):
    (tmp_path / "community").write_text("lab-community\n")
    (tmp_path / "auth").write_text("auth-pass-phrase-1\n")
    (tmp_path / "priv").write_text("priv-pass-phrase-1\n")
    return tmp_path


async def send(trap, varbinds, port, *, community=None, v3=None, v1=False):
    from pyasn1.type.univ import ObjectIdentifier
    from pysnmp.hlapi.v3arch.asyncio import (CommunityData, ContextData, NotificationType, ObjectIdentity,
                                             ObjectType, SnmpEngine, UdpTransportTarget, UsmUserData,
                                             send_notification)
    from pysnmp.proto.rfc1902 import Integer32, OctetString
    vbs = []
    for oid, v in varbinds:
        val = OctetString(v) if isinstance(v, (str, bytes)) else Integer32(v) if isinstance(v, int) \
            else ObjectIdentifier(v[1])
        vbs.append(ObjectType(ObjectIdentity(oid), val))
    eng = v3[0] if v3 else SnmpEngine()
    auth = v3[1] if v3 else CommunityData(community, mpModel=0 if v1 else 1)
    await send_notification(eng, auth, await UdpTransportTarget.create(("127.0.0.1", port)), ContextData(), "trap",
                            NotificationType(ObjectIdentity(trap)).add_varbinds(*vbs))


async def settle(cond, tries=100):
    for _ in range(tries):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


def active(rt):
    return {l["severity"]: v for l, v in samples(rt, "smo_alarms_active") if l["source"].endswith("-snmp")}


async def test_v2c_traps_raise_and_clear_an_alarm(runtime_factory, snmp_files):
    port = free_port()
    rt = runtime_factory(snmp={"enabled": True, "port": port, "host": "127.0.0.1",
                               "v2c_community_file": str(snmp_files / "community")})
    rt.snmp.start()
    try:
        oid = ("oid", "1.3.6.1.2.1.2.2.1.1.7")
        await send(ACTIVE, [(RES + ".1.5", oid)], port, community="lab-community")
        assert await settle(lambda: len(rt.snmp_alarms.active) == 1)
        assert rt.sink.events("alarm.new")[0]["reason"] == "notification"
        await send(CLEAR, [(RES + ".1.5", oid)], port, community="lab-community")
        assert await settle(lambda: not rt.snmp_alarms.active)
        await send(ACTIVE, [(RES + ".1.5", oid)], port, community="wrong")              # dropped by the engine
        await send(f"{ENT}.2.0.7", [(f"{ENT}.1.9.0", 1)], port, community="lab-community")
        assert await settle(lambda: rt.sink.events("snmp.notification_unmapped"))
        ev = rt.sink.events("snmp.notification_unmapped")[0]
        assert ev["trap_oid"] == f"{ENT}.2.0.7" and ev["varbind_oids"] == [f"{ENT}.1.9.0"]
        res = {l["result"]: v for l, v in samples(rt, "smo_snmp_notifications_total")}
        assert res == {"raised": 1, "cleared": 1, "unmapped": 1}
        assert not rt.snmp_alarms.active
    finally:
        rt.snmp.stop()
        await rt.client.aclose()


async def test_v1_is_refused(runtime_factory, snmp_files):
    port = free_port()
    rt = runtime_factory(snmp={"enabled": True, "port": port, "host": "127.0.0.1",
                               "v2c_community_file": str(snmp_files / "community")})
    rt.snmp.start()
    try:
        await send(ACTIVE, [], port, community="lab-community", v1=True)
        assert await settle(lambda: rt.sink.events("snmp.notification_refused"))
        assert "SNMPv1" in rt.sink.events("snmp.notification_refused")[0]["reason"]
        assert not rt.snmp_alarms.active
    finally:
        rt.snmp.stop()
        await rt.client.aclose()


async def test_v3_authpriv_accepted_and_sources_restricted(runtime_factory, snmp_files):
    from pysnmp.hlapi.v3arch.asyncio import (SnmpEngine, UsmUserData, usmAesCfb128Protocol,
                                             usmHMAC192SHA256AuthProtocol)
    sender = SnmpEngine()
    engine_id = bytes(sender.snmpEngineID).hex()
    user = UsmUserData("fm-nbi", "auth-pass-phrase-1", "priv-pass-phrase-1",
                       authProtocol=usmHMAC192SHA256AuthProtocol, privProtocol=usmAesCfb128Protocol)
    port = free_port()
    v3 = {"name": "fm-nbi", "auth_key_file": str(snmp_files / "auth"), "priv_key_file": str(snmp_files / "priv"),
          "engine_id": engine_id}
    rt = runtime_factory(snmp={"enabled": True, "port": port, "host": "127.0.0.1", "v3_user": v3})
    rt.snmp.start()
    try:
        await send(ACTIVE, [(RES + ".1.5", ("oid", "1.3.6.1.2.1.2.2.1.1.9"))], port, v3=(sender, user))
        assert await settle(lambda: len(rt.snmp_alarms.active) == 1)
        await send(ACTIVE, [], port, community="lab-community")                     # v2c not configured: dropped
        no_priv = UsmUserData("fm-nbi", "auth-pass-phrase-1", authProtocol=usmHMAC192SHA256AuthProtocol)
        await send(ACTIVE, [(RES + ".1.5", ("oid", "1.3.6.1.2.1.2.2.1.1.10"))], port, v3=(sender, no_priv))
        await asyncio.sleep(0.3)
        assert len(rt.snmp_alarms.active) == 1                                       # authNoPriv: no alarm
    finally:
        rt.snmp.stop()
        await rt.client.aclose()
    port = free_port()
    rt = runtime_factory(snmp={"enabled": True, "port": port, "host": "127.0.0.1", "v3_user": v3,
                               "allowed_sources": ["10.0.0.0/8"]})
    rt.snmp.start()
    try:
        await send(ACTIVE, [], port, v3=(sender, user))
        assert await settle(lambda: rt.sink.events("snmp.notification_refused"))
        assert "allowed_sources" in rt.sink.events("snmp.notification_refused")[0]["reason"]
    finally:
        rt.snmp.stop()
        await rt.client.aclose()


async def test_active_snmp_alarms_survive_a_restart(runtime_factory, snmp_files):
    """A trap-only source cannot be read again: the active set is kept in state_dir (restored as initial_sync)."""
    state = snmp_files / "state"
    cfg = {"enabled": True, "port": free_port(), "host": "127.0.0.1",
           "v2c_community_file": str(snmp_files / "community")}
    rt = runtime_factory(snmp=cfg, state_dir=str(state))
    rt.on_snmp("192.0.2.1", rfc3877(ACTIVE))
    assert len(rt.snmp_alarms.active) == 1
    rt.writer.flush()                       # written in the background; a kill right after a trap can lose only it
    assert (state / "snmp-alarms-lab.journal").read_text().count("\n") == 1      # the change, not a full rewrite
    await rt.client.aclose()
    rt2 = runtime_factory(snmp=cfg, state_dir=str(state))
    assert len(rt2.snmp_alarms.active) == 1
    assert rt2.sink.events("alarm.new")[0]["reason"] == "initial_sync"
    rt2.on_snmp("192.0.2.1", rfc3877(CLEAR))
    assert not rt2.snmp_alarms.active
    assert [v for _, v in samples(rt2, "smo_alarm_time_to_clear_seconds_count")] == [1]
    await rt2.client.aclose()


async def test_heartbeat_timeout_marks_the_interface_down(runtime_factory, snmp_files):
    rt = runtime_factory(snmp={"enabled": True, "port": free_port(), "host": "127.0.0.1", "heartbeat_timeout_s": 1,
                               "v2c_community_file": str(snmp_files / "community")})
    rt.on_snmp("192.0.2.1", [(SNMP_TRAP_OID, "1.3.6.1.4.1.99999.2.0.9")])           # anything counts as alive
    assert {l["interface"]: v for l, v in samples(rt, "smo_interface_up")}["snmp-fm-notifications"] == 1
    rt._snmp_last -= 5
    task = asyncio.create_task(rt._snmp_watch())
    assert await settle(lambda: {l["interface"]: v for l, v in samples(rt, "smo_interface_up")}
                        ["snmp-fm-notifications"] == 0)
    rt._stop.set()
    await task
    await rt.client.aclose()


async def test_interfaces_not_set_up_are_marked_not_configured(runtime_factory):
    """Dashboard 20 shows NOT USED from smo_interface_configured 0 (not a red NO about the source)."""
    rt = runtime_factory()
    await rt.rediscover()
    conf = {l["interface"]: v for l, v in samples(rt, "smo_interface_configured")}
    assert conf["snmp-fm-notifications"] == 0 and conf["3gpp-fault-mns"] == 1
    await rt.client.aclose()


async def test_active_alarms_are_listed_one_by_one_and_bounded(runtime_factory, snmp_files):
    """Dashboard 02's Active alarms table: one series per alarm, most severe first, capped."""
    from smo_observability.configuration.settings import SnmpMapping
    rt = runtime_factory(snmp={"enabled": True, "port": free_port(), "host": "127.0.0.1",
                               "v2c_community_file": str(snmp_files / "community")},
                         cardinality={"max_alarm_series": 2})
    rt.settings.snmp.mapping = SnmpMapping.model_validate(
        {"raise_notifications": [f"{ENT}.2.0.1"], "fields": {"alarm_id": f"{ENT}.1.1", "severity": f"{ENT}.1.3",
                                                             "managed_object": f"{ENT}.1.2"}})
    for aid, sev in (("a", 5), ("b", 3), ("c", 4)):
        rt.on_snmp("192.0.2.1", [(SNMP_TRAP_OID, f"{ENT}.2.0.1"), (f"{ENT}.1.1.0", aid.encode()),
                                 (f"{ENT}.1.2.0", b"SubNetwork=1,ManagedElement=x"), (f"{ENT}.1.3.0", sev)])
    listed = samples(rt, "smo_alarm_active_raised_timestamp_seconds")
    assert sorted(l["severity"] for l, _ in listed) == ["CRITICAL", "MAJOR"]          # MINOR left out
    assert listed[0][0]["nf"] == "SubNetwork=1,ManagedElement=x" and listed[0][1] > 0
    assert [v for l, v in samples(rt, "smo_alarm_active_not_listed")] == [1]
    assert listed[0][0]["source"] == "lab" and listed[0][0]["sources"] == "lab-snmp"
    await rt.client.aclose()


async def test_an_alarm_read_through_two_interfaces_is_listed_and_counted_once(runtime_factory):
    """The alarm list and R1 alarm records report the same alarm: one row (both sources), counted once."""
    from smo_observability.models.alarm import from_alarm_record
    rt = runtime_factory(snmp={"enabled": True, "port": free_port(), "host": "127.0.0.1",
                               "v2c_community_file": "/tmp/unused"})
    rec = {"perceivedSeverity": "MAJOR", "objectInstance": "SubNetwork=DEMO,MeContext=O-RU",
           "specificProblem": "SYNTHETIC demo fault", "alarmRaisedTime": "2026-12-22T23:17:46Z"}
    rt.alarms.reconcile([from_alarm_record("lab", "3103", rec)])
    rt.snmp_alarms.reconcile([from_alarm_record("lab-snmp", "3103", rec),
                              from_alarm_record("lab-snmp", "9", {**rec, "perceivedSeverity": "MINOR"})])
    listed = samples(rt, "smo_alarm_active_raised_timestamp_seconds")
    rows = {l["alarm_id"]: l for l, _ in listed}
    assert len(listed) == 2 and rows["3103"]["sources"] == "lab, lab-snmp"
    distinct = {l["severity"]: v for l, v in samples(rt, "smo_alarms_active_distinct")}
    assert distinct["MAJOR"] == 1 and distinct["MINOR"] == 1
    await rt.client.aclose()


async def test_nothing_from_one_interface_is_merged_and_its_faults_are_reported(runtime_factory):
    """Only interfaces are combined. Inside one interface, an alarm ID listed twice, or one fault under two alarm
    IDs, stays visible and is counted as a problem of the management system's data; disagreement between interfaces
    is counted too."""
    from smo_observability.models.alarm import from_alarm_record
    rt = runtime_factory(snmp={"enabled": True, "port": free_port(), "host": "127.0.0.1",
                               "v2c_community_file": "/tmp/unused"})
    seen = []
    rt.events.emit = lambda name, **kw: seen.append((name, kw))
    rec = {"perceivedSeverity": "MAJOR", "objectInstance": "SubNetwork=DEMO,MeContext=O-RU,ManagedElement=1",
           "alarmType": "EQUIPMENT_ALARM", "probableCause": "x", "specificProblem": "SYNTHETIC fan fault"}
    # one answer of one interface: ID 1 twice, and the same fault again as ID 2
    rt.alarms.reconcile([from_alarm_record("lab", "1", rec), from_alarm_record("lab", "1", rec),
                         from_alarm_record("lab", "2", rec)])
    rt._check_alarm_data(rt.alarms)
    listed = samples(rt, "smo_alarm_active_raised_timestamp_seconds")
    assert sorted(l["alarm_id"] for l, _ in listed) == ["1", "2"]          # the same fault twice: both rows kept
    assert {l["severity"]: v for l, v in samples(rt, "smo_alarms_active_distinct")}["MAJOR"] == 2
    p = {(l["source"], l["problem"]): v for l, v in samples(rt, "smo_alarm_data_problems")}
    assert p[("lab", "repeated_alarm_id")] == 1 and p[("lab", "same_fault_several_ids")] == 1
    assert p[("lab", "interfaces_disagree")] == 0
    found = {kw["problem"]: kw["alarm_ids"] for n, kw in seen if n == "source.alarm_data_problem"}
    assert found == {"repeated_alarm_id": "1", "same_fault_several_ids": "1 + 2"}   # text: Loki's json keeps it
    rt._check_alarm_data(rt.alarms)                                        # reported once, not on every read
    assert len([n for n, _ in seen if n == "source.alarm_data_problem"]) == 2
    # a second interface reports alarm 1 with another severity: still one row, the disagreement counted
    rt.snmp_alarms.reconcile([from_alarm_record("lab-snmp", "1", {**rec, "perceivedSeverity": "MINOR"})])
    p = {(l["source"], l["problem"]): v for l, v in samples(rt, "smo_alarm_data_problems")}
    assert p[("lab", "interfaces_disagree")] == 1
    assert len(samples(rt, "smo_alarm_active_raised_timestamp_seconds")) == 2
    await rt.client.aclose()


async def test_nf_name_found_for_an_alarm_dn_that_stops_at_mecontext(runtime_factory):
    """The alarm names SubNetwork=DEMO,MeContext=O-CU-CP,GNBCUCPFunction=1 (no ManagedElement); the inventory lists
    SubNetwork=DEMO,MeContext=O-CU-CP,ManagedElement=1 as DEMO-O-CU-CP. The name is found; a DN is never a name."""
    from smo_observability.models.alarm import from_alarm_record
    from smo_observability.models.state import ManagedElement
    rt = runtime_factory()
    rt.inventory.replace([ManagedElement(dn="SubNetwork=DEMO,MeContext=O-CU-CP,ManagedElement=1", name="DEMO-O-CU-CP"),
                          ManagedElement(dn="SubNetwork=DEMO,MeContext=X,ManagedElement=1", name="SubNetwork=DEMO,MeContext=X")])
    rec = {"perceivedSeverity": "MINOR", "specificProblem": "SYNTHETIC transport degraded"}
    rt.alarms.reconcile([
        from_alarm_record("lab", "1", rec | {"objectInstance": "SubNetwork=DEMO,MeContext=O-CU-CP,GNBCUCPFunction=1"}),
        from_alarm_record("lab", "2", rec | {"objectInstance": "SubNetwork=DEMO,MeContext=X,ManagedElement=1,F=1"})])
    names = {l["alarm_id"]: l["nf_name"] for l, _ in samples(rt, "smo_alarm_active_raised_timestamp_seconds")}
    assert names == {"1": "DEMO-O-CU-CP", "2": "X"}
    rt.inventory.replace([ManagedElement(dn="SubNetwork=DEMO,MeContext=O-DU", name="DEMO-O-DU")])
    rt.alarms.reconcile([from_alarm_record("lab", "3", rec | {
        "objectInstance": "SubNetwork=DEMO,MeContext=O-DU,ManagedElement=1,GNBDUFunction=1,NRCellDU=2"})])
    names = {l["alarm_id"]: l["nf_name"] for l, _ in samples(rt, "smo_alarm_active_raised_timestamp_seconds")}
    assert names["3"] == "DEMO-O-DU"
    await rt.client.aclose()


async def test_a_trap_costs_the_same_with_many_alarms_held(runtime_factory, snmp_files):
    """No alarm is dropped, and a trap's cost does not grow with the alarms held: one journal line, written in the
    background, with a snapshot now and then."""
    import time as _t
    from smo_observability import runtime as rtmod
    state = snmp_files / "state"
    cfg = {"enabled": True, "port": free_port(), "host": "127.0.0.1",
           "v2c_community_file": str(snmp_files / "community")}
    rt = runtime_factory(snmp=cfg, state_dir=str(state))
    from smo_observability.models.alarm import from_alarm_record
    rt.snmp_alarms.reconcile([from_alarm_record(rt.snmp_alarms.source, f"snmp-{i}", {
        "perceivedSeverity": "MAJOR", "objectInstance": f"ManagedElement=E{i}", "specificProblem": "x" * 200})
        for i in range(20000)])
    rt._snmp_snapshot_at = _t.time()                       # no snapshot due during the timing
    t0 = _t.perf_counter()
    for _ in range(50):
        rt.on_snmp("192.0.2.1", rfc3877(ACTIVE))
    per_trap = (_t.perf_counter() - t0) / 50
    assert per_trap < 0.01, per_trap                        # the old full rewrite took seconds at this size
    assert len(rt.snmp_alarms.active) == 20001              # nothing dropped
    rt._snapshot_snmp_alarms()
    rt.writer.flush()
    assert (state / "snmp-alarms-lab.journal").read_text() == ""
    rt2 = runtime_factory(snmp=cfg, state_dir=str(state))
    assert len(rt2.snmp_alarms.active) == 20001
    await rt.client.aclose()
    await rt2.client.aclose()


async def test_journal_after_the_snapshot_is_replayed(runtime_factory, snmp_files):
    """A crash between snapshots: the snapshot plus the journal lines after it restore the active set."""
    state = snmp_files / "state"
    cfg = {"enabled": True, "port": free_port(), "host": "127.0.0.1",
           "v2c_community_file": str(snmp_files / "community")}
    rt = runtime_factory(snmp=cfg, state_dir=str(state))
    rt.on_snmp("192.0.2.1", rfc3877(ACTIVE))
    rt._snapshot_snmp_alarms()
    rt.on_snmp("192.0.2.1", rfc3877(CLEAR))                 # after the snapshot: only in the journal
    rt.writer.flush()
    with (state / "snmp-alarms-lab.journal").open("a") as f:
        f.write('{"op": "raise", "id": "half')               # a line cut short by the crash
    rt2 = runtime_factory(snmp=cfg, state_dir=str(state))
    assert not rt2.snmp_alarms.active                       # the clear in the journal counted
    await rt.client.aclose()
    await rt2.client.aclose()
