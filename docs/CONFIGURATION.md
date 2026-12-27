# Configuration

One YAML file (`--config`). Validated strictly: unknown keys are errors. Secrets never go in it: they are read
from files (mounted Kubernetes / Juju secrets). Check a file with `smo-observability validate --config <file>`.
Under Juju the charm writes this file from `juju config` options (charm option names in brackets).

## `source` — the management system

| Key | Default | Meaning |
|---|---|---|
| `id` [source-id] | required | Short name, becomes the `source` label |
| `url` [smo-url] | — | The system's https address, e.g. `https://smo.example`. Fills in `mns_root` (`/3GPPManagement`), `tmf639_base` (`/tmf-api/resourceInventoryManagement/v4`) and `tmf642_base` (`/tmf-api/alarm/v4`) where they are not given. At start-up each filled-in location is asked once (read-only); the ones that answer "not offered" (404/405/501) are dropped |
| `mns_root` [mns-root] | — | 3GPP MnSRoot, https only, e.g. `https://smo:8770/3GPPManagement` |
| `mns_version` [mns-version] | `v1800` | MnS version path segment the producer uses |
| `paths.fault` [fault-mns-name] | `FaultSupervisionMnS` | Fault MnS resource name |
| `paths.provisioning` | `ProvMnS` | |
| `paths.file_data_reporting` | `fileDataReportingMnS` | |
| `paths.*_version` | `mns_version` | Per-service version when they differ |
| `mns_roots.fault` [fault-mns-root] | `mns_root` | MnSRoot of the Fault Supervision MnS when the system offers it at another address (host, port or path), https only |
| `mns_roots.provisioning` [prov-mns-root] | `mns_root` | MnSRoot of the Provisioning MnS (inventory, intent reports, TS 28.111 alarm list) at an address of its own |
| `mns_roots.file_data_reporting` [file-data-mns-root] | `mns_root` | MnSRoot of the file data reporting MnS at an address of its own. PM files may also be fetched from its host |
| `tmf639_base` [tmf639-base] | — | TMF639 base URL, https only |
| `tmf642_base` [tmf642-base] | — | TMF642 base URL, https only (alarm source alternative) |
| `token_file` / `token_env` | — | Static bearer token location (file preferred) |
| `oauth2.token_url` [oauth2-token-url] | — | OAuth 2.0 token endpoint (https). Replaces the static token |
| `oauth2.client_id` [oauth2-client-id] | — | |
| `oauth2.client_secret_file` | — | File with the client secret (charm: secret key `client-secret`) |
| `oauth2.scope` [oauth2-scope] | — | Space-separated scopes |
| `oauth2.auth_method` [oauth2-auth-method] | `client_secret_basic` | or `client_secret_post` (RFC 6749 2.3.1) |
| `ca_file` [trusted-ca] | system CAs | CA or pinned server certificate that the producer's certificate must chain to. Verification (chain, validity, host name) cannot be disabled. Under Juju, the `trust-producer-certificate` action fills this in |
| `client_cert_file`, `client_key_file` | — | Mutual TLS toward the producer |
| `timeout_s` | 10 | Per request |
| `max_concurrency` | 4 | Parallel requests to the producer |

`url`, or at least one of `mns_root` / `mns_roots.*` / `tmf639_base` / `tmf642_base`, is required. Locations given
explicitly are never dropped. The credentials are sent to every address configured here and to no other. With `oauth2`, tokens are fetched with
the client credentials grant (RFC 6749 4.4), cached until 30 s before `expires_in`, and refreshed once after a 401.

## Adapters

| Key | Default | Meaning |
|---|---|---|
| `fault.enabled` | true | |
| `fault.interface` [fault-interface] | `auto` | Alarm source standard: `auto` (the 3GPP Fault MnS when the system offers it, else the TS 28.111 alarm list when `alarm_list_dn` is set and offered, else TMF642; decided at start-up), `3gpp-fault-mns`, `3gpp-alarm-list` or `tmf642-alarm-management` |
| `fault.alarm_list_dn` [alarm-list-dn] | — | DN whose TS 28.111 AlarmList is read with the Provisioning MnS (3GPP Release 18 onwards, where the Fault Supervision MnS was moved out of TS 28.532; also O-RAN R1 fault management, with `source.paths.provisioning_version: v1`). `,AlarmList=1` is added unless the DN names an AlarmList. Polled every `poll_interval_s`; `fault.subscribe` does not apply |
| `fault.alarm_list_covers_all` [alarm-list-covers-all] | false | The list at `alarm_list_dn` holds every alarm of the system (a top-level list). Then it is compared alarm by alarm with R1 alarm records: an alarm on one and missing from the other for 3 minutes or more is reported (`smo_alarm_data_problems{problem="missing_on_interface"}`, Loki `source.alarm_data_problem`). Leave false for a list of one part of the network. The Fault Supervision MnS and TMF642 always hold every alarm and are always compared |
| `fault.poll_interval_s` [fault-poll-interval] | 60 | Full alarm-list reconciliation; with a polled list (alarm list, or no subscription) how often changes are seen |
| (charm only) [metrics-scrape-interval] | 60 | Seconds between Prometheus reads of `/metrics` (10-300), sent to Prometheus with the scrape job. Dashboards lag the connector by up to this much |
| `fault.subscribe` [fault-subscribe] | false | Own subscription (opt-in): TS 28.532 `/subscriptions` or TMF642 `/hub` |
| `fault.callback_base_url` [callback-base-url] | — | How the producer reaches `:8443` |
| `fault.nf_label` | true | Per-NF alarm counts |
| `inventory.enabled` | true | |
| `inventory.interval_s` [inventory-interval] | 300 | Seconds between inventory reads. An alarm from a network function the inventory does not know reads it at once (at most once a minute) |
| `inventory.use_tmf639` | true | Enumerate NFs from TMF639 |
| `inventory.dns` [inventory-dns] | [] | Extra DNs for ProvMnS reads |
| `inventory.container_dns` [inventory-container-dns] | [] | SubNetwork / MeContext DNs: one scoped ProvMnS read lists their ManagedElements (no TMF639 needed) |
| `inventory.container_scope_level` | 3 | scopeLevel of that read (nesting depth) |
| `inventory.attribute_allowlist` | administrativeState, operationalState, availabilityStatus, userLabel, vendorName, swVersion, managedElementTypeList, locationName | Only these attributes are requested and kept |
| `pm_files.enabled` | true | |
| `pm_files.interval_s` [pm-interval] | 300 | |
| `pm_files.subscribe` [pm-subscribe] | false | Own notifyFileReady subscription (TS 28.532): a file is fetched as soon as it is announced; listing stays as the safety net. Needs `fault.callback_base_url` and a token the producer lets subscribe |
| `pm_files.lookback_s` | 3600 | Listing window |
| `pm_files.max_file_bytes` | 20 MB | Also bounds decompression |
| `pm_files.allowed_file_hosts` [pm-allowed-file-hosts] | [] | Extra hosts `fileLocation` may name (their certificate must verify; no token unless `send_token_to_file_hosts`) |
| `pm_files.job_ids` [pm-file-jobs, comma-separated] | [] | Read only files whose FileInfo `jobId` is one of these; others and files without a jobId are counted (`smo_pm_files_total{result="other_job"}`) and skipped. For producers where several jobs put the same values into files |
| `pm_files.send_token_to_file_hosts` [pm-send-token-to-file-hosts] | false | Also send the management system's token to those hosts. The token otherwise only goes to the management system's own addresses |
| `pm_files.rewrite_file_hosts` [pm-rewrite-file-hosts] | [] | Fetch these hosts' files through the MnSRoot host (NAT, certificate mismatch) |
| `pm_files.sftp.enabled` [pm-sftp-host set] | false | Read TS 32.435 files (`.xml`, `.xml.gz`) that the system exports to an SFTP directory. Read only: list and read, never write, rename or delete |
| `pm_files.sftp.host`, `.port` [pm-sftp-host, pm-sftp-port] | —, 22 | SFTP server |
| `pm_files.sftp.username` [pm-sftp-user] | — | |
| `pm_files.sftp.password_file` / `.private_key_file` [secret keys `sftp-password` / `sftp-private-key`] | — | One of the two |
| `pm_files.sftp.host_key_sha256` [pm-sftp-host-key] | — | Required: the server's host key fingerprint, `SHA256:<base64>` (`ssh-keyscan <host> \| ssh-keygen -lf -`). Another key is refused (status `host_key_mismatch`) |
| `pm_files.sftp.directory` [pm-sftp-directory], `.patterns` [pm-sftp-patterns] | `.`, `*.xml`, `*.xml.gz` | Where and which files. Files older than `pm_files.lookback_s` are skipped; each file is read once |
| `pm_files.sftp.interval_s` [pm-interval] | 300 | |
| `r1.enabled` [r1-dme-types set] | false | O-RAN R1 data management and exposure, consumer side (R1AP clause 7) |
| `r1.api_root` [r1-api-root] | `source.url` | R1 apiRoot (https) |
| `r1.dme_type_ids` [r1-dme-types] | [] | DME types to request, `{namespace}:{name}:{version}`. Each interval: one data request per type (ONE_TIME, PULL_HTTP); the connector creates its own data job, pulls the data and deletes the job. Items that are TS 28.111 alarm records (alarms, source `<id>-r1`, the whole active set) or VES 7.x events (measurements, faults; each event used once, also when a later answer repeats it, and faults only when no alarm-record type answers) are used; others are counted in `smo_r1_items_total{kind="unrecognized"}`. `show-standards-coverage` lists the types the system offers |
| `r1.production_job_definition` | {} | productionJobDefinition sent with each request |
| `r1.interval_s` [r1-interval] | 300 | |
| `ves.enabled` [ves-enabled] | false | VES receiver on `:8443` |
| `ves.basic_auth_user` [ves-user], `ves.basic_auth_password_file` | — | Expected sender credentials; required when `ves.enabled` |
| `ves.allow_unauthenticated` [ves-allow-unauthenticated] | false | Accept VES without credentials (closed lab only: anyone reaching the port could inject events) |
| `ves.accept_fault` | false | Also keep VES fault events (separate `<id>-ves` source) |
| `intent.enabled`, `intent.report_dns` [intent-report-dns], `intent.interval_s` | off | TS 28.312 IntentReport DNs |

## `snmp` — SNMP fault notifications

Traps and informs from an SNMP agent: an element manager's FM SNMP northbound interface, or a network function.
Receive only: the connector never sends a SET. Alarms go to their own set, source label `<id>-snmp`. With only
`snmp.enabled` (no `source.url`, `mns_root` or TMF base), the connector runs as an SNMP alarm receiver alone.

| Key [charm option] | Default | Meaning |
|---|---|---|
| `snmp.enabled` [snmp-enabled] | false | Listen for notifications |
| `snmp.host`, `snmp.port` [snmp-port] | `0.0.0.0`, 1162 | UDP address. Point the sender at this port (162 needs privileges the container does not have) |
| `snmp.v3_user.name` [snmp-v3-user] | — | SNMPv3 user; authentication and privacy (authPriv) are required, lower levels are refused |
| `snmp.v3_user.auth_protocol` [snmp-v3-auth-protocol], `.auth_key_file` [secret key `snmp-auth-key`] | SHA-256 | SHA, SHA-224, SHA-256, SHA-384, SHA-512 |
| `snmp.v3_user.priv_protocol` [snmp-v3-priv-protocol], `.priv_key_file` [secret key `snmp-priv-key`] | AES-128 | AES-128, AES-192, AES-256 |
| `snmp.v3_user.engine_id` [snmp-v3-engine-id] | — | The sender's snmpEngineID (hex). Needed for SNMPv3 traps; informs work without it |
| `snmp.v2c_community_file` [snmp-allow-v2c, secret key `snmp-community`] | — | Also accept SNMPv2c with this community. Not encrypted: trusted networks only. SNMPv1 is never accepted |
| `snmp.allowed_sources` [snmp-allowed-sources] | [] | Sender addresses or networks (CIDR); empty accepts any sender with valid credentials |
| `snmp.heartbeat_timeout_s` [snmp-heartbeat-timeout] | 0 | The interface is reported down when nothing arrives for this long (0: off) |
| `snmp.mapping` [snmp-mapping, YAML] | IETF RFC 3877 | How notifications become alarms (below) |

### `snmp.mapping`

The default is IETF RFC 3877 (ALARM-MIB): `alarmActiveState` (1.3.6.1.2.1.118.0.2) raises, `alarmClearState`
(1.3.6.1.2.1.118.0.3) clears, the resource is `alarmActiveResourceId` and the problem `alarmActiveModelPointer`.
Those notifications carry no severity, so such alarms are INDETERMINATE.

For any other agent, describe its MIB. Nothing in the connector is specific to a vendor:

| Key | Meaning |
|---|---|
| `raise_notifications` | snmpTrapOID values that raise or change an alarm |
| `clear_notifications` | snmpTrapOID values that clear one |
| `heartbeat_notifications` | snmpTrapOID values that only show the agent is alive |
| `severity_by_notification` | snmpTrapOID → severity, for MIBs with one notification per severity (these also raise) |
| `severity_values` | severity varbind value → X.733 severity. Default: ItuPerceivedSeverity (1 cleared, 2 indeterminate, 3 critical, 4 major, 5 minor, 6 warning). A value that maps to CLEARED clears the alarm |
| `fields.alarm_id`, `.managed_object`, `.severity`, `.specific_problem`, `.probable_cause`, `.event_type`, `.additional_text`, `.event_time` | Varbind OIDs. A varbind matches its OID exactly or as a prefix (a table column: the instance index follows). `event_time` is a DateAndTime (no zone given: read as UTC); unset: the receive time |
| `identity` | When `fields.alarm_id` is unset, the fields that identify an alarm (raise and clear must carry the same values). Default: managed_object, specific_problem, probable_cause, event_type |

Example (illustrative OIDs under the example enterprise arc 99999; take the real ones from the sender's MIB):

```yaml
snmp:
  enabled: true
  v3_user: {name: fm-nbi, auth_key_file: /run/secrets/snmp-auth-key, priv_key_file: /run/secrets/snmp-priv-key,
            engine_id: "0x80001f8880c71100000000"}
  mapping:
    raise_notifications: [1.3.6.1.4.1.99999.2.0.1]
    clear_notifications: [1.3.6.1.4.1.99999.2.0.2]
    heartbeat_notifications: [1.3.6.1.4.1.99999.2.0.9]
    fields:
      alarm_id: 1.3.6.1.4.1.99999.1.1
      managed_object: 1.3.6.1.4.1.99999.1.2
      severity: 1.3.6.1.4.1.99999.1.3
      specific_problem: 1.3.6.1.4.1.99999.1.4
      event_time: 1.3.6.1.4.1.99999.1.5
```

**Drafting the mapping from a MIB.** `smo-observability snmp-draft-mapping <files or directories>` (charm:
action `draft-snmp-mapping`) reads the sender's MIB modules offline and prints a proposed mapping. Give the alarm
MIB and the modules it imports from (SNMPv2-SMI, SNMPv2-TC and SNMPv2-MIB roots are built in); MIBs of one sender
per draft, because the fields describe one MIB. It resolves every OID, classifies notifications by their names
(…Clear…/…Cleared → clear; …Critical/Major/Minor/Warning/Indeterminate… → `severity_by_notification`;
…HeartBeat/KeepAlive… → heartbeat; other …Alarm…/…Fault…/…Active… → raise) and picks fields from the
notifications' objects by name and syntax (ItuPerceivedSeverity or …Severity → severity; DateAndTime → event_time;
…AlarmId… → alarm_id; …ManagedObject…/…ResourceId…/…Source… → managed_object; …SpecificProblem…, …ProbableCause…,
…EventType…/…AlarmType…, …AdditionalText…). An INTEGER severity with labels gives `severity_values`. The draft
lists every OID with its MIB name, and what it could not decide (notifications it left out, unresolved OIDs,
missing fields): review it before use. SMIv1 TRAP-TYPEs get their SNMPv2 OIDs (RFC 3584); SNMPv1 itself is still
not accepted, so the sender must send them as SNMPv2c or SNMPv3.

A notification the mapping does not cover is counted (`smo_snmp_notifications_total{result="unmapped"}`) and
logged once per notification type as `snmp.notification_unmapped`, with its snmpTrapOID and varbind OIDs (not the
values): what you need to write the mapping. Active SNMP alarms are kept in `state_dir`, because a trap-only
source cannot be read again after a restart.

## Cardinality

| Key | Default | Meaning |
|---|---|---|
| `cardinality.max_pm_series` [max-pm-series] | 20000 | Hard cap; extra samples dropped and counted |
| `cardinality.max_alarm_series` [max-alarm-series] | 1000 | Active alarms exported one by one (`smo_alarm_active_raised_timestamp_seconds`, the Active alarms table of dashboard 02), most severe and newest first; the rest counted in `smo_alarm_active_not_listed`. 0: counts only |
| `cardinality.pm_per_object` [pm-per-object] | true | Keep measured object as `object` label; off keeps NF-level objects only (no invented aggregation) |
| `cardinality.measurement_allowlist` [measurement-allowlist] | [] (all) | Names or prefixes ending in `*` |

## Server, coordination, misc

| Key | Default | Meaning |
|---|---|---|
| `streaming.enabled` [pm-streaming] | false | Accept TS 28.532 performance data streams (PerfMetricJob with `reportingCtrl.streamTarget`). The connector never creates the job; `smo-observability stream-target` (Juju: `show-stream-target` action) prints the value to put in it |
| `streaming.path_token_file` | — | Random path segment of the stream target; must stay the same across restarts. Unset: created in `state_dir` (Juju: kept in the peer relation) |
| `streaming.max_streams`, `streaming.max_frame_bytes` | 5000, 1 MB | Per-connection limits |
| `server.port` | 8080 | HTTP: metrics, health |
| `server.tls_port` | 8443 | HTTPS: callbacks (only with a certificate) |
| `server.tls_cert_file`, `server.tls_key_file` | — | Without them callbacks are plain HTTP on `port` (lab only; warning event) |
| `server.max_body_bytes` | 2 MB | Callback body limit |
| `pm_late_window_s` [pm-late-window, e.g. `2h`] | 7200 | PM values whose period ended longer ago are not exported (`smo_pm_values_too_late`). Set COS Prometheus' `out_of_order_time_window` to the same value; an NF that delivers every N hours needs N hours plus a margin. 0: no limit |
| `scrape_interval_s` [metrics-scrape-interval] | 60 | How often Prometheus reads `/metrics`. PM values that arrive together are exposed one after the other, each for 2.5 scrapes, so every period reaches Prometheus |
| `server.callback_allowed_sources` [callback-allowed-sources] | [] | Addresses or networks that may send notifications, streams and VES events (others: 403, `callback.sender_refused` event). Empty: any sender that knows the callback secret or the VES credentials. Behind a NodePort, the Service needs `externalTrafficPolicy: Local` so the sender's address is kept |
| `coordination.mode` [ha-mode] | `single` | `kubernetes-lease` for active-standby |
| `coordination.lease_name`, `namespace`, `lease_duration_s` | `smo-observability`, pod namespace, 15 | |
| `state_dir` | — | Keeps the own subscription URL so a crash leaves no orphan |
| `stale_after_s` [stale-after] | 900 | |
| `log_level` [log-level] | INFO | |
| — [use-juju-proxy] | false | Charm only. When true, the charm gives the connector the model's `juju-https-proxy`, `juju-http-proxy` and `juju-no-proxy` (as `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`), always adding `localhost`, `127.0.0.1`, `.svc`, `.cluster.local` and the Kubernetes API address to `NO_PROXY`. Standalone: set those variables in the process environment yourself |

Example: `deployment/examples/config.example.yaml`.
