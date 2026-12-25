from datetime import datetime, timedelta, timezone

from smo_observability.models.alarm import Alarm, managed_element
from smo_observability.reconciliation.alarm_store import AlarmStore

T0 = datetime(2026, 12, 13, 10, tzinfo=timezone.utc)


def mk(aid, sev="MAJOR", ack="UNACKNOWLEDGED", t=T0):
    return Alarm("lab", aid, "SubNetwork=1,ManagedElement=DU-1,NRCellDU=3", sev, raised=t, changed=t, ack_state=ack)


def store():
    ev = []
    return AlarmStore("lab", lambda k, a, r: ev.append((k, a.alarm_id, r))), ev


def test_initial_sync_then_reconcile_clears_missing():
    s, ev = store()
    s.reconcile([mk("1"), mk("2")])
    assert ev == [("new", "1", "initial_sync"), ("new", "2", "initial_sync")]
    ev.clear()
    s.reconcile([mk("2")])
    assert ev == [("cleared", "1", "reconciled")]
    assert set(s.active) == {"2"}


def test_reconcile_detects_ack_and_severity_change():
    s, ev = store()
    s.reconcile([mk("1")])
    ev.clear()
    s.reconcile([mk("1", ack="ACKNOWLEDGED")])
    s.reconcile([mk("1", sev="CRITICAL", ack="ACKNOWLEDGED")])
    assert ev == [("acknowledged", "1", "reconciled"), ("changed", "1", "reconciled")]


def n(aid, ntype, t, **kw):
    return ntype, {"alarmId": aid, "notificationType": ntype, "eventTime": t.isoformat(), **kw}


def test_duplicate_notification_ignored():
    s, ev = store()
    nt, b = n("9", "notifyNewAlarm", T0, perceivedSeverity="MINOR", objectInstance="ManagedElement=X")
    assert s.notify(nt, b) == "accepted"
    assert s.notify(nt, dict(b)) == "duplicate"
    assert len(ev) == 1 and s.stats["duplicate"] == 1


def test_out_of_order_change_ignored_and_clear_wins():
    s, ev = store()
    s.notify(*n("9", "notifyNewAlarm", T0 + timedelta(minutes=5), perceivedSeverity="MAJOR"))
    assert s.notify(*n("9", "notifyChangedAlarm", T0, perceivedSeverity="MINOR")) == "out_of_order"
    assert s.active["9"].severity == "MAJOR"
    assert s.notify(*n("9", "notifyClearedAlarm", T0 + timedelta(minutes=6))) == "accepted"
    # a late raise older than the clear must not bring it back
    assert s.notify(*n("9", "notifyNewAlarm", T0 + timedelta(minutes=1), perceivedSeverity="MAJOR")) == "out_of_order"
    assert "9" not in s.active
    # a repeated clear is a duplicate
    assert s.notify(*n("9", "notifyClearedAlarm", T0 + timedelta(minutes=7))) == "duplicate"


def test_invalid_notifications():
    s, _ = store()
    assert s.notify("notifyNewAlarm", {}) == "invalid"
    assert s.notify("somethingElse", {"alarmId": "1"}) == "invalid"


def test_list_wins_over_tombstone():
    s, _ = store()
    s.notify(*n("4", "notifyClearedAlarm", T0))
    s.reconcile([mk("4")])          # the producer says it is active: trust it
    assert "4" in s.active


def test_managed_element_label():
    assert managed_element("SubNetwork=1,ManagedElement=A,GNBDUFunction=1") == "SubNetwork=1,ManagedElement=A"
    assert managed_element("OCloud=7") == "OCloud=7"
    assert managed_element("") == "unknown"


def test_raise_carrying_cleared_severity_never_activates():
    # Seen live (MiniSMO e1246f8): clear delivered first, then a notifyNewAlarm whose body already says CLEARED.
    s, ev = store()
    s.reconcile([])
    ev.clear()
    assert s.notify(*n("29", "notifyClearedAlarm", T0 + timedelta(seconds=1), perceivedSeverity="CLEARED")) == "accepted"
    assert s.notify(*n("29", "notifyNewAlarm", T0 + timedelta(seconds=2), perceivedSeverity="CLEARED")) == "out_of_order"
    assert "29" not in s.active and ev == [("cleared", "29", "notification")]
    # without an earlier clear, the CLEARED raise counts as the clear itself
    s.reconcile([mk("30")])
    ev.clear()
    assert s.notify(*n("30", "notifyChangedAlarm", T0 + timedelta(seconds=3), perceivedSeverity="CLEARED")) == "accepted"
    assert "30" not in s.active and ev == [("cleared", "30", "notification")]


def test_change_already_applied_by_list_read_is_late():
    s, ev = store()
    s.reconcile([mk("1", sev="MAJOR")])
    s.reconcile([mk("1", sev="CRITICAL")])          # the list read sees the change first
    ev.clear()
    assert s.notify(*n("1", "notifyChangedAlarm", T0 + timedelta(seconds=5), perceivedSeverity="CRITICAL")) == "late"
    assert ev == []
    assert s.notify(*n("1", "notifyChangedAlarm", T0 + timedelta(seconds=9), perceivedSeverity="MINOR")) == "accepted"
    assert ev == [("changed", "1", "notification")]


def test_ocloud_resources_group_under_their_ocloud():
    from smo_observability.models.alarm import display_name
    assert managed_element("OCloud=DEMO-OCLOUD,Resource=edge-sw-1") == "OCloud=DEMO-OCLOUD"
    assert managed_element("SubNetwork=DEMO,OCloud=EDGE,Resource=r1") == "SubNetwork=DEMO,OCloud=EDGE"
    assert managed_element("SubNetwork=DEMO,MeContext=O-CU-UP,ManagedElement=1,GNBCUUPFunction=1") == \
        "SubNetwork=DEMO,MeContext=O-CU-UP,ManagedElement=1"
    assert display_name("OCloud=DEMO-OCLOUD") == "DEMO-OCLOUD"
    assert display_name("MiniSMO=1") == "MiniSMO=1"
    assert display_name("SubNetwork=DEMO,MeContext=O-DU") == "O-DU"


def test_alarm_data_problems_are_found_not_hidden():
    from smo_observability.models.alarm import from_alarm_record
    from smo_observability.reconciliation.alarm_store import AlarmStore
    st = AlarmStore("s")
    a = {"perceivedSeverity": "MAJOR", "objectInstance": "SubNetwork=1,ManagedElement=A", "probableCause": "p"}
    st.reconcile([from_alarm_record("s", "1", a), from_alarm_record("s", "1", a), from_alarm_record("s", "2", a),
                  from_alarm_record("s", "3", {**a, "objectInstance": "SubNetwork=1,ManagedElement=B"}),
                  from_alarm_record("s", "4", {"perceivedSeverity": "MINOR", "objectInstance": "SubNetwork=1"}),
                  from_alarm_record("s", "5", {"perceivedSeverity": "MINOR", "objectInstance": "SubNetwork=1"})])
    assert st.repeated_ids == {"1": 2}
    assert st.same_fault_groups() == [["1", "2"]]       # 4 and 5 carry no cause or problem: not judged
    assert sorted(st.active) == ["1", "2", "3", "4", "5"]
    st.reconcile([from_alarm_record("s", "1", a)])
    assert st.repeated_ids == {} and st.same_fault_groups() == []


def test_nf_grouping_assumes_no_vendor_class_names():
    assert managed_element("Cloud=EDGE-1,Host=h7,Card=2") == "Cloud=EDGE-1"
    assert managed_element("SubNetwork=A,SubNetwork=B,Site=S1,Rack=3") == "SubNetwork=A,SubNetwork=B,Site=S1"
    assert managed_element("System=1") == "System=1"
    assert managed_element("SubNetwork=A") == "SubNetwork=A"


def test_fault_index_matches_a_full_scan_through_random_changes():
    """The incremental index of faults (same object, type, cause, problem) always equals a scan of all alarms."""
    import random
    from smo_observability.models.alarm import from_alarm_record
    from smo_observability.reconciliation.alarm_store import AlarmStore, fault_key
    rnd = random.Random(7)
    st = AlarmStore("s")
    seen_groups = 0

    def ts(step):                                      # steadily later times: nothing rejected as out of order
        return f"2030-01-01T{step // 3600:02d}:{step // 60 % 60:02d}:{step % 60:02d}Z"

    def scan():
        g = {}
        for a in st.active.values():
            if (k := fault_key(a)) is not None:
                g.setdefault(k, []).append(a.alarm_id)
        return sorted(sorted(v) for v in g.values() if len(v) > 1)

    for step in range(3000):
        aid = str(rnd.randrange(60))
        if rnd.random() < 0.6:
            st.notify("notifyNewAlarm" if aid not in st.active else "notifyChangedAlarm",
                      {"alarmId": aid, "notificationId": step, "eventTime": ts(step),
                       "objectInstance": f"ManagedElement=E{rnd.randrange(3)}", "perceivedSeverity": "MAJOR",
                       "probableCause": rnd.choice(["p1", "p2"]), "specificProblem": rnd.choice(["", "x"])})
        elif rnd.random() < 0.5:
            st.notify("notifyClearedAlarm", {"alarmId": aid, "notificationId": step, "perceivedSeverity": "CLEARED",
                                             "eventTime": ts(step)})
        else:
            keep = [a for a in st.active.values() if rnd.random() < 0.8]
            st.reconcile(keep)
        assert st.same_fault_groups() == scan(), step
        seen_groups += bool(scan())
    assert st.stats["accepted"] > 1000 and seen_groups > 500       # the index was really exercised


def test_long_alarm_texts_are_shortened_not_dropped():
    from smo_observability.models.alarm import SHORTENED, from_alarm_record
    from smo_observability.reconciliation.alarm_store import AlarmStore
    st = AlarmStore("s")
    huge = "A" * 200_000
    st.notify("notifyNewAlarm", {"alarmId": "1", "eventTime": "2030-01-01T00:00:00Z", "perceivedSeverity": "MAJOR",
                                 "objectInstance": "ManagedElement=E", "additionalText": huge, "specificProblem": huge})
    a = st.active["1"]
    assert len(a.additional_text) == 4096 and a.additional_text.endswith(SHORTENED)
    assert len(a.specific_problem) == 4096
    r = from_alarm_record("s", "2", {"perceivedSeverity": "MINOR", "objectInstance": "X=" + huge})
    assert len(r.object_instance) == 2048 and r.alarm_id == "2"
