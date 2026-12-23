"""Resilience behaviour against the MOCK producer (not live)."""
import asyncio

import httpx

from smo_observability.coordination.lease import LeaseElector
from smo_observability.runtime import Runtime
from conftest import Capture, make_settings
from tests.integration.test_runtime_mock_producer import samples

DU = "ManagedElement=DU-1"


async def test_missed_clear_recovered_by_reconcile(producer, runtime_factory):
    aid = producer.raise_alarm(DU)
    rt = runtime_factory(fault={"subscribe": True, "callback_base_url": "https://connector.test"})
    await rt.sync_alarms()
    producer.clear_alarm(aid)              # the clear notification never arrives
    await rt.sync_alarms()
    assert rt.alarms.active == {}
    assert rt.sink.events("alarm.cleared")[0]["reason"] == "reconciled"
    assert samples(rt, "smo_alarm_reconcile_corrections_total")      # a correction: notifications were expected
    await rt.client.aclose()


async def test_polled_source_changes_are_not_corrections_and_give_time_to_clear(producer, runtime_factory):
    """Without notifications every change comes from the list read: reason polled, counted for time to clear."""
    aid = producer.raise_alarm(DU)
    rt = runtime_factory()                 # no subscription: polled
    await rt.sync_alarms()
    producer.raise_alarm(DU, "MAJOR")
    producer.clear_alarm(aid)
    await rt.sync_alarms()
    assert rt.sink.events("alarm.cleared")[0]["reason"] == "polled"
    assert rt.sink.events("alarm.new")[-1]["reason"] == "polled"
    assert not [v for _, v in samples(rt, "smo_alarm_reconcile_corrections_total") if v]
    ttc = [v for l, v in samples(rt, "smo_alarm_time_to_clear_seconds_count")]
    assert ttc and ttc[0] == 1
    await rt.client.aclose()


async def test_connector_restart_rebuilds_state(producer, runtime_factory):
    producer.raise_alarm(DU, "CRITICAL")
    rt1 = runtime_factory()
    await rt1.sync_alarms()
    await rt1.client.aclose()
    rt2 = runtime_factory()                # new process: empty state
    await rt2.sync_alarms()
    assert len(rt2.alarms.active) == 1
    assert rt2.sink.events("alarm.new")[0]["reason"] == "initial_sync"   # not counted as a new alarm
    await rt2.client.aclose()


async def test_producer_errors_back_off_then_recover(producer, runtime_factory):
    producer.raise_alarm(DU)
    rt = runtime_factory(fault={"poll_interval_s": 10})
    rt.capabilities = {}
    producer.fail_next = 2
    task = asyncio.create_task(rt._loop("fault", "3gpp-fault-mns", 0.05, rt.sync_alarms))
    for _ in range(200):
        await asyncio.sleep(0.02)
        if rt.alarms.active:
            break
    rt._stop.set()
    await task
    assert rt.alarms.active, "recovered after transient 500s"
    assert rt.sink.events("collection.failed")
    await rt.client.aclose()


async def test_producer_unreachable_keeps_running():
    def boom(req):
        raise httpx.ConnectError("refused", request=req)
    rt = Runtime(make_settings(), transport=httpx.MockTransport(boom), events=Capture())
    caps = await rt.rediscover()
    assert caps["3gpp-fault-mns"].status == "unreachable"
    await rt.client.aclose()


class FakeK8s:
    """Minimal coordination.k8s.io Lease API with resourceVersion conflicts."""

    def __init__(self):
        self.lease = None
        self.rv = 0
        self.labels: dict[str, str] = {}

    def handler(self, req: httpx.Request):
        import json
        if "/pods/" in req.url.path:                       # pod label patches
            pod = req.url.path.rsplit("/", 1)[1]
            self.labels[pod] = json.loads(req.content)["metadata"]["labels"]["smo-observability/role"]
            return httpx.Response(200, json={})
        if req.method == "GET":
            return httpx.Response(404) if self.lease is None else httpx.Response(200, json=self.lease)
        body = json.loads(req.content)
        if req.method == "POST":
            if self.lease is not None:
                return httpx.Response(409)
        if req.method == "PUT" and body["metadata"].get("resourceVersion") != str(self.rv):
            return httpx.Response(409)
        self.rv += 1
        body["metadata"]["resourceVersion"] = str(self.rv)
        self.lease = body
        return httpx.Response(200 if req.method == "PUT" else 201, json=body)


async def test_lease_single_leader_and_takeover():
    k = FakeK8s()
    mk = lambda i: LeaseElector("smo", "ns", 2, identity=i,
                                client=httpx.AsyncClient(transport=httpx.MockTransport(k.handler)), api="https://k8s")
    a, b = mk("a"), mk("b")
    assert await a.try_acquire() is True
    assert await b.try_acquire() is False            # a holds a live lease
    assert await a.try_acquire() is True             # renew
    k.lease["spec"]["renewTime"] = "2000-01-01T00:00:00.000000Z"   # a stopped renewing
    assert await b.try_acquire() is True
    assert k.lease["spec"]["holderIdentity"] == "b" and k.lease["spec"]["leaseTransitions"] == 1
    # stale resourceVersion: a's write after b took over is refused
    stale = dict(k.lease)
    stale["metadata"] = {**k.lease["metadata"], "resourceVersion": "0"}
    r = await a._http().put(a.url, json=stale)
    assert r.status_code == 409


async def test_runtime_leadership_switch(producer, runtime_factory):
    producer.raise_alarm(DU)
    rt = runtime_factory(coordination={"mode": "kubernetes-lease"})
    rt.set_leader(True)
    await rt.sync_alarms()
    assert rt.alarms.active
    rt.set_leader(False)
    assert rt.sink.events("leadership.changed")[-1]["leader"] is False
    await rt.client.aclose()


async def test_orphan_subscription_deleted_after_crash(tmp_path, producer, runtime_factory):
    over = {"fault": {"subscribe": True, "callback_base_url": "https://c.test"}, "state_dir": str(tmp_path)}
    rt1 = runtime_factory(**over)
    url = await rt1.fault.subscribe(rt1.callback_secret)
    rt1._remember_subscription(url)
    await rt1.client.aclose()                 # crash: no unsubscribe
    assert len(producer.subscriptions) == 1
    rt2 = runtime_factory(**over)
    assert await rt2.cleanup_orphan_subscription() == url
    assert producer.subscriptions == {}
    assert not list(tmp_path.iterdir())
    await rt2.client.aclose()


async def test_pods_labelled_leader_and_standby_from_the_first_round(monkeypatch):
    """Lab finding 2026-12-16: a replica that starts as standby never got its `standby` label."""
    import asyncio
    k = FakeK8s()
    elect = {}
    for pod in ("app-0", "app-1"):
        monkeypatch.setenv("POD_NAME", pod)
        e = LeaseElector("smo", "ns", 2, identity=pod,
                         client=httpx.AsyncClient(transport=httpx.MockTransport(k.handler)), api="https://k8s")
        e._set(await e.try_acquire())
        await e._label_task
        elect[pod] = e
    assert k.labels == {"app-0": "leader", "app-1": "standby"}
    k.labels.clear()
    elect["app-1"]._set(False)                          # same role again: nothing to patch
    assert elect["app-1"]._label_task.done() and k.labels == {}
    monkeypatch.setenv("POD_NAME", "app-1")
    elect["app-1"]._set(True)                           # takeover
    await elect["app-1"]._label_task
    assert k.labels == {"app-1": "leader"}


async def test_a_tls_error_is_checked_again_within_a_minute(runtime_factory, monkeypatch):
    """A server restarting mid-handshake gives a TLS error; discovery runs again soon (as for 5xx or unreachable),
    not an hour later, so an interface the connector does not poll does not keep the charm Blocked."""
    import asyncio
    from smo_observability import runtime as rtmod
    from smo_observability.discovery.capabilities import Capability
    rt = runtime_factory()
    rt.leader = True
    waits = []

    async def rediscover():
        rt.capabilities = {"tmf642-alarm-management": Capability("tmf642-alarm-management", "TMF642", None,
                                                                  "tls_error" if not waits else "supported")}
        return rt.capabilities
    rt.rediscover = rediscover
    real_wait_for = asyncio.wait_for

    async def wait_for(aw, timeout):
        waits.append(timeout)
        if len(waits) == 2:
            rt._stop.set()
        aw.close()
        raise asyncio.TimeoutError
    monkeypatch.setattr(rtmod.asyncio, "wait_for", wait_for)
    await rt._housekeeping()
    monkeypatch.setattr(rtmod.asyncio, "wait_for", real_wait_for)
    assert waits == [rtmod.RETRY_DISCOVER_S, rtmod.REDISCOVER_S]
    await rt.client.aclose()
