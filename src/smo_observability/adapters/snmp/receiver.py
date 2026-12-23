"""SNMP notification receiver (pysnmp, asyncio). Receive only.

Accepted: SNMPv3 with authentication and privacy (authPriv) for the configured user, and SNMPv2c with the
configured community when one is set. SNMPv1, SNMPv3 below authPriv, unknown users and wrong communities are
refused (pysnmp drops bad credentials itself; the rest is checked here). Informs are acknowledged by pysnmp, which
is part of receiving them, not a change at the sender.
"""
from __future__ import annotations

import ipaddress
from typing import Any, Callable, Optional

from ...configuration.settings import SnmpConfig

INTERFACE = "snmp-fm-notifications"

_AUTH = {"SHA": "USM_AUTH_HMAC96_SHA", "SHA-224": "USM_AUTH_HMAC128_SHA224", "SHA-256": "USM_AUTH_HMAC192_SHA256",
         "SHA-384": "USM_AUTH_HMAC256_SHA384", "SHA-512": "USM_AUTH_HMAC384_SHA512"}
_PRIV = {"AES-128": "USM_PRIV_CFB128_AES", "AES-192": "USM_PRIV_CFB192_AES", "AES-256": "USM_PRIV_CFB256_AES"}

Handler = Callable[[str, list[tuple[str, Any]]], None]          # (sender address, varbinds)
Refused = Callable[[str, str], None]                             # (sender address, reason)


def _plain(v: Any) -> Any:
    """A pysnmp value as plain Python: OIDs and addresses as dotted text, octet strings as bytes, numbers as int."""
    name = v.__class__.__name__
    if name in ("ObjectIdentifier", "ObjectName", "IpAddress"):
        return v.prettyPrint()
    if name in ("OctetString", "DisplayString", "SnmpAdminString", "Opaque", "Bits"):
        return bytes(v.asOctets())
    try:
        return int(v)
    except (TypeError, ValueError):
        return v.prettyPrint()


def _read(path) -> str:
    return path.read_text().strip()


class SnmpReceiver:
    def __init__(self, cfg: SnmpConfig, on_notification: Handler, on_refused: Refused):
        self.cfg = cfg
        self.on_notification = on_notification
        self.on_refused = on_refused
        self._nets = [ipaddress.ip_network(n, strict=False) for n in cfg.allowed_sources]
        self._engine = None

    def _allowed(self, addr: str) -> bool:
        if not self._nets:
            return True
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        return any(ip in n for n in self._nets)

    def start(self) -> None:
        from pysnmp.carrier.asyncio.dgram import udp
        from pysnmp.entity import config, engine
        from pysnmp.entity.rfc3413 import ntfrcv
        from pysnmp.proto.rfc1902 import OctetString

        eng = engine.SnmpEngine()
        config.add_transport(eng, udp.DOMAIN_NAME,
                             udp.UdpTransport().open_server_mode((self.cfg.host, self.cfg.port)))
        if self.cfg.v2c_community_file:
            config.add_v1_system(eng, "connector", _read(self.cfg.v2c_community_file))
        u = self.cfg.v3_user
        if u:
            engine_id = OctetString(hexValue=u.engine_id[2:] if u.engine_id.lower().startswith("0x") else u.engine_id) \
                if u.engine_id else None
            config.add_v3_user(eng, u.name, getattr(config, _AUTH[u.auth_protocol]), _read(u.auth_key_file),
                               getattr(config, _PRIV[u.priv_protocol]), _read(u.priv_key_file),
                               securityEngineId=engine_id)

        def cb(snmp_engine, state_ref, ctx_engine_id, ctx_name, varbinds, cb_ctx):
            ctx = snmp_engine.observer.get_execution_context("rfc3412.receiveMessage:request") or {}
            addr = ctx.get("transportAddress")
            sender = str(addr[0]) if addr else ""
            model, level = int(ctx.get("securityModel") or 0), int(ctx.get("securityLevel") or 0)
            if model == 1:
                self.on_refused(sender, "SNMPv1 is not accepted")
                return
            if model == 3 and level < 3:
                self.on_refused(sender, "SNMPv3 without authentication and privacy (authPriv) is not accepted")
                return
            if model == 2 and not self.cfg.v2c_community_file:
                self.on_refused(sender, "SNMPv2c is not configured")
                return
            if not self._allowed(sender):
                self.on_refused(sender, "sender not in snmp.allowed_sources")
                return
            self.on_notification(sender, [(str(o), _plain(v)) for o, v in varbinds])

        ntfrcv.NotificationReceiver(eng, cb)
        eng.transport_dispatcher.job_started(1)          # keep the dispatcher open
        self._engine = eng

    def stop(self) -> None:
        if self._engine is not None:
            try:
                self._engine.transport_dispatcher.job_finished(1)
                self._engine.transport_dispatcher.close_dispatcher()
            finally:
                self._engine = None

    @property
    def running(self) -> Optional[bool]:
        return self._engine is not None
