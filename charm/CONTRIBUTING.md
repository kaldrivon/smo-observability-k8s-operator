# Contributing to the charm

This is the guide for `charm/` (the Juju charm `smo-observability-k8s`). The project-wide rules (standards
only, read-only, no fake data, documentation with every change, nothing internal in what operators see) and the
connector's own development are in the repository's [CONTRIBUTING.md](../CONTRIBUTING.md); they apply here too.

## Set up

Ubuntu 26.04 or 24.04 (or any Linux with Python 3.12 or later; the charm runs on 3.14) and [uv](https://docs.astral.sh/uv/):

```bash
sudo snap install astral-uv --classic          # or: curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/kaldrivon/smo-observability-k8s-operator && cd smo-observability-k8s-operator/charm
uv tool install tox --with tox-uv              # or run every tox command below as: uvx --with tox-uv tox ...
sudo apt-get install -y libatomic1             # pyright's Node.js needs it; minimal Ubuntu images lack it
```

The charm's dependencies are in `pyproject.toml` and locked in `uv.lock`; tox creates its environments from the
lock. After changing dependencies: `uv lock`, and commit both files. CI fails when they disagree
(`uv lock --check`).

## Commands

| Command | Does |
|---|---|
| `tox -e format` | formats the code (ruff format, ruff check --fix) |
| `tox -e lint` | codespell, ruff check, ruff format --check, pyright |
| `tox -e unit` | unit tests with `ops.testing` (no Juju), with coverage |
| `tox -e integration` | integration tests on a real Juju model (below) |
| `tox` | format, lint and unit |

Conventions: Python 3.12+ (runs on 3.14), line length 120, ruff rules in `pyproject.toml`, type-checked with pyright (basic). Log with
the `logging` module, never `print`; never log or return secret values (tokens, passwords, proxy URLs, private
keys): `tests/unit/test_charm.py::test_secrets_never_in_status_logs_or_action_results` guards this. Status is set
only in the `collect-status` handler. Commands in the workload container run through Pebble with an argument list
and a timeout.

## Build

```bash
python3 sync_assets.py            # copies dashboards and alert rules from the repository into src/
charmcraft pack --platform ubuntu-26.04-amd64   # uses LXD; on an Ubuntu 26.04 machine also with --destructive-mode (sudo)
# ubuntu-24.04-amd64 builds the 24.04 charm; without --platform both are built
```

The charm uses Charmcraft's `uv` plugin. Packages with compiled parts (cryptography, cffi, pydantic-core, rpds-py,
PyYAML) are installed only as binary wheels (`[tool.uv] no-build-package`), so a pack never needs a Rust or C
toolchain.

The workload image is built separately from `containers/rockcraft.yaml` with `../containers/pack-rock.sh` (LXD; it packs from the repository root because the rock takes its source from there).

## Integration tests

They deploy the packed charm with the real `prometheus-k8s`, `grafana-k8s`, `loki-k8s` and
`self-signed-certificates` charms and check every relation, relation removal, a configuration error and recovery,
and a workload restart. The management system is the synthetic test system `tests/serve_mock_smo.py`. Details:
[tests/integration/README.md](tests/integration/README.md). In CI they run on every change to `main` and every pull request that touches the charm, the connector or the image
(`.github/workflows/integration.yaml`).

## Charm libraries

`lib/charms/` holds unmodified copies of upstream libraries; `lib/SOURCES.txt` records the commit of each. Update one
with `charmcraft fetch-lib <library>` and record the new commit. Do not edit them.

## Proposing a change

1. Open an issue first for anything larger than a fix, so the approach can be agreed.
2. Branch from `main`, keep one logical change per commit, imperative subject line.
3. Run `tox` (and the repository checks in `../CONTRIBUTING.md` when you touch more than `charm/`).
4. Update the documentation the change affects in the same pull request: `README.md` here for anything an operator
   sees (options, actions, status, relations), `../docs/CHARM-INTEGRATION.md` for relation data, and
   `../CHANGELOG.md`.
5. Open a pull request against `main`. CI runs lint, unit tests, the dependency audit and the integration tests.

Report security issues privately, not in a pull request: [SECURITY.md](SECURITY.md).
