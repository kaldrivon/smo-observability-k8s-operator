import httpx
import pytest
from pydantic import ValidationError

from smo_observability.adapters.threegpp.fault import FaultMnS
from smo_observability.security import redact
from smo_observability.security.http import GuardedClient, WriteRefused
from conftest import make_settings


def ok_transport():
    return httpx.MockTransport(lambda req: httpx.Response(200, json={}))


async def test_guard_refuses_patch_put_and_unregistered_post():
    s = make_settings(fault={"subscribe": True, "callback_base_url": "https://conn.test"})
    c = GuardedClient(s.source, FaultMnS.write_patterns(s), transport=ok_transport())
    base = "https://smo.test/3GPPManagement/FaultSupervisionMnS/v1800"
    for m, u in (("PATCH", f"{base}/alarms/1"), ("PUT", f"{base}/subscriptions/1"),
                 ("POST", f"{base}/alarms/1/comments"), ("DELETE", f"{base}/alarms/1"),
                 ("POST", "https://smo.test/3GPPManagement/ProvMnS/v1800/ManagedElement=1")):
        with pytest.raises(WriteRefused):
            await c.request(m, u)
    assert (await c.request("POST", f"{base}/subscriptions")).status_code == 200
    assert (await c.request("DELETE", f"{base}/subscriptions/42")).status_code == 200
    await c.aclose()


async def test_no_writes_at_all_without_subscription():
    s = make_settings()
    c = GuardedClient(s.source, FaultMnS.write_patterns(s), transport=ok_transport())
    with pytest.raises(WriteRefused):
        await c.request("POST", "https://smo.test/3GPPManagement/FaultSupervisionMnS/v1800/subscriptions")
    await c.aclose()


async def test_bearer_token_sent():
    seen = {}

    def h(req):
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json={})
    s = make_settings()
    c = GuardedClient(s.source, transport=httpx.MockTransport(h))
    await c.get("https://smo.test/x")
    assert seen["auth"] == "Bearer test-token"
    await c.aclose()


def test_settings_refuse_plain_http_and_incomplete_subscription():
    with pytest.raises(ValidationError):
        make_settings(source={"mns_root": "http://smo.test/3GPPManagement"})
    with pytest.raises(ValidationError):
        make_settings(fault={"subscribe": True})
    with pytest.raises(ValidationError):
        make_settings(source={"client_cert_file": "/x.pem"})
    with pytest.raises(ValidationError):
        make_settings(unknown_key=1)


def test_redaction():
    v = redact.value({"token": "abc", "token_file": "/run/t", "nested": {"password": "p", "ok": "Bearer abcdef123456"}})
    assert v == {"token": "***", "token_file": "/run/t", "nested": {"password": "***", "ok": "Bearer ***"}}
    assert "PRIVATE" not in redact.text("-----BEGIN PRIVATE KEY-----\nAAA\n-----END PRIVATE KEY-----")


def test_vendor_paths_configurable():
    s = make_settings(source={"paths": {"fault": "fmMnS", "fault_version": "v1"}})
    assert s.source.mns_base("fault") == "https://smo.test/3GPPManagement/fmMnS/v1"
    assert s.source.mns_base("provisioning") == "https://smo.test/3GPPManagement/ProvMnS/v1800"


def test_fetch_certificate_offers_the_ca_the_server_sends(tmp_path):
    """The CA in the server's chain is what gets offered for trust, also on Python 3.10-3.12 (the image ran 3.12 until 0.2.3),
    where only the internal SSL object can return the chain. Lab finding 2026-12-16 (integration tests on the rock)."""
    import shutil
    import socket
    import ssl
    import subprocess
    import threading

    import pytest

    from smo_observability.security.fetchcert import fetch

    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")

    def run(*args):
        subprocess.run(["openssl", *args], cwd=tmp_path, check=True, capture_output=True)

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=Test CA",
        "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", "ca.key", "-out", "ca.pem")
    run("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=server", "-keyout", "s.key", "-out", "s.csr")
    (tmp_path / "ext.cnf").write_text("subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\n")
    run("x509", "-req", "-in", "s.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "1",
        "-extfile", "ext.cnf", "-out", "s.pem")
    (tmp_path / "chain.pem").write_text((tmp_path / "s.pem").read_text() + (tmp_path / "ca.pem").read_text())

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "chain.pem", tmp_path / "s.key")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        try:
            with ctx.wrap_socket(conn, server_side=True):
                pass
        except (ssl.SSLError, OSError):
            pass

    threading.Thread(target=serve, daemon=True).start()
    out = fetch(f"https://127.0.0.1:{srv.getsockname()[1]}")
    srv.close()
    ca_der = ssl.PEM_cert_to_DER_cert((tmp_path / "ca.pem").read_text())
    import hashlib
    want = ":".join(f"{b:02X}" for b in hashlib.sha256(ca_der).digest())
    assert out["to_trust"]["kind"].startswith("CA certificate sent by the server")
    assert out["to_trust"]["sha256_fingerprint"] == want
