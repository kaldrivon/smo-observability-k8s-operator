# Troubleshooting

Method: (1) is the connector up? (2) can it reach the interface? (3) does the producer have the data? (4) does
COS receive it? Work along the chain; each step has a metric or command.

Quick commands (Juju): `juju status smo-observability-k8s`, `juju debug-log --include smo-observability-k8s/0`,
`juju run smo-observability-k8s/0 check-connectivity`, `juju run smo-observability-k8s/0 show-collection-statistics`,
`juju ssh --container connector smo-observability-k8s/0 /charm/bin/pebble logs smo-observability -n 50`.
Plain Kubernetes: `kubectl -n smo-observability logs deploy/smo-observability`, `kubectl … exec … -- smo-observability check --config /etc/smo-observability/config/config.yaml`.

## Critical alarms
Alert `SmoCriticalAlarmsActive`. This is network state, not a connector problem. Open dashboard 02, filter
severity CRITICAL, use the Loki panel for the alarm details, then handle the alarm in the SMO (the connector does
not acknowledge or clear).

## Alarm storm
`SmoAlarmStorm`: many `alarm.new` events in 10 minutes. Dashboard 03 shows which NFs; Loki:
`sum by (nf) (count_over_time({juju_application="smo-observability-k8s"} | json | event="alarm.new" [10m]))`.
Threshold is an example; tune it.

## NF disabled
`SmoNetworkFunctionDisabled`: TMF639 / ProvMnS operational state is disabled. Check the NF in the SMO.

## Intent
`SmoIntentNotFulfilled`: read the IntentReport in the SMO; dashboard 15 shows which target failed.

## Missing PM
`SmoPerformanceDataMissing`, or dashboard 04 empty.
- `smo_pm_files_total{result=…}`: `skipped_foreign_host` → fileLocation names another host (set
  `rewrite_file_hosts` / `allowed_file_hosts`); `invalid` → not a TS 32.435 file (Loki `pm.file_invalid`).
- No files listed: the producer has no files in the lookback window. Some management systems write files only
  after an export has been requested.
- `smo_pm_values_unavailable` grows: the producer sends empty results; they are not shown as zero on purpose.
- SFTP (`sftp-pm-files`): `host_key_mismatch` → the server presents another host key than
  `pm_files.sftp.host_key_sha256` (compare it with `ssh-keyscan <host> | ssh-keygen -lf -`, then update the option);
  `unauthorized` → user name, password or key refused; no files → check `directory`, `patterns` and that the files
  are newer than `pm_files.lookback_s`. Files are read once each (name, time, size) and never removed. Files read are remembered in the
  state directory, so a restart does not read them again (a new pod does: the state directory is in the container).

## Alarm data problems
- Dashboard 02 "Problems in the management system's alarm data" above 0 (metric `smo_alarm_data_problems`, Loki
  `source.alarm_data_problem` with the alarm IDs). The management system sent something wrong; the connector shows it
  and does not correct it. `repeated_alarm_id`: one answer listed an alarm ID twice (only one copy can be kept, so
  compare the alarm with the management system). `same_fault_several_ids`: one fault is active under several alarm
  IDs; all are listed. `interfaces_disagree` for more than a few minutes: one interface reports another severity or
  acknowledgement than another; check which one matches the management system's own alarm list.
  `missing_on_interface` (source: the interface lacking the alarms): an alarm active on one interface that holds
  every alarm is missing from another for 3 minutes or more, for example a clear the management system applied to
  one interface only. Seen right after setting `alarm-list-covers-all=true` on a list of part of the network: set it
  back to false.

## R1 data
- `smo_r1_items_total{kind="unrecognized"}` grows (Loki `r1.items_unrecognized`): the DME type's items are not
  TS 28.111 alarm records or VES events. R1 leaves each type's format to its producer; ask for a type that delivers
  one of these standard formats.
- Loki `r1.type_not_available`: the type is not offered, or not as a one-time data request pulled over HTTP.
  `show-standards-coverage` lists the types the system offers.
- `smo_r1_items_total{kind="unrecognized"}` grows by thousands an hour for one type: its one-time answer returns the
  producer's whole history each time (seen with a file-ready type). Harmless, but only configure types whose items
  the connector uses.
- `smo_r1_items_total{kind="already_seen"}` grows: a one-time answer repeats VES events the connector already used
  (a producer answering from an event log does this). They are not used again; nothing to do.
- VES fault events change nothing while a type with TS 28.111 alarm records is also configured and answers: the
  alarm records are the active set.

## SNMP alarms

- `smo_snmp_notifications_total{result="unmapped"}` grows, no alarms: the mapping does not cover the sender's
  notifications. The event `snmp.notification_unmapped` (once per notification type) gives the snmpTrapOID and the
  varbind OIDs; put them in `snmp.mapping` (CONFIGURATION).
- `result="refused"` grows: `snmp.notification_refused` says why: SNMPv1 (never accepted), SNMPv3 below authPriv,
  SNMPv2c not configured, or a sender outside `snmp.allowed_sources`.
- Nothing counted at all: the sender uses another port (default 1162, not 162), a wrong community or user (dropped
  before the connector sees them, by design), or for SNMPv3 traps another engine ID than `snmp.v3_user.engine_id`.
  `snmp.listen_failed` at start: the port is taken.
- Severity always INDETERMINATE: the notifications carry none (true for the RFC 3877 default) or `fields.severity` /
  `severity_values` do not match the sender's values.

## PRB
`SmoHighPrbUtilisation` only fires for producers that use TS 28.552 names and percentages. Check the unit.

## Interface unavailable
`SmoInterfaceUnavailable` / `smo_interface_up == 0`. Loki `collection.failed` gives the reason:
`ConnectError` (network, DNS, firewall, SMO down), `ConnectTimeout`, `http_5xx` (producer error),
`tls_error` (see Certificates). An outbound proxy set through `HTTPS_PROXY` is used by the connector; add the SMO's
addresses to `NO_PROXY` when it must be reached directly. When every interface fails, dashboard 01 shows **Connection: DOWN** and its alarm
figures stay at the last values read; the network functions already known are kept until the connection is back. From the pod: `python3 -c "import socket;socket.create_connection(('<host>',<port>),5)"`.

## Authentication
`SmoAuthenticationFailing`: HTTP 401/403. Token revoked or wrong scope. Rotate: `juju update-secret
smo-credentials token=<new>` (the charm reacts to `secret-changed` and restarts the service).

## Stale data
`SmoAlarmDataStale`: no successful alarm-list read for 15 min. Usually follows an interface problem; also check
`smo_leader` (a standby does not collect).

## Subscription
`SmoSubscriptionMissing`: only when `fault-subscribe=true` (or `pm-subscribe=true` for file announcements). Loki
`subscription.refused` with `http_status` 401 or 403 → the token may read but not subscribe (MiniSMO: give it
SUBSCRIBE rights); the connector tries again every 15 minutes, and a token update restarts it at once.
`subscription.failed` → another reason, in `reason` and `detail`. Polling continues meanwhile and the interface stays
up.
Notifications not arriving although subscribed: check in the SMO whether deliveries fail (certificate of the
callback not trusted, wrong `callback-base-url`, firewall to the NodePort).

## Notifications
`SmoNotificationsRejected`: `late` = the notification arrived after a list read had already applied it (normal when the producer delays
notifications); `duplicate` = the same notification again; `rejected` = wrong secret in the callback path (an old subscription from a previous
process: enable `state_dir` so it is cleaned up); `invalid` = body not JSON / not a known notification type.

## Leader
`SmoNoLeader`: no replica holds the Lease. Check RBAC (`leases` get/create/update in the namespace), and that
`--trust` was given under Juju for `ha-mode=kubernetes-lease`. `kubectl -n <ns> get lease <name> -o yaml`.

## Certificates
Discovery status `tls_error`: the producer's certificate is not signed by `ca_file`, or the host in the URL is not in
its SANs. After a producer changes its certificate (for example MiniSMO 0.7.1 → 0.7.2) the connector must be given
the new one: under Juju run `juju run smo-observability-k8s/leader trust-producer-certificate`, compare
the fingerprint with the producer's, and run it again with `fingerprint=<value>`; standalone, use
`smo-observability fetch-certificate --url <https address>` and save its `pem` as `ca_file`. `SmoCertificateExpiringSoon`; TLS errors to the producer: `ca_file` must sign the producer's certificate and the
host in `mns_root` must be in its SANs. Check with
`openssl s_client -connect <host>:<port> -CAfile <ca> -verify_hostname <host> </dev/null | grep Verify`.

## Slow collection
`SmoCollectionSlow`: producer slow or large lists. Raise `fault.poll_interval_s`, lower `max_concurrency`, check
the producer's load.

## Cardinality
`SmoPmSeriesLimitReached`: set `measurement-allowlist`, turn `pm-per-object` off, or raise `max-pm-series` after
checking Prometheus capacity.

## Juju blocked messages
| Message | Fix |
|---|---|
| `set smo-url (the management system's https address)` | `juju config <app> smo-url=https://<host>:<port>` |
| active "certificate not trusted: run the trust-producer-certificate action" | `juju run <app>/leader trust-producer-certificate`, compare the fingerprint, run again with `fingerprint=<value>`. When the message ends with `with url=…`, the address is another one of the system's addresses (e.g. `fault-mns-root`): add that `url=` to both runs |
| active "certificate changed or no longer trusted: …" | the management system presents a new certificate (renewed, or issued again for a new address). Check with the management system's administrator that the change is expected, compare fingerprints, then `trust-producer-certificate fingerprint=...`. Until then nothing is collected from it. Right after the management system restarted, wait 2 minutes first: a restart mid-handshake looks like a TLS error, and the connector checks again every minute while one lasts. Shown only when no HTTPS interface works on that address; one failing interface while others work shows as `degraded: <interface>` instead |
| `… must start with https://` | plain HTTP is refused |
| `set credentials-secret …` / `not found or not granted` | `juju add-secret`, `juju grant-secret`, `juju config credentials-secret=<uri>` |
| `credentials-secret has no `token` value (missing or empty)` | the secret's `token` is empty or absent, for example a paste that did not land; update it again (check the file is not empty first). The running connector keeps the previous token meanwhile |
| `fault-subscribe needs TLS …` | integrate with a `tls-certificates` provider |
| `waiting for the connector container` | image pulling or Pebble not up: `kubectl describe pod` |

## Notifications refused, VES not starting
- Notifications stopped after setting `callback-allowed-sources`; Loki shows `callback.sender_refused` with the
  sender's address. The management system now sends from another address: `show-enabled-interfaces` lists the
  addresses seen (`callback-senders-seen`); set the option again. Behind a NodePort, all senders appearing as one node
  address means the Service lacks `externalTrafficPolicy: Local` (the lab installer sets it).
- Blocked `ves-enabled needs ves-user`: VES now requires HTTP Basic credentials (`ves-user`, key `ves-password` in
  the secret). Only for a closed lab: `ves-allow-unauthenticated=true`.
- Callbacks configured with `http://`: refused at start (`fault.callback_base_url must be https`).

## Data the connector holds back, and where it shows
Nothing is dropped silently. Where a limit applies, a counter, a dashboard tile or an alert says so:
- Active alarm list (dashboard 02) longer than `max-alarm-series`: the tile "Active alarms not in the list" turns red,
  alert `SmoAlarmListIncomplete`. The severity counts always include every alarm.
- Measurement series over `max-pm-series`: `smo_pm_series_dropped`, alert `SmoPmSeriesLimitReached`.
- A notification over `server.max_body_bytes` (2 MB): refused, `smo_notifications_received_total{result="too_large"}`,
  Loki `callback.payload_too_large`, alert `SmoNotificationTooLarge`; the alarms return at the next resynchronisation.
- A measurement file over `pm_files.max_file_bytes`: `pm.file_invalid` with the reason, counted as invalid.
- Alarm texts over 4,096 characters (object 2,048) end in `[shortened]`; values over 200 characters in the alarm list
  end in `[shortened <hash>]`. Alarm IDs are never shortened in the connector.
- `measurement-allowlist`, when set, keeps only the measurements named.
- `pm-file-jobs`, when set, reads only the files of the jobs named: the others count as
  `smo_pm_files_total{result="other_job"}`.

## Hardening
Port 8080 (`/metrics`, `/capabilities`) needs no login inside the cluster: alarm details and the management system's
addresses are visible to any pod. Allow it only from the COS namespace (Canonical Kubernetes enforces this with its
default network plugin; replace the model and application names):

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: smo-observability, namespace: smo}
spec:
  podSelector: {matchLabels: {app.kubernetes.io/name: smo-observability-k8s}}
  policyTypes: [Ingress]
  ingress:
  - from: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: cos}}}]
    ports: [{port: 8080, protocol: TCP}]
  - ports: [{port: 8443, protocol: TCP}, {port: 1162, protocol: UDP}]   # callbacks and SNMP, from anywhere
```

After applying it, check that dashboard 01 still updates (Prometheus reaches the connector).

## Log panels empty (alarm log, most frequent problems)
The Prometheus panels have data but every Loki panel says "No data": the connector's log lines do not reach Loki.
Look at Pebble's own messages in the container log:

```bash
sudo k8s kubectl -n smo logs smo-observability-k8s-0 -c connector --tail=3000 | grep -i -E 'loki|log target' | tail -5
```

- `Cannot flush logs to target ... x509: certificate signed by unknown authority`: COS serves Loki over HTTPS with a
  private CA. Relate the connector to that CA (`receive-ca-cert`; see "Integrations" in `charm/README.md`).
  Logs held back while it failed are not resent: Pebble keeps only a small buffer.
- No such lines and nothing in Grafana Explore for `{juju_application="smo-observability-k8s"}`: check the
  `logging` relation (`juju status --relations`).
- Lines in Explore but the panels stay empty: check the dashboard's Loki data source selector at the top.

