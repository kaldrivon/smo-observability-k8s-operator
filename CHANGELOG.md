# Changelog

## Unreleased

- Optional address per 3GPP service, for systems whose northbound services are not all below one MnSRoot: charm
  options `fault-mns-root`, `prov-mns-root`, `file-data-mns-root` (connector `source.mns_roots.fault`,
  `.provisioning`, `.file_data_reporting`). Each defaults to `mns-root` / `smo-url`; https only; the credentials go
  to these addresses too. Discovery probes each service at its own root; a filled-in MnSRoot is dropped only when the
  services still below it are not offered.
- `trust-producer-certificate` and `forget-producer-certificate` take an optional `url` (one of the configured
  addresses) and keep one confirmed certificate per address; a certificate stored by an earlier version is kept. The
  "certificate not trusted" status names the address when there is more than one.
- probableCause in one form: the `probable_cause` label of `smo_alarm_active_raised_timestamp_seconds` (the Probable
  cause column of dashboard 02) is the 3GPP TS 28.111 Annex B name (`THRESHOLD_CROSSED`) whichever spelling an
  interface sends (X.733 / TMF642 camelCase, British or American), `INDETERMINATE` for none or `unspecified`, other
  causes and integers unchanged. The "same fault, several IDs" check compares causes in that form. Names generated
  by `tools/gen_probable_causes.py` from 3GPP's TS28111_FaultNrm.yaml (Tag_Rel18_SA113). Events keep the text as
  received. (For MiniSMO 0.7.3, whose 3GPP interfaces send the Annex B names.)

## 0.2.4 — 2026-12-26 (Charmhub revision 40 for ubuntu@26.04 and 41 for ubuntu@24.04, image resource revision 37)

Ubuntu 26.04 LTS:
- Charm and rock base `ubuntu@26.04` (Python 3.14; Juju 3.6 or later). `requirements.lock` carries CPython 3.14 wheel
  hashes (also 3.12 and 3.13 for development); the plain Dockerfile uses `ubuntu:26.04`.
- CI, integration, release and promote workflows run on `ubuntu-26.04` runners (the charm is packed on
  the runner, the rock in an LXD instance with `containers/pack-rock.sh`); connector tests and charm unit tests on
  Python 3.14. pyright targets 3.14.
- Lab installer: accepts Ubuntu 26.04 and 24.04 (other releases get a warning); guides launch a 26.04 VM.
- The charm is built for both bases, `ubuntu@26.04` and `ubuntu@24.04` (platforms `ubuntu-26.04-amd64`,
  `ubuntu-24.04-amd64`), with the same image resource; the release workflow packs the 24.04 charm on a 24.04 runner.
- Installer deploys the connector with `--base ubuntu@26.04` (`CONNECTOR_BASE`; Charmhub keeps a revision per base in
  each channel).
- Refreshing a running application from the 24.04-based revisions to this one was not tested.
- Dashboard 04's measurement graph draws one step per period without point markers: each sample repeats at every
  query step for 5 minutes (Prometheus' lookback), which showed as a cluster of dots per period.
- New option `pm-file-jobs` (`pm_files.job_ids`): read only the files made by the jobs named (FileInfo `jobId`,
  TS 28.532); others are counted as `smo_pm_files_total{result="other_job"}`. Files of different jobs count as different
  sources for `smo_pm_values_repeated` (`other_interface`), so two jobs carrying the same value are not reported as the
  producer sending it twice.
- Lab installer: creates no `cos-files` job when the management system already lists PM files (any job), instead of
  looking for MiniSMO's `demo-default` job by name (MiniSMO 0.7.2 replaced it with `minismo-default` for all NFs).
- Dashboard 04's Latest values table shows each value's Period start and Period end (the sample's own time, read
  with `timestamp()` in a subquery, minus the granularity); the Juju application and model columns are hidden.
- The charm now `assumes: juju >= 3.6` (it said 3.4), which the ubuntu@26.04 base needs.
- Lab installer: no longer looks for an application of the charm's pre-2026-12-16 name or switches it; such an
  application is switched by hand first (`juju refresh <application> --switch smo-observability-k8s`).

PM that arrives late for an earlier period:
- `smo_pm_measurement` samples carry their period's end as timestamp: a value that arrives late (a network function
  that delivers in batches; MiniSMO 0.7.2 sends such values in a later stream message or an extra file with the
  original period) lands at its period in Prometheus. Earlier periods are no longer dropped; values that arrive
  together are exposed one after the other (each for 2.5 scrapes, `scrape_interval_s` from
  `metrics-scrape-interval`).
- A value for a period the series already has is stored once and counted in `smo_pm_values_repeated{kind}`:
  `same_interface` (the producer sent it again) or `other_interface` (file and stream both carry it). A second file
  for the same period is new data; files are recognised by their location.
- Dashboards and the PRB example alert read "latest" with `last_over_time(...[2h])`; graphs draw a point per period
  and join periods up to an hour apart.
- New charm option `pm-late-window` (default `2h`, connector `pm_late_window_s`): values whose period ended longer
  ago are not exported and are counted in `smo_pm_values_too_late`, since Prometheus would refuse them. A network
  function that delivers every N hours needs N hours plus a margin (daily: `26h`). Dashboards look back 26 h for
  "latest" values.
- Lab installer: sets COS Prometheus `out_of_order_time_window` to `PROM_OOO` (default 2h) on a new or existing COS
  when it is lower (the Prometheus charm's default is 0s, off), keeps a larger value, sets the connector's
  `pm-late-window` to the value Prometheus ends up with, and says so when the Prometheus charm has no such option.
- Checked against Prometheus 2.45: with `out_of_order_time_window: 2h` a value 65 minutes late was stored at its
  period; without it, the same value was not stored.

Dashboards and inventory:
- Newly integrated network functions appear with their first alarm: an alarm from an NF the inventory does not know
  reads the inventory at once (at most once a minute) instead of waiting for `inventory-interval` (300 s).
- Dashboard 01: the Managed elements, Operationally disabled and Intents tiles open dashboards 06 and 15. Dashboard
  06 lists the operationally disabled network functions on top.
- Dashboard 02: "Interfaces in an alarm storm" names each interface in a storm with its changes per minute.
- Dashboard 04: the Network function list holds the names the measurements use (it came from the inventory, whose
  names can differ, so a selected NF could show no data); Newest PM period and PM series follow the selection; a
  table lists which network functions report measurements and how recent their newest period is.
- Measurement files whose `managedElement localDn` stops at the MeContext while `measObjLdn` continues with the
  ManagedElement now name the network function with that ManagedElement, as streams and alarms do. The same
  network function appeared twice in dashboard 04 (once from files, once from the stream).
- Dashboard 20: an offered interface the connector does not collect from (TMF642 while the Fault MnS is the alarm
  interface) stayed "Reachable: NO" after a single failed probe, because nothing set it back. A probe that answers
  now sets it reachable.
- `smo_pm_values_filtered`: values left out by `measurement-allowlist` or `pm-per-object=false` are counted (they
  were the only PM values not counted anywhere).
- Tiles with no value showed nothing: their "No data" / "none configured" text was drawn transparent. Now grey.

Charmhub page:
- The charm README is laid out in lists, which Charmhub shows at full width (it narrows plain paragraphs), and the
  interface list includes SNMP. The note on the earlier charm name is no longer on the page.
- The charm description names every standard interface, SNMP and O-RAN R1 included.

## 0.2.3 — built as revision 31 (image 28), on edge only; released to stable as part of 0.2.4

Security hardening after a red-team review (each attack has a test):
- **VES requires HTTP Basic credentials**; `ves.allow_unauthenticated` / `ves-allow-unauthenticated` for a closed
  lab only. The charm blocks VES without `ves-user`, and `ves-user` without `ves-password` in the secret.
- **Sender allowlist** `server.callback_allowed_sources` / `callback-allowed-sources` on notifications, streams and VES
  (403 and a `callback.sender_refused` event otherwise); the addresses seen are reported
  (`/capabilities` `callback_sources`, `show-enabled-interfaces` `callback-senders-seen`). The lab installer's
  NodePort keeps the sender's address (`externalTrafficPolicy: Local`) and suggests the command.
- **`rotate-stream-target`** action: a new stream secret, the old one refused at once.
- **`fault.callback_base_url` must be https** (the charm already required it).
- **Token scope:** the token goes only to the management system's configured addresses;
  `pm_files.send_token_to_file_hosts` / `pm-send-token-to-file-hosts` for extra file hosts. Writes to any other
  address are refused.
- **Bounded downloads:** file data is read up to `max_file_bytes` (after content decoding) and no further.
- **No alarm cap, no stall:** state files are written by a background thread; SNMP alarms as a journal plus periodic
  snapshots (a trap's cost no longer grows with the alarms held); the same-fault check uses an index kept on every
  change (it scanned all alarms per change); alarm texts are shortened to 4 KB. Dashboard 02: alarm changes per
  minute per interface and an alarm-storm indicator. The unit's status warns while SNMPv2c is on.
- **No silent limits on the way to the dashboards:** dashboard 02 shows a red tile and alert `SmoAlarmListIncomplete`
  when more alarms are active than the alarm list holds (`max-alarm-series`); an oversized notification is counted
  as `too_large`, logged (`callback.payload_too_large`) and alerted (`SmoNotificationTooLarge`); long label values in
  the alarm list end in `[shortened <hash>]` so two long alarm IDs can no longer collide into one row.
- **Installer:** tokens via header files, never on a command line; temporary token files removed on any exit; the
  COS module pinned by commit; a suggestion to change the Grafana admin password.

## 0.2.2 — 2026-12-23 (Charmhub revision 30, image resource revision 27)

- **Installer: COS volumes that fit the lab VM.** 0.2.1 asked for 15 GB (Prometheus), 10 GB (Loki) and 2 GB
  (Grafana); the lab's local storage counts each volume's full size as used from the start, so on the 60 GB VM it
  refused Loki's volume and the install stopped. The defaults are now 10 GB, 5 GB and 2 GB, and can be set with
  `COS_PROMETHEUS_SIZE`, `COS_LOKI_SIZE` and `COS_GRAFANA_SIZE` for a bigger disk.
- **Installer: a refused volume stops the install with the reason** and what to do, instead of waiting 40 minutes.

## 0.2.1 — 2026-12-23 (Charmhub revision 29, image resource revision 26)

- **Installer: COS Lite from stable channels.** The lab installer now deploys COS Lite with Canonical's released
  deployment module (tag `tf-cos-lite-3.1.4`, risk `stable`), not its development branch on edge channels.
- **Installer: room for data.** A new COS gets 15 GB for Prometheus, 10 GB for Loki and 2 GB for Grafana instead of
  1 GB each, which Prometheus filled within days. An existing COS deployment is left exactly as it is.
- **Installer: readable progress.** While waiting, it prints one line whenever something changes, naming the units
  still starting and why, instead of a repeated "waiting" line.
- **Installer: no surprises at the end.** Before the long part it says what the last step needs (the management
  system's UI, a SUBSCRIBE token, optionally an OPERATE token, a CA file to import). The menu path in the last step
  is corrected (Northbound > API & Webhooks).
- **Dashboard 02: "Read through" filter** keeps the alarms read through the chosen interfaces (for example only R1).
  It applies to the Active alarms list; the counts stay for the whole system.
- **Dashboard 01: "Intents not fulfilled"** says "none configured" when the connector is not set up to read intent
  reports, instead of an empty panel.

## 0.2.0 — 2026-12-23 (Charmhub revision 28, image resource revision 25)

- **3GPP TS 28.111 alarm list.** Alarms can be read from an AlarmList with the Provisioning MnS, the form 3GPP uses
  from Release 18 onwards (the Fault Supervision MnS was moved out of TS 28.532) and O-RAN R1 uses for fault
  management. `fault.interface: 3gpp-alarm-list` with `fault.alarm_list_dn`; `auto` takes it when the Fault
  Supervision MnS is not offered. Charm: `alarm-list-dn`. Polled; read only.
- **Measurement files from SFTP.** TS 32.435 files (`.xml`, `.xml.gz`) that a management system exports to an SFTP
  server are read (`pm_files.sftp`; charm: `pm-sftp-host`, `pm-sftp-user`, `pm-sftp-host-key`,
  `pm-sftp-directory`, secret key `sftp-password` or `sftp-private-key`). The host key must match the configured
  SHA-256 fingerprint. Read only: list and read, never write, rename or delete.
- **O-RAN R1 data management and exposure.** The connector can request data from R1 DME types (one-time data
  requests pulled over HTTPS; its own data jobs are created and deleted each time). Items that are TS 28.111 alarm
  records or VES 7.x events are used; others are counted. A VES event is used once, also when later answers
  repeat it; VES faults count only when no alarm-record type is configured. `show-standards-coverage` lists the DME types offered.
  Charm: `r1-dme-types`, `r1-api-root`, `r1-interval`.
- `show-enabled-interfaces` reports the alarm interface in use; with `fault-interface=auto` that is the one the
  connector chose when it started, not `auto`.
- Right after a start or restart the unit shows waiting `connector discovering the management system's interfaces`
  instead of active `0 interface(s) available`.
- **Alarms over SNMP.** The connector can receive SNMP fault notifications (traps and informs; SNMPv3 authPriv,
  or SNMPv2c when allowed; SNMPv1 never), for example from an element manager's FM SNMP northbound interface or a
  network function, from any vendor. Receive only. IETF RFC 3877 (ALARM-MIB) is built in; any other MIB is
  described by a mapping (raise, clear and heartbeat notifications, and the varbinds of the alarm ID, object,
  severity and problem). Unmapped notifications are counted and logged with their OIDs. Alarms have source
  `<id>-snmp` and are kept across restarts. SNMP can be the only source. Charm: `snmp-enabled`, `snmp-port`
  (UDP 1162), `snmp-v3-*`, `snmp-allow-v2c`, `snmp-allowed-sources`, `snmp-heartbeat-timeout`, `snmp-mapping`;
  secret keys `snmp-auth-key`, `snmp-priv-key`, `snmp-community`. New metric `smo_snmp_notifications_total`.
  The image includes pysnmp and pyasn1 (BSD-2-Clause).
- **"Certificate changed" only when it is the certificate.** The charm blocks with "certificate changed or no
  longer trusted" only for an address where no HTTPS interface works. A TLS error on one interface while others on
  the same address work (the certificate is evidently trusted) shows as degraded, naming that interface.
- **No Blocked status left over from a management system restart.** A TLS error (which is what a server restarting
  mid-handshake looks like) is checked again within a minute, like an unreachable server, instead of an hour later.
  A real certificate change still blocks until the new certificate is trusted.
- **NF name found whichever level the inventory uses.** When an alarm's DN stops at MeContext while the inventory
  lists the NF's ManagedElement inside it, or the alarm names the ManagedElement while the inventory lists the
  MeContext, the Active alarms table still shows the inventory's NF name; a DN is never shown as a name.
- **Fresher dashboards on request.** New option `metrics-scrape-interval` (default 60 s) sets how often Prometheus
  reads the connector. With it and `fault-poll-interval` at 15 s, an alarm change shows within about 30 seconds;
  the user guide explains the three steps between the management system and a dashboard.
- **Management system mistakes stay visible.** Alarms are combined only across interfaces of one system, never
  within one. Dashboard 02 has a new "Alarm data checks" section: an alarm ID listed twice in one answer, one fault
  active under several alarm IDs, and interfaces that disagree on an alarm's severity or acknowledgement are counted
  (`smo_alarm_data_problems`) and logged with the alarm IDs (`source.alarm_data_problem`). An alarm that stays on
  one interface holding every alarm and is missing from another for 3 minutes is reported too (new option
  `alarm-list-covers-all` for an alarm list that holds every alarm).
- **Objects outside network functions grouped by their top object.** When a DN has no ManagedElement or MeContext,
  the `nf` label is the DN up to the first RDN below the SubNetworks, so the resources of an O-Cloud (or anything a
  system names there) count under it, like an NF's objects count under the NF. No vendor's class names are assumed. Where the inventory has no name for
  the NF, the Active alarms table shows the last part of the DN (`DEMO-OCLOUD` for `OCloud=DEMO-OCLOUD`).
- **Active alarms listed, each once.** Dashboard 02 has an Active alarms table: one row per alarm with NF name (from
  the inventory), network function DN, managed object, severity, specific problem, probable cause, type,
  acknowledgement and raise time. An alarm read through several interfaces of the same system (the alarm list and
  R1 alarm records, say) is one row, with the interfaces in "Read through", and is counted once: dashboards 01 and
  02 count with the new `smo_alarms_active_distinct` / `smo_alarms_unacknowledged_distinct`. New metric
  `smo_alarm_active_raised_timestamp_seconds` (bounded by `max-alarm-series`, default 1000, most severe and newest
  first; `smo_alarm_active_not_listed` counts the rest).
- **Alarm history.** Dashboard 02 has an Alarm history table from Loki: one row per raise, change,
  acknowledgement, comment and clear in the selected time range, with reason (notification, polled, reconciled,
  initial_sync), severity, NF, object, problem and alarm ID.
- **Mapping drafted from MIB files.** `smo-observability snmp-draft-mapping` (charm action `draft-snmp-mapping`)
  reads a sender's MIB modules offline (SMIv2, and SMIv1 TRAP-TYPE with RFC 3584 OIDs) and proposes the mapping:
  OIDs resolved across the modules, notifications classified by name, fields picked by name and syntax, severity
  values from INTEGER labels. Every OID is listed with its MIB name, and what could not be decided is said; the
  draft is reviewed before use. No vendor names in the code.
- Dashboard 20 shows NOT USED (grey) for interfaces the connector is not set up to use, instead of a red NO that
  read as "not offered by the system". New metric `smo_interface_configured`.
- A clear for an alarm the connector never saw raised no longer counts as a time to clear of 0 s.
- A polled alarm source (the TS 28.111 alarm list, R1 alarm records, or no subscription of the connector's own) reports
  its changes with reason `polled`: they count for time to clear and no longer as reconciliation corrections, which
  now mean missed notifications only. Dashboard 03 time to clear works for polled sources; empty tiles say why.
- Measurement files already read are remembered in the state directory, so a restart (a configuration change
  restarts the connector) does not read the look-back window again.
- Dashboard 04 is now called Performance: it shows the measurements of any network function, not only the radio
  network. Its link (uid `kdv-smo-04`) is unchanged.
- New metric `smo_r1_items_total`, also listed by `show-collection-statistics`; dashboard 20 lists the new
  interfaces.
- The image now includes asyncssh (EPL-2.0 OR GPL-2.0-or-later) and its dependencies (cryptography, cffi,
  pycparser) for SFTP.

## 0.1.6 — 2026-12-17

From the Charmhub listing review:

- Juju status is **blocked** (it needs a person) when the management system's certificate is not trusted, or has
  changed, and when no interface answers. Some interfaces failing while others work stays active ("degraded").
- `show-enabled-interfaces` reports what the connector actually uses, including interfaces found from `smo-url`
  (before, with only `smo-url` set, it showed them as False).
- The charm reads the connector's state over the pod network instead of running a command in the workload
  container; an empty stop handler was removed.
- CONTRIBUTING.md says how pull requests are handled.

## 0.1.5 — 2026-12-17

- "No data" tiles are no longer coloured green; they stay neutral.
- Tiles that look back several days ("Last successful contact", data-age tiles, dashboard 20's time since last
  success) show only management systems that have a connector running now, not ones whose connector was removed.

## 0.1.4 — 2026-12-17

- Dashboard 01 tiles show current values: after a restart while the management system cannot be reached they show
  "No data" instead of the last values from before. "Last successful contact" and the data-age tiles look back up
  to 7 days, so they stay correct across restarts.
- Juju status says `management system not reachable` when no interface answers.
- All dashboard tiles (alarm age, subscription, managed elements, ...) show current values the same way.
- Inventory age keeps growing while the network function list cannot be read (it was reset by every failed
  attempt).

## 0.1.3 — 2026-12-17

- Fixed: when the management system's host silently dropped connections, the connector took over a minute to start,
  failed its health check and was restarted over and over (Juju status "crash loop backoff"). It now answers its
  health check within seconds and checks all interfaces at the same time.

## 0.1.2 — 2026-12-17

- A connector that starts while the management system cannot be reached (down, or its certificate not trusted)
  now shows every interface as not reachable and dashboard 01 as Connection: DOWN. Before, the overview could keep
  showing CONNECTED and alarm counts of 0.
- Alarm counts appear only after the alarm list has been read once; until then the alarm tiles show "No data"
  instead of 0.
- Dashboard tiles show the current value, or "No data", instead of the last value from before a restart.

## 0.1.1 — 2026-12-17

- Dashboard 01 Network Operations Overview starts with the connection to the management system: CONNECTED or
  DOWN, and the time since it last answered. While it is down, the alarm figures are the last ones read.
- When the management system goes down, the Provisioning MnS interface now shows as not offered and not reachable
  like the others (before, it kept showing YES on dashboard 20). Dashboard 20 shows "-" instead of a green "No data"
  for interfaces the connector sends no requests to.
- When the network function list cannot be read (management system down), the connector keeps the network
  functions it knows instead of reporting all of them as removed.

## 0.1.0 — 2026-12-16

Charmhub `smo-observability-k8s` on `latest/stable`: revision 3 (image resource r1), then revision 4 (r2: charm page
contact, links and lists; same code).


First version.
- The image starts when it is built in a deep directory: pip's `/bin/sh` wrapper for long interpreter paths is
  rewritten in the rock (found by the integration tests after the repository rename).
- The repository is now `kaldrivon/smo-observability-k8s-operator` (was `KaldrivonCOS`).
- The charm is renamed `smo-observability-k8s` (was `kaldrivon-smo-observability-k8s`, revisions up to 20): Charmhub
  charm names may not contain the publisher. Existing applications switch in place with
  `juju refresh <app> --switch smo-observability-k8s`. Dashboard 19 matches both names.
- Certificate trust on Python 3.10-3.12 (the image runs 3.12): `trust-producer-certificate` now offers the CA the
  management system sends, as documented, instead of pinning the server certificate.
- Security: starlette 1.10.0 (was 0.52.1), fixing published advisories PYSEC-2026-161, -248, -249, -2280, -2281.
- New charm option `use-juju-proxy` (default off): the connector uses the model's `juju-https-proxy` and
  `juju-no-proxy`; cluster addresses never go through the proxy.
- Charm prepared for Charmhub public listing: documentation, issues, source, website and contact links; icon;
  `optional` on every endpoint and `additionalProperties` on every action; Charmcraft `uv` plugin with
  `charm/pyproject.toml` and `charm/uv.lock` (compiled packages as wheels only); `tox -e format|lint|unit|integration`;
  integration tests on a real Juju model with the COS charms in CI; Dependabot (monthly);
  pip-audit of both lock files in CI and weekly; optional automatic `latest/edge` release after integration tests pass on `main`; security policy with
  private reporting. Readiness: `docs/charmhub-listing-readiness.md`.
- VES measurement values use the same `nf` as file and stream values (the inventory DN for the NF name), so one NF no
  longer appears twice in the PM dashboards.
- Adapters: 3GPP TS 28.532 Fault Supervision MnS (list, counts, own subscription), Provisioning MnS reads
  (allowlisted attributes, TS 28.312 IntentReports), file data reporting MnS with TS 32.435 parsing, TM Forum
  TMF639 inventory, ONAP VES 7.x receiver.
- Capability discovery, alarm reconciliation with idempotent notification handling, crash-safe subscription
  cleanup, Kubernetes Lease active-standby.
- Prometheus metrics with cardinality limits, structured JSON events for Loki.
- Grafana dashboards 01, 02, 03, 04, 06, 15, 19, 20 (+21 optional); Prometheus alert rules.
- Juju charm `kaldrivon-smo-observability-k8s`, published on Charmhub by the release workflow (prometheus_scrape, grafana_dashboard, loki_push_api, tls-certificates).
- Ubuntu rock and Dockerfile; plain Kubernetes manifests.
- TM Forum TMF642 as an alternative alarm source (list + own hub subscription), live-tested.
- A raise or change notification that already reports CLEARED is applied as the clear, never shown as an active alarm.
- One address is enough: `source.url` / charm option `smo-url` finds the standard interface locations and drops the
  ones the system does not offer; `fault.interface: auto` (now the default) picks the 3GPP Fault MnS, else TMF642.
- Charm actions `trust-producer-certificate` (show, then confirm by fingerprint) and `forget-producer-certificate`;
  CLI `smo-observability fetch-certificate`.
- The notification server's certificate also names the host of `callback-base-url`, so the management system can
  verify it at that address.
- PM files fetched as soon as they are announced: optional own notifyFileReady subscription (`pm_files.subscribe`,
  charm `pm-subscribe`).
- PM streaming (TS 28.532 streaming data reporting, consumer side): GPB performance data units over a WebSocket,
  for a PerfMetricJob whose `streamTarget` the operator points at the connector (`streaming.enabled`, charm
  `pm-streaming`, action `show-stream-target`, CLI `stream-target`). `show-collection-statistics` also shows the stream
  counters, as 0 until the first stream arrives; `stream-target` reports a missing stream secret file as an error message.
- Geographic dashboard: NF coordinates are also read when the inventory gives them inside the NF's site
  (TMF639 place as a GeographicSite with a GeographicLocation point), which is how MiniSMO reports NFs that have
  both a site and a location.
- Geographic dashboard: every NF with coordinates gets a dot (NFs without critical or major alarms showed only
  their name), larger markers, and no blurry zoom when all NFs are at one site.
- Logs reach Loki when COS serves HTTPS with a private CA: new optional relation `receive-ca-cert`
  (certificate_transfer) gives the connector the CA. Before, COS behind HTTPS left the alarm log and other Loki
  panels empty.
- A subscription the management system refuses (for example a token without subscription rights) no longer marks
  the interface as down or counts as an authentication failure; polling continues, `smo_subscription_active` is 0, a
  `subscription.refused` event says why, and it is tried again after 15 minutes.
- Discovery treats HTTP 429 (rate limited) and 502/503/504 as temporary: a short Retry-After is waited out once, and
  discovery runs again every minute until such an interface answers (before: only after an hour).
- Dashboards: a connector appears in the Source selector as soon as it has checked its management system, also when
  every interface fails (before: only after its first successful or failed collection).
- Active-standby: every replica labels its pod `leader` or `standby` from the start (a standby that never changed
  role was left unlabelled); the lab installer points the notification Service at the leader when HA is on.
- Dashboards, alert rules and actions no longer point to project-internal documents: alerts carry their hint in the
  description (no repository links), the standards dashboard and `show-standards-coverage` explain "not offered" in
  plain words.
- When the management system's certificate changes, the status says so at once ("certificate changed or no longer
  trusted"); the connector reports an interface as failing from its latest collection, not only from the last
  discovery.
- Charm status for an empty token now says so ("no `token` value (missing or empty)").
- The `nf` label uses the MeContext DN when an object has no ManagedElement in its DN.
- Dashboards: geographic map on OpenStreetMap tiles (the default base map needs an API key); hourly and daily
  counts rounded; PM series count no longer coloured as an error; inventory table without Juju topology columns.
- A change notification that a list read already applied counts as `late` instead of a second change event.
- OAuth 2.0 client credentials grant (RFC 6749 4.4) with token caching and refresh.
- Hashes in `requirements.lock`, CycloneDX SBOM, both checked in CI.
- Inventory from one scoped ProvMnS read of SubNetwork / MeContext DNs; coordinates from TMF639 `place`;
  dashboard 08 Geographic Network Overview.
- `late` notification result; notifyAlarmListRebuilt handling with fallback when a producer refuses it; TLS
  failures reported as `tls_error`.
