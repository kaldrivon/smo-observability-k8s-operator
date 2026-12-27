"""Charm state-transition tests (ops.testing). The workload is simulated; no Juju or Kubernetes needed."""

import json
import logging
import sys
from pathlib import Path

import ops
import yaml
from ops import testing

ROOT = Path(__file__).resolve().parents[2]
# charm code and libraries, plus the connector's configuration model (repository src/, which needs only pydantic
# and PyYAML) so the tests can check that the connector accepts what the charm renders
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "lib"), str(ROOT.parent / "src")]
from charm import CONF, SECRETS, SmoObservabilityCharm  # noqa: E402


def results(c: testing.Context) -> dict:
    """The results of the action the context just ran."""
    assert c.action_results is not None
    return c.action_results


def ctx():
    return testing.Context(SmoObservabilityCharm, charm_root=ROOT)


def container(tmp_path, **kw):
    return testing.Container(
        "connector",
        can_connect=True,
        mounts={"etc": testing.Mount(location="/etc/smo-observability", source=tmp_path)},
        execs={testing.Exec(["smo-observability", "--version"], stdout="0.1.0\n")},
        **kw,
    )


def secret():
    return testing.Secret(tracked_content={"token": "t0ken-value"}, owner=None)


def test_blocked_without_endpoint(tmp_path):
    out = ctx().run(ctx().on.config_changed(), testing.State(containers={container(tmp_path)}))
    assert isinstance(out.unit_status, ops.BlockedStatus)


def test_blocked_without_secret(tmp_path):
    st = testing.State(containers={container(tmp_path)}, config={"mns-root": "https://smo:8770/3GPPManagement"})
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status == ops.BlockedStatus("set credentials-secret (a Juju secret with key `token`)")


def test_rejects_plain_http(tmp_path):
    st = testing.State(containers={container(tmp_path)}, config={"mns-root": "http://smo/3GPPManagement"})
    out = ctx().run(ctx().on.config_changed(), st)
    assert "https" in out.unit_status.message


def test_renders_config_pushes_token_and_layer(tmp_path):
    s = secret()
    con = container(tmp_path)
    st = testing.State(
        leader=True,
        containers={con},
        secrets={s},
        config={
            "mns-root": "https://smo:8770/3GPPManagement",
            "credentials-secret": s.id,
            "tmf639-base": "https://smo:8770/tmf-api/resourceInventoryManagement/v4",
            "inventory-dns": "ManagedElement=A; ManagedElement=B",
            "source-id": "lab",
            "pm-rewrite-file-hosts": "10.0.0.5",
            "pm-allowed-file-hosts": "192.0.2.2",
            "inventory-container-dns": "SubNetwork=Lab; SubNetwork=East",
            "trusted-ca": "-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----",
        },
    )
    c = ctx()
    out = c.run(c.on.pebble_ready(con), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["source"]["id"] == "lab" and cfg["source"]["token_file"] == f"{SECRETS}/token"
    assert cfg["inventory"]["dns"] == ["ManagedElement=A", "ManagedElement=B"]
    assert cfg["pm_files"]["rewrite_file_hosts"] == ["10.0.0.5"]
    assert cfg["pm_files"]["allowed_file_hosts"] == ["192.0.2.2"]
    assert cfg["inventory"]["container_dns"] == ["SubNetwork=Lab", "SubNetwork=East"]
    assert cfg["source"]["ca_file"].endswith("trusted-ca.pem")
    assert (tmp_path / "secrets" / "token").read_text() == "t0ken-value"
    from smo_observability.configuration.settings import Settings  # the connector accepts what the charm renders

    Settings.model_validate(cfg)
    assert "t0ken-value" not in (tmp_path / "config.yaml").read_text()  # never in the config file
    layer = out.get_container("connector").layers["smo-observability"]
    svc = layer.services["smo-observability"]
    assert svc.command == f"smo-observability run --config {CONF}"
    assert svc.user_id == 584792
    assert set(layer.checks) == {"alive", "ready"}
    assert out.opened_ports == {testing.TCPPort(8080), testing.TCPPort(8443)}


def test_subscription_needs_tls(tmp_path):
    s = secret()
    st = testing.State(
        containers={container(tmp_path)},
        secrets={s},
        config={
            "mns-root": "https://smo/3GPPManagement",
            "credentials-secret": s.id,
            "fault-subscribe": True,
            "callback-base-url": "https://conn.example:30443",
        },
    )
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status == ops.BlockedStatus("fault-subscribe needs TLS: integrate with a tls-certificates provider")


def test_show_enabled_interfaces_action(tmp_path):
    st = testing.State(
        containers={container(tmp_path)}, config={"mns-root": "https://smo/3GPPManagement", "ves-enabled": True}
    )
    c = ctx()
    c.run(c.on.action("show-enabled-interfaces"), st)
    assert results(c)["ves"] == "True" and results(c)["tmf639"] == "False"


def test_oauth2_and_tmf642_render(tmp_path):
    s = testing.Secret(tracked_content={"client-secret": "cs-value"}, owner=None)
    con = container(tmp_path)
    st = testing.State(
        leader=True,
        containers={con},
        secrets={s},
        config={
            "tmf642-base": "https://nms:9443/tmf-api/alarm/v4",
            "fault-interface": "tmf642-alarm-management",
            "oauth2-token-url": "https://idp:8443/oauth2/token",
            "oauth2-client-id": "cos",
            "oauth2-scope": "alarm.read",
            "credentials-secret": s.id,
        },
    )
    c = ctx()
    c.run(c.on.pebble_ready(con), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["fault"]["interface"] == "tmf642-alarm-management"
    assert cfg["source"]["oauth2"]["client_secret_file"].endswith("client-secret") and "token_file" not in cfg["source"]
    assert (tmp_path / "secrets" / "client-secret").read_text() == "cs-value"
    from smo_observability.configuration.settings import Settings

    Settings.model_validate(cfg)


def test_tmf642_interface_needs_base(tmp_path):
    st = testing.State(
        containers={container(tmp_path)},
        config={"mns-root": "https://smo/3GPPManagement", "fault-interface": "tmf642-alarm-management"},
    )
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status == ops.BlockedStatus("fault-interface tmf642-alarm-management needs smo-url or tmf642-base")


def test_smo_url_alone_is_enough(tmp_path):
    s = secret()
    con = container(tmp_path)
    st = testing.State(
        leader=True,
        containers={con},
        secrets={s},
        config={"smo-url": "https://smo.example:8770", "credentials-secret": s.id},
    )
    c = ctx()
    c.run(c.on.pebble_ready(con), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["source"]["url"] == "https://smo.example:8770" and cfg["fault"]["interface"] == "auto"
    from smo_observability.configuration.settings import Settings

    s2 = Settings.model_validate(cfg)
    assert str(s2.source.mns_root) == "https://smo.example:8770/3GPPManagement"


FETCHED = {
    "to_trust": {
        "subject": "commonName=smo",
        "issuer": "commonName=smo",
        "kind": "self-signed server certificate",
        "not_after": "Dec 12 21:01:47 2031 GMT",
        "sha256_fingerprint": "AB:CD:EF",
    },
    "pem": "-----BEGIN CERTIFICATE-----\nPINNED\n-----END CERTIFICATE-----\n",
    "host_name_matches": True,
}


def trust_state(tmp_path, s):
    import json

    con = testing.Container(
        "connector",
        can_connect=True,
        mounts={"etc": testing.Mount(location="/etc/smo-observability", source=tmp_path)},
        execs={
            testing.Exec(["smo-observability", "--version"], stdout="0.1.0\n"),
            testing.Exec(
                ["smo-observability", "fetch-certificate", "--url", "https://smo.example:8770"],
                stdout=json.dumps(FETCHED),
            ),
        },
    )
    return con, testing.State(
        leader=True,
        containers={con},
        secrets={s},
        relations={testing.PeerRelation("smo-peers")},
        config={"smo-url": "https://smo.example:8770", "credentials-secret": s.id},
    )


def test_trust_action_shows_then_trusts(tmp_path):
    s = secret()
    con, st = trust_state(tmp_path, s)
    c = ctx()
    c.run(c.on.action("trust-producer-certificate"), st)
    assert results(c)["sha256-fingerprint"] == "AB:CD:EF" and "next-step" in results(c)
    assert not (tmp_path / "trusted-ca.pem").exists()  # showing trusts nothing
    out = c.run(c.on.action("trust-producer-certificate", params={"fingerprint": "abcdef"}), st)
    assert "PINNED" in (tmp_path / "trusted-ca.pem").read_text()
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["source"]["ca_file"].endswith("trusted-ca.pem")
    assert "PINNED" in out.get_relation(next(iter(st.relations)).id).local_app_data["producer-certificate"]


def test_trust_action_refuses_wrong_fingerprint(tmp_path):
    s = secret()
    con, st = trust_state(tmp_path, s)
    c = ctx()
    import pytest

    with pytest.raises(testing.ActionFailed):
        c.run(c.on.action("trust-producer-certificate", params={"fingerprint": "00:11"}), st)
    assert not (tmp_path / "trusted-ca.pem").exists()


def test_streaming_secret_shared_and_rendered(tmp_path):
    s = secret()
    con = container(tmp_path)
    st = testing.State(
        leader=True,
        containers={con},
        secrets={s},
        relations={testing.PeerRelation("smo-peers")},
        config={
            "smo-url": "https://smo.example:8770",
            "credentials-secret": s.id,
            "callback-base-url": "https://10.0.0.5:30443",
            "pm-streaming": True,
            "pm-subscribe": True,
        },
    )
    c = ctx()
    out = c.run(c.on.config_changed(), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["streaming"]["enabled"] is True and cfg["pm_files"]["subscribe"] is True
    rel = out.get_relation(next(iter(st.relations)).id)
    secret_value = rel.local_app_data["stream-target-secret"]
    assert (tmp_path / "secrets" / "stream-target").read_text().strip() == secret_value
    c.run(c.on.action("show-stream-target"), out)
    assert results(c)["stream-target"] == (
        f"https://10.0.0.5:30443/streaming/{secret_value}/StreamingDataReportingMnS/v1800"
    )
    from smo_observability.configuration.settings import Settings

    Settings.model_validate(cfg)
    c.run(c.on.action("rotate-stream-target"), out)
    new_value = results(c)["stream-target"].split("/streaming/")[1].split("/")[0]
    assert new_value != secret_value and len(new_value) >= 32
    assert (tmp_path / "secrets" / "stream-target").read_text().strip() == new_value


def test_receivers_hardening_rendered(tmp_path):
    """VES without credentials only when allowed explicitly; the callback sender allowlist reaches the connector."""
    s = secret()
    for extra, ves in (
        ({"ves-allow-unauthenticated": True}, {"enabled": True, "allow_unauthenticated": True}),
        ({"ves-user": "ves"}, None),
    ):
        st = testing.State(
            containers={container(tmp_path)},
            secrets={s},
            config={
                "smo-url": "https://smo.example:8770",
                "credentials-secret": s.id,
                "ves-enabled": True,
                "callback-allowed-sources": "192.168.138.226, 10.97.0.0/24",
                **extra,
            },
        )
        out = ctx().run(ctx().on.config_changed(), st)
        if ves is None:  # ves-user, but no ves-password in the secret
            assert "ves-password" in out.unit_status.message, out.unit_status
            continue
        cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
        assert cfg["ves"]["enabled"] is True and cfg["ves"]["allow_unauthenticated"] is True
        assert cfg["server"]["callback_allowed_sources"] == ["192.168.138.226", "10.97.0.0/24"]
        from smo_observability.configuration.settings import Settings

        Settings.model_validate(cfg)


def test_certificate_names_the_callback_address(tmp_path):
    s = secret()
    st = testing.State(
        leader=True,
        containers={container(tmp_path)},
        secrets={s},
        config={
            "smo-url": "https://smo.example:8770",
            "credentials-secret": s.id,
            "callback-base-url": "https://10.97.0.12:30443",
        },
    )
    c = ctx()
    with c(c.on.update_status(), st) as mgr:
        req = mgr.charm._cert_request()
        assert req.sans_ip == {"10.97.0.12"}
        assert any(n.endswith(".svc.cluster.local") for n in (req.sans_dns or ()))


CA1 = "-----BEGIN CERTIFICATE-----\nQ09TLWNh\n-----END CERTIFICATE-----"
KILL = ["python3", "-c", "import os, signal; os.kill(1, signal.SIGTERM)"]


def ca_container(tmp_path, forwarding=False):
    layers = {}
    if forwarding:
        layers["logs"] = ops.pebble.Layer(
            {
                "log-targets": {
                    "loki-logging/0": {
                        "override": "replace",
                        "type": "loki",
                        "location": "https://lb/cos-loki-0/loki/api/v1/push",
                        "services": ["all"],
                    }
                }
            }
        )
    return testing.Container(
        "connector",
        can_connect=True,
        layers=layers,
        mounts={
            "etc": testing.Mount(location="/etc/smo-observability", source=tmp_path / "etc"),
            "ssl": testing.Mount(location="/etc/ssl/certs", source=tmp_path / "ssl"),
        },
        execs={testing.Exec(["smo-observability", "--version"], stdout="0.1.0\n"), testing.Exec(KILL)},
    )


def ca_relation(v1=True):
    if v1:
        return testing.Relation("receive-ca-cert", remote_app_data={"certificates": json.dumps([CA1]), "version": "1"})
    return testing.Relation(
        "receive-ca-cert",
        remote_units_data={
            0: {"ca": json.dumps(CA1), "certificate": json.dumps(CA1), "chain": json.dumps([CA1]), "version": "0"}
        },
    )


def test_receive_ca_written_before_forwarding_without_restart(tmp_path):
    (tmp_path / "etc").mkdir()
    (tmp_path / "ssl").mkdir()
    con, rel = ca_container(tmp_path), ca_relation()
    loki = testing.Relation(
        "logging", remote_units_data={0: {"endpoint": json.dumps({"url": "https://lb/cos-loki-0/loki/api/v1/push"})}}
    )
    c = ctx()
    out = c.run(c.on.pebble_ready(con), testing.State(leader=True, containers={con}, relations={rel, loki}))
    assert (tmp_path / "ssl" / "kaldrivon-receive-ca.pem").read_text().strip() == CA1
    assert KILL not in [h.command for h in c.exec_history.get("connector", [])]  # CA first, then log targets
    assert out.get_container("connector").plan.to_dict().get("log-targets")  # forwarding set up after it
    assert out.get_relation(rel.id).local_app_data["version"] == "1"


def test_receive_ca_v0_late_arrival_restarts_once(tmp_path):
    (tmp_path / "etc").mkdir()
    (tmp_path / "ssl").mkdir()
    con, rel = ca_container(tmp_path, forwarding=True), ca_relation(v1=False)
    c = ctx()
    c.run(c.on.relation_changed(rel), testing.State(containers={con}, relations={rel}))
    assert (tmp_path / "ssl" / "kaldrivon-receive-ca.pem").read_text().strip() == CA1
    assert KILL in [h.command for h in c.exec_history["connector"]]
    c2 = ctx()  # same CA again: nothing to do, no second restart
    c2.run(c2.on.relation_changed(rel), testing.State(containers={con}, relations={rel}))
    assert KILL not in [h.command for h in c2.exec_history.get("connector", [])]


def test_receive_ca_removed_when_relation_goes(tmp_path):
    (tmp_path / "etc").mkdir()
    (tmp_path / "ssl").mkdir()
    (tmp_path / "ssl" / "kaldrivon-receive-ca.pem").write_text(CA1 + "\n")
    con, rel = ca_container(tmp_path), ca_relation()
    c = ctx()
    c.run(c.on.relation_broken(rel), testing.State(containers={con}, relations={rel}))
    assert not (tmp_path / "ssl" / "kaldrivon-receive-ca.pem").exists()


def test_empty_token_is_reported_as_missing_or_empty(tmp_path):
    s = testing.Secret(tracked_content={"token": ""}, owner=None)
    st = testing.State(
        containers={container(tmp_path)},
        secrets={s},
        config={"mns-root": "https://smo:8770/3GPPManagement", "credentials-secret": s.id},
    )
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status == ops.BlockedStatus("credentials-secret has no `token` value (missing or empty)")


def _running(tmp_path):
    layer = ops.pebble.Layer(
        {"services": {"smo-observability": {"override": "replace", "command": "x", "startup": "enabled"}}}
    )
    return testing.Container(
        "connector",
        can_connect=True,
        layers={"base": layer},
        service_statuses={"smo-observability": ops.pebble.ServiceStatus.ACTIVE},
        mounts={"etc": testing.Mount(location="/etc/smo-observability", source=tmp_path)},
        execs={testing.Exec(["smo-observability", "--version"], stdout="0.1.0\n")},
    )


def _status_with_tls_error(tmp_path, monkeypatch, pinned: bool):
    import charm as charm_mod

    caps = {
        "leader": True,
        "interfaces": {"3gpp-fault-mns": {"status": "tls_error"}, "tmf639-resource-inventory": {"status": "supported"}},
    }
    monkeypatch.setattr(charm_mod.SmoObservabilityCharm, "_capabilities", lambda self: caps)
    s = secret()
    peer = testing.PeerRelation(
        "smo-peers",
        local_app_data={"producer-certificate": json.dumps({"url": "https://smo:8770", "sha256": "AA", "pem": CA1})}
        if pinned
        else {},
    )
    st = testing.State(
        leader=True,
        containers={_running(tmp_path)},
        secrets={s},
        relations={peer},
        config={"mns-root": "https://smo:8770/3GPPManagement", "credentials-secret": s.id},
    )
    return ctx().run(ctx().on.update_status(), st).unit_status


def test_tls_error_with_a_stored_certificate_says_it_changed(tmp_path, monkeypatch):
    st = _status_with_tls_error(tmp_path, monkeypatch, pinned=True)
    assert st.name == "blocked" and st.message.startswith("certificate changed or no longer trusted")


def test_tls_error_without_a_stored_certificate_says_not_trusted(tmp_path, monkeypatch):
    st = _status_with_tls_error(tmp_path, monkeypatch, pinned=False)
    assert st == ops.BlockedStatus("certificate not trusted: run the trust-producer-certificate action")


def test_tls_error_on_a_host_whose_other_interfaces_work_is_degraded_not_blocked(tmp_path, monkeypatch):
    """The certificate is trusted (the alarm list works on that host); TMF642 on the same host drops its connection:
    degraded, not 'certificate changed'. The same error on another host, where nothing works, still blocks."""
    import charm as charm_mod

    url = "https://smo:8770"
    for other, expected in ((url, "active"), ("https://tmf.other:443", "blocked")):
        caps = {
            "leader": True,
            "interfaces": {
                "3gpp-alarm-list": {
                    "status": "supported",
                    "url": f"{url}/3GPPManagement/ProvMnS/v1800/X=1/AlarmList=1",
                },
                "tmf642-alarm-management": {"status": "tls_error", "url": f"{other}/tmf-api/alarm/v4/alarm"},
            },
        }
        monkeypatch.setattr(charm_mod.SmoObservabilityCharm, "_capabilities", lambda self, c=caps: c)
        s = secret()
        peer = testing.PeerRelation(
            "smo-peers",
            local_app_data={"producer-certificate": json.dumps({"url": url, "sha256": "AA", "pem": CA1})},
        )
        st = testing.State(
            leader=True,
            containers={_running(tmp_path)},
            secrets={s},
            relations={peer},
            config={"mns-root": f"{url}/3GPPManagement", "credentials-secret": s.id},
        )
        out = ctx().run(ctx().on.update_status(), st).unit_status
        assert out.name == expected, out
        if expected == "active":
            assert "tmf642-alarm-management" in out.message


def test_every_interface_down_is_blocked_some_down_is_degraded(tmp_path, monkeypatch):
    import charm as charm_mod

    def status(ifs):
        monkeypatch.setattr(
            charm_mod.SmoObservabilityCharm, "_capabilities", lambda self: {"leader": True, "interfaces": ifs}
        )
        s = secret()
        st = testing.State(
            leader=True,
            containers={_running(tmp_path)},
            secrets={s},
            config={"mns-root": "https://smo:8770/3GPPManagement", "credentials-secret": s.id},
        )
        return ctx().run(ctx().on.update_status(), st).unit_status

    down = status({"3gpp-fault-mns": {"status": "unreachable"}, "tmf639-resource-inventory": {"status": "unreachable"}})
    assert down.name == "blocked" and down.message.startswith("management system not reachable")
    some = status({"3gpp-fault-mns": {"status": "unreachable"}, "tmf639-resource-inventory": {"status": "supported"}})
    assert some == ops.ActiveStatus("degraded: 3gpp-fault-mns")
    starting = status({})  # right after a (re)start
    assert starting == ops.WaitingStatus("connector discovering the management system's interfaces")
    pending = status({"sftp-pm-files": {"status": "pending"}, "ves-event-listener": {"status": "not_configured"}})
    assert pending.name == "waiting"


def test_show_enabled_interfaces_uses_discovery(tmp_path, monkeypatch):
    import charm as charm_mod

    caps = {
        "leader": True,
        "interfaces": {
            "3gpp-fault-mns": {"status": "supported"},
            "tmf639-resource-inventory": {"status": "supported"},
            "tmf642-alarm-management": {"status": "not_offered"},
        },
    }
    monkeypatch.setattr(charm_mod.SmoObservabilityCharm, "_capabilities", lambda self: caps)
    c = ctx()
    c.run(
        c.on.action("show-enabled-interfaces"),
        testing.State(containers={container(tmp_path)}, config={"smo-url": "https://smo:8770"}),
    )
    r = results(c)
    assert r["based-on"] == "connector discovery"
    assert r["fault-mns"] == "True" and r["tmf639"] == "True" and r["tmf642"] == "False (not_offered)"


def test_show_enabled_interfaces_smo_url_only_without_connector(tmp_path):
    c = ctx()
    c.run(
        c.on.action("show-enabled-interfaces"),
        testing.State(containers={container(tmp_path)}, config={"smo-url": "https://smo:8770"}),
    )
    r = results(c)
    assert r["based-on"].startswith("configuration only")
    assert r["fault-mns"] == "found from smo-url (not checked yet)"


# ------------------------------------------------------------------------------------- proxy and secret redaction
TOKEN = "t0ken-value"
VES_PASSWORD = "ves-pa55word-value"
PROXY = "http://proxyuser:proxy-pa55@proxy.example:3128"


def _ready_state(tmp_path, **config):
    s = testing.Secret(tracked_content={"token": TOKEN, "ves-password": VES_PASSWORD}, owner=None)
    return testing.State(
        leader=True,
        containers={container(tmp_path)},
        secrets={s},
        relations={testing.PeerRelation("smo-peers")},
        config={"smo-url": "https://smo.example:8770", "credentials-secret": s.id, **config},
    )


def _service_env(out: testing.State) -> dict:
    layer = out.get_container("connector").layers["smo-observability"]
    return dict(layer.services["smo-observability"].environment)


def test_model_proxy_not_used_unless_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("JUJU_CHARM_HTTPS_PROXY", PROXY)
    out = ctx().run(ctx().on.config_changed(), _ready_state(tmp_path))
    env = _service_env(out)
    assert not {"HTTPS_PROXY", "https_proxy", "NO_PROXY"} & set(env)


def test_model_proxy_passed_with_cluster_addresses_excluded(tmp_path, monkeypatch):
    monkeypatch.setenv("JUJU_CHARM_HTTPS_PROXY", PROXY)
    monkeypatch.setenv("JUJU_CHARM_NO_PROXY", "smo.internal,10.0.0.5")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.152.183.1")
    out = ctx().run(ctx().on.config_changed(), _ready_state(tmp_path, **{"use-juju-proxy": True}))
    env = _service_env(out)
    assert env["HTTPS_PROXY"] == env["https_proxy"] == PROXY
    no_proxy = env["NO_PROXY"].split(",")
    assert env["no_proxy"] == env["NO_PROXY"]
    assert {"smo.internal", "10.0.0.5", "10.152.183.1", "127.0.0.1", "localhost", ".svc", ".cluster.local"} <= set(
        no_proxy
    )


def test_model_proxy_enabled_without_model_proxy_changes_nothing(tmp_path, monkeypatch):
    for name in ("JUJU_CHARM_HTTPS_PROXY", "JUJU_CHARM_HTTP_PROXY", "JUJU_CHARM_NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    out = ctx().run(ctx().on.config_changed(), _ready_state(tmp_path, **{"use-juju-proxy": True}))
    assert "NO_PROXY" not in _service_env(out)


def test_secrets_never_in_status_logs_or_action_results(tmp_path, monkeypatch, caplog):
    """Token, VES password and proxy credentials stay out of everything an operator or a log collector sees."""
    import charm as charm_mod

    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("JUJU_CHARM_HTTPS_PROXY", PROXY)
    monkeypatch.setattr(charm_mod.SmoObservabilityCharm, "_http", lambda self, path, method="GET": "smo_leader 1\n")
    monkeypatch.setattr(charm_mod.SmoObservabilityCharm, "_cli", lambda self, *args: "ok")
    c = ctx()
    out = c.run(c.on.config_changed(), _ready_state(tmp_path, **{"use-juju-proxy": True, "ves-user": "ves"}))
    seen = [out.unit_status.message]
    for action in (
        "diagnostic-report",
        "show-enabled-interfaces",
        "show-collection-statistics",
        "show-subscription-status",
        "validate-config",
        "check-connectivity",
        "show-standards-coverage",
    ):
        c.run(c.on.action(action), out)
        seen.append(json.dumps(results(c)))
    seen.append(caplog.text)
    seen.append((tmp_path / "config.yaml").read_text())
    everything = "\n".join(seen)
    assert (tmp_path / "secrets" / "ves-password").read_text() == VES_PASSWORD  # delivered to the workload only
    for value in (TOKEN, VES_PASSWORD, "proxy-pa55", PROXY):
        assert value not in everything


# ------------------------------------------------------------------ 0.2.0: alarm list, SFTP files, R1 DME
FP = "SHA256:" + "A" * 43


def _cfg(tmp_path) -> dict:
    return yaml.safe_load((tmp_path / "config.yaml").read_text())


def test_alarm_list_sftp_and_r1_render(tmp_path):
    s = testing.Secret(tracked_content={"token": "t", "sftp-password": "sftp-pw-value"}, owner=None)
    st = testing.State(
        leader=True,
        containers={container(tmp_path)},
        secrets={s},
        relations={testing.PeerRelation("smo-peers")},
        config={
            "smo-url": "https://smo.example:8770",
            "credentials-secret": s.id,
            "fault-interface": "3gpp-alarm-list",
            "alarm-list-dn": "SubNetwork=1",
            "pm-sftp-host": "files.example",
            "pm-sftp-user": "pm",
            "pm-sftp-host-key": FP,
            "pm-sftp-directory": "/export/pm",
            "r1-dme-types": "example.std:alarm-records:1.0.0",
        },
    )
    ctx().run(ctx().on.config_changed(), st)
    cfg = _cfg(tmp_path)
    assert cfg["fault"]["interface"] == "3gpp-alarm-list" and cfg["fault"]["alarm_list_dn"] == "SubNetwork=1"
    assert cfg["fault"]["alarm_list_covers_all"] is False
    sftp = cfg["pm_files"]["sftp"]
    assert sftp["host_key_sha256"] == FP and sftp["password_file"].endswith("sftp-password")
    assert (tmp_path / "secrets" / "sftp-password").read_text() == "sftp-pw-value"
    assert cfg["r1"]["dme_type_ids"] == ["example.std:alarm-records:1.0.0"]
    assert "sftp-pw-value" not in (tmp_path / "config.yaml").read_text()


def test_new_option_problems(tmp_path):
    base = {"smo-url": "https://smo.example:8770", "credentials-secret": secret().id}
    for extra, msg in (
        ({"fault-interface": "3gpp-alarm-list"}, "needs alarm-list-dn"),
        ({"pm-sftp-host": "files.example", "pm-sftp-user": "pm"}, "needs pm-sftp-host-key"),
        ({"r1-dme-types": "a:b:1", "smo-url": "", "mns-root": "https://smo.example/3GPPManagement"}, "r1-dme-types"),
        ({"metrics-scrape-interval": 5}, "metrics-scrape-interval"),
        ({"ves-enabled": True}, "ves-enabled needs ves-user"),
        ({"callback-allowed-sources": "10.0.0.0/8, not-an-ip"}, "callback-allowed-sources: not-an-ip"),
    ):
        st = testing.State(containers={container(tmp_path)}, secrets={secret()}, config={**base, **extra})
        out = ctx().run(ctx().on.config_changed(), st)
        assert out.unit_status.name == "blocked" and msg in out.unit_status.message, out.unit_status


def test_sftp_needs_a_credential(tmp_path):
    s = secret()
    st = testing.State(
        containers={container(tmp_path)},
        secrets={s},
        config={
            "smo-url": "https://smo.example:8770",
            "credentials-secret": s.id,
            "pm-sftp-host": "files.example",
            "pm-sftp-user": "pm",
            "pm-sftp-host-key": FP,
        },
    )
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status == ops.BlockedStatus(
        "credentials-secret has no `sftp-password` or `sftp-private-key` (needed by pm-sftp-host)"
    )


MAPPING = """
raise_notifications: [1.3.6.1.4.1.99999.2.0.1]
clear_notifications: [1.3.6.1.4.1.99999.2.0.2]
fields: {alarm_id: 1.3.6.1.4.1.99999.1.1, managed_object: 1.3.6.1.4.1.99999.1.2, severity: 1.3.6.1.4.1.99999.1.3}
"""


def test_snmp_renders_v3_v2c_mapping_and_opens_the_udp_port(tmp_path):
    s = testing.Secret(
        tracked_content={
            "token": "t",
            "snmp-auth-key": "Au7hValue",
            "snmp-priv-key": "Pr1vValue",
            "snmp-community": "C0mmValue",
        },
        owner=None,
    )
    st = testing.State(
        leader=True,
        containers={container(tmp_path)},
        secrets={s},
        relations={testing.PeerRelation("smo-peers")},
        config={
            "smo-url": "https://smo.example:8770",
            "credentials-secret": s.id,
            "snmp-enabled": True,
            "snmp-v3-user": "fm-nbi",
            "snmp-v3-engine-id": "0x80001f8880c71100000000",
            "snmp-allow-v2c": True,
            "snmp-allowed-sources": "10.0.0.0/8, 192.0.2.7",
            "snmp-mapping": MAPPING,
        },
    )
    out = ctx().run(ctx().on.config_changed(), st)
    snmp = _cfg(tmp_path)["snmp"]
    assert snmp["v3_user"]["name"] == "fm-nbi" and snmp["v3_user"]["auth_key_file"].endswith("snmp-auth-key")
    assert snmp["v2c_community_file"].endswith("snmp-community")
    assert snmp["allowed_sources"] == ["10.0.0.0/8", "192.0.2.7"]
    assert snmp["mapping"]["fields"]["severity"] == "1.3.6.1.4.1.99999.1.3"
    assert (tmp_path / "secrets" / "snmp-priv-key").read_text() == "Pr1vValue\n"
    text = (tmp_path / "config.yaml").read_text()
    assert not [v for v in ("Au7hValue", "Pr1vValue", "C0mmValue") if v in text]
    assert ops.Port("udp", 1162) in out.opened_ports


def test_snmp_alone_needs_no_management_system_or_token(tmp_path):
    s = testing.Secret(tracked_content={"snmp-community": "c0m"}, owner=None)
    st = testing.State(
        leader=True,
        containers={container(tmp_path)},
        secrets={s},
        relations={testing.PeerRelation("smo-peers")},
        config={"credentials-secret": s.id, "snmp-enabled": True, "snmp-allow-v2c": True},
    )
    ctx().run(ctx().on.config_changed(), st)
    cfg = _cfg(tmp_path)
    assert "url" not in cfg["source"] and cfg["snmp"]["enabled"]


def test_snmp_problems_block(tmp_path):
    def status(**c):
        s = testing.Secret(tracked_content={"token": "t", "snmp-community": "x"}, owner=None)
        st = testing.State(
            containers={container(tmp_path)},
            secrets={s},
            config={"smo-url": "https://smo.example:8770", "credentials-secret": s.id, "snmp-enabled": True, **c},
        )
        return ctx().run(ctx().on.config_changed(), st).unit_status

    assert "snmp-v3-user or snmp-allow-v2c" in status().message
    assert "unknown key" in status(**{"snmp-allow-v2c": True, "snmp-mapping": "traps: [1.2.3]"}).message
    assert "list of OIDs" in status(**{"snmp-allow-v2c": True, "snmp-mapping": "raise_notifications: [abc]"}).message
    blocked = status(**{"snmp-v3-user": "u"})
    assert "snmp-auth-key" in blocked.message and "snmp-priv-key" in blocked.message


def test_draft_snmp_mapping_runs_the_connector_offline(tmp_path):
    draft = "# Draft snmp.mapping from: EXAMPLE-ALARM-MIB\nraise_notifications: []\n"
    con = testing.Container(
        "connector",
        can_connect=True,
        mounts={"state": testing.Mount(location="/var/lib/smo-observability", source=tmp_path)},
        execs={testing.Exec(["smo-observability", "snmp-draft-mapping"], stdout=draft)},
    )
    c = ctx()
    mib = "EXAMPLE-ALARM-MIB DEFINITIONS ::= BEGIN END"
    c.run(c.on.action("draft-snmp-mapping", params={"mibs": mib}), testing.State(containers={con}))
    assert c.action_results == {"mapping": draft}
    assert not (tmp_path / "mib-draft").exists()  # the MIB text is not kept


def test_draft_snmp_mapping_refuses_non_mib_text(tmp_path):
    import pytest

    c = ctx()
    with pytest.raises(testing.ActionFailed):
        c.run(
            c.on.action("draft-snmp-mapping", params={"mibs": "hello"}), testing.State(containers={container(tmp_path)})
        )


def test_scrape_interval_is_sent_to_prometheus(tmp_path):
    import json

    rel = testing.Relation("metrics-endpoint")
    st = testing.State(
        leader=True,
        containers={container(tmp_path)},
        secrets={secret()},
        relations={rel, testing.PeerRelation("smo-peers")},
        config={"smo-url": "https://smo.example", "credentials-secret": secret().id, "metrics-scrape-interval": 15},
    )
    out = ctx().run(ctx().on.config_changed(), st)
    jobs = json.loads(out.get_relation(rel.id).local_app_data["scrape_jobs"])
    assert jobs[0]["scrape_interval"] == "15s"


def test_snmp_v2c_is_flagged_in_the_status(tmp_path, monkeypatch):
    import charm as charm_mod

    caps = {"leader": True, "interfaces": {"snmp-fm-notifications": {"status": "listening"}}}
    monkeypatch.setattr(charm_mod.SmoObservabilityCharm, "_capabilities", lambda self: caps)
    s = testing.Secret({"token": "t", "snmp-community": "public"})
    st = testing.State(
        leader=True,
        containers={_running(tmp_path)},
        secrets={s},
        config={"snmp-enabled": True, "snmp-allow-v2c": True, "credentials-secret": s.id},
    )
    out = ctx().run(ctx().on.update_status(), st).unit_status
    assert out.name == "active" and "SNMP v2c on" in out.message, out


def test_pm_late_window_rendered_and_checked(tmp_path):
    """pm-late-window (a Prometheus-style duration) reaches the connector in seconds; a bad value blocks."""
    s = secret()
    base = {"smo-url": "https://smo.example:8770", "credentials-secret": s.id}
    st = testing.State(containers={container(tmp_path)}, secrets={s}, config={**base, "pm-late-window": "26h"})
    ctx().run(ctx().on.config_changed(), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["pm_late_window_s"] == 26 * 3600 and cfg["scrape_interval_s"] == 60
    st = testing.State(containers={container(tmp_path)}, secrets={s}, config={**base, "pm-late-window": "two hours"})
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status.name == "blocked" and "pm-late-window" in out.unit_status.message


def test_mns_roots_rendered_and_checked(tmp_path):
    """fault-mns-root, prov-mns-root and file-data-mns-root reach the connector as source.mns_roots; https only."""
    s = secret()
    base = {"smo-url": "https://smo.example:8770", "credentials-secret": s.id}
    roots = {
        "fault-mns-root": "https://fm.example:8443/3GPPManagement",
        "file-data-mns-root": "https://pm.example/3GPPManagement",
    }
    st = testing.State(containers={container(tmp_path)}, secrets={s}, config={**base, **roots})
    ctx().run(ctx().on.config_changed(), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["source"]["mns_roots"] == {
        "fault": "https://fm.example:8443/3GPPManagement",
        "file_data_reporting": "https://pm.example/3GPPManagement",
    }
    assert cfg["source"]["url"] == "https://smo.example:8770"
    st = testing.State(
        containers={container(tmp_path)},
        secrets={s},
        config={"credentials-secret": s.id, "prov-mns-root": "http://prov.example/3GPPManagement"},
    )
    out = ctx().run(ctx().on.config_changed(), st)
    assert out.unit_status.name == "blocked" and "prov-mns-root must start with https://" in out.unit_status.message


def test_mns_root_alone_is_a_management_system(tmp_path):
    s = secret()
    st = testing.State(
        containers={container(tmp_path)},
        secrets={s},
        config={"credentials-secret": s.id, "fault-mns-root": "https://fm.example/3GPPManagement"},
    )
    ctx().run(ctx().on.config_changed(), st)
    cfg = yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert cfg["source"]["mns_roots"] == {"fault": "https://fm.example/3GPPManagement"} and "url" not in cfg["source"]


def test_trust_keeps_one_certificate_per_address(tmp_path):
    """A second address (fault-mns-root on another host) gets its own confirmed certificate; the first one stays."""
    import json

    s = secret()
    con, st = trust_state(tmp_path, s)
    peer = next(iter(st.relations))
    old = {"url": "https://fm.example:8443", "sha256": "11", "pem": CA1}  # format before 0.2.5: a single object
    peer = testing.PeerRelation("smo-peers", id=peer.id, local_app_data={"producer-certificate": json.dumps(old)})
    st = testing.State(
        leader=True,
        containers={con},
        secrets={s},
        relations={peer},
        config={
            "smo-url": "https://smo.example:8770",
            "credentials-secret": s.id,
            "fault-mns-root": "https://fm.example:8443/3GPPManagement",
        },
    )
    c = ctx()
    out = c.run(c.on.action("trust-producer-certificate", params={"fingerprint": "abcdef"}), st)
    pins = json.loads(out.get_relation(peer.id).local_app_data["producer-certificate"])
    assert {p["url"] for p in pins} == {"https://smo.example:8770", "https://fm.example:8443"}
    pem = (tmp_path / "trusted-ca.pem").read_text()
    assert "PINNED" in pem and "Q09TLWNh" in pem
    import pytest

    with pytest.raises(testing.ActionFailed):  # only the system's own addresses
        c.run(c.on.action("trust-producer-certificate", params={"url": "https://elsewhere.example"}), st)
    out = c.run(c.on.action("forget-producer-certificate", params={"url": "https://fm.example:8443"}), out)
    pins = json.loads(out.get_relation(peer.id).local_app_data["producer-certificate"])
    assert [p["url"] for p in pins] == ["https://smo.example:8770"]
