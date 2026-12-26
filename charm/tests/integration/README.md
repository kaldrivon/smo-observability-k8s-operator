# Integration tests

Real deployments, nothing mocked on the Juju or Kubernetes side: the packed charm and the connector image on a Juju
model, with `prometheus-k8s`, `grafana-k8s`, `loki-k8s` (track `2/stable`) and `self-signed-certificates`
(`1/stable`) from Charmhub. The only test double is the management system: `tests/serve_mock_smo.py`, a synthetic
system that speaks the standard interfaces over HTTPS (three network functions, two alarms, one measurement file).

| Test | Checks |
|---|---|
| `test_deploy_blocks_until_configured` | deploys; `blocked` with the reason while unconfigured |
| `test_active_after_address_secret_and_certificate` | secret, address, certificate confirmed by fingerprint (compared with the CA file); `active`, both alarms and the inventory in `/metrics` |
| `test_actions_read_only_and_without_secrets` | diagnostic actions answer and never contain the token |
| `test_prometheus_scrapes_metrics_and_loads_alert_rules` | `metrics-endpoint`: the alarms queried from Prometheus; every alert rule loaded |
| `test_grafana_receives_dashboards` | `grafana-dashboard`: every shipped dashboard listed by Grafana's API |
| `test_loki_receives_logs` | `logging`: the application's logs in Loki |
| `test_certificates_relation_serves_issued_certificate` | `certificates`: port 8443 presents a certificate for the service name, verified with the provider's CA |
| `test_receive_ca_cert_installs_ca_for_log_forwarding` | `receive-ca-cert`: the provider's CA in the workload container's trust store |
| `test_config_error_and_recovery` | a wrong option blocks with its reason; fixing it restores collection |
| `test_workload_restart_reconciles` | the service restarts; the connector reads the alarms again and the unit is ready |
| `test_relation_removal_keeps_the_unit_working[*]` | each relation removed in turn: the unit stays ready and cleans up (CA file removed, issued certificate withdrawn) |

## Run

On Ubuntu 26.04 (or 24.04) with Juju 3.6 bootstrapped on MicroK8s (for example `sudo concierge prepare -p microk8s`), plus the
`rockcraft` and `charmcraft` snaps:

```bash
cd smo-observability-k8s-operator
charm/tests/integration/prepare.sh      # builds the rock, imports it, starts the test system, writes ~/smo-it/env
. ~/smo-it/env
cd charm
charmcraft pack --platform ubuntu-26.04-amd64   # one .charm; or with --destructive-mode (sudo) on Ubuntu 26.04
tox -e integration                      # about 20-30 minutes
```

`KEEP_MODEL=1` keeps the model for inspection; `COS_CHANNEL` and `SSC_CHANNEL` change the channels of the COS and
certificate charms. CI: `.github/workflows/integration.yaml` (same steps, Concierge on a GitHub runner), on every relevant change; it stops at
the first failure (`-x`).

The tests reach the pods by their addresses from the host, which works on MicroK8s. They do not run with
`charmcraft test` (spread): spread copies only `charm/` into its test machine, and the tests need the connector image
and the test system from the rest of the repository.
