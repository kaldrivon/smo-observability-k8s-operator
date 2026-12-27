"""Connector configuration.

One YAML file describes the source (where the standardized interfaces are) and which adapters run. Secrets are
never in that file: the bearer token is read from a file path (a mounted Kubernetes or Juju secret) or from the
environment variable named in `token_env`.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, HttpUrl, PrivateAttr, field_validator, model_validator


class Strict(BaseModel):
    model_config = {"extra": "forbid"}


class PathsConfig(Strict):
    """Resource names below MnSRoot. The defaults are the TS 28.532 names; a producer that publishes another
    MnS name or version for the same standard service can be followed here without code changes."""

    fault: str = Field("FaultSupervisionMnS", pattern=r"^[A-Za-z0-9_.-]+$")
    provisioning: str = Field("ProvMnS", pattern=r"^[A-Za-z0-9_.-]+$")
    file_data_reporting: str = Field("fileDataReportingMnS", pattern=r"^[A-Za-z0-9_.-]+$")
    fault_version: Optional[str] = Field(None, pattern=r"^v[0-9]{1,4}$")
    provisioning_version: Optional[str] = Field(None, pattern=r"^v[0-9]{1,4}$")
    file_data_reporting_version: Optional[str] = Field(None, pattern=r"^v[0-9]{1,4}$")


class MnsRootsConfig(Strict):
    """A separate MnSRoot for one 3GPP management service, for a system that offers its MnSs at different addresses
    (another host, port or path). Unset: the service is below `source.mns_root`."""

    fault: Optional[HttpUrl] = Field(None, description="MnSRoot of the Fault Supervision MnS")
    provisioning: Optional[HttpUrl] = Field(None, description="MnSRoot of the Provisioning MnS (inventory, intents, "
                                            "the TS 28.111 alarm list)")
    file_data_reporting: Optional[HttpUrl] = Field(None, description="MnSRoot of the file data reporting MnS")

    @field_validator("fault", "provisioning", "file_data_reporting")
    @classmethod
    def _https(cls, v):
        if v is not None and v.scheme != "https":
            raise ValueError("management interfaces must use https")
        return v


MNS_KINDS = ("fault", "provisioning", "file_data_reporting")


class OAuth2Config(Strict):
    """OAuth 2.0 client credentials grant (RFC 6749 4.4). Replaces token_file / token_env when set."""

    token_url: HttpUrl
    client_id: str = Field(min_length=1, max_length=256)
    client_secret_file: Path
    scope: Optional[str] = Field(None, max_length=1024)
    auth_method: Literal["client_secret_basic", "client_secret_post"] = "client_secret_basic"

    @field_validator("token_url")
    @classmethod
    def _https(cls, v):
        if v.scheme != "https":
            raise ValueError("the token endpoint must use https")
        return v


# Where the standards place each interface below the system's address (TS 32.158 MnSRoot; TM Forum API paths).
STANDARD_PATHS = {
    "mns_root": "/3GPPManagement",
    "tmf639_base": "/tmf-api/resourceInventoryManagement/v4",
    "tmf642_base": "/tmf-api/alarm/v4",
}


class SourceConfig(Strict):
    """One standards-based management system (an SMO, OSS or NMS)."""

    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$",
                    description="Short name used as the `source` label on every metric and event.")
    url: Optional[HttpUrl] = Field(None, description="Address of the management system, e.g. https://smo.example. "
                                   "Fills in the standard locations of MnSRoot (/3GPPManagement), TMF639 and TMF642 "
                                   "that are not given; the ones the system does not offer are dropped at start-up.")
    mns_root: Optional[HttpUrl] = Field(None, description="3GPP MnSRoot, e.g. https://smo:8443/3GPPManagement")
    mns_version: str = Field("v1800", pattern=r"^v[0-9]{3,4}$",
                             description="MnS version path segment (TS 32.158); the producer decides it.")
    paths: PathsConfig = Field(default_factory=PathsConfig)
    mns_roots: MnsRootsConfig = Field(default_factory=MnsRootsConfig,
                                      description="Optional MnSRoot per 3GPP service where they are not all below "
                                      "mns_root.")
    tmf642_base: Optional[HttpUrl] = Field(None, description="TMF642 base, e.g. https://smo:8443/tmf-api/alarm/v4")
    tmf639_base: Optional[HttpUrl] = Field(None, description="TMF639 base, e.g. https://smo:8443/tmf-api/resourceInventoryManagement/v4")
    token_file: Optional[Path] = None
    token_env: Optional[str] = None
    oauth2: Optional[OAuth2Config] = None
    ca_file: Optional[Path] = Field(None, description="CA bundle used to verify the producer. System CAs when unset.")
    client_cert_file: Optional[Path] = None
    client_key_file: Optional[Path] = None
    timeout_s: float = Field(10.0, gt=0, le=120)
    max_concurrency: int = Field(4, ge=1, le=64)

    _derived: set = PrivateAttr(default_factory=set)

    @field_validator("url", "mns_root", "tmf639_base", "tmf642_base")
    @classmethod
    def _https(cls, v):
        if v is not None and v.scheme != "https":
            raise ValueError("management interfaces must use https")
        return v

    @model_validator(mode="after")
    def _pair(self):
        if bool(self.client_cert_file) != bool(self.client_key_file):
            raise ValueError("client_cert_file and client_key_file are set together")
        if self.oauth2 and (self.token_file or self.token_env):
            raise ValueError("use either oauth2 or token_file / token_env, not both")
        if self.url is not None:
            base = str(self.url).rstrip("/")
            for field, path in STANDARD_PATHS.items():
                if getattr(self, field) is None:
                    object.__setattr__(self, field, HttpUrl(base + path))
                    self._derived.add(field)
        return self

    @property
    def has_management_system(self) -> bool:
        return bool(self.mns_root or self.tmf639_base or self.tmf642_base
                    or any(getattr(self.mns_roots, k) for k in MNS_KINDS))

    def mns_root_for(self, kind: str) -> Optional[HttpUrl]:
        """MnSRoot of one 3GPP service (fault | provisioning | file_data_reporting): its own when given, else
        mns_root."""
        return getattr(self.mns_roots, kind) or self.mns_root

    @property
    def derived(self) -> set:
        """Fields filled in from `url` (not given explicitly)."""
        return set(self._derived)

    def mns_base(self, kind: str) -> str:
        """{MnSRoot}/{MnS name}/{MnS version} for kind fault | provisioning | file_data_reporting."""
        name = getattr(self.paths, kind)
        ver = getattr(self.paths, f"{kind}_version") or self.mns_version
        return f"{str(self.mns_root_for(kind)).rstrip('/')}/{name}/{ver}"

    def token(self) -> Optional[str]:
        if self.token_file:
            return self.token_file.read_text(encoding="utf-8").strip() or None
        if self.token_env:
            return (os.environ.get(self.token_env) or "").strip() or None
        return None


class FaultConfig(Strict):
    enabled: bool = True
    interface: Literal["auto", "3gpp-fault-mns", "3gpp-alarm-list", "tmf642-alarm-management"] = Field(
        "auto", description="Which standard to read alarms from: 3GPP TS 28.532 Fault Supervision MnS "
                            "(needs source.mns_root), the 3GPP TS 28.111 alarm list read with the Provisioning MnS "
                            "(Rel-18 onwards and O-RAN R1 fault management; needs source.mns_root and "
                            "fault.alarm_list_dn), TM Forum TMF642 (needs source.tmf642_base), or auto: the 3GPP Fault "
                            "MnS when the system offers it, else the alarm list when alarm_list_dn is set and the "
                            "system offers it, else TMF642 (decided at start-up).")
    alarm_list_dn: Optional[str] = Field(None, pattern=r"^[A-Za-z][A-Za-z0-9-]*=[^,]+(,[A-Za-z][A-Za-z0-9-]*=[^,]+)*$",
                                         description="DN of the object whose TS 28.111 AlarmList is read (for example "
                                                     "SubNetwork=1), or of the AlarmList itself (…,AlarmList=1). "
                                                     "',AlarmList=1' is added when the DN does not end in an AlarmList.")
    alarm_list_covers_all: bool = Field(False, description="The alarm list at alarm_list_dn holds every alarm of the "
                                        "system (for example a top-level list), so it is compared alarm by alarm with "
                                        "the other interfaces that hold every alarm (R1 alarm records). Off: only "
                                        "severity and acknowledgement of alarms both report are compared.")
    poll_interval_s: int = Field(60, ge=10, le=3600, description="Full alarm-list reconciliation period.")
    subscribe: bool = Field(False, description="Create the connector's own FaultMnS subscription (needs a token "
                                               "the producer allows to subscribe). Off by default.")
    callback_base_url: Optional[HttpUrl] = Field(None, description="How the producer reaches this connector.")
    nf_label: bool = Field(True, description="Add the ManagedElement DN as `nf` label on alarm counts.")

    @model_validator(mode="after")
    def _cb(self):
        if self.subscribe and not self.callback_base_url:
            raise ValueError("fault.subscribe needs fault.callback_base_url")
        if self.callback_base_url is not None and self.callback_base_url.scheme != "https":
            raise ValueError("fault.callback_base_url must be https: the callback secret and the notifications "
                             "cross the network")
        return self


class InventoryConfig(Strict):
    enabled: bool = True
    interval_s: int = Field(300, ge=30, le=86400)
    use_tmf639: bool = True
    dns: list[str] = Field(default_factory=list, description="Extra ManagedElement DNs to read over ProvMnS.")
    container_dns: list[str] = Field(default_factory=list,
                                     description="SubNetwork / MeContext DNs whose ManagedElements are enumerated with a "
                                                 "scoped ProvMnS read (TS 28.532 getMOIAttributes, TS 28.622 "
                                                 "containment). Lets a 3GPP-only producer serve the NF list.")
    container_scope_level: int = Field(3, ge=1, le=10, description="scopeLevel for those reads (nesting depth)")
    attribute_allowlist: list[str] = Field(
        default_factory=lambda: ["administrativeState", "operationalState", "availabilityStatus", "userLabel",
                                 "vendorName", "swVersion", "managedElementTypeList", "locationName"])


class SftpConfig(Strict):
    """Measurement files (TS 32.435 XML, optionally gzip) exported by the management system to an SFTP directory.
    Read only: the connector lists and reads; it never writes, renames or deletes there."""
    enabled: bool = False
    host: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9.:_-]+$")
    port: int = Field(22, ge=1, le=65535)
    username: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9._@-]+$")
    password_file: Optional[Path] = None
    private_key_file: Optional[Path] = None
    host_key_sha256: Optional[str] = Field(None, pattern=r"^SHA256:[A-Za-z0-9+/=]{20,}$",
                                           description="The server's host key fingerprint (OpenSSH form "
                                                       "SHA256:<base64>, as ssh-keyscan | ssh-keygen -lf - shows). "
                                                       "Required: a server with another key is refused.")
    directory: str = Field(".", max_length=1024)
    patterns: list[str] = Field(default_factory=lambda: ["*.xml", "*.xml.gz"],
                                description="File name patterns (fnmatch) to read.")
    interval_s: int = Field(300, ge=30, le=86400)

    @model_validator(mode="after")
    def _complete(self):
        if self.enabled:
            missing = [f for f in ("host", "username", "host_key_sha256") if not getattr(self, f)]
            if missing:
                raise ValueError(f"pm_files.sftp needs {', '.join(missing)}")
            if not (self.password_file or self.private_key_file):
                raise ValueError("pm_files.sftp needs password_file or private_key_file")
        return self


class PmFilesConfig(Strict):
    enabled: bool = True
    sftp: SftpConfig = Field(default_factory=SftpConfig)
    subscribe: bool = Field(False, description="Create the connector's own file data reporting subscription "
                                               "(notifyFileReady, TS 28.532): a file is fetched as soon as it is "
                                               "announced; listing every interval_s stays as the safety net. Needs "
                                               "fault.callback_base_url (the address the producer reaches) and a token "
                                               "the producer allows to subscribe.")
    interval_s: int = Field(300, ge=30, le=86400)
    lookback_s: int = Field(3600, ge=300, le=7 * 86400)
    max_file_bytes: int = Field(20_000_000, ge=10_000, le=200_000_000)
    job_ids: list[str] = Field(default_factory=list,
                               description="Read only the files whose FileInfo names one of these jobs (jobId, "
                                           "TS 28.532 listAvailableFiles and notifyFileReady); files of other jobs, "
                                           "and files without a jobId, are counted and skipped. Empty: every file. "
                                           "Use it when several jobs make files with the same values.")
    allowed_file_hosts: list[str] = Field(default_factory=list,
                                          description="Hosts besides the MnSRoot host that fileLocation may point to "
                                                      "(same TLS trust; the token only with "
                                                      "send_token_to_file_hosts).")
    send_token_to_file_hosts: bool = Field(False, description="Also send the management system's token to the hosts "
                                           "in allowed_file_hosts. Off: those hosts get no credentials.")
    rewrite_file_hosts: list[str] = Field(default_factory=list,
                                          description="Hosts in fileLocation that are fetched through the MnSRoot "
                                                      "host and port instead (NAT, proxies, or a producer that names "
                                                      "itself by an address its certificate does not cover). Only "
                                                      "the path of the location is kept.")


class VesConfig(Strict):
    enabled: bool = False
    accept_fault: bool = Field(False, description="Also keep VES fault events as alarms (a separate alarm set, "
                                                  "source label '<id>-ves'). Off: avoids counting alarms the "
                                                  "Fault Supervision MnS already reports.")
    basic_auth_user: Optional[str] = None
    basic_auth_password_file: Optional[Path] = None
    allow_unauthenticated: bool = Field(False, description="Accept VES events without HTTP Basic credentials. Anyone "
                                        "who reaches the callback port could then inject events: only for a closed "
                                        "lab.")

    @model_validator(mode="after")
    def _auth(self):
        if self.enabled and not (self.basic_auth_user and self.basic_auth_password_file) \
                and not self.allow_unauthenticated:
            raise ValueError("ves.enabled needs ves.basic_auth_user and ves.basic_auth_password_file "
                             "(or ves.allow_unauthenticated: true, for a closed lab only)")
        return self


class IntentConfig(Strict):
    enabled: bool = False
    interval_s: int = Field(300, ge=30, le=86400)
    report_dns: list[str] = Field(default_factory=list,
                                  description="IntentReport DNs, e.g. SubNetwork=1,IntentHandlingFunction=1,IntentReport=7")


class CardinalityConfig(Strict):
    max_pm_series: int = Field(20000, ge=100, le=2_000_000)
    max_alarm_series: int = Field(1000, ge=0, le=100_000, description="Active alarms exported one by one "
                                  "(smo_alarm_active_raised_timestamp_seconds, the active alarm list in Grafana), "
                                  "most severe and newest first. 0: none (counts only).")
    pm_per_object: bool = Field(True, description="Keep the measured object (cell etc.) as the `object` label. "
                                                  "Off: only NF-level measurements are kept; nothing is aggregated, "
                                                  "because an aggregation rule is not known for every measurement.")
    measurement_allowlist: list[str] = Field(default_factory=list,
                                             description="Measurement names or prefixes ending in '*'. Empty: all.")


class ServerConfig(Strict):
    """`port`: plain HTTP for /metrics, /healthz, /readyz, /capabilities (cluster-internal scraping).
    `tls_port`: HTTPS for notification callbacks (and health), used when a certificate is configured. Without a
    certificate the callbacks are served on `port` too, which is only acceptable in a closed lab."""

    host: str = "0.0.0.0"
    port: int = Field(8080, ge=1, le=65535)
    tls_port: int = Field(8443, ge=1, le=65535)
    tls_cert_file: Optional[Path] = None
    tls_key_file: Optional[Path] = None
    max_body_bytes: int = Field(2_000_000, ge=10_000, le=50_000_000)
    callback_allowed_sources: list[str] = Field(default_factory=list, description="Addresses or networks (CIDR) "
                                                "that may send notifications, streams and VES events. Empty: any "
                                                "sender that knows the callback secret (or the VES credentials).")

    @field_validator("callback_allowed_sources")
    @classmethod
    def _cb_nets(cls, v):
        import ipaddress
        for n in v:
            ipaddress.ip_network(n, strict=False)
        return v


class CoordinationConfig(Strict):
    mode: Literal["single", "kubernetes-lease"] = "single"
    lease_name: str = "smo-observability"
    namespace: Optional[str] = None
    lease_duration_s: int = Field(15, ge=5, le=300)


class StreamingConfig(Strict):
    """TS 28.532 streaming data reporting, consumer side (performance streams, TS 28.550 Annex I GPB units).
    The connector does not create the PerfMetricJob: an operator creates it with
    reportingCtrl.streamTarget = the connector's stream target (`smo-observability stream-target`)."""
    enabled: bool = False
    path_token_file: Optional[Path] = Field(None, description="File holding the random path segment of the stream "
                                            "target (TS 28.532 streaming has no consumer credentials). It must "
                                            "stay the same across restarts because the job names it. Unset: kept "
                                            "in state_dir, created on first start.")
    max_streams: int = Field(5000, ge=1, le=100000, description="Streams (measured objects) kept per connection.")
    max_frame_bytes: int = Field(1_000_000, ge=1_000, le=50_000_000)


OID_PATTERN = r"^[0-9]+(\.[0-9]+)+$"
# IETF RFC 3877 (ALARM-MIB, mib-2 118): the standard SNMP alarm notifications. Other agents (an element manager's
# FM SNMP northbound interface, a network function) are described by a mapping from their own MIB.
RFC3877_ACTIVE_STATE = "1.3.6.1.2.1.118.0.2"          # alarmActiveState
RFC3877_CLEAR_STATE = "1.3.6.1.2.1.118.0.3"           # alarmClearState
RFC3877_RESOURCE_ID = "1.3.6.1.2.1.118.1.2.2.1.10"    # alarmActiveResourceId
RFC3877_MODEL_POINTER = "1.3.6.1.2.1.118.1.2.2.1.13"  # alarmActiveModelPointer
ITU_SEVERITIES = {"1": "CLEARED", "2": "INDETERMINATE", "3": "CRITICAL", "4": "MAJOR", "5": "MINOR", "6": "WARNING"}


class SnmpFields(Strict):
    """Which varbind carries what. Each value is a varbind OID; a varbind matches it exactly or as a prefix (the
    column OID of a table: the instance index follows)."""
    alarm_id: Optional[str] = Field(None, pattern=OID_PATTERN, description="Alarm identifier, when the MIB has one. "
                                                                         "Unset: the alarm is identified by `identity`.")
    managed_object: Optional[str] = Field(RFC3877_RESOURCE_ID, pattern=OID_PATTERN)
    severity: Optional[str] = Field(None, pattern=OID_PATTERN)
    specific_problem: Optional[str] = Field(RFC3877_MODEL_POINTER, pattern=OID_PATTERN)
    probable_cause: Optional[str] = Field(None, pattern=OID_PATTERN)
    event_type: Optional[str] = Field(None, pattern=OID_PATTERN)
    additional_text: Optional[str] = Field(None, pattern=OID_PATTERN)
    event_time: Optional[str] = Field(None, pattern=OID_PATTERN, description="A DateAndTime varbind. Unset: the "
                                                                           "time the notification was received.")


class SnmpMapping(Strict):
    """How the agent's notifications become alarms. The defaults are IETF RFC 3877 (ALARM-MIB)."""
    raise_notifications: list[str] = Field(default_factory=lambda: [RFC3877_ACTIVE_STATE],
                                           description="snmpTrapOID values that raise or change an alarm")
    clear_notifications: list[str] = Field(default_factory=lambda: [RFC3877_CLEAR_STATE])
    heartbeat_notifications: list[str] = Field(default_factory=list, description="Notifications that only show "
                                                                                 "the agent is alive")
    severity_by_notification: dict[str, str] = Field(default_factory=dict, description="For MIBs with one "
                                                     "notification per severity: snmpTrapOID → severity")
    severity_values: dict[str, str] = Field(default_factory=lambda: dict(ITU_SEVERITIES), description="Severity "
                                            "varbind value → X.733 severity (default: ITU ItuPerceivedSeverity)")
    fields: SnmpFields = Field(default_factory=SnmpFields)
    identity: list[Literal["managed_object", "specific_problem", "probable_cause", "event_type"]] = Field(
        default_factory=lambda: ["managed_object", "specific_problem", "probable_cause", "event_type"],
        description="Fields that identify an alarm when `fields.alarm_id` is unset (raise and clear must match)")

    @field_validator("raise_notifications", "clear_notifications", "heartbeat_notifications")
    @classmethod
    def _oids(cls, v):
        import re
        for o in v:
            if not re.match(OID_PATTERN, o):
                raise ValueError(f"not an OID: {o!r}")
        return v

    @field_validator("severity_by_notification", "severity_values")
    @classmethod
    def _severities(cls, v):
        allowed = set(ITU_SEVERITIES.values())
        for k, sev in v.items():
            if str(sev).upper() not in allowed:
                raise ValueError(f"{k}: severity must be one of {sorted(allowed)}")
        return {str(k): str(sev).upper() for k, sev in v.items()}

    @model_validator(mode="after")
    def _distinct(self):
        if set(self.raise_notifications) & set(self.clear_notifications):
            raise ValueError("a notification cannot both raise and clear (use severity_values for one with a "
                             "severity varbind that can be cleared)")
        return self


class SnmpV3User(Strict):
    name: str = Field(min_length=1, max_length=32)
    auth_protocol: Literal["SHA", "SHA-224", "SHA-256", "SHA-384", "SHA-512"] = "SHA-256"
    auth_key_file: Path
    priv_protocol: Literal["AES-128", "AES-192", "AES-256"] = "AES-128"
    priv_key_file: Path
    engine_id: Optional[str] = Field(None, pattern=r"^(0x)?[0-9A-Fa-f]{10,64}$", description="The sending agent's "
                                     "snmpEngineID (hex). Needed for traps; informs work without it.")


class SnmpConfig(Strict):
    """SNMP fault notifications (traps and informs) from an agent: an element manager's FM SNMP northbound
    interface or a network function. Read only: the connector receives, it never sends a SET."""
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = Field(1162, ge=1, le=65535, description="UDP port. 162 needs privileges the container does not have.")
    v3_user: Optional[SnmpV3User] = Field(None, description="SNMPv3 with authentication and privacy (authPriv)")
    v2c_community_file: Optional[Path] = Field(None, description="SNMPv2c community. v2c sends it in clear text: "
                                               "use only on a trusted network. SNMPv1 is never accepted.")
    allowed_sources: list[str] = Field(default_factory=list, description="Sender addresses or networks (CIDR) "
                                       "accepted. Empty: any sender with valid credentials.")
    heartbeat_timeout_s: int = Field(0, ge=0, le=86400, description="Report the interface down when nothing "
                                     "arrives for this long (0: off). Use with heartbeat notifications.")
    mapping: SnmpMapping = Field(default_factory=SnmpMapping)

    @field_validator("allowed_sources")
    @classmethod
    def _nets(cls, v):
        import ipaddress
        for n in v:
            ipaddress.ip_network(n, strict=False)
        return v

    @model_validator(mode="after")
    def _credentials(self):
        if self.enabled and not (self.v3_user or self.v2c_community_file):
            raise ValueError("snmp.enabled needs snmp.v3_user or snmp.v2c_community_file")
        return self


class R1Config(Strict):
    """O-RAN R1 data management and exposure, consumer side (R1AP clause 7): data requests for the listed DME types,
    pulled over HTTP. Items in a published standard format are used (TS 28.111 AlarmRecords, VES 7.x events); others
    are counted. Writes: only the connector's own data jobs (created and deleted every interval)."""
    enabled: bool = False
    api_root: Optional[HttpUrl] = Field(None, description="R1 apiRoot, e.g. https://smo.example. Default: source.url.")
    dme_type_ids: list[str] = Field(default_factory=list,
                                    description="DME types to request, '{namespace}:{name}:{version}'. Empty: only "
                                                "discover what the SMO offers (shown by show-standards-coverage).")
    production_job_definition: dict = Field(default_factory=dict,
                                            description="productionJobDefinition sent with each request (its schema "
                                                        "is the DME type's dataProductionSchema).")
    interval_s: int = Field(300, ge=30, le=86400)

    @field_validator("api_root")
    @classmethod
    def _https(cls, v):
        if v is not None and v.scheme != "https":
            raise ValueError("r1.api_root must be https")
        return v


class Settings(Strict):
    source: SourceConfig
    r1: R1Config = Field(default_factory=R1Config)
    snmp: SnmpConfig = Field(default_factory=SnmpConfig)
    fault: FaultConfig = Field(default_factory=FaultConfig)
    inventory: InventoryConfig = Field(default_factory=InventoryConfig)
    pm_files: PmFilesConfig = Field(default_factory=PmFilesConfig)
    ves: VesConfig = Field(default_factory=VesConfig)
    intent: IntentConfig = Field(default_factory=IntentConfig)
    cardinality: CardinalityConfig = Field(default_factory=CardinalityConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    coordination: CoordinationConfig = Field(default_factory=CoordinationConfig)
    streaming: StreamingConfig = Field(default_factory=StreamingConfig)
    state_dir: Optional[Path] = Field(None, description="Small state kept across process restarts (the connector's "
                                                       "own subscription URL, so an orphan left by a crash is "
                                                       "deleted at the next start). Unset: nothing persisted.")
    stale_after_s: int = Field(900, ge=60, le=86400)
    pm_late_window_s: int = Field(7200, ge=0, le=172800, description="0: no limit. PM values whose period ended longer ago "
                                  "than this are not exported (counted in smo_pm_values_too_late): Prometheus "
                                  "stores them only within its out_of_order_time_window, so set both the same. A "
                                  "network function that delivers every N hours needs N hours plus a margin.")
    scrape_interval_s: int = Field(60, ge=5, le=600, description="How often Prometheus reads /metrics. PM values "
                                   "that arrive together are exposed one after the other, each for 2.5 scrapes.")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def _fault_source(self):
        if not self.source.has_management_system and not self.snmp.enabled:
            raise ValueError("give source.url, or at least one of source.mns_root, mns_roots, tmf639_base or tmf642_base "
                             "(or only snmp.enabled, for SNMP fault notifications alone)")
        if self.fault.enabled and self.fault.interface == "tmf642-alarm-management" and not self.source.tmf642_base:
            raise ValueError("fault.interface tmf642-alarm-management needs source.tmf642_base")
        if self.fault.enabled and self.fault.interface == "3gpp-fault-mns" and not self.source.mns_root_for("fault"):
            raise ValueError("fault.interface 3gpp-fault-mns needs source.mns_root, mns_roots.fault or source.url")
        if self.fault.enabled and self.fault.interface == "3gpp-alarm-list":
            if not self.source.mns_root_for("provisioning") or not self.fault.alarm_list_dn:
                raise ValueError("fault.interface 3gpp-alarm-list needs source.mns_root, mns_roots.provisioning or "
                                 "source.url, and fault.alarm_list_dn")
            if self.fault.subscribe:
                raise ValueError("fault.subscribe is not available with 3gpp-alarm-list (the alarm list is polled)")
        if self.r1.enabled and not self.r1.api_root:
            if not self.source.url:
                raise ValueError("r1.enabled needs r1.api_root or source.url")
            object.__setattr__(self.r1, "api_root", self.source.url)
        if self.pm_files.subscribe and not self.fault.callback_base_url:
            raise ValueError("pm_files.subscribe needs fault.callback_base_url (how the producer reaches the connector)")
        if self.streaming.enabled and not self.fault.callback_base_url:
            raise ValueError("streaming.enabled needs fault.callback_base_url (the stream target is built from it)")
        if self.streaming.enabled and not (self.streaming.path_token_file or self.state_dir):
            raise ValueError("streaming.enabled needs streaming.path_token_file or state_dir (the stream target "
                             "must stay the same across restarts)")
        return self

    def fault_interface(self) -> str:
        """The alarm interface in use. `auto` before start-up probing: 3GPP when MnSRoot is known, else TMF642."""
        if self.fault.interface != "auto":
            return self.fault.interface
        if self.source.mns_root or not self.source.tmf642_base:
            return "3gpp-fault-mns"          # without MnSRoot no alarm adapter runs at all
        return "tmf642-alarm-management"


def load(path: str | Path) -> Settings:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return Settings.model_validate(data)
