"""Command line: `smo-observability run|check|discover --config <file>`."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from contextlib import suppress

from . import __version__
from .configuration.settings import load


class _JsonLog(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        from .security import redact
        return json.dumps({"ts": self.formatTime(r, "%Y-%m-%dT%H:%M:%S%z"), "level": r.levelname.lower(),
                           "logger": r.name, "message": redact.text(r.getMessage())})


def _logging(level: str) -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(_JsonLog())
    logging.basicConfig(level=level, handlers=[h], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("asyncssh").setLevel(logging.WARNING)      # per-connection INFO lines every SFTP read


async def _run(path: str) -> int:
    import uvicorn

    from .runtime import Runtime
    from .server.app import build

    from .discovery.resolve import resolve

    s = load(path)
    _logging(s.log_level)
    res = await resolve(s)
    s = res.settings
    rt = Runtime(s)
    if s.source.derived or res.dropped:
        rt.events.emit("source.resolved", source=s.source.id, **res.as_dict())
    elector = None
    if s.coordination.mode == "kubernetes-lease":
        from .coordination.lease import LeaseElector
        elector = LeaseElector(s.coordination.lease_name, s.coordination.namespace, s.coordination.lease_duration_s,
                               on_change=rt.set_leader)
    tls = bool(s.server.tls_cert_file)
    servers = [uvicorn.Server(uvicorn.Config(build(rt, metrics_routes=True, callback_routes=not tls),
                                             host=s.server.host, port=s.server.port, log_level="warning",
                                             access_log=False, lifespan="off", **NO_WS_PING))]
    if tls:
        servers.append(uvicorn.Server(uvicorn.Config(build(rt, metrics_routes=False, callback_routes=True),
                                                     host=s.server.host, port=s.server.tls_port, log_level="warning",
                                                     access_log=False, lifespan="off", **NO_WS_PING,
                                                     ssl_certfile=str(s.server.tls_cert_file),
                                                     ssl_keyfile=str(s.server.tls_key_file))))
    else:
        rt.events.emit("server.no_tls", level="warning",
                       detail="notification callbacks are served over plain HTTP; configure server.tls_cert_file")
    for sv in servers:
        sv.install_signal_handlers = lambda: None
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    # HTTP first: the health check must answer while discovery waits on a slow or silent management system.
    tasks = [asyncio.create_task(sv.serve(), name=f"http-{i}") for i, sv in enumerate(servers)]
    await rt.start()
    if elector:
        tasks.append(asyncio.create_task(elector.run(), name="lease"))
    await stop.wait()
    if elector:
        await elector.release()
    await rt.stop()                     # deletes the connector's own subscription
    for sv in servers:
        sv.should_exit = True
    for t in tasks:
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(t, timeout=10)
    return 0


async def _check(path: str, discover_only: bool) -> int:
    from .runtime import Runtime

    from .discovery.resolve import resolve

    s = load(path)
    _logging("WARNING")
    res = await resolve(s)
    s = res.settings
    rt = Runtime(s, events=_NullSink())
    try:
        caps = await rt.rediscover()
        out = {"version": __version__, "source": s.source.id, "alarm_interface": res.fault_interface,
               "not_offered_dropped": res.dropped,
               "interfaces": {k: {"status": c.status, "standard": c.standard, "detail": c.detail} for k, c in caps.items()}}
        if not discover_only:
            if rt.fault and rt.supported(rt.fault_if):
                out["active_alarms"] = len(await rt.fault.alarms())
            if s.inventory.enabled:
                out["managed_elements"] = await rt.sync_inventory()
                out["prov_mns"] = rt.capabilities.get("3gpp-prov-mns").status
        print(json.dumps(out, indent=2))
        bad = [c for c in caps.values() if c.status in ("unauthorized", "unreachable", "tls_error", "error", "invalid")]
        return 1 if bad else 0
    finally:
        await rt.client.aclose()


class _NullSink:
    emitted = 0

    def emit(self, *a, **k):
        return {}


def _stream_target(path: str) -> int:
    """The value for reportingCtrl.streamTarget, plus an example job body. Creating the job is the operator's
    action on the producer; the connector never does it."""
    s = load(path)
    if not s.streaming.enabled:
        print(json.dumps({"error": "streaming.enabled is false"}))
        return 1
    from .runtime import Runtime
    try:
        target = Runtime(s).stream_target()
    except ValueError as e:                             # e.g. the stream secret file is missing
        print(json.dumps({"error": str(e)}))
        return 1
    print(json.dumps({"streamTarget": target, "examplePerfMetricJob": {"attributes": {
        "administrativeState": "UNLOCKED", "jobId": "cos-stream", "performanceMetrics": ["*"],
        "granularityPeriod": 300, "reportingCtrl": {"streamTarget": target}}}}, indent=2))
    return 0


# No server-initiated WebSocket pings on the streaming endpoint: a producer that only sends (TS 28.532 streaming)
# may never read the socket and so never answer a ping (RFC 6455 says it must); uvicorn would then close a working
# stream after 40 s (seen live with MiniSMO 0.7.2). A dead connection is still noticed by TCP and by the producer's
# next connection request.
NO_WS_PING = {"ws_ping_interval": None, "ws_ping_timeout": None}


def _draft_mapping(paths: list[str]) -> int:
    from pathlib import Path

    from .adapters.snmp.mib import draft_yaml
    texts = []
    for p in paths:
        for f in (sorted(x for x in Path(p).rglob("*") if x.is_file()) if Path(p).is_dir() else [Path(p)]):
            texts.append(f.read_text(encoding="utf-8", errors="replace"))
    print(draft_yaml(texts))
    return 0


def cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="smo-observability", description="Kaldrivon SMO Observability Connector")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, hlp in (("run", "run the connector"), ("check", "validate configuration and test connectivity"),
                      ("discover", "probe which standardized interfaces the source offers"),
                      ("validate", "validate the configuration file only"),
                      ("stream-target", "print the streamTarget for a PerfMetricJob that streams PM to this connector")):
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("--config", "-c", required=True)
    fc = sub.add_parser("fetch-certificate", help="show the certificate a server presents, for the operator to confirm "
                                                   "its fingerprint before trusting it (reads only the certificate)")
    fc.add_argument("--url", required=True)
    dm = sub.add_parser("snmp-draft-mapping", help="draft snmp.mapping from the MIB files of one sender "
                                                   "(offline; review the result before using it)")
    dm.add_argument("mibs", nargs="+", help="MIB files or directories (all modules the sender's alarm MIB imports)")
    a = p.parse_args(argv)
    if a.cmd == "snmp-draft-mapping":
        return _draft_mapping(a.mibs)
    if a.cmd == "fetch-certificate":
        from .security.fetchcert import fetch
        try:
            print(json.dumps(fetch(a.url), indent=2))
            return 0
        except Exception as e:  # noqa: BLE001 - shown to the operator
            print(json.dumps({"error": f"{type(e).__name__}: {e}"[:300]}))
            return 1
    if a.cmd == "validate":
        load(a.config)
        print("configuration valid")
        return 0
    if a.cmd == "run":
        return asyncio.run(_run(a.config))
    if a.cmd == "stream-target":
        return _stream_target(a.config)
    return asyncio.run(_check(a.config, a.cmd == "discover"))


if __name__ == "__main__":
    sys.exit(cli())
