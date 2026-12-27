"""source.mns_roots: a 3GPP service at its own address, against MOCK producers (not live interoperability tests)."""
import os

import httpx
import pytest

from mock_producer import MockProducer
from smo_observability.configuration.settings import Settings
from smo_observability.discovery.resolve import resolve
from smo_observability.security.http import management_addresses


class ByHost(httpx.AsyncBaseTransport):
    """One mock producer per host name: a system whose services answer at different addresses."""

    def __init__(self, hosts: dict):
        self.t = {h: httpx.ASGITransport(app=p.app()) for h, p in hosts.items()}

    async def handle_async_request(self, request):
        t = self.t.get(request.url.host)
        if t is None:
            raise httpx.ConnectError("no such host")
        return await t.handle_async_request(request)


def settings(source: dict, **fault) -> Settings:
    os.environ["SMO_TEST_TOKEN"] = "test-token"
    return Settings.model_validate({"source": {"id": "lab", "token_env": "SMO_TEST_TOKEN", **source}, "fault": fault})


def test_own_root_for_one_service_others_below_mns_root():
    s = settings({"url": "https://smo.test", "mns_roots": {"fault": "https://fm.test:9443/3GPPManagement"}})
    assert s.source.mns_base("fault") == "https://fm.test:9443/3GPPManagement/FaultSupervisionMnS/v1800"
    assert s.source.mns_base("provisioning") == "https://smo.test/3GPPManagement/ProvMnS/v1800"
    assert s.source.mns_base("file_data_reporting") == "https://smo.test/3GPPManagement/fileDataReportingMnS/v1800"


def test_service_roots_alone_are_enough():
    s = settings({"mns_roots": {"fault": "https://fm.test/3GPPManagement",
                                "file_data_reporting": "https://pm.test/3GPPManagement"}})
    assert s.source.has_management_system and s.source.mns_root is None
    assert s.fault_interface() == "3gpp-fault-mns"
    assert s.source.mns_root_for("provisioning") is None


def test_service_root_must_be_https():
    with pytest.raises(ValueError):
        settings({"url": "https://smo.test", "mns_roots": {"file_data_reporting": "http://pm.test/3GPPManagement"}})


def test_credentials_go_to_every_configured_address():
    s = settings({"url": "https://smo.test", "mns_roots": {"file_data_reporting": "https://pm.test:8443/x"}})
    assert {("smo.test", 443), ("pm.test", 8443)} <= management_addresses(s.source)


async def test_fault_mns_elsewhere_on_a_tm_forum_system():
    s = settings({"url": "https://smo.test", "mns_roots": {"fault": "https://fm.test/3GPPManagement"}})
    r = await resolve(s, ByHost({"smo.test": MockProducer(offer=("tmf639", "tmf642")),
                                 "fm.test": MockProducer(offer=("3gpp",))}))
    # the fault MnS answers at its own address; the 3GPP services under the system's address do not exist
    assert r.fault_interface == "3gpp-fault-mns" and r.complete
    assert "mns_root" in r.dropped and r.settings.source.mns_root is None
    assert r.settings.source.mns_base("fault").startswith("https://fm.test/")


async def test_mns_root_kept_when_its_own_services_answer():
    s = settings({"url": "https://smo.test", "mns_roots": {"fault": "https://fm.test/3GPPManagement"}})
    r = await resolve(s, ByHost({"smo.test": MockProducer(), "fm.test": MockProducer(offer=("3gpp",))}))
    assert "mns_root" not in r.dropped and r.fault_interface == "3gpp-fault-mns"
