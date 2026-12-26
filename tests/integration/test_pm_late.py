"""PM that arrives late for an earlier period (a network function that delivers in batches): every value lands at
its own period in Prometheus, nothing is stored or counted twice. Synthetic files and stream units."""
from datetime import datetime, timedelta, timezone

from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families

from smo_observability.adapters.threegpp import streaming as sm

P = datetime(2026, 12, 25, 10, 15, tzinfo=timezone.utc)          # the period both NFs measured (end time)
A = "SubNetwork=T,MeContext=A"
B = "SubNetwork=T,MeContext=B"
OBJ = ",ManagedElement=1,GNBDUFunction=1,NRCellDU=1"


def pm_file(me: str, end: datetime, value: float) -> bytes:
    begin = (end - timedelta(seconds=300)).strftime("%Y-%m-%dT%H:%M:%SZ")
    e = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<measCollecFile xmlns="http://www.3gpp.org/ftp/specs/archive/32_series/32.435#measCollec">
  <fileHeader fileFormatVersion="32.435 V10.0" vendorName="SYNTHETIC"><fileSender localDn="{me}"/>
    <measCollec beginTime="{begin}"/></fileHeader>
  <measData><managedElement localDn="{me}"/>
    <measInfo measInfoId="m"><granPeriod duration="PT300S" endTime="{e}"/><measTypes>RRU.PrbUsedDl</measTypes>
      <measValue measObjLdn="{me}{OBJ}"><measResults>{value}</measResults></measValue></measInfo></measData>
  <fileFooter><measCollec endTime="{e}"/></fileFooter>
</measCollecFile>""".encode()


def drain(rt) -> dict[tuple, list[tuple[float, float]]]:
    """Everything the exporter shows, scrape after scrape, until every series shows its newest value."""
    seen: dict[tuple, list] = {}
    t, step = 0.0, 2.5 * rt.settings.scrape_interval_s
    for _ in range(50):
        for key, v, ts in rt.pm.exposed(t, step):
            if not seen.get(key) or seen[key][-1] != (ts, v):
                seen.setdefault(key, []).append((ts, v))
        t += step
        if not any(rt.pm.queue.values()):
            break
    return seen


def key(me):
    return (me + ",ManagedElement=1", "RRU.PrbUsedDl", "GNBDUFunction=1,NRCellDU=1", 300)


async def test_late_file_for_an_earlier_period_lands_at_that_period(producer, runtime_factory):
    rt = runtime_factory()
    files = [("a-P.xml", pm_file(A, P, 40)), ("a-P5.xml", pm_file(A, P + timedelta(minutes=5), 41)),
             ("a-P10.xml", pm_file(A, P + timedelta(minutes=10), 42)),
             ("b-P-late.xml", pm_file(B, P, 70))]          # B's values for P, 20 minutes after P, own file
    for name, body in files:
        producer.add_file(name, body)
        assert await rt.process_file({"fileLocation": f"https://smo.test/3GPPManagement/files/{name}"})
    # the same file announced again (duplicate by file name): not read twice
    assert not await rt.process_file({"fileLocation": "https://smo.test/3GPPManagement/files/b-P-late.xml"})
    out = drain(rt)
    assert out[key(A)] == [(P.timestamp(), 40), ((P + timedelta(minutes=5)).timestamp(), 41),
                           ((P + timedelta(minutes=10)).timestamp(), 42)]
    assert out[key(B)] == [(P.timestamp(), 70)]                   # at P, not at the time it arrived
    assert rt.pm.repeated == {}


async def test_late_stream_message_for_an_earlier_period_lands_at_that_period(runtime_factory):
    rt = runtime_factory()
    c = sm.Connection("c1", "SubNetwork=T", 10)
    info = [sm.Info(1, A + OBJ, ["RRU.PrbUsedDl"]), sm.Info(2, B + OBJ, ["RRU.PrbUsedDl"])]
    before = P - timedelta(minutes=5)
    rt.pm.add(c.samples(info + [sm.Data(1, before, [39.0]), sm.Data(2, before, [69.0])]), via="stream")
    rt.pm.add(c.samples([sm.Data(1, P, [40.0])]), via="stream")                       # on time: A only
    rt.pm.add(c.samples([sm.Data(1, P + timedelta(minutes=5), [41.0])]), via="stream")
    rt.pm.add(c.samples([sm.Data(2, P, [70.0])]), via="stream")   # later message, original period end P
    out = drain(rt)
    assert [ts for ts, _ in out[key(A)]] == [before.timestamp(), P.timestamp(), (P + timedelta(minutes=5)).timestamp()]
    assert out[key(B)] == [(before.timestamp(), 69.0), (P.timestamp(), 70.0)]
    assert rt.pm.repeated == {}


async def test_file_and_stream_with_the_same_values_are_stored_once(producer, runtime_factory):
    rt = runtime_factory()
    producer.add_file("b.xml", pm_file(B, P, 70))
    assert await rt.process_file({"fileLocation": "https://smo.test/3GPPManagement/files/b.xml"})
    c = sm.Connection("c1", "SubNetwork=T", 10)
    rt.pm.add(c.samples([sm.Info(2, B + OBJ, ["RRU.PrbUsedDl"]), sm.Data(2, P - timedelta(minutes=5), [69.0]),
                         sm.Data(2, P, [70.0])]), via="stream")
    rt.pm.add(c.samples([sm.Data(2, P, [70.0])]), via="stream")     # the producer sends P again on the stream
    out = drain(rt)
    assert [ts for ts, _ in out[key(B)]].count(P.timestamp()) == 1
    assert rt.pm.repeated == {"other_interface": 1, "same_interface": 1}


async def test_the_exporter_writes_the_period_end_as_sample_time(producer, runtime_factory):
    rt = runtime_factory()
    producer.add_file("b.xml", pm_file(B, P, 70))
    await rt.process_file({"fileLocation": "https://smo.test/3GPPManagement/files/b.xml"})
    text = generate_latest(rt.registry).decode()
    got = [(s.value, s.timestamp) for f in text_string_to_metric_families(text) for s in f.samples
           if s.name == "smo_pm_measurement"]
    assert got == [(70.0, P.timestamp())]


def test_the_late_window_follows_the_slowest_delivery_interval(runtime_factory):
    """A daily-reporting NF's value arrives 25 h after its period: kept with a 26 h window, and with a 2 h window
    not exported but counted (Prometheus would refuse it anyway)."""
    from smo_observability.collection.pm_xml import PmSample
    end = datetime.now(timezone.utc) - timedelta(hours=25)
    sample = PmSample(B + ",ManagedElement=1", "m", "RRU.PrbUsedDl", B + OBJ, 1.0, 86400, end, False)
    wide = runtime_factory(pm_late_window_s=26 * 3600)
    assert wide.pm.add([sample], via="file") == 1 and wide.pm.too_late == 0
    narrow = runtime_factory(pm_late_window_s=7200)
    assert narrow.pm.add([sample], via="file") == 0 and narrow.pm.too_late == 1
    assert not any(narrow.pm.queue.values())


async def test_only_the_files_of_the_chosen_jobs_are_read(producer, runtime_factory):
    """pm_files.job_ids: files of other jobs and files without a jobId are counted and skipped, once."""
    rt = runtime_factory(pm_files={"job_ids": ["minismo-default"]})
    for name, job in (("d.xml", "minismo-default"), ("o.xml", "cos-files"), ("m.xml", None)):
        producer.add_file(name, pm_file(B, P, 70))
        info = {"fileLocation": f"https://smo.test/3GPPManagement/files/{name}"}
        if job:
            info["jobId"] = job
        assert await rt.process_file(info) == (job == "minismo-default")
        assert not await rt.process_file(info)                      # never looked at again
    from tests.integration.test_runtime_mock_producer import samples
    files = {l["result"]: v for l, v in samples(rt, "smo_pm_files_total")}
    assert files["parsed"] == 1 and files["other_job"] == 2
    assert rt.pm.repeated == {}


async def test_the_same_value_in_two_jobs_files_is_a_repeat_from_another_source(producer, runtime_factory):
    rt = runtime_factory()
    for name, job in (("a.xml", "minismo-default"), ("b.xml", "cos-files")):
        producer.add_file(name, pm_file(B, P, 70))
        await rt.process_file({"fileLocation": f"https://smo.test/3GPPManagement/files/{name}", "jobId": job})
    assert rt.pm.repeated == {"other_interface": 1}
    assert len(drain(rt)[key(B)]) == 1
