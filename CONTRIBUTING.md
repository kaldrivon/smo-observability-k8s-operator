# Contributing

The repository holds the connector (`src/`), its image (`containers/`), the Juju charm (`charm/`, own guide:
[charm/CONTRIBUTING.md](charm/CONTRIBUTING.md)), dashboards, alert rules and documentation.

## Development setup

Ubuntu 26.04 (Python 3.14) or any Linux with Python 3.12 to 3.14:

```bash
git clone https://github.com/kaldrivon/smo-observability-k8s-operator && cd smo-observability-k8s-operator
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements.lock     # exact runtime pins with hashes
pip install --no-deps -e .
pip install pytest pytest-asyncio
python3 -m pytest                                     # connector tests (synthetic fixtures, no network)
smo-observability run --config deployment/examples/config.example.yaml   # run it locally
```

Synthetic management system for local runs: `python3 tests/serve_mock_smo.py --help`.

Coding conventions: Python 3.12+, asyncio, type hints, line length 120, standard `logging` with JSON events (never
`print`, never secret values), small modules per standard (`adapters/<standards body>/`). Dependencies: ranges in
`pyproject.toml`, exact pins with hashes in `requirements.lock` (`tools/gen_lock_hashes.py`), SBOM regenerated with
`tools/gen_sbom.py`.

Building: the image with `cd containers && rockcraft pack` (or `docker build -f containers/Dockerfile .`), the charm
as described in `charm/CONTRIBUTING.md`.

## Rules

Rules that keep the project what it is:

1. **Standards only.** New data sources must have a published specification. No product APIs, no UI scraping, no
   vendor-name branches in the core. Name the specification and clause in the pull request.
2. **Read-only.** Never add PATCH/PUT or other writes toward a producer. The connector's own subscription
   lifecycle is the only exception and stays opt-in.
3. **No fake data.** Missing is missing. Tests use synthetic fixtures labelled as such; never present mock results
   as interoperability evidence.
4. **Docs with code.** Update `docs/` (and regenerate `docs/METRICS-CATALOG.md`, dashboards, charm assets) in the
   same change.
5. **Nothing internal in what operators see.** Dashboards, alert rules (summaries, descriptions), charm status
   messages and action results are read by people who may not have this repository: no links into it, no file
   names from `docs/`, no gap or proposal numbers, no test-run references, no product names of a test peer. Give
   the operator hint itself in plain words. `tools/check_docs.py` checks the alert rules for repository links.

## Before a pull request


```bash
python3 -m pytest                                   # connector
(cd charm && tox)                                   # charm: format, lint, unit (see charm/CONTRIBUTING.md)
python3 dashboards/build_dashboards.py && python3 dashboards/check_queries.py
python3 charm/sync_assets.py --check
python3 tools/gen_metrics_catalog.py --check
python3 tools/check_docs.py
promtool check rules alert-rules/smo-observability.rules && promtool test rules alert-rules/tests/rules_test.yml
```

The probable cause names (3GPP TS 28.111 Annex B) in `src/smo_observability/models/probable_causes_annex_b.py` are
generated from 3GPP's public OpenAPI definition, never edited by hand:
`python3 tools/gen_probable_causes.py TS28111_FaultNrm.yaml` (SA5 MnS repository, tag `Tag_Rel18_SA113`).

## Proposing changes

Open an issue for anything larger than a fix, branch from `main`, one logical change per commit with an imperative
subject line, and open a pull request against `main`. CI (`ci.yaml`) runs the connector tests, charm lint and unit
tests, the dependency audit, the image build and the documentation checks; `integration.yaml` deploys the charm on a real Juju model
when the charm, the connector or the image changes.

Pull requests are welcome here. The maintainers keep the development history in a separate repository and publish
this one from it, so a merged pull request is applied there and comes back here with the next update, with you
credited as co-author (`Co-authored-by:`). Report security issues privately
([SECURITY.md](SECURITY.md)).
