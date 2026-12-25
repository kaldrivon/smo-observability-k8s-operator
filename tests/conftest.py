import io
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from mock_producer import MockProducer  # noqa: E402

from smo_observability.configuration.settings import Settings  # noqa: E402
from smo_observability.events.sink import EventSink  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def make_settings(**over) -> Settings:
    os.environ["SMO_TEST_TOKEN"] = "test-token"
    base = {"pm_late_window_s": 0,           # fixtures carry fixed past dates; the window has its own tests
            "source": {"id": "lab", "mns_root": "https://smo.test/3GPPManagement",
                       "tmf639_base": "https://smo.test/tmf-api/resourceInventoryManagement/v4",
                       "token_env": "SMO_TEST_TOKEN"}}
    for k, v in over.items():
        base[k] = {**base.get(k, {}), **v} if isinstance(v, dict) else v
    return Settings.model_validate(base)


class Capture(EventSink):
    def __init__(self):
        self.buf = io.StringIO()
        super().__init__(stream=self.buf)

    def events(self, name=None):
        out = [json.loads(line) for line in self.buf.getvalue().splitlines()]
        return [e for e in out if name is None or e["event"] == name]


@pytest.fixture
def producer():
    return MockProducer()


@pytest.fixture
def runtime_factory(producer):
    made = []

    def _make(**over):
        from smo_observability.runtime import Runtime
        s = make_settings(**over)
        sink = Capture()
        rt = Runtime(s, transport=httpx.ASGITransport(app=producer.app()), events=sink)
        rt.sink = sink
        made.append(rt)
        return rt
    yield _make
