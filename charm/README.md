# Kaldrivon SMO Observability Connector charm

`smo-observability-k8s` brings a telecom management system's data into the
[Canonical Observability Stack](https://documentation.ubuntu.com/observability/) (COS).

- **What it reads:** alarms, performance measurements, inventory and intent reports from an SMO, OSS, element manager or network management system, through published standard interfaces only.
- **Where the data goes:** metrics to Prometheus, events and logs to Loki, ready-made dashboards to Grafana.
- **Who it is for:** operators who run COS and want the fault and performance data of their network functions, from any network domain and any vendor, next to the rest of their infrastructure, without vendor-specific integrations.
- **Read-only by design:** it never acknowledges or clears alarms, never changes configuration and never creates measurement jobs. It verifies TLS on every connection and keeps its credentials in a Juju secret.

Standard interfaces:

- 3GPP TS 28.532 Fault Supervision MnS, the TS 28.111 alarm list (3GPP Release 18 onwards, O-RAN R1 fault management), or TM Forum TMF642: alarms (list, counts, optional notifications)
- SNMP v3 (v2c optional) traps and informs from an element manager's FM northbound interface or a network function: alarms (IETF RFC 3877, or a mapping of the sender's MIB)
- 3GPP TS 28.532 file data reporting MnS + TS 32.435 files, TS 32.435 files from an SFTP directory; TS 28.532 streaming: performance measurements
- O-RAN R1 data management and exposure (optional): alarm records and VES events in R1 data
- TM Forum TMF639, 3GPP TS 28.532 Provisioning MnS (read only): network function inventory and locations
- 3GPP TS 28.312 intent reports: intent fulfilment
- ONAP VES 7.x: measurement and fault events pushed by the system (optional)

## Requirements

- Juju 3.6 LTS or later on a Kubernetes cloud, e.g. Canonical Kubernetes or MicroK8s, amd64. The charm runs on the `ubuntu@26.04` base.
- COS or COS Lite (Prometheus, Grafana, Loki), in the same model or offered across models.
- A management system that offers at least one of the interfaces above, and an API token for it (read rights are enough; subscription rights only for live notifications). SNMP alone needs no token.

## Deploy

```bash
juju deploy smo-observability-k8s --channel=latest/stable --trust
juju config smo-observability-k8s smo-url=https://<management-system>:<port>

# the API token, in a Juju secret
juju add-secret smo-credentials token=<TOKEN>
juju grant-secret smo-credentials smo-observability-k8s
juju config smo-observability-k8s credentials-secret=<secret URI printed by add-secret>

# trust the management system's certificate: show it, compare the fingerprint with the one the system shows,
# then confirm it
juju run smo-observability-k8s/leader trust-producer-certificate
juju run smo-observability-k8s/leader trust-producer-certificate fingerprint=<sha256-fingerprint>
```

- The unit becomes `active` with `N interface(s) available`.
- `--trust` is needed only for active-standby with several units (`ha-mode=kubernetes-lease`).
- Then connect it to COS (Integrations, below).

## Try it without a management system

- What it is: the small synthetic test management system of the integration tests (three network functions, two alarms, one measurement file; all synthetic).
- Where: any Ubuntu 26.04 LTS or 24.04 machine with Juju on MicroK8s.

```bash
git clone https://github.com/kaldrivon/smo-observability-k8s-operator && cd smo-observability-k8s-operator
charm/tests/integration/prepare.sh            # builds the image, starts the test system, writes ~/smo-it/env
. ~/smo-it/env
(cd charm && charmcraft pack)
juju add-model demo
juju deploy ./charm/smo-observability-k8s_ubuntu-26.04-amd64.charm --resource connector-image=$CONNECTOR_IMAGE
juju add-secret smo-credentials token=$MOCK_SMO_TOKEN
juju grant-secret smo-credentials smo-observability-k8s
juju config smo-observability-k8s smo-url=$MOCK_SMO_URL credentials-secret=<secret URI>
juju run smo-observability-k8s/0 trust-producer-certificate          # compare with:
openssl x509 -in $MOCK_SMO_CA -noout -fingerprint -sha256
juju run smo-observability-k8s/0 trust-producer-certificate fingerprint=<sha256-fingerprint>
juju deploy prometheus-k8s prometheus --channel=2/stable --trust
juju deploy grafana-k8s grafana --channel=2/stable --trust
juju integrate smo-observability-k8s:metrics-endpoint prometheus
juju integrate smo-observability-k8s:grafana-dashboard grafana
juju run grafana/0 get-admin-password                  # then open the URL it prints
```

- *01 Network Operations Overview*: the two synthetic alarms (one critical, one major)
- *06 Network Function Inventory*: the three network functions
- *08 Geographic Network Overview*: their positions

## Integrations

Every endpoint is optional: the charm reaches `active` without any of them, and keeps collecting when one is removed.

- `metrics-endpoint` (provides). Interface: `prometheus_scrape`. Integrate with: `prometheus-k8s`. Prometheus scrapes port 8080 `/metrics` on every unit and receives the charm's alert rules (critical alarms, alarm storms, interface down, stale data and more).
- `grafana-dashboard` (provides). Interface: `grafana_dashboard`. Integrate with: `grafana-k8s`. Nine dashboards appear in Grafana (a tenth with `cross-domain-dashboard=true`)
- `logging` (requires). Interface: `loki_push_api`. Integrate with: `loki-k8s`. Pebble forwards the connector's structured events and logs to Loki
- `certificates` (requires). Interface: `tls-certificates`. Integrate with: `self-signed-certificates`, Vault or another TLS provider. Certificate for the HTTPS port 8443 that receives notifications, measurement streams and VES. Needed for `fault-subscribe`, `pm-subscribe` and `pm-streaming`
- `receive-ca-cert` (requires). Interface: `certificate_transfer`. Integrate with: the CA behind COS's HTTPS addresses (`send-ca-cert`). The charm installs that CA so Pebble can push logs to an HTTPS Loki address. Without it such pushes fail with `x509: certificate signed by unknown authority`

Same model:

```bash
juju integrate smo-observability-k8s:metrics-endpoint prometheus:metrics-endpoint
juju integrate smo-observability-k8s:grafana-dashboard grafana:grafana-dashboard
juju integrate smo-observability-k8s:logging loki:logging
juju integrate smo-observability-k8s:certificates self-signed-certificates:certificates
```

COS in another model (`cos`), as COS Lite is usually deployed:

```bash
juju offer cos.prometheus:metrics-endpoint prometheus-scrape
juju offer cos.grafana:grafana-dashboard grafana-dashboards
juju offer cos.loki:logging loki-logging
juju offer cos.ca:send-ca-cert cos-ca                    # only when COS serves HTTPS with a private CA
juju integrate smo-observability-k8s:receive-ca-cert admin/cos.cos-ca   # before logging, if you can
juju integrate smo-observability-k8s admin/cos.prometheus-scrape
juju integrate smo-observability-k8s admin/cos.grafana-dashboards
juju integrate smo-observability-k8s admin/cos.loki-logging
```

- If the CA arrives after log forwarding started, the charm restarts the workload container once (Pebble reads its trusted certificates only at its first connection).
- Relation details for charm authors: [CHARM-INTEGRATION](https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/docs/CHARM-INTEGRATION.md).

## Configuration

Usually two options are enough: `smo-url` and `credentials-secret`.

- `juju config smo-observability-k8s` lists all options with descriptions; [CONFIGURATION](https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/docs/CONFIGURATION.md) maps them to the connector's settings.

- The system publishes an interface somewhere other than the standard location: `mns-root`, `tmf639-base`, `tmf642-base`, `mns-version`, `fault-mns-name`
- One 3GPP service has an address of its own: `fault-mns-root`, `prov-mns-root`, `file-data-mns-root`
- Force one alarm standard: `fault-interface` (`auto`, `3gpp-fault-mns`, `3gpp-alarm-list`, `tmf642-alarm-management`)
- Alarms from a TS 28.111 alarm list (3GPP Release 18 onwards, O-RAN R1): `alarm-list-dn`, e.g. `SubNetwork=1`
- Measurement files the system exports to an SFTP server: `pm-sftp-host`, `pm-sftp-user`, `pm-sftp-host-key`, `pm-sftp-directory`; key `sftp-password` or `sftp-private-key` in the secret. Read only
- O-RAN R1 data: `r1-dme-types` (and `r1-api-root` when it is not `smo-url`); `show-standards-coverage` lists the types the system offers
- OAuth 2.0 instead of a static token: `oauth2-token-url`, `oauth2-client-id`, `oauth2-scope`, `oauth2-auth-method`; key `client-secret` in the secret
- Live notifications, files as soon as ready, streams: `certificates` relation, `callback-base-url`, then `fault-subscribe`, `pm-subscribe`, `pm-streaming`; accept them only from the management system with `callback-allowed-sources`; `rotate-stream-target` replaces the stream address
- VES events: `ves-enabled`, `ves-user`; key `ves-password` in the secret (VES without credentials only with `ves-allow-unauthenticated`, for a closed lab)
- Alarms over SNMP (traps and informs from an element manager's FM SNMP northbound interface or a network function, any vendor): `snmp-enabled`, `snmp-v3-user` (keys `snmp-auth-key`, `snmp-priv-key`) or `snmp-allow-v2c` (key `snmp-community`), `snmp-port` (UDP, default 1162), `snmp-mapping` (YAML describing the sender's MIB; empty uses IETF RFC 3877; the `draft-snmp-mapping` action drafts it from the sender's MIB files). Works without `smo-url` too: then the charm is an SNMP alarm receiver only
- PM that arrives late for its period (network functions that deliver in batches): `pm-late-window` (default `2h`; every N hours needs N hours plus a margin), with the same value in COS Prometheus' `out_of_order_time_window`
- Several jobs putting the same values into files: `pm-file-jobs` reads only the files of the jobs named (`jobId` in the file listing)
- Fewer series: `measurement-allowlist`, `max-pm-series`, `pm-per-object`, `max-alarm-series`
- Reach the system through the model's web proxy: `use-juju-proxy=true` (the model's `juju-https-proxy` and `juju-no-proxy`)
- Active-standby: `ha-mode=kubernetes-lease`, deployed with `--trust`, `juju add-unit`

- Juju's own model settings (logging of the charm itself, proxies for downloads) stay in `juju model-config`; the charm has no options that duplicate them.
- `log-level` sets the connector's log level, not the charm's.

## Actions

All are read-only toward the management system.


- `check-connectivity`: whether each configured interface is reachable, authorised and offered
- `discover-capabilities`: which standard interfaces the system offers
- `show-enabled-interfaces`: which standardized interfaces the connector uses, as its discovery found them (also those found from `smo-url`)
- `validate-config`: whether the rendered connector configuration is valid
- `draft-snmp-mapping mibs=...`: drafts an `snmp-mapping` from a sender's alarm MIB (offline); review it before use
- `show-collection-statistics`, `show-subscription-status`: collection, notification, file and stream counters
- `reconcile-alarms`: re-reads the full alarm list now
- `show-standards-coverage`: the standard behind each interface and its status
- `show-stream-target`: the value for a PerfMetricJob's `streamTarget`
- `rotate-stream-target`: a new stream address; the old one is refused at once
- `diagnostic-report`: configuration (without secrets), capabilities and counters, for support
- `trust-producer-certificate` [`fingerprint`]: the system's certificate; with `fingerprint`, trusts it
- `forget-producer-certificate`: removes the trusted certificate (this and the one above change only the connector's own trust store)

## Status

- blocked `set smo-url …`: no address configured
- blocked `set credentials-secret …` / `credentials-secret not found …` / `… has no token value`: create the secret, grant it, set the option
- blocked `… must start with https://`: the connector talks only HTTPS
- blocked `fault-subscribe needs TLS: …`: integrate `certificates`
- waiting / maintenance: the connector is starting
- blocked `certificate not trusted: …`: run `trust-producer-certificate` (see Deploy)
- blocked `certificate changed or no longer trusted: …`: the system presents another certificate: compare its fingerprint, then trust it again
- blocked `management system not reachable: ...`: no interface answers (stopped, address, firewall); it clears by itself once the system answers; `check-connectivity` says why
- blocked `SFTP server's host key is not pm-sftp-host-key …`: the SFTP server presents another key: compare it, then update the option
- active `degraded: <interfaces>`: those interfaces are unreachable, unauthorised or rate-limited; `check-connectivity` says why
- active `N interface(s) available`: collecting
- waiting `connector discovering the management system's interfaces`: just started; it changes at the next status update (within 5 minutes)
- active `standby`: another unit is active (`ha-mode=kubernetes-lease`)

More: [TROUBLESHOOTING](https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/docs/TROUBLESHOOTING.md).

## Upgrade and rollback

```bash
juju refresh smo-observability-k8s --channel=latest/stable         # charm and image together
juju refresh smo-observability-k8s --revision=<previous> --resource connector-image=<previous resource revision>
```

- Each charm revision is released with one image revision, so a refresh never pulls an untested image, and nothing upgrades by itself.
- The connector keeps no state that a new version must migrate.
- During the restart (a few seconds) collection pauses; the next alarm-list read catches up on anything missed.

## Charm or standalone

- Standalone: the connector also runs without Juju (container or Python package) with a YAML configuration ([INSTALLATION](https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/docs/INSTALLATION.md)); you wire the rest yourself.
- The charm adds: configuration from `juju config`, the token in a Juju secret, certificates from a TLS provider, Prometheus, Grafana and Loki through COS relations, the `trust-producer-certificate` workflow, actions, and active-standby with a Kubernetes lease.

## Limitations

- amd64 only.
- Read-only: no alarm acknowledgement or configuration from Grafana.
- O-RAN R1 standardizes how data is found and delivered, not the format of each data type: R1 items that are not TS 28.111 alarm records or VES 7.x events are counted, not used.
- The TS 28.111 alarm list is polled (no notifications).
- SNMP: notifications only. Alarms raised before the connector first listened are not known until the sender repeats them (resynchronisation over SNMP GET is not implemented); the active set is kept across restarts. Notifications the mapping does not cover are counted and logged, not guessed.
- Live notifications need the management system to reach the connector's port 8443 (`callback-base-url`); without them alarms are still read every `fault-poll-interval` seconds.
- Some dashboards need data the management system may not offer (coordinates for the map, intent reports, measurement jobs for performance panels); those panels stay empty rather than showing invented values.
- Tested with Juju 3.6 on MicroK8s and Canonical Kubernetes; the integration tests use a synthetic test management system; the maintainers also test each release against a real one.

## More

- Project, issues and source: <https://github.com/kaldrivon/smo-observability-k8s-operator>
- Security reports: [SECURITY.md](https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/charm/SECURITY.md) · Contributing: [CONTRIBUTING.md](https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/charm/CONTRIBUTING.md)
- Juju: <https://documentation.ubuntu.com/juju/> · COS: <https://documentation.ubuntu.com/observability/>
- Standards: 3GPP TS 28.532, TS 32.435, TS 28.622, TS 28.312 (<https://www.3gpp.org/specifications>), TM Forum Open APIs TMF639 and TMF642 (<https://www.tmforum.org/oda/open-apis/>), ONAP VES (<https://docs.onap.org/projects/onap-vnfrqts-requirements/>)
