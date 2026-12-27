#!/usr/bin/env python3
"""Juju Kubernetes charm for the Kaldrivon SMO Observability Connector.

The charm runs in its own container (the "charm container"); the connector runs in the `connector` workload
container under Pebble. The charm's whole job is reconciliation: every event (config changed, relation changed,
secret changed, Pebble ready, upgrade) leads to the same `_reconcile()`, which renders the connector's
configuration, pushes files into the workload container, updates the Pebble layer and sets the unit status.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import ops
import yaml
from charms.grafana_k8s.v0.grafana_dashboard import GrafanaDashboardProvider
from charms.loki_k8s.v1.loki_push_api import LogForwarder
from charms.prometheus_k8s.v0.prometheus_scrape import MetricsEndpointProvider
from charms.tls_certificates_interface.v4.tls_certificates import (
    CertificateRequestAttributes,
    Mode,
    TLSCertificatesRequiresV4,
)

logger = logging.getLogger(__name__)

CONTAINER = "connector"
SERVICE = "smo-observability"
CONF_DIR = "/etc/smo-observability"
CONF = f"{CONF_DIR}/config.yaml"
SECRETS = f"{CONF_DIR}/secrets"
STATE_DIR = "/var/lib/smo-observability"
HTTP_PORT = 8080
TLS_PORT = 8443
WORKLOAD_UID = 584792  # the rock's non-root `_daemon_` user (containers/rockcraft.yaml)
DASHBOARD_21 = "src/grafana_dashboards_optional/21-cross-domain-service-assurance.json"
PEER = "smo-peers"
STREAM_KEY = "stream-target-secret"  # peer application data: random path segment of the stream target
RECEIVE_CA = "receive-ca-cert"
# interfaces that do not use the management system's HTTPS certificate
NOT_HTTPS = frozenset({"sftp-pm-files", "snmp-fm-notifications", "ves"})
# Pebble's Loki client uses Go's default TLS settings: it trusts the container's system store, and Go reads every
# file in /etc/ssl/certs once per process. The CA must therefore be in place before the first push.
RECEIVE_CA_PATH = "/etc/ssl/certs/kaldrivon-receive-ca.pem"
# Failures of a command run in the workload container through Pebble (the container may be restarting).
PEBBLE_ERRORS = (
    ops.pebble.ExecError,
    ops.pebble.ChangeError,
    ops.pebble.APIError,
    ops.pebble.ConnectionError,
    ops.pebble.TimeoutError,
    ConnectionError,
    TimeoutError,
)
# Addresses inside the cluster are never sent through a proxy (Kubernetes API for the lease, COS, localhost).
CLUSTER_NO_PROXY = ("localhost", "127.0.0.1", "::1", ".svc", ".cluster.local")
PIN_KEY = "producer-certificate"  # peer application data: a list of {"url", "sha256", "pem"} (public certificates)
# the 3GPP services that may have an address of their own: charm option -> source.mns_roots key
MNS_ROOT_OPTIONS = {
    "fault-mns-root": "fault",
    "prov-mns-root": "provisioning",
    "file-data-mns-root": "file_data_reporting",
}
URL_OPTIONS = ("smo-url", "mns-root", *MNS_ROOT_OPTIONS, "tmf642-base", "tmf639-base")


def _duration_s(v: str) -> int:
    """Seconds of a duration like 2h, 90m, 1h30m (Prometheus style); 0 when it is not one."""
    v = v.strip()
    if not re.fullmatch(r"(\d+[hms])+", v):
        return 0
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in re.findall(r"(\d+)([hms])", v))


def _receiver_problems(c) -> list[str]:
    """What the connector receives: callbacks, streams, VES."""
    out = []
    for opt in ("fault-subscribe", "pm-subscribe", "pm-streaming"):
        if c.get(opt) and not c.get("callback-base-url"):
            out.append(f"{opt} needs callback-base-url")
    w = _duration_s(str(c.get("pm-late-window", "2h")))
    if not 300 <= w <= 172800:
        out.append("pm-late-window is a duration from 5m to 48h, for example 2h or 26h")
    if c.get("ves-enabled") and not c.get("ves-user") and not c.get("ves-allow-unauthenticated"):
        out.append(
            "ves-enabled needs ves-user (password: ves-password in the credentials secret), "
            "or ves-allow-unauthenticated=true for a closed lab"
        )
    for n in _split(c.get("callback-allowed-sources", ""), ","):
        try:
            ipaddress.ip_network(n, strict=False)
        except ValueError:
            out.append(f"callback-allowed-sources: {n} is not an address or network")
    return out


def _split(v: object, sep: str) -> list[str]:
    return [x.strip() for x in str(v or "").split(sep) if x.strip()]


SNMP_MAPPING_KEYS = {
    "raise_notifications",
    "clear_notifications",
    "heartbeat_notifications",
    "severity_by_notification",
    "severity_values",
    "fields",
    "identity",
}
SNMP_FIELDS = {
    "alarm_id",
    "managed_object",
    "severity",
    "specific_problem",
    "probable_cause",
    "event_type",
    "additional_text",
    "event_time",
}
OID = re.compile(r"[0-9]+(\.[0-9]+)+")


def _snmp_mapping(text: str) -> tuple[dict | None, str | None]:
    """The snmp-mapping option: YAML with known keys and OIDs (the connector checks the rest at start)."""
    if not str(text or "").strip():
        return {}, None
    try:
        m = yaml.safe_load(text)
    except yaml.YAMLError:
        return None, "snmp-mapping is not valid YAML"
    if not isinstance(m, dict):
        return None, "snmp-mapping must be a YAML mapping"
    unknown = set(m) - SNMP_MAPPING_KEYS
    if unknown:
        return None, f"snmp-mapping: unknown key(s) {', '.join(sorted(map(str, unknown)))}"
    for k in ("raise_notifications", "clear_notifications", "heartbeat_notifications"):
        v = m.get(k, [])
        if not isinstance(v, list) or not all(OID.fullmatch(str(o)) for o in v):
            return None, f"snmp-mapping: {k} must be a list of OIDs"
    fields = m.get("fields", {})
    if not isinstance(fields, dict) or set(fields) - SNMP_FIELDS:
        return None, f"snmp-mapping: fields may hold {', '.join(sorted(SNMP_FIELDS))}"
    if not all(v is None or OID.fullmatch(str(v)) for v in fields.values()):
        return None, "snmp-mapping: each field is a varbind OID"
    return m, None


def _snmp_problems(c) -> list[str]:
    if not c.get("snmp-enabled"):
        return []
    out = []
    if not c.get("snmp-v3-user") and not c.get("snmp-allow-v2c"):
        out.append("snmp-enabled needs snmp-v3-user or snmp-allow-v2c")
    if c.get("snmp-v3-auth-protocol") not in ("SHA", "SHA-224", "SHA-256", "SHA-384", "SHA-512"):
        out.append("snmp-v3-auth-protocol is SHA, SHA-224, SHA-256, SHA-384 or SHA-512")
    if c.get("snmp-v3-priv-protocol") not in ("AES-128", "AES-192", "AES-256"):
        out.append("snmp-v3-priv-protocol is AES-128, AES-192 or AES-256")
    if not 1024 <= int(c.get("snmp-port") or 0) <= 65535:
        out.append("snmp-port is 1024-65535")
    if c.get("snmp-v3-engine-id") and not re.fullmatch(r"(0x)?[0-9A-Fa-f]{10,64}", str(c["snmp-v3-engine-id"])):
        out.append("snmp-v3-engine-id is hex (10-64 digits)")
    for n in _split(c.get("snmp-allowed-sources", ""), ","):
        try:
            ipaddress.ip_network(n, strict=False)
        except ValueError:
            out.append(f"snmp-allowed-sources: {n} is not an address or network")
    if not 0 <= int(c.get("snmp-heartbeat-timeout") or 0) <= 86400:
        out.append("snmp-heartbeat-timeout is 0-86400")
    _, err = _snmp_mapping(str(c.get("snmp-mapping") or ""))
    if err:
        out.append(err)
    return out


class SmoObservabilityCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        self.container = self.unit.get_container(CONTAINER)
        self.framework.observe(self.on.collect_unit_status, self._on_collect_status)

        self.metrics = MetricsEndpointProvider(
            self,
            jobs=[
                {
                    "static_configs": [{"targets": [f"*:{HTTP_PORT}"]}],
                    "metrics_path": "/metrics",
                    "scrape_interval": f"{self._scrape_interval()}s",
                }
            ],
            refresh_event=[self.on.connector_pebble_ready, self.on.update_status, self.on.config_changed],
        )
        self.dashboards = GrafanaDashboardProvider(self)
        # observed before LogForwarder is created, so on pebble-ready the CA is written before log targets exist
        for ev in (
            self.on.connector_pebble_ready,
            self.on.upgrade_charm,
            self.on[RECEIVE_CA].relation_changed,
            self.on[RECEIVE_CA].relation_broken,
        ):
            self.framework.observe(ev, self._sync_receive_ca)
        self.log_forwarder = LogForwarder(self)
        self.tls = TLSCertificatesRequiresV4(self, "certificates", [self._cert_request()], mode=Mode.UNIT)

        for ev in (
            self.on.connector_pebble_ready,
            self.on.config_changed,
            self.on.upgrade_charm,
            self.on.secret_changed,
            self.on.leader_elected,
            self.on.update_status,
            self.on.smo_peers_relation_changed,
            self.on.certificates_relation_broken,
            self.tls.on.certificate_available,
        ):
            self.framework.observe(ev, self._reconcile)
        for name in (
            "check_connectivity",
            "discover_capabilities",
            "show_enabled_interfaces",
            "validate_config",
            "show_collection_statistics",
            "show_subscription_status",
            "reconcile_alarms",
            "show_standards_coverage",
            "diagnostic_report",
            "trust_producer_certificate",
            "forget_producer_certificate",
            "show_stream_target",
            "rotate_stream_target",
            "draft_snmp_mapping",
        ):
            self.framework.observe(getattr(self.on, f"{name}_action"), getattr(self, f"_act_{name}"))

    # ------------------------------------------------------------------ helpers
    def _cert_request(self) -> CertificateRequestAttributes:
        """The notification server's certificate names the in-cluster service names and the host of
        callback-base-url, because that is the address the management system connects to and checks."""
        import ipaddress

        fqdn = socket.getfqdn()
        app = f"{self.app.name}.{self.model.name}.svc.cluster.local"
        dns, ips = {fqdn, app}, set()
        cb = str(self.config.get("callback-base-url") or "")
        host = urlsplit(cb).hostname if cb.startswith("https://") else None
        if host:
            try:
                ips.add(str(ipaddress.ip_address(host)))
            except ValueError:
                dns.add(host)
        return CertificateRequestAttributes(
            common_name=self.app.name, sans_dns=frozenset(dns), sans_ip=frozenset(ips) or None
        )

    def _collection_problems(self, url) -> list[str]:
        """Options of the alarm list, SFTP files and R1 (kept apart to keep _problems readable)."""
        c = self.config
        out: list[str] = []
        if c.get("fault-interface") == "3gpp-alarm-list" and not (
            c.get("alarm-list-dn") and (c.get("prov-mns-root") or c.get("mns-root") or url)
        ):
            out.append("fault-interface 3gpp-alarm-list needs alarm-list-dn and smo-url, mns-root or prov-mns-root")
        elif c.get("fault-interface") == "3gpp-alarm-list" and c.get("fault-subscribe"):
            out.append("fault-subscribe does not apply to 3gpp-alarm-list (the alarm list is polled): turn it off")
        if c.get("alarm-list-dn") and not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9-]*=[^,]+(,[A-Za-z][A-Za-z0-9-]*=[^,]+)*", str(c["alarm-list-dn"]).replace(", ", ",")
        ):
            out.append("alarm-list-dn is a DN such as SubNetwork=1")
        if c.get("pm-sftp-host"):
            if not c.get("pm-sftp-user"):
                out.append("pm-sftp-host needs pm-sftp-user")
            if not re.fullmatch(r"SHA256:[A-Za-z0-9+/=]{20,}", str(c.get("pm-sftp-host-key") or "")):
                out.append("pm-sftp-host needs pm-sftp-host-key (SHA256:<base64>, from ssh-keyscan | ssh-keygen -lf -)")
        if _split(c.get("r1-dme-types", ""), ",") and not (c.get("r1-api-root") or url):
            out.append("r1-dme-types needs smo-url or r1-api-root")
        out += _snmp_problems(c)
        return out

    def _scrape_interval(self) -> int:
        """metrics-scrape-interval within 10-300 s (outside: 60, reported by _problems)."""
        try:
            v = int(self.config.get("metrics-scrape-interval", 60))
        except (TypeError, ValueError):
            return 60
        return v if 10 <= v <= 300 else 60

    def _problems(self) -> list[str]:
        c = self.config
        out = []
        if not 10 <= int(c.get("metrics-scrape-interval", 60)) <= 300:
            out.append("metrics-scrape-interval is 10 to 300 seconds")
        for k in (*URL_OPTIONS, "callback-base-url", "oauth2-token-url", "r1-api-root"):
            v = str(c.get(k) or "")
            if v and not v.startswith("https://"):
                out.append(f"{k} must start with https://")
        url = c.get("smo-url")
        if not self._has_management_system() and not c.get("snmp-enabled"):
            out.append("set smo-url (the management system's https address)")
        if c.get("fault-interface") not in ("auto", "3gpp-fault-mns", "3gpp-alarm-list", "tmf642-alarm-management"):
            out.append("fault-interface is auto, 3gpp-fault-mns, 3gpp-alarm-list or tmf642-alarm-management")
        elif c.get("fault-interface") == "tmf642-alarm-management" and not (c.get("tmf642-base") or url):
            out.append("fault-interface tmf642-alarm-management needs smo-url or tmf642-base")
        elif c.get("fault-interface") == "3gpp-fault-mns" and not (c.get("fault-mns-root") or c.get("mns-root") or url):
            out.append("fault-interface 3gpp-fault-mns needs smo-url, mns-root or fault-mns-root")
        if c.get("oauth2-token-url") and not c.get("oauth2-client-id"):
            out.append("oauth2-token-url needs oauth2-client-id")
        if c.get("oauth2-auth-method") not in ("client_secret_basic", "client_secret_post"):
            out.append("oauth2-auth-method is client_secret_basic or client_secret_post")
        out += _receiver_problems(c)
        out += self._collection_problems(url)
        if c.get("ha-mode") not in ("single", "kubernetes-lease"):
            out.append("ha-mode is single or kubernetes-lease")
        if str(c.get("log-level")) not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            out.append("log-level is DEBUG, INFO, WARNING or ERROR")
        return out

    def _has_management_system(self) -> bool:
        c = self.config
        return any(c.get(k) for k in URL_OPTIONS)

    def _credentials(self) -> tuple[dict | None, str | None]:
        sid = self.config.get("credentials-secret")
        if not sid:
            return None, "set credentials-secret (a Juju secret with key `token`)"
        try:
            content = self.model.get_secret(id=str(sid)).get_content(refresh=True)
        except (ops.SecretNotFoundError, ops.ModelError):
            return None, "credentials-secret not found or not granted to this application"
        key = "client-secret" if self.config.get("oauth2-token-url") else "token"
        if self._has_management_system() and not content.get(key):
            return None, f"credentials-secret has no `{key}` value (missing or empty)"
        if self.config.get("snmp-enabled"):
            need = (["snmp-auth-key", "snmp-priv-key"] if self.config.get("snmp-v3-user") else []) + (
                ["snmp-community"] if self.config.get("snmp-allow-v2c") else []
            )
            missing = [k for k in need if not content.get(k)]
            if missing:
                return None, f"credentials-secret has no `{'`, `'.join(missing)}` (needed by snmp-enabled)"
        if self.config.get("ves-enabled") and self.config.get("ves-user") and not content.get("ves-password"):
            return None, "credentials-secret has no `ves-password` (needed by ves-user)"
        if self.config.get("pm-sftp-host") and not (content.get("sftp-password") or content.get("sftp-private-key")):
            return None, "credentials-secret has no `sftp-password` or `sftp-private-key` (needed by pm-sftp-host)"
        return content, None

    def _tls(self) -> tuple[str | None, str | None]:
        if not self.model.get_relation("certificates"):
            return None, None
        cert, key = self.tls.get_assigned_certificate(self._cert_request())
        if not cert or not key:
            return None, None
        chain = "\n".join(str(c) for c in ([cert.certificate] + list(cert.chain or [])))
        return chain, str(key)

    def _pins(self) -> list[dict]:
        """Certificates confirmed with trust-producer-certificate, one per address (a single one before 0.2.5)."""
        rel = self.model.get_relation(PEER)
        raw = rel.data[self.app].get(PIN_KEY) if rel else None
        try:
            v = json.loads(raw) if raw else []
        except ValueError:
            return []
        return [p for p in ([v] if isinstance(v, dict) else v) if isinstance(p, dict)]

    def _trusted_pem(self) -> str:
        """trusted-ca config plus the certificates confirmed with trust-producer-certificate."""
        parts = [str(self.config.get("trusted-ca") or "").strip()]
        parts += [str(p["pem"]).strip() for p in self._pins() if p.get("pem")]
        return "\n".join(p for p in parts if p)

    def _stream_secret(self) -> str | None:
        """Random path segment of the stream target, the same on every unit and across restarts (the producer's
        PerfMetricJob names it). Created once by the leader."""
        rel = self.model.get_relation(PEER)
        if rel is None:
            return None
        v = rel.data[self.app].get(STREAM_KEY)
        if not v and self.unit.is_leader():
            import secrets as _secrets

            v = _secrets.token_urlsafe(32)
            rel.data[self.app][STREAM_KEY] = v
        return v or None

    def _act_show_stream_target(self, event: ops.ActionEvent) -> None:
        """The value for reportingCtrl.streamTarget of a PerfMetricJob that streams PM to this connector."""
        c = self.config
        if not c.get("pm-streaming") or not c.get("callback-base-url"):
            event.fail("set pm-streaming=true and callback-base-url first")
            return
        st = self._stream_secret()
        if not st:
            event.fail("the stream target is not created yet; wait for the leader unit")
            return
        target = str(c["callback-base-url"]).rstrip("/") + f"/streaming/{st}/StreamingDataReportingMnS/v1800"
        event.set_results(
            {
                "stream-target": target,
                "next-step": "Create a PerfMetricJob on the management system with reportingCtrl "
                '{"streamTarget": "<stream-target>"} (the connector never creates it). '
                "Treat the stream target like a password: it is the only credential.",
            }
        )

    def _act_rotate_stream_target(self, event: ops.ActionEvent) -> None:
        """A new random stream target (the old one stops working at once). Use it when the old one may be known
        to someone else; the PerfMetricJob on the management system must then be changed to the new value."""
        if not self.unit.is_leader():
            event.fail(f"run this on the leader unit: juju run {self.app.name}/leader rotate-stream-target")
            return
        rel = self.model.get_relation(PEER)
        if rel is None or not self.config.get("pm-streaming") or not self.config.get("callback-base-url"):
            event.fail("set pm-streaming=true and callback-base-url first")
            return
        import secrets as _secrets

        rel.data[self.app][STREAM_KEY] = _secrets.token_urlsafe(32)
        self._reconcile()
        self._act_show_stream_target(event)
        event.log("the old stream target no longer works; change reportingCtrl.streamTarget of the PerfMetricJob")

    def _producer_urls(self) -> list[str]:
        """The distinct https addresses (scheme and host:port) of the management system, smo-url first."""
        out: list[str] = []
        for k in (*URL_OPTIONS, "r1-api-root"):
            v = str(self.config.get(k) or "")
            if v.startswith("https://"):
                origin = f"https://{urlsplit(v).netloc}"
                if origin not in out:
                    out.append(origin)
        return out

    def _snmp_config(self) -> dict:
        c = self.config
        out: dict = {
            "enabled": True,
            "port": int(c["snmp-port"]),
            "allowed_sources": _split(c.get("snmp-allowed-sources", ""), ","),
            "heartbeat_timeout_s": int(c["snmp-heartbeat-timeout"]),
        }
        if c.get("snmp-v3-user"):
            out["v3_user"] = {
                "name": str(c["snmp-v3-user"]),
                "auth_protocol": str(c["snmp-v3-auth-protocol"]),
                "auth_key_file": f"{SECRETS}/snmp-auth-key",
                "priv_protocol": str(c["snmp-v3-priv-protocol"]),
                "priv_key_file": f"{SECRETS}/snmp-priv-key",
                **({"engine_id": str(c["snmp-v3-engine-id"])} if c.get("snmp-v3-engine-id") else {}),
            }
        if c.get("snmp-allow-v2c"):
            out["v2c_community_file"] = f"{SECRETS}/snmp-community"
        mapping, _ = _snmp_mapping(str(c.get("snmp-mapping") or ""))
        if mapping:
            out["mapping"] = mapping
        return out

    def render(self, has_ves_password: bool, tls: bool, sftp_key: bool = False) -> dict:
        """The connector configuration (same schema as the standalone YAML; see docs/CONFIGURATION.md)."""
        c = self.config
        source: dict = {
            "id": str(c["source-id"]),
            "mns_version": str(c["mns-version"]),
            "paths": {"fault": str(c["fault-mns-name"])},
        }
        if c.get("oauth2-token-url"):
            source["oauth2"] = {
                "token_url": str(c["oauth2-token-url"]),
                "client_id": str(c["oauth2-client-id"]),
                "client_secret_file": f"{SECRETS}/client-secret",
                "auth_method": str(c["oauth2-auth-method"]),
                **({"scope": str(c["oauth2-scope"])} if c.get("oauth2-scope") else {}),
            }
        else:
            source["token_file"] = f"{SECRETS}/token"
        if c.get("smo-url"):
            source["url"] = str(c["smo-url"])
        if c.get("tmf642-base"):
            source["tmf642_base"] = str(c["tmf642-base"])
        if c.get("mns-root"):
            source["mns_root"] = str(c["mns-root"])
        if c.get("tmf639-base"):
            source["tmf639_base"] = str(c["tmf639-base"])
        roots = {key: str(c[opt]) for opt, key in MNS_ROOT_OPTIONS.items() if c.get(opt)}
        if roots:
            source["mns_roots"] = roots
        if self._trusted_pem():
            source["ca_file"] = f"{CONF_DIR}/trusted-ca.pem"
        cfg = {
            "source": source,
            "fault": {
                "interface": str(c["fault-interface"]),
                **({"alarm_list_dn": str(c["alarm-list-dn"]).replace(", ", ",")} if c.get("alarm-list-dn") else {}),
                "alarm_list_covers_all": bool(c.get("alarm-list-covers-all")),
                "poll_interval_s": int(c["fault-poll-interval"]),
                "subscribe": bool(c["fault-subscribe"]),
                **({"callback_base_url": str(c["callback-base-url"])} if c.get("callback-base-url") else {}),
            },
            "inventory": {
                "interval_s": int(c["inventory-interval"]),
                "dns": _split(c["inventory-dns"], ";"),
                "container_dns": _split(c["inventory-container-dns"], ";"),
            },
            "pm_files": {
                "interval_s": int(c["pm-interval"]),
                "subscribe": bool(c["pm-subscribe"]),
                "rewrite_file_hosts": _split(c["pm-rewrite-file-hosts"], ","),
                "allowed_file_hosts": _split(c["pm-allowed-file-hosts"], ","),
                "job_ids": _split(c.get("pm-file-jobs", ""), ","),
                "send_token_to_file_hosts": bool(c.get("pm-send-token-to-file-hosts")),
                **(
                    {
                        "sftp": {
                            "enabled": True,
                            "host": str(c["pm-sftp-host"]),
                            "port": int(c["pm-sftp-port"]),
                            "username": str(c["pm-sftp-user"]),
                            "host_key_sha256": str(c["pm-sftp-host-key"]),
                            "directory": str(c["pm-sftp-directory"] or "."),
                            "patterns": _split(c["pm-sftp-patterns"], ",") or ["*.xml", "*.xml.gz"],
                            "interval_s": int(c["pm-interval"]),
                            **(
                                {"private_key_file": f"{SECRETS}/sftp-private-key"}
                                if sftp_key
                                else {"password_file": f"{SECRETS}/sftp-password"}
                            ),
                        }
                    }
                    if c.get("pm-sftp-host")
                    else {}
                ),
            },
            "ves": {
                "enabled": bool(c["ves-enabled"]),
                **(
                    {"basic_auth_user": str(c["ves-user"]), "basic_auth_password_file": f"{SECRETS}/ves-password"}
                    if c.get("ves-user") and has_ves_password
                    else {}
                ),
                "allow_unauthenticated": bool(c.get("ves-allow-unauthenticated")),
            },
            "intent": {
                "enabled": bool(_split(c["intent-report-dns"], ";")),
                "report_dns": _split(c["intent-report-dns"], ";"),
            },
            "cardinality": {
                "max_pm_series": int(c["max-pm-series"]),
                "max_alarm_series": int(c["max-alarm-series"]),
                "pm_per_object": bool(c["pm-per-object"]),
                "measurement_allowlist": _split(c["measurement-allowlist"], ","),
            },
            "server": {
                "port": HTTP_PORT,
                "tls_port": TLS_PORT,
                "callback_allowed_sources": _split(c.get("callback-allowed-sources", ""), ","),
                **(
                    {"tls_cert_file": f"{CONF_DIR}/tls/server.crt", "tls_key_file": f"{CONF_DIR}/tls/server.key"}
                    if tls
                    else {}
                ),
            },
            "coordination": {
                "mode": str(c["ha-mode"]),
                "lease_name": f"{self.app.name}-leader",
                "namespace": self.model.name,
            },
            "streaming": {
                "enabled": bool(c["pm-streaming"]),
                **({"path_token_file": f"{SECRETS}/stream-target"} if c["pm-streaming"] else {}),
            },
            **(
                {
                    "r1": {
                        "enabled": True,
                        "dme_type_ids": _split(c["r1-dme-types"], ","),
                        "interval_s": int(c["r1-interval"]),
                        **({"api_root": str(c["r1-api-root"])} if c.get("r1-api-root") else {}),
                    }
                }
                if _split(c.get("r1-dme-types", ""), ",")
                else {}
            ),
            **({"snmp": self._snmp_config()} if c.get("snmp-enabled") else {}),
            "state_dir": STATE_DIR,
            "stale_after_s": int(c["stale-after"]),
            "pm_late_window_s": _duration_s(str(c.get("pm-late-window", "2h"))) or 7200,
            "scrape_interval_s": self._scrape_interval(),
            "log_level": str(c["log-level"]),
        }
        return cfg

    def _receive_ca_pem(self, skip_relation: int | None = None) -> str:
        """PEM bundle from receive-ca-cert: certificate_transfer v1 (application data `certificates`, a JSON list)
        or v0 (unit data `ca` and `chain`)."""
        pems: set[str] = set()

        def add(v) -> None:
            if isinstance(v, str) and "BEGIN CERTIFICATE" in v:
                pems.add(v.strip())

        def decode(raw):
            try:
                return json.loads(raw)
            except (TypeError, ValueError):
                return raw

        for rel in self.model.relations.get(RECEIVE_CA, []):
            if rel.id == skip_relation:
                continue
            if self.unit.is_leader():
                rel.data[self.app]["version"] = "1"  # ask the provider for v1 (application data)
            if rel.app is not None:
                v = decode(rel.data[rel.app].get("certificates"))
                for c in v if isinstance(v, list) else [v]:
                    add(c)
            for u in rel.units:
                d = rel.data[u]
                add(decode(d.get("ca")))
                ch = decode(d.get("chain"))
                for c in ch if isinstance(ch, list) else [ch]:
                    add(c)
        return "\n".join(sorted(pems)) + "\n" if pems else ""

    def _sync_receive_ca(self, event=None) -> None:
        """Write the received CAs where Pebble's log forwarding finds them. If Pebble has already been forwarding
        (it read its trusted certificates then), restart the workload container once so it reads them again."""
        if not self.container.can_connect():
            return
        gone = event.relation.id if isinstance(event, ops.RelationBrokenEvent) else None
        pem = self._receive_ca_pem(skip_relation=gone)
        try:
            current = self._read(RECEIVE_CA_PATH) if self.container.exists(RECEIVE_CA_PATH) else ""
        except ops.pebble.PathError:
            current = ""
        if pem == current:
            return
        if not pem:
            self.container.remove_path(RECEIVE_CA_PATH)
            return
        forwarding = bool(self.container.get_plan().to_dict().get("log-targets"))
        self.container.push(RECEIVE_CA_PATH, pem, make_dirs=True, permissions=0o644)
        logger.info("receive-ca-cert: %d CA certificate(s) written for log forwarding", pem.count("BEGIN CERTIFICATE"))
        if forwarding:
            # Pebble keeps the trusted certificates it read at its first TLS connection; a container restart is the
            # only way to make it read them again. Kubernetes restarts the container, Juju sends pebble-ready.
            logger.warning("restarting the workload container once so Pebble trusts the new CA for log forwarding")
            try:
                self.container.exec(
                    ["python3", "-c", "import os, signal; os.kill(1, signal.SIGTERM)"], timeout=30
                ).wait()
            except (
                ops.pebble.ExecError,
                ops.pebble.ChangeError,
                ops.pebble.APIError,
                ops.pebble.ConnectionError,
                ConnectionError,
            ):
                pass  # Pebble went away while answering: expected

    def _proxy_env(self) -> dict[str, str]:
        """Proxy variables for the connector when use-juju-proxy is on: the model's juju-http(s)-proxy and
        juju-no-proxy (Juju gives them to the charm as JUJU_CHARM_*), plus the cluster addresses, which never go
        through a proxy. The values may contain credentials: they go only into the Pebble layer, never into logs,
        status or action results."""
        if not self.config.get("use-juju-proxy"):
            return {}
        env: dict[str, str] = {}
        for name in ("HTTPS_PROXY", "HTTP_PROXY"):
            value = os.environ.get(f"JUJU_CHARM_{name}", "").strip()
            if value:
                env[name] = env[name.lower()] = value
        if not env:
            return {}
        no_proxy = [x.strip() for x in os.environ.get("JUJU_CHARM_NO_PROXY", "").split(",") if x.strip()]
        no_proxy += list(CLUSTER_NO_PROXY)
        if os.environ.get("KUBERNETES_SERVICE_HOST"):
            no_proxy.append(os.environ["KUBERNETES_SERVICE_HOST"])
        env["NO_PROXY"] = env["no_proxy"] = ",".join(dict.fromkeys(no_proxy))
        return env

    def _layer(self) -> ops.pebble.LayerDict:
        return {
            "summary": "Kaldrivon SMO Observability Connector",
            "services": {
                SERVICE: {
                    "override": "replace",
                    "summary": "connector",
                    "startup": "enabled",
                    "command": f"smo-observability run --config {CONF}",
                    "user-id": WORKLOAD_UID,
                    "group-id": WORKLOAD_UID,
                    "environment": {
                        "POD_NAME": self.unit.name.replace("/", "-"),
                        "PYTHONUNBUFFERED": "1",
                        **self._proxy_env(),
                    },
                    "kill-delay": "20s",  # time to delete the own subscription and give up the lease
                    "on-check-failure": {"alive": "restart"},
                }
            },
            "checks": {
                "alive": {
                    "override": "replace",
                    "level": "alive",
                    "period": "10s",
                    "threshold": 3,
                    "http": {"url": f"http://localhost:{HTTP_PORT}/healthz"},
                },
                "ready": {
                    "override": "replace",
                    "level": "ready",
                    "period": "15s",
                    "threshold": 4,
                    "http": {"url": f"http://localhost:{HTTP_PORT}/readyz"},
                },
            },
        }

    def _read(self, path: str) -> str:
        """Text of a file in the workload container."""
        with self.container.pull(path) as f:
            return str(f.read())

    def _push(self, path: str, content: str, secret: bool = False) -> bool:
        """Write a file only when it changed; return True when it did."""
        try:
            if self.container.exists(path) and self._read(path) == content:
                return False
        except ops.pebble.PathError:
            pass
        self.container.push(
            path,
            content,
            make_dirs=True,
            permissions=0o600 if secret else 0o640,
            user_id=WORKLOAD_UID,
            group_id=WORKLOAD_UID,
        )
        return True

    # ------------------------------------------------------------------ reconcile
    def _push_credentials(self, creds: dict) -> bool:
        """The secret's values the configuration uses, as files only the connector reads. True if any changed."""
        changed = False
        if self.config.get("oauth2-token-url"):
            changed |= self._push(f"{SECRETS}/client-secret", creds["client-secret"], secret=True)
        elif creds.get("token"):
            changed |= self._push(f"{SECRETS}/token", creds["token"], secret=True)
        if self.config.get("snmp-enabled"):
            for k in ("snmp-auth-key", "snmp-priv-key", "snmp-community"):
                if creds.get(k):
                    changed |= self._push(f"{SECRETS}/{k}", creds[k].strip() + "\n", secret=True)
        if creds.get("ves-password"):
            changed |= self._push(f"{SECRETS}/ves-password", creds["ves-password"], secret=True)
        if self.config.get("pm-sftp-host"):
            if creds.get("sftp-private-key"):
                changed |= self._push(
                    f"{SECRETS}/sftp-private-key", creds["sftp-private-key"].strip() + "\n", secret=True
                )
            else:
                changed |= self._push(f"{SECRETS}/sftp-password", creds["sftp-password"], secret=True)
        return changed

    def _reconcile(self, _event=None) -> None:
        if self._problems() or not self.container.can_connect():
            return
        creds, err = self._credentials()
        if err or creds is None:
            return
        cert, key = self._tls()
        self.dashboards.remove_non_builtin_dashboards()  # idempotent: optional dashboards are re-added below
        if self.config.get("cross-domain-dashboard"):
            try:
                self.dashboards.add_dashboard(Path(DASHBOARD_21).read_text(encoding="utf-8"))
            except OSError:
                logger.warning("optional dashboard 21 missing from the charm")
        changed = self._push_credentials(creds)
        if self.config.get("pm-streaming"):
            st = self._stream_secret()
            if not st:
                return  # the leader creates it; this unit waits for the peer data
            changed |= self._push(f"{SECRETS}/stream-target", st + "\n", secret=True)
        ca = self._trusted_pem()
        if ca:
            changed |= self._push(f"{CONF_DIR}/trusted-ca.pem", ca + "\n")
        if cert and key:
            changed |= self._push(f"{CONF_DIR}/tls/server.crt", cert)
            changed |= self._push(f"{CONF_DIR}/tls/server.key", key, secret=True)
        self.container.make_dir(STATE_DIR, make_parents=True, user_id=WORKLOAD_UID, group_id=WORKLOAD_UID)
        changed |= self._push(
            CONF,
            yaml.safe_dump(
                self.render(bool(creds.get("ves-password")), bool(cert and key), bool(creds.get("sftp-private-key"))),
                sort_keys=False,
            ),
        )
        self.container.add_layer(SERVICE, self._layer(), combine=True)
        if changed:
            logger.info("connector configuration, credentials or certificates changed: restarting the connector")
            self.container.restart(SERVICE)  # reads config, token and certificates at start
        else:
            self.container.replan()
        ports = [ops.Port("tcp", HTTP_PORT), ops.Port("tcp", TLS_PORT)]
        if self.config.get("snmp-enabled"):
            ports.append(ops.Port("udp", int(self.config["snmp-port"])))
        self.unit.set_ports(*ports)
        self.unit.set_workload_version(self._version() or "")

    def _version(self) -> str | None:
        try:
            out, _ = self.container.exec(["smo-observability", "--version"], timeout=10).wait_output()
            return out.strip()
        except PEBBLE_ERRORS as e:  # the version is informational; the status reports real problems
            logger.debug("could not read the connector version: %s", type(e).__name__)
            return None

    def _interface_statuses(self, ifs: dict) -> list[ops.StatusBase]:
        """Statuses from the connector's discovery result (collect-status keeps the most severe)."""
        out: list[ops.StatusBase] = []
        ok = sorted(k for k, v in ifs.items() if v.get("status") in ("supported", "listening"))
        bad = sorted(
            k
            for k, v in ifs.items()
            if v.get("status")
            in (
                "unauthorized",
                "unreachable",
                "tls_error",
                "error",
                "invalid",
                "rate_limited",
                "unavailable",
                "host_key_mismatch",
            )
        )
        if any(v.get("status") == "host_key_mismatch" for v in ifs.values()):
            out.append(
                ops.BlockedStatus("SFTP server's host key is not pm-sftp-host-key: compare it, then update the option")
            )

        # Nothing is collected until someone acts (trust the new certificate, or bring the management system back):
        # blocked, because it needs a human. Some interfaces failing while others work stays active ("degraded").
        # A certificate problem is only claimed for a host where no HTTPS interface works: while one does, its
        # certificate is trusted, and a TLS error on another interface of that host (a connection dropped
        # mid-answer) is a fault of that interface, shown as degraded. Unknown address: claimed, to be safe.
        def host(v: dict) -> str | None:
            return urllib.parse.urlsplit(str(v.get("url") or "")).netloc or None

        hosts_ok = {host(ifs[k]) for k in ok if k not in NOT_HTTPS} - {None}
        cert_bad = [k for k, v in ifs.items() if v.get("status") == "tls_error" and host(v) not in hosts_ok]
        if cert_bad:
            # with several addresses, name the one to check (the action's default is the first one)
            bad_host = host(ifs[cert_bad[0]])
            which = f" with url=https://{bad_host}" if bad_host and len(self._producer_urls()) > 1 else ""
            if self._trusted_pem():
                out.append(
                    ops.BlockedStatus(
                        "certificate changed or no longer trusted: compare the fingerprint, "
                        f"then run the trust-producer-certificate action{which}"
                    )
                )
            else:
                out.append(
                    ops.BlockedStatus(f"certificate not trusted: run the trust-producer-certificate action{which}")
                )
        if bad and not ok:
            out.append(
                ops.BlockedStatus("management system not reachable: run the check-connectivity action for the reason")
            )
        if bad:
            out.append(ops.ActiveStatus(f"degraded: {', '.join(bad)}"))
        if not ok and not bad:
            # just started: discovery has not found anything yet (not "0 available", which reads as a working setup)
            out.append(ops.WaitingStatus("connector discovering the management system's interfaces"))
        note = (
            "; SNMP v2c on: its community travels in clear text, prefer v3"
            if self.config.get("snmp-enabled") and self.config.get("snmp-allow-v2c")
            else ""
        )
        out.append(ops.ActiveStatus(f"{len(ok)} interface(s) available{note}"))
        return out

    def _on_collect_status(self, event: ops.CollectStatusEvent) -> None:
        for p in self._problems():
            event.add_status(ops.BlockedStatus(p))
        _, err = self._credentials()
        if err:
            event.add_status(ops.BlockedStatus(err))
        for opt in ("fault-subscribe", "pm-subscribe", "pm-streaming"):
            if self.config.get(opt) and not self._tls()[0]:
                event.add_status(ops.BlockedStatus(f"{opt} needs TLS: integrate with a tls-certificates provider"))
        if not self.container.can_connect():
            event.add_status(ops.WaitingStatus("waiting for the connector container"))
            return
        try:
            svc = self.container.get_service(SERVICE)
        except ops.ModelError:
            event.add_status(ops.WaitingStatus("connector not started"))
            return
        if not svc.is_running():
            event.add_status(ops.MaintenanceStatus("connector starting"))
            return
        caps = self._capabilities()
        if caps is None:
            event.add_status(ops.WaitingStatus("connector not answering yet"))
            return
        if not caps.get("leader"):
            event.add_status(ops.ActiveStatus("standby"))
            return
        for st in self._interface_statuses(caps.get("interfaces", {})):
            event.add_status(st)

    # ------------------------------------------------------------------ workload queries
    def _http(self, path: str, method: str = "GET") -> str | None:
        # The charm and workload containers share the pod's network namespace, so the charm asks the connector's
        # local HTTP endpoint directly (no exec into the workload). Never through a proxy: it is the same pod.
        req = urllib.request.Request(f"http://127.0.0.1:{HTTP_PORT}{path}", method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as r:
                return r.read().decode()
        except (urllib.error.URLError, OSError, ValueError) as e:  # not answering yet, or restarting
            logger.debug("connector did not answer %s %s: %s", method, path, type(e).__name__)
            return None

    def _capabilities(self) -> dict | None:
        out = self._http("/capabilities")
        try:
            return json.loads(out) if out else None
        except ValueError:
            return None

    def _cli(self, *args: str) -> str:
        proc = self.container.exec(["smo-observability", *args, "--config", CONF], timeout=60)
        try:
            out, _ = proc.wait_output()
        except ops.pebble.ExecError as e:
            out = (e.stdout or "") + (e.stderr or "")
        return out

    def _need_workload(self, event: ops.ActionEvent) -> bool:
        if not self.container.can_connect():
            event.fail("workload container not reachable")
            return False
        return True

    # ------------------------------------------------------------------ actions (all read-only toward the producer)
    def _act_check_connectivity(self, event: ops.ActionEvent) -> None:
        if self._need_workload(event):
            event.set_results({"result": self._cli("check")})

    def _act_discover_capabilities(self, event: ops.ActionEvent) -> None:
        if self._need_workload(event):
            event.set_results({"result": self._cli("discover")})

    def _act_draft_snmp_mapping(self, event: ops.ActionEvent) -> None:
        if not self._need_workload(event):
            return
        text = str(event.params.get("mibs") or "")
        if "DEFINITIONS" not in text:
            event.fail("mibs holds no MIB module (expected text with 'DEFINITIONS ::= BEGIN')")
            return
        path = f"{STATE_DIR}/mib-draft/input.mib"
        self.container.push(path, text, make_dirs=True, permissions=0o600)
        proc = self.container.exec(["smo-observability", "snmp-draft-mapping", path], timeout=60)
        try:
            out, _ = proc.wait_output()
        except ops.pebble.ExecError as e:
            event.fail(((e.stdout or "") + (e.stderr or ""))[-2000:])
            return
        finally:
            self.container.remove_path(f"{STATE_DIR}/mib-draft", recursive=True)
        event.set_results({"mapping": out})

    def _act_validate_config(self, event: ops.ActionEvent) -> None:
        if self._need_workload(event):
            event.set_results({"result": self._cli("validate")})

    def _act_show_enabled_interfaces(self, event: ops.ActionEvent) -> None:
        """What the connector actually uses: its discovery result (also for interfaces found from smo-url), or the
        configuration when the connector is not answering."""
        cfg = self.render(False, bool(self._tls()[0]))
        src = cfg["source"]
        names = {
            "fault-mns": ("3gpp-fault-mns", "mns_root"),
            "file-data-reporting": ("3gpp-file-data-reporting-mns", "mns_root"),
            "prov-mns": ("3gpp-prov-mns", "mns_root"),
            "tmf642": ("tmf642-alarm-management", "tmf642_base"),
            "tmf639": ("tmf639-resource-inventory", "tmf639_base"),
            "alarm-list": ("3gpp-alarm-list", "mns_root"),
        }
        caps = self._capabilities()
        ifs = (caps or {}).get("interfaces", {})
        results = {
            "alarm-interface": (caps or {}).get("alarm_interface") or cfg["fault"]["interface"],
            "auth": "oauth2-client-credentials" if src.get("oauth2") else "static-token",
            "fault-subscription": str(cfg["fault"]["subscribe"]),
            "ves": str(cfg["ves"]["enabled"]),
            "intent-reports": str(len(cfg["intent"]["report_dns"])),
            "based-on": "connector discovery" if caps else "configuration only (connector not answering)",
        }
        seen = (caps or {}).get("callback_sources") or {}
        if seen:  # the addresses notifications came from, for callback-allowed-sources
            results["callback-senders-seen"] = ", ".join(sorted(seen))
        results["callback-allowed-sources"] = str(self.config.get("callback-allowed-sources") or "any")
        results["sftp-pm-files"] = (
            (
                "True"
                if ifs.get("sftp-pm-files", {}).get("status") == "supported"
                else f"False ({ifs.get('sftp-pm-files', {}).get('status', 'not_configured')})"
            )
            if caps
            else str(bool(cfg["pm_files"].get("sftp")))
        )
        results["snmp-fm-notifications"] = (
            (
                "True (listening)"
                if ifs.get("snmp-fm-notifications", {}).get("status") == "listening"
                else f"False ({ifs.get('snmp-fm-notifications', {}).get('status', 'not_configured')})"
            )
            if caps
            else str(bool(cfg.get("snmp", {}).get("enabled")))
        )
        results["r1-dme"] = (
            (
                "True"
                if ifs.get("r1-dme", {}).get("status") == "supported"
                else f"False ({ifs.get('r1-dme', {}).get('status', 'not_configured')})"
            )
            if caps
            else str(bool(cfg.get("r1")))
        )
        for key, (iface, option) in names.items():
            if caps:
                status = ifs.get(iface, {}).get("status", "not_configured")
                results[key] = "True" if status in ("supported", "listening") else f"False ({status})"
            elif src.get(option) or (
                option == "mns_root"
                and src.get("mns_roots", {}).get(
                    {"fault-mns": "fault", "file-data-reporting": "file_data_reporting"}.get(key, "provisioning")
                )
            ):
                results[key] = "True (configured, not checked yet)"
            elif src.get("url"):
                results[key] = "found from smo-url (not checked yet)"
            else:
                results[key] = "False"
        event.set_results(results)

    def _metrics_lines(self, prefixes: tuple[str, ...]) -> str:
        out = self._http("/metrics") or ""
        return "\n".join(line for line in out.splitlines() if line.startswith(prefixes) and not line.startswith("#"))

    def _act_show_collection_statistics(self, event: ops.ActionEvent) -> None:
        if self._need_workload(event):
            event.set_results(
                {
                    "result": self._metrics_lines(
                        (
                            "smo_interface_up",
                            "smo_collection_failures_total",
                            "smo_notifications_received_total",
                            "smo_pm_files_total",
                            "smo_r1_items_total",
                            "smo_snmp_notifications_total",
                            "smo_pm_series",
                            "smo_stream_connections",
                            "smo_stream_units_total",
                            "smo_alarms_active{",
                            "smo_leader",
                        )
                    )
                }
            )

    def _act_show_subscription_status(self, event: ops.ActionEvent) -> None:
        if self._need_workload(event):
            event.set_results(
                {
                    "result": self._metrics_lines(
                        (
                            "smo_subscription_active",
                            "smo_notifications_received_total",
                            "smo_alarm_reconcile_corrections_total",
                        )
                    )
                }
            )

    def _act_reconcile_alarms(self, event: ops.ActionEvent) -> None:
        if self._need_workload(event):
            event.set_results({"result": self._http("/admin/reconcile", "POST") or "no answer"})

    def _act_show_standards_coverage(self, event: ops.ActionEvent) -> None:
        caps = self._capabilities() or {}
        event.set_results(
            {
                "interfaces": json.dumps(
                    {
                        k: {"standard": v.get("standard"), "status": v.get("status")}
                        for k, v in (caps.get("interfaces") or {}).items()
                    }
                ),
                "note": "not_offered: the management system does not provide it; not_configured: "
                "turned off in the connector's configuration",
                **({"r1-dme-types": ", ".join(caps["r1_dme_types"])} if caps.get("r1_dme_types") else {}),
            }
        )

    def _fetch_certificate(self, url: str) -> dict:
        proc = self.container.exec(["smo-observability", "fetch-certificate", "--url", url], timeout=30)
        try:
            out, _ = proc.wait_output()
        except ops.pebble.ExecError as e:
            out = e.stdout or ""
        try:
            return json.loads(out)
        except ValueError:
            return {"error": (out or "no answer")[:300]}

    def _act_trust_producer_certificate(self, event: ops.ActionEvent) -> None:
        """Step 1 (no fingerprint): show the certificate the management system presents. Step 2: confirm it by
        passing its SHA-256 fingerprint, which the operator compares with the one the system itself shows."""
        if not self._need_workload(event):
            return
        urls = self._producer_urls()
        if not urls:
            event.fail("set smo-url first")
            return
        asked = str(event.params.get("url") or "").strip()
        if asked:
            u = urlsplit(asked)
            url = f"https://{u.netloc}" if u.scheme == "https" and u.netloc else ""
            if url not in urls:
                event.fail(f"url is one of the management system's configured addresses: {', '.join(urls)}")
                return
        else:
            url = urls[0]
        info = self._fetch_certificate(url)
        if info.get("error"):
            event.fail(f"could not read the certificate of {url}: {info['error']}")
            return
        trust = info["to_trust"]
        want = re.sub(r"[^0-9A-F]", "", str(event.params.get("fingerprint") or "").upper())
        have = re.sub(r"[^0-9A-F]", "", trust["sha256_fingerprint"].upper())
        results = {
            "url": url,
            "subject": trust["subject"],
            "issuer": trust["issuer"],
            "kind": trust["kind"],
            "valid-until": str(trust["not_after"]),
            "sha256-fingerprint": trust["sha256_fingerprint"],
            "host-name-matches": str(info.get("host_name_matches")),
        }
        if info.get("warning"):
            results["warning"] = info["warning"]
        if len(urls) > 1:
            results["other-addresses"] = ", ".join(u for u in urls if u != url) + " (check each with url=...)"
        if not want:
            results["next-step"] = (
                "Compare sha256-fingerprint with the one the management system shows. If they are "
                f"the same, run: juju run {self.app.name}/leader trust-producer-certificate "
                + (f"url={url} " if len(urls) > 1 else "")
                + "fingerprint=<sha256-fingerprint>"
            )
            event.set_results(results)
            return
        if want != have:
            event.fail("the fingerprint does not match the certificate the system presents now; nothing was trusted")
            return
        rel = self.model.get_relation(PEER)
        if not self.unit.is_leader() or rel is None:
            event.fail(f"run this on the leader unit: juju run {self.app.name}/leader trust-producer-certificate ...")
            return
        pins = [p for p in self._pins() if p.get("url") != url]  # one per address: a new one replaces the old
        pins.append({"url": url, "sha256": trust["sha256_fingerprint"], "pem": info["pem"]})
        rel.data[self.app][PIN_KEY] = json.dumps(pins)
        self._reconcile()
        results["result"] = "trusted; the connector restarts with it"
        event.set_results(results)

    def _act_forget_producer_certificate(self, event: ops.ActionEvent) -> None:
        rel = self.model.get_relation(PEER)
        if not self.unit.is_leader() or rel is None:
            event.fail(f"run this on the leader unit: juju run {self.app.name}/leader forget-producer-certificate")
            return
        asked = str(event.params.get("url") or "").strip()
        origin = f"https://{urlsplit(asked).netloc}" if asked else ""
        pins = self._pins()
        gone = [p for p in pins if not origin or p.get("url") == origin]
        keep = [p for p in pins if p not in gone]
        if keep:
            rel.data[self.app][PIN_KEY] = json.dumps(keep)
        else:
            rel.data[self.app].pop(PIN_KEY, None)
        if self.container.can_connect() and not self._trusted_pem():
            try:
                self.container.remove_path(f"{CONF_DIR}/trusted-ca.pem")
            except ops.pebble.PathError:
                pass
        self._reconcile()
        event.set_results(
            {
                "result": "forgot " + ", ".join(f"{p.get('url')} {p.get('sha256')}" for p in gone)
                if gone
                else "no confirmed certificate was stored" + (f" for {origin}" if origin else "")
            }
        )

    def _act_diagnostic_report(self, event: ops.ActionEvent) -> None:
        cfg = self.render(False, bool(self._tls()[0]))  # paths only, never secret values
        event.set_results(
            {
                "config": yaml.safe_dump(cfg),
                "capabilities": json.dumps(self._capabilities() or {}),
                "statistics": self._metrics_lines(("smo_",)),
                "problems": "; ".join(self._problems()) or "none",
            }
        )


if __name__ == "__main__":  # pragma: nocover
    ops.main(SmoObservabilityCharm)
