"""Where the token goes, where writes may go, and how much of an answer is read."""
import gzip

import httpx
import pytest

from smo_observability.configuration.settings import SourceConfig
from smo_observability.security.http import GuardedClient, WriteRefused, management_addresses


def _client(handler, **kw):
    import os
    os.environ["GUARD_TEST_TOKEN"] = "SECRET-TOKEN"
    src = SourceConfig(id="lab", url="https://smo.example:8770", token_env="GUARD_TEST_TOKEN")
    return GuardedClient(src, [("DELETE", r"/x/subscriptions/\w+")], transport=httpx.MockTransport(handler),
                         addresses=management_addresses(src), **kw)


async def test_token_only_to_the_management_system():
    seen = {}

    def handler(req):
        seen[req.url.netloc.decode()] = req.headers.get("authorization")
        return httpx.Response(200, text="ok")
    c = _client(handler)
    await c.get("https://smo.example:8770/files/a.xml")
    await c.get("https://files.example/a.xml")                      # an allowed file host: no credentials
    await c.get("https://smo.example:9999/a.xml")                   # same name, other port: not the system
    assert seen == {"smo.example:8770": "Bearer SECRET-TOKEN", "files.example": None, "smo.example:9999": None}
    await c.aclose()
    seen.clear()
    c = _client(handler, token_extra_hosts=["files.example"])        # send_token_to_file_hosts
    await c.get("https://files.example/a.xml")
    assert seen == {"files.example": "Bearer SECRET-TOKEN"}
    await c.aclose()


async def test_writes_only_to_the_management_system():
    c = _client(lambda req: httpx.Response(204))
    assert (await c.request("DELETE", "https://smo.example:8770/x/subscriptions/1")).status_code == 204
    with pytest.raises(WriteRefused, match="not the management system"):
        await c.request("DELETE", "https://elsewhere.example/x/subscriptions/1")
    await c.aclose()


async def test_reading_stops_at_the_limit():
    big = b"x" * 5_000_000
    bomb = gzip.compress(b"\0" * 50_000_000)                         # 50 MB that is 49 kB on the wire

    def handler(req):
        if req.url.path == "/bomb":
            return httpx.Response(200, content=bomb, headers={"Content-Encoding": "gzip"})
        return httpx.Response(200, content=big)
    c = _client(handler)
    with pytest.raises(ValueError, match="larger than"):
        await c.get_bounded("https://smo.example:8770/big", 1_000_000)
    with pytest.raises(ValueError, match="larger than"):
        await c.get_bounded("https://smo.example:8770/bomb", 1_000_000)
    r, body = await c.get_bounded("https://smo.example:8770/big", 10_000_000)
    assert r.status_code == 200 and len(body) == 5_000_000
    await c.aclose()
