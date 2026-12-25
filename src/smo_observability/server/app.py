"""The connector's HTTP endpoints.

  GET  /metrics                                 Prometheus exposition (OpenMetrics when the scraper asks for it)
  GET  /healthz                                 process alive (Pebble check, liveness probe)
  GET  /readyz                                  configuration loaded and first collection done (readiness probe)
  GET  /capabilities                            discovery result (connector diagnostics, read only, no secrets)
  POST /notifications/3gpp/fault/{secret}       TS 28.532 alarm notifications for the connector's subscription
  POST /notifications/3gpp/files/{secret}       TS 28.532 notifyFileReady for the connector's file subscription
  POST /streaming/{secret}/StreamingDataReportingMnS/v1800/connections        TS 28.532 streaming: connection
  WS   /streaming/{secret}/StreamingDataReportingMnS/v1800/connections/{id}   request, then the stream (GPB units)
  POST /eventListener/v7                        VES event   (when ves.enabled)
  POST /eventListener/v7/eventBatch             VES batch   (when ves.enabled)

Callbacks, streams and VES are refused (403) from senders outside server.callback_allowed_sources when it is set.

The fault callback carries a random secret in its path, because TS 28.532 has no member for consumer credentials;
it is generated per process and only the leader's subscription uses it. A standby answers 503 so the producer's
retry can reach the leader.
"""
from __future__ import annotations

import base64
import dataclasses
import hmac
import ipaddress
import json
from typing import TYPE_CHECKING

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from prometheus_client.openmetrics.exposition import CONTENT_TYPE_LATEST as OM_TYPE
from prometheus_client.openmetrics.exposition import generate_latest as om_latest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from ..adapters.threegpp import streaming as stream_mns
from ..adapters.threegpp.filedata import FileDataReporting
from ..adapters.tmforum.tmf642 import event_to_notification
from ..adapters.ves import receiver as ves

if TYPE_CHECKING:
    from ..runtime import Runtime

def build(rt: "Runtime", metrics_routes: bool = True, callback_routes: bool = True) -> Starlette:
    s = rt.settings
    src = s.source.id
    FAULT_IF = rt.fault_if  # noqa: N806 - label value of the configured alarm interface
    tmf642 = FAULT_IF == "tmf642-alarm-management"
    ves_pw = None
    if s.ves.basic_auth_password_file:
        ves_pw = s.ves.basic_auth_password_file.read_text(encoding="utf-8").strip()

    nets = [ipaddress.ip_network(n, strict=False) for n in s.server.callback_allowed_sources]

    def sender_ok(host: str | None) -> bool:
        """server.callback_allowed_sources, when set; records the addresses seen (a short list, for setting it)."""
        host = host or "?"
        seen = rt.callback_sources
        if host in seen or len(seen) < 20:
            seen[host] = seen.get(host, 0) + 1
        if not nets:
            return True
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        return any(ip in n for n in nets)

    def refuse(interface: str, host: str | None) -> Response:
        rt.m.notifications.labels(src, interface, "rejected").inc()
        rt.note_refused_sender(host or "?")
        return PlainTextResponse("forbidden", 403)

    async def body_json(req: Request, interface: str):
        """The request's JSON body. Too large or not JSON: counted on the interface, and an oversized one logged
        as a warning, because its content is lost on this path (the next resynchronisation brings alarms back)."""
        raw = b""
        async for chunk in req.stream():
            raw += chunk
            if len(raw) > s.server.max_body_bytes:
                rt.m.notifications.labels(src, interface, "too_large").inc()
                rt.events.emit("callback.payload_too_large", level="warning", source=src, interface=interface,
                               limit_bytes=s.server.max_body_bytes)
                return None, PlainTextResponse("payload too large", 413)
        try:
            return json.loads(raw), None
        except ValueError:
            return None, PlainTextResponse("body is not JSON", 400)

    async def metrics(req: Request):
        if "application/openmetrics-text" in req.headers.get("accept", ""):
            return Response(om_latest(rt.registry), media_type=OM_TYPE)
        return Response(generate_latest(rt.registry), media_type=CONTENT_TYPE_LATEST)

    async def healthz(_req: Request):
        return PlainTextResponse("ok")

    async def readyz(_req: Request):
        return PlainTextResponse("ready" if rt.ready else "starting", 200 if rt.ready else 503)

    async def capabilities(_req: Request):
        out = {}
        for k, c in rt.capabilities.items():
            d = c.as_dict()
            if k in rt.failures and d.get("status") in ("supported", "pending"):
                # discovery found it, but the latest collection failed: report that until the next success
                d["status"], d["detail"] = rt.failures[k][0], "latest collection: " + rt.failures[k][1]
            out[k] = d
        extra = {"r1_dme_types": sorted(rt.r1.types)} if rt.r1 else {}
        # the alarm interface in use: with fault.interface auto, the one chosen at start
        alarm_if = rt.fault_if if rt.fault is not None else None
        return JSONResponse({"source": src, "leader": rt.leader, "alarm_interface": alarm_if, "interfaces": out,
                             "callback_sources": dict(rt.callback_sources), **extra})

    async def fault_notification(req: Request):
        if not sender_ok(req.client.host if req.client else None):
            return refuse(FAULT_IF, req.client.host if req.client else None)
        if not hmac.compare_digest(req.path_params["secret"], rt.callback_secret):
            rt.m.notifications.labels(src, FAULT_IF, "rejected").inc()
            return PlainTextResponse("not found", 404)
        if not rt.leader:
            return PlainTextResponse("standby", 503)
        body, err = await body_json(req, FAULT_IF)
        if err:
            if err.status_code != 413:
                rt.m.notifications.labels(src, FAULT_IF, "invalid").inc()
            return err
        items = body if isinstance(body, list) else [body]
        for b in items:
            if not isinstance(b, dict):
                rt.m.notifications.labels(src, FAULT_IF, "invalid").inc()
                continue
            if tmf642:                                   # TMF642 event -> the same lifecycle as TS 28.532
                mapped = event_to_notification(b)
                if mapped is None:
                    rt.m.notifications.labels(src, FAULT_IF, "invalid").inc()
                    continue
                b = mapped[1]
            nt = str(b.get("notificationType") or "")
            if nt == "notifyAlarmListRebuilt":            # TS 28.532: the producer's list changed wholesale
                rt.m.notifications.labels(src, FAULT_IF, "accepted").inc()
                rt.events.emit("alarm.list_rebuilt", source=src, reason=str(b.get("reason") or "")[:200])
                rt.request_reconcile()
                continue
            res = rt.alarms.notify(nt, b)
            rt.m.notifications.labels(src, FAULT_IF, res).inc()
            if res == "accepted":
                a = rt.alarms.active.get(str(b.get("alarmId")))
                if a is not None and not a.object_instance:
                    rt.request_reconcile()           # the notification did not name the object: fetch the list
            elif res == "out_of_order" and nt == "notifyAckStateChanged":
                rt.request_reconcile()
        return Response(status_code=204)

    async def files_notification(req: Request):
        if not sender_ok(req.client.host if req.client else None):
            return refuse(FileDataReporting.INTERFACE, req.client.host if req.client else None)
        if not hmac.compare_digest(req.path_params["secret"], rt.files_secret):
            rt.m.notifications.labels(src, FileDataReporting.INTERFACE, "rejected").inc()
            return PlainTextResponse("not found", 404)
        if not rt.leader:
            return PlainTextResponse("standby", 503)
        body, err = await body_json(req, FileDataReporting.INTERFACE)
        if err:
            if err.status_code != 413:
                rt.m.notifications.labels(src, FileDataReporting.INTERFACE, "invalid").inc()
            return err
        for b in (body if isinstance(body, list) else [body]):
            infos = FileDataReporting.ready_files(b) if rt.files else []
            if not infos:
                rt.m.notifications.labels(src, FileDataReporting.INTERFACE, "invalid").inc()
                continue
            rt.m.notifications.labels(src, FileDataReporting.INTERFACE, "accepted").inc()
            rt.on_file_ready(infos)
        return Response(status_code=204)

    def stream_secret_ok(secret: str) -> bool:
        return bool(rt.stream_secret) and hmac.compare_digest(secret, rt.stream_secret)

    async def stream_connect(req: Request):
        """TS 28.532 12.5.1.1.2: the producer asks to open a streaming connection."""
        if not sender_ok(req.client.host if req.client else None):
            return refuse(stream_mns.INTERFACE, req.client.host if req.client else None)
        if not stream_secret_ok(req.path_params["secret"]):
            rt.m.notifications.labels(src, stream_mns.INTERFACE, "rejected").inc()
            return PlainTextResponse("not found", 404)
        if not rt.leader:
            return PlainTextResponse("standby", 503)
        body, err = await body_json(req, stream_mns.INTERFACE)
        if err:
            return err
        try:
            producer, streams = stream_mns.streams_of(body)
        except stream_mns.StreamError as e:
            rt.m.notifications.labels(src, stream_mns.INTERFACE, "invalid").inc()
            return JSONResponse({"error": {"errorInfo": str(e)}}, 400)
        import secrets as _secrets
        cid = _secrets.token_urlsafe(12)
        conn = stream_mns.Connection(cid, producer, s.streaming.max_streams, rt.stream_memory)
        for st in streams:
            info = stream_mns.info_from_stream(st)
            if info:
                conn.learn(info)
        if len(rt.stream_connections) >= 50:                        # bounded: stale requests that never upgraded
            for k in [k for k, c in rt.stream_connections.items() if not c.opened][:10]:
                rt.stream_connections.pop(k, None)
        rt.stream_connections[cid] = conn
        rt.m.notifications.labels(src, stream_mns.INTERFACE, "accepted").inc()
        rt.events.emit("stream.connection_requested", source=src, producer=producer[:200], streams=len(streams),
                       connection=cid)
        loc = str(req.url.path).rstrip("/") + f"/{cid}"
        return JSONResponse({"connectionId": cid}, 201, headers={"Location": loc})

    async def stream_ws(ws: WebSocket):
        """The producer upgrades GET .../connections/{id} and sends one PDSUs message per binary frame."""
        if not sender_ok(ws.client.host if ws.client else None):
            rt.note_refused_sender(ws.client.host if ws.client else "?")
            await ws.close(code=1008)
            return
        if not stream_secret_ok(ws.path_params["secret"]):
            await ws.close(code=1008)
            return
        conn = rt.stream_connections.get(ws.path_params["cid"])
        if conn is None or not rt.leader:
            await ws.close(code=1008 if conn is None else 1013)
            return
        await ws.accept()
        conn.opened = True
        rt.m.stream_connections.labels(src).inc()
        rt.events.emit("stream.connected", source=src, producer=conn.producer[:200], connection=conn.id)
        reason = "closed"
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                data = msg.get("bytes")
                if data is None:
                    continue                                    # text frames are not part of the stream
                if len(data) > s.streaming.max_frame_bytes:
                    rt.m.stream_units.labels(src, "invalid").inc()
                    reason = "frame too large"
                    await ws.close(code=1009)
                    break
                try:
                    units = stream_mns.decode_pdsus(data)
                except stream_mns.StreamError as e:
                    rt.m.stream_units.labels(src, "invalid").inc()
                    rt.events.emit("stream.invalid_frame", level="warning", source=src, connection=conn.id,
                                   reason=str(e)[:200])
                    continue
                before = conn.unknown_stream
                samples = conn.samples(units)
                for u in units:
                    rt.m.stream_units.labels(src, "info" if isinstance(u, stream_mns.Info) else "data").inc()
                if conn.unknown_stream > before:
                    rt.m.stream_units.labels(src, "unknown_stream").inc(conn.unknown_stream - before)
                if samples:
                    rt.pm.add(samples, via="stream")
        except WebSocketDisconnect:
            pass
        finally:
            rt.m.stream_connections.labels(src).dec()
            rt.stream_connections.pop(conn.id, None)
            rt.events.emit("stream.disconnected", source=src, connection=conn.id, units=conn.units, reason=reason)

    async def admin_reconcile(req: Request):
        """Loopback only (Juju action / operator on the pod): re-read the alarm list now. Read-only toward the
        producer."""
        if not req.client or req.client.host not in ("127.0.0.1", "::1"):
            return PlainTextResponse("forbidden", 403)
        if not rt.leader:
            return JSONResponse({"leader": False, "queued": False})
        rt.request_reconcile()
        return JSONResponse({"leader": True, "queued": True})

    def ves_authorized(req: Request) -> bool:
        if not s.ves.basic_auth_user:
            return True
        h = req.headers.get("authorization", "")
        if not h.lower().startswith("basic "):
            return False
        try:
            user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
        except Exception:  # noqa: BLE001
            return False
        return hmac.compare_digest(user, s.ves.basic_auth_user) and hmac.compare_digest(pw, ves_pw or "")

    async def ves_event(req: Request):
        if not sender_ok(req.client.host if req.client else None):
            return refuse(ves.INTERFACE, req.client.host if req.client else None)
        if not ves_authorized(req):
            rt.m.notifications.labels(src, ves.INTERFACE, "rejected").inc()
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="ves"'})
        if not rt.leader:
            return PlainTextResponse("standby", 503)
        body, err = await body_json(req, ves.INTERFACE)
        if err:
            if err.status_code != 413:
                rt.m.notifications.labels(src, ves.INTERFACE, "invalid").inc()
            return err
        try:
            events = ves.events_of(body)
        except ves.VesError as e:
            rt.m.notifications.labels(src, ves.INTERFACE, "invalid").inc()
            return JSONResponse({"requestError": {"serviceException": {"messageId": "SVC0002", "text": str(e)}}}, 400)
        for ev in events:
            try:
                samples = ves.measurement_samples(ev)
                if samples and (dn := rt.inventory.dn_for_name(samples[0].managed_element)):
                    # VES names the NF (sourceName); use its inventory DN so files, streams and VES share one `nf`
                    samples = [dataclasses.replace(x, managed_element=dn) for x in samples]
                if samples:
                    kept = rt.pm.add(samples, via="ves")
                    rt.events.emit("pm.ves_measurement", source=src, nf=samples[0].managed_element,
                                   samples=len(samples), kept=kept)
                elif s.ves.accept_fault and (fa := ves.fault_alarm(rt.ves_alarms.source, ev)):
                    nt, a = fa
                    rt.ves_alarms.notify(nt, {"alarmId": a.alarm_id, "notificationType": nt,
                                              "eventTime": a.changed.isoformat() if a.changed else None,
                                              "objectInstance": a.object_instance, "perceivedSeverity": a.severity,
                                              "probableCause": a.probable_cause, "specificProblem": a.specific_problem,
                                              "alarmType": a.alarm_type})
                rt.m.notifications.labels(src, ves.INTERFACE, "accepted").inc()
            except ves.VesError:
                rt.m.notifications.labels(src, ves.INTERFACE, "invalid").inc()
        return Response(status_code=202)

    routes = [Route("/healthz", healthz), Route("/readyz", readyz)]
    if metrics_routes:
        routes += [Route("/metrics", metrics), Route("/capabilities", capabilities),
                   Route("/admin/reconcile", admin_reconcile, methods=["POST"])]
    if callback_routes:
        # an alarm source without notifications (the TS 28.111 alarm list is polled) gets no callback route
        cb = getattr(rt.fault, "CALLBACK", None) if rt.fault is not None else "/notifications/3gpp/fault"
        if cb:
            routes.append(Route(cb + "/{secret}", fault_notification, methods=["POST"]))
        routes.append(Route(FileDataReporting.CALLBACK + "/{secret}", files_notification, methods=["POST"]))
    if callback_routes and s.streaming.enabled:
        base = "/streaming/{secret}" + stream_mns.SERVICE_PATH + "/connections"
        routes += [Route(base, stream_connect, methods=["POST"]), WebSocketRoute(base + "/{cid}", stream_ws)]
    if callback_routes and s.ves.enabled:
        routes += [Route("/eventListener/v7", ves_event, methods=["POST"]),
                   Route("/eventListener/v7/eventBatch", ves_event, methods=["POST"])]
    return Starlette(routes=routes)
