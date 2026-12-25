"""Hardening found by a red-team review: each test is an attack that must fail, plus the legitimate use that must
still work."""
import httpx
import pytest
from pydantic import ValidationError

from smo_observability.configuration.settings import FaultConfig, VesConfig
from smo_observability.server.app import build

VES_FAULT = {"event": {"commonEventHeader": {
    "domain": "fault", "eventId": "x1", "eventName": "Fault_x", "priority": "High", "reportingEntityName": "x",
    "sequence": 1, "sourceName": "gNB-7", "startEpochMicrosec": 1, "lastEpochMicrosec": 1, "version": "4.1",
    "vesEventListenerVersion": "7.2.1"},
    "faultFields": {"faultFieldsVersion": "4.0", "alarmCondition": "FAKE", "eventSeverity": "CRITICAL",
                    "specificProblem": "SYNTHETIC injected", "vfStatus": "Active", "eventSourceType": "x"}}}


def test_ves_without_credentials_is_refused_unless_allowed_explicitly():
    with pytest.raises(ValidationError, match="ves.enabled needs"):
        VesConfig(enabled=True)
    assert VesConfig(enabled=True, allow_unauthenticated=True).allow_unauthenticated


def test_callback_base_url_must_be_https():
    with pytest.raises(ValidationError, match="must be https"):
        FaultConfig(subscribe=True, callback_base_url="http://10.0.0.5:8080")
    FaultConfig(subscribe=True, callback_base_url="https://10.0.0.5:30443")


async def _post(app, path, **kw):
    # httpx's ASGI transport presents the client as 127.0.0.1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://c.test") as c:
        return await c.post(path, **kw)


async def test_callbacks_from_outside_the_allowed_sources_are_refused(runtime_factory):
    rt = runtime_factory(server={"callback_allowed_sources": ["10.0.0.0/8"]},
                         fault={"subscribe": True, "callback_base_url": "https://c.test"},
                         ves={"enabled": True, "allow_unauthenticated": True, "accept_fault": True})
    rt.events.emit = (lambda seen: lambda name, **kw: seen.append((name, kw)))(events := [])
    app = build(rt)
    note = {"notificationType": "notifyNewAlarm", "alarmId": "1", "perceivedSeverity": "CRITICAL",
            "objectInstance": "SubNetwork=A,ManagedElement=E", "eventTime": "2026-12-25T10:00:00Z"}
    # even with the right secret, a sender outside the list gets nothing in
    assert (await _post(app, f"/notifications/3gpp/fault/{rt.callback_secret}", json=note)).status_code == 403
    assert (await _post(app, f"/notifications/3gpp/files/{rt.files_secret}", json={})).status_code == 403
    assert (await _post(app, "/eventListener/v7", json=VES_FAULT)).status_code == 403
    assert not rt.alarms.active and not rt.ves_alarms.active
    assert [kw["sender"] for n, kw in events if n == "callback.sender_refused"] == ["127.0.0.1"]   # once
    assert rt.callback_sources == {"127.0.0.1": 3}
    await rt.client.aclose()


async def test_callbacks_from_an_allowed_source_still_work(runtime_factory):
    rt = runtime_factory(server={"callback_allowed_sources": ["127.0.0.1/32"]},
                         fault={"subscribe": True, "callback_base_url": "https://c.test"})
    app = build(rt)
    note = {"notificationType": "notifyNewAlarm", "alarmId": "1", "perceivedSeverity": "CRITICAL",
            "objectInstance": "SubNetwork=A,ManagedElement=E", "eventTime": "2026-12-25T10:00:00Z"}
    assert (await _post(app, f"/notifications/3gpp/fault/{rt.callback_secret}", json=note)).status_code == 204
    assert (await _post(app, "/notifications/3gpp/fault/guessed", json=note)).status_code == 404
    assert list(rt.alarms.active) == ["1"]
    await rt.client.aclose()


async def test_an_oversized_notification_is_refused_counted_and_logged(runtime_factory):
    """Not silent: the size limit shows in the metric (and the SmoNotificationTooLarge alert) and in Loki."""
    from tests.integration.test_runtime_mock_producer import samples
    rt = runtime_factory(server={"max_body_bytes": 10_000},
                         fault={"subscribe": True, "callback_base_url": "https://c.test"})
    rt.events.emit = (lambda seen: lambda name, **kw: seen.append((name, kw)))(events := [])
    app = build(rt)
    big = {"notificationType": "notifyNewAlarm", "alarmId": "1", "additionalText": "x" * 20_000}
    assert (await _post(app, f"/notifications/3gpp/fault/{rt.callback_secret}", json=big)).status_code == 413
    got = {l["result"]: v for l, v in samples(rt, "smo_notifications_received_total") if l["interface"] == rt.fault_if}
    assert got.get("too_large") == 1 and not got.get("invalid")
    assert [kw["limit_bytes"] for n, kw in events if n == "callback.payload_too_large"] == [10_000]
    await rt.client.aclose()


async def test_long_alarm_ids_stay_separate_rows_in_the_alarm_list(runtime_factory):
    """Label values are shortened for Prometheus; two long IDs with the same start must stay two rows, marked."""
    from tests.integration.test_runtime_mock_producer import samples
    rt = runtime_factory(fault={"subscribe": True, "callback_base_url": "https://c.test"})
    app = build(rt)
    for tail in ("A", "B"):
        note = {"notificationType": "notifyNewAlarm", "alarmId": "id-" + "7" * 250 + tail, "perceivedSeverity": "MAJOR",
                "objectInstance": "SubNetwork=A,ManagedElement=E", "eventTime": "2026-12-25T10:00:00Z"}
        assert (await _post(app, f"/notifications/3gpp/fault/{rt.callback_secret}", json=note)).status_code == 204
    ids = [l["alarm_id"] for l, _ in samples(rt, "smo_alarm_active_raised_timestamp_seconds")]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert all(len(i) <= 200 and "[shortened " in i for i in ids)
    await rt.client.aclose()


async def test_an_alarm_from_an_unknown_network_function_reads_the_inventory_early(producer, runtime_factory):
    """A network function integrated after the last inventory read shows up with its first alarm, not after
    inventory-interval; once a minute at most, and not for an NF the inventory knows."""
    producer.add_nf("SubNetwork=Lab,ManagedElement=DU-1", "DU-1", "O-DU")
    rt = runtime_factory()
    await rt.rediscover()
    await rt.sync_inventory()
    known = "SubNetwork=Lab,ManagedElement=DU-1"
    assert known in rt.inventory.elements
    rt._wake_inventory_for(known)
    assert not rt._inventory_now.is_set()
    rt._wake_inventory_for("SubNetwork=NEW,ManagedElement=just-integrated")
    assert rt._inventory_now.is_set()
    rt._inventory_now.clear()
    rt._wake_inventory_for("SubNetwork=NEW,ManagedElement=another-one")       # within the minute: waits
    assert not rt._inventory_now.is_set()
    await rt.client.aclose()


async def test_an_offered_interface_the_connector_does_not_collect_from_recovers_its_reachability(runtime_factory):
    """TMF642 is offered but the Fault MnS is the alarm interface: after one failed probe it showed NO for good
    (nothing collects from it to set it back). The next probe that answers sets it reachable."""
    from tests.integration.test_runtime_mock_producer import samples
    rt = runtime_factory(source={"tmf642_base": "https://smo.test/tmf-api/alarm/v4"})
    rt.m.interface_up.labels("lab", "tmf642-alarm-management").set(0)        # an earlier probe failed
    caps = await rt.rediscover()
    assert caps["tmf642-alarm-management"].status == "supported"
    up = {l["interface"]: v for l, v in samples(rt, "smo_interface_up")}
    assert up["tmf642-alarm-management"] == 1
    await rt.client.aclose()
