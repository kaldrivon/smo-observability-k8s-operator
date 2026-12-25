# Charmhub public listing readiness

Charm `smo-observability-k8s` (until 2026-12-16 `kaldrivon-smo-observability-k8s`), directory `charm/`, repository <https://github.com/kaldrivon/smo-observability-k8s-operator> (named `KaldrivonCOS` until 2026-12-17).
Assessed 2026-12-16 against Canonical's listing criteria
(<https://canonical.com/juju/docs/ops/latest/howto/make-your-charm-discoverable/>) and the self-review tool
`canonical/charmhub-listing-review`.

## Review tool version

The self-review reported by the maintainer (1 passed, 9 failed, 27 manual) was run with tool commit
`95ee5974854f2ed3050d96b13ffede0eb42abcc3`. That is also the tool's current `main` (checked 2026-12-16), so the
criteria below are the current ones. The tool source was read in full (its `evaluate.py`, `self_review.py` and the listing
request template); it was not executed in the development environment (running code
fetched from the network is not permitted there). Each automated check was reproduced statically from that source.

How the tool decides, from its source (this explains the 9 failures):

- **Remote mode** (`--repository https://github.com/...`) fetches `https://github.com/<repo>/blob/<branch>/CONTRIBUTING.md`,
  `LICENSE` and `SECURITY.md` (repository root) and the `--ci-linting-url` **anonymously**. The repository is
  private, so every one of these answers 404 and the check fails, whatever the files contain.
- **Local mode** (`--repository file://...` with `--charm-dir charm`) looks for `charm/CONTRIBUTING.md`,
  `charm/LICENSE` and `charm/SECURITY.md`, not the root files.
- `metadata_links` needs `documentation`, `issues`, `source`, `website` links that answer HEAD with a non-error
  status, and a `contact` string.
- `charmcraft_tooling` needs `Makefile`, `Justfile` or `tox.ini` **in the charm directory** with `format`, `lint`,
  `unit` and `integration`, and **runs** `format`, `lint` and `unit`: they must exit 0.
- `python_requires_version` and `repo_has_lock_file` look for `pyproject.toml` (with `requires-python`) and
  `uv.lock` or `poetry.lock` in the charm directory.
- `repository_name` passes only `<charm>-operator(s)`; the documented exception for repositories with a charm and
  other artefacts is for the human reviewer.
- `charm_has_icon` (optional) needs a 100×100 `icon.svg` that the build includes.

## Summary

| | Count | Items |
|---|---|---|
| PASS | 34 | A01–A10, M03, M04, M05, M06–M23, M25–M27 |
| MANUAL REVIEW | 2 | M01, M02 |
| NOT APPLICABLE | 1 | M24 |
| FAIL | 0 | |

Expected self-review result once the repository is public (remote mode, with `--ci-linting-url`): every automated
check passes except `repository_name` (by design, see A06). Local mode now passes A03, A04, A05, A07, A09, A10 and
the icon check; A02 and A08 still depend on the GitHub URLs answering.

## Automated criteria

| ID | Requirement | Original | Now | Changes | Evidence | Tests | Remaining | Reviewer justification |
|---|---|---|---|---|---|---|---|---|
| A01 | Charm name: `<workload>[-<function>][-k8s]`, ASCII lowercase, no `charm`/`operator`, **no organisation or publisher name** | PASS | PASS | Renamed `kaldrivon-smo-observability-k8s` → `smo-observability-k8s` everywhere (charm, workflows, docs). Title stays "Kaldrivon SMO Observability Connector" (display name, not the charm name). Existing applications switch in place (`juju refresh <app> --switch smo-observability-k8s`); dashboard 19 matches both names | `charm/charmcraft.yaml`, `charm/README.md` "Installations from before the rename" | tool rule reproduced: passes; human rule: workload `smo-observability`, `-k8s` suffix, no publisher | Register the name on Charmhub and release the first revision under it (below). The switch with `--switch` is not yet tested on a live model | `-k8s` is justified: a machine charm of the connector is possible (it also runs as a plain service). The old name keeps its revisions; it is not deleted. |
| A02 | Metadata: name, title, summary, description not defaults; links documentation, issues, source, website reachable; contact | FAIL | PASS | `links` now: documentation `…/blob/main/charm/README.md` (charm documentation), issues `…/issues`, source and website `…KaldrivonCOS`, contact `info@kaldrivon.com` (Charmhub shows it as an email link) | `charm/charmcraft.yaml` | static check: all fields present and not defaults; all links answer anonymously since the repository went public | The three GitHub links answer 404 until the repository is public. Links reach Charmhub with the next uploaded revision. | No invented URLs: every link is the public GitHub repository or a file in it. The contact address is the publisher's address, as the maintainer asked. |
| A03 | Contribution guidelines | FAIL | PASS | `charm/CONTRIBUTING.md` (charm: setup, tox commands, conventions, build, integration tests, libraries, proposing changes); root `CONTRIBUTING.md` gained development setup, conventions, building, proposing changes | `charm/CONTRIBUTING.md`, `CONTRIBUTING.md` | file present where the tool looks in local mode | Remote mode: repository must be public | Two files, no duplication: the charm guide covers the charm and refers to the root guide for project rules. |
| A04 | Licence statement (known licence text) | FAIL | PASS | `charm/LICENSE` = root `LICENSE` (Apache 2.0); CI checks they are identical; `charm/pyproject.toml` `license = "Apache-2.0"` | SHA-512 of the stripped text = the tool's Apache 2.0 hash (`fdae7ed2…`), computed for both files | `cmp LICENSE charm/LICENSE` in `ci.yaml` | Remote mode: public repository | Consistent: root `pyproject.toml`, rock (`license: Apache-2.0`), charm, charm libraries (Apache 2.0 headers from Canonical). Runtime dependencies are Apache 2.0, BSD, MIT or PSF (SBOM `sbom/smo-observability.cdx.json`). No licence or ownership change. |
| A05 | Security statement (supported versions, private reporting) | FAIL | PASS | `SECURITY.md` rewritten: scope, private reporting via GitHub private vulnerability reporting, what to include, supported versions (latest revision per channel), how fixes are published, security model link; `charm/SECURITY.md` identical (CI checks) | `SECURITY.md`, `charm/SECURITY.md`, `docs/SECURITY.md` | `cmp` in CI | Enable private vulnerability reporting once public (Settings → Code security). No email address was invented. | No response-time commitment is made; none was given. |
| A06 | Repository named `<charm>-operator` | FAIL | PASS | Repository renamed `KaldrivonCOS` → `smo-observability-k8s-operator` (2026-12-17); every link in the repository updated (GitHub also redirects the old URLs) | repository URL | maintainer's self-review | — | The repository also holds the workload and its rock, which the documented exception would have allowed; the maintainer chose the standard name. |
| A07 | Standard commands `format`, `lint`, `unit`, `integration` (Makefile, Justfile or tox.ini in the charm directory) | FAIL | PASS | `charm/tox.ini` (Charmcraft profile layout, `uv-venv-lock-runner`): format (ruff format, ruff --fix), lint (codespell, ruff check, ruff format --check, pyright), unit (ops.testing + coverage), integration (Jubilant) | `charm/tox.ini`, `charm/pyproject.toml` | Executed 2026-12-16: `tox -e format` OK, `tox -e lint` OK (0 pyright errors), `tox -e unit` OK (23 passed, 78 % coverage), also with Python 3.12; CI jobs `charm-lint`, `charm-unit` green | — | Real checks: lint found and fixed 27 ruff and 22 pyright problems in the existing charm code. |
| A08 | Automated CI (linting) | FAIL | PASS | `ci.yaml`: connector tests, charm lint, charm unit (3.12), pip-audit of both lock files (also weekly), image build, documentation, dashboard, alert-rule and release-pack checks; `integration.yaml`; Dependabot | `--ci-linting-url https://github.com/kaldrivon/smo-observability-k8s-operator/actions/workflows/ci.yaml` | CI run on commit `1a216c3` succeeded (all jobs) | The tool's check is a HEAD request on that URL: 404 while private | Workflow exists and passes; the automated check only tests that the URL answers. |
| A09 | `pyproject.toml` and lock file committed | FAIL | PASS | `charm/pyproject.toml` (runtime dependencies + groups lint, unit, integration, ci), `charm/uv.lock`; the charm's old requirements file removed (one definition) | files committed | `uv lock --check` in CI; clean pack with the lock in CI (integration job) | — | The workload keeps its own definition (`pyproject.toml` ranges, `requirements.lock` hashed pins) because it ships in the image, not in the charm; the two never install into one environment. |
| A10 | `requires-python` | FAIL | PASS | `requires-python = ">=3.12"` | `charm/pyproject.toml` | unit tests pass on 3.12.3 and 3.13; uv refuses 3.11 | — | The charm runs on the ubuntu@26.04 base (Python 3.14) since 0.2.4; unit tests also pass on 3.12 and 3.13. |

## Manual criteria

| ID | Requirement | Now | Changes | Evidence | Tests | Remaining | Reviewer justification |
|---|---|---|---|---|---|---|---|
| M01 | Demonstration or tutorial | MANUAL REVIEW | "Try it without a management system" tutorial in `charm/README.md` (synthetic test system, real COS charms) | `charm/README.md`, `tests/serve_mock_smo.py`, `charm/tests/integration/prepare.sh`; real system: the maintainers' lab tests | The integration tests run the same steps automatically | A reviewer runs the tutorial; optionally record a short video of the lab | The tutorial's data is synthetic and labelled so; the maintainers also test with a real management system. |
| M02 | Charmhub page quality | MANUAL REVIEW | links, icon, documentation link to the charm README; description unchanged (accurate) | `charm/charmcraft.yaml` | — | The Charmhub page changes only with the next uploaded revision; check the page after it (title, icon, links, documentation tab) | Deployment instructions, limitations and support are in the documentation page. |
| M03 | Icon | PASS | `charm/icon.svg`: original, 100×100, flat circle, white symbol (mast, signal arcs, metrics line), padding; staged by the `charm-files` part (the uv plugin does not copy it) | `charm/icon.svg`, `charm/charmcraft.yaml` | rendered at 160 and 32 px and checked; tool rule reproduced (size, inclusion) | Visible on Charmhub after the next upload | No third-party marks. Colour `#0E5A6E`; swap it for the Kaldrivon brand colour if there is one (none was found in the repository or on kaldrivon.com). |
| M04 | Automated releases to unstable channels | PASS | `release.yaml`: new `workflow_run` trigger releases to `latest/edge` after `integration` succeeded on a push to `main`, building exactly that commit, recording it in the summary; **only when the repository variable `AUTO_RELEASE_EDGE` is `true`**. Tag and manual releases unchanged; stable promotion stays manual (`promote.yaml`) | `.github/workflows/release.yaml` | not triggered (not allowed during this work) | Set `AUTO_RELEASE_EDGE=true` (Settings → Secrets and variables → Actions → Variables) to turn it on | Traceable (commit in the release summary), reproducible (rock from hashed lock, charm from uv.lock), protected (runs only after integration success, and re-runs connector tests, lint and unit). |
| M05 | Integration tests on every change to the default branch; every endpoint; `charmcraft test` | PASS | Jubilant tests in `charm/tests/integration/` (11 tests, 15 cases): deploy and blocked state, active after secret + certificate confirmation, actions without secrets, `metrics-endpoint` (alarms queried in Prometheus, all alert rules loaded), `grafana-dashboard` (all dashboards in Grafana's API), `logging` (application's logs in Loki), `certificates` (port 8443 verified against the provider CA), `receive-ca-cert` (CA in the workload trust store), config error and recovery, workload restart, removal of every relation with clean-up. Workflow `integration.yaml` | `charm/tests/integration/`, `.github/workflows/integration.yaml` | see "Integration run" below | (1) a complete green run; (2) runs on every change to main and every pull request touching the charm, connector or image (automatic again since the repository went public). `charmcraft test` (spread) not used: spread copies only `charm/` into its test machine, and the tests need the rock and the test system from the rest of the repository; the tests run with `tox -e integration` as the Charmcraft profile's own CI does | Only the management system is a test double (synthetic, labelled); Juju, Kubernetes and the COS charms are real. No tracing endpoint. |
| M06 | User documentation | PASS | `charm/README.md`: deploy, tutorial, integrations, configuration, actions, status, upgrade and rollback, charm vs standalone, limitations; `docs/CONFIGURATION.md`, `TROUBLESHOOTING.md`, `INSTALLATION.md`, `CHARM-INTEGRATION.md` | those files | `tools/check_docs.py` (0 problems) | — | |
| M07 | Relation documentation | PASS | every endpoint with interface, provider, behaviour, `juju integrate` examples (same model and cross-model), troubleshooting (CA for HTTPS Loki) | `charm/README.md` "Integrations", `docs/CHARM-INTEGRATION.md` | integration tests exercise each one | — | |
| M08 | Developer integration documentation | PASS | `docs/CHARM-INTEGRATION.md`: endpoints, libraries and commits, relation data per endpoint, data flow, compatibility | `docs/CHARM-INTEGRATION.md`, `docs/METRICS-CATALOG.md` | — | — | The charm provides no library of its own (`charm_lib_docs` not applicable). |
| M09 | Contributor documentation | PASS | see A03 | `charm/CONTRIBUTING.md`, `CONTRIBUTING.md`, `charm/tests/integration/README.md` | — | — | |
| M10 | No `print`; logging; subprocess output captured | PASS | no `print` in charm code (the only one is inside the probe script run in the workload, whose stdout is captured); broad `except Exception` replaced by Pebble error types with debug logs; all workload commands capture output (`wait_output`) | `charm/src/charm.py` | ruff (incl. `BLE`, `LOG`, `G` rules) | — | Workload logging (JSON events to stdout, forwarded by Pebble) is separate from charm logging (`juju debug-log`). |
| M11 | Meaningful logging | PASS | info on restart reason, warning on container restart for a new CA, debug on failed workload probes; no per-event logging | `charm/src/charm.py` | — | — | Status messages carry the operator hints; logs do not repeat them. |
| M12 | No secrets in logs, status, actions, debug output, tests, CI | PASS | regression test: token, VES password and proxy credentials absent from status, charm logs (DEBUG), seven actions' results and the rendered config; integration test checks actions on a real deployment | `charm/tests/unit/test_charm.py::test_secrets_never_in_status_logs_or_action_results`, integration `test_actions_read_only_and_without_secrets`; connector `security/redact.py` | unit tests pass | — | Secrets travel only as files (0600, workload user) in the workload container. CI uses only the synthetic test token. |
| M13 | No duplication of model-config | PASS | review of all 36 options | `charm/charmcraft.yaml` | — | — | No option duplicates model-config. `log-level` is the connector's level, not the charm's. `use-juju-proxy` is a switch that uses the model's own proxy settings, not a copy of them. |
| M14 | Libraries do not set status | PASS | AST scan of `charm/lib`: no status assignment in executable code (only in docstring examples); status is set only in the charm's `collect-status` handler | `charm/lib/`, `charm/src/charm.py` | — | — | Libraries unmodified (commits in `charm/lib/SOURCES.txt`). |
| M15 | Proxy handling | PASS | new option `use-juju-proxy` (default off, so existing deployments are unchanged): passes `JUJU_CHARM_HTTP(S)_PROXY` and `JUJU_CHARM_NO_PROXY` to the connector, always adding `localhost`, `127.0.0.1`, `::1`, `.svc`, `.cluster.local` and the Kubernetes API address to `NO_PROXY`; never logged or reported | `charm/src/charm.py` `_proxy_env`; docs `CONFIGURATION.md`, `charm/README.md` | 3 unit tests (off by default; values and exclusions; no model proxy) + the redaction test | Not tested against a real proxy | The connector's HTTP client honours these variables. |
| M16 | Workload version pinning | PASS | — | rock built from `requirements.lock` with hashes (`--require-hashes`); each release attaches one specific image revision to the charm revision (`charmcraft release --resource connector-image:<rev>`); the charm never pulls or upgrades anything itself; changes only with `juju refresh` | `release.yaml`, `containers/rockcraft.yaml` | — | — | |
| M17 | Subprocess handling | PASS | the charm runs no local subprocesses; workload commands go through Pebble `exec` with argument lists and timeouts (the one without a timeout now has 30 s) | `charm/src/charm.py` | ruff `S` rules | — | Executables are resolved through the image's `PATH` (`smo-observability`, `python3`), not absolute paths, because the rock and the plain Dockerfile image install them in different places; both are found the same way by the Pebble service. |
| M18 | uv (or poetry) plugin | PASS | migrated from `charm` to `uv` plugin; compiled packages restricted to binary wheels (`[tool.uv] no-build-package`) so the Rust/maturin failure cannot return; icon, licence and readme staged by a `dump` part | `charm/charmcraft.yaml`, `charm/pyproject.toml` | clean pack in CI (`sudo charmcraft pack --destructive-mode`, Ubuntu 24.04 runner, integration workflow) | the release workflow packs the same way; it was not run (no release during this work) | |
| M19 | Dependency monitoring | PASS | `.github/dependabot.yaml`: GitHub Actions, pip (root), uv (`charm/`), Docker (`containers/`), monthly with cooldowns, grouping and at most 2 open pull requests each (each runs CI); pip-audit of both locks in CI and weekly (audit job only) | `.github/dependabot.yaml`, `ci.yaml` | Dependabot ran all four ecosystems successfully on 2026-12-16; pip-audit found 5 advisories in starlette 0.52.1, fixed by upgrading to 1.10.0 (99 connector tests pass, live check against the test system) | Dependabot does not parse `requirements.lock`; pip-audit covers it | Nothing merges or releases automatically. |
| M20 | Architectures | PASS | — | amd64 only, consistently: charm `platforms`, rock `platforms`, lock hashes for x86_64 | — | — | arm64 not advertised because not built or tested. |
| M21 | `optional` on every endpoint | PASS | `optional: true` on all five (`metrics-endpoint`, `grafana-dashboard`, `logging` added) | `charm/charmcraft.yaml` | integration tests: active without relations, and after removing each | — | All are optional in fact: the charm reaches active and keeps collecting without any of them. |
| M22 | `additionalProperties` on every action | PASS | `additionalProperties: false` on all 12 actions | `charm/charmcraft.yaml` | unit tests run actions (incl. `trust-producer-certificate` with its parameter); integration runs it on Juju 3.6 | Juju 4 not tested | Explicit `false` gives the same behaviour on Juju 3 and 4 (unknown parameters are refused). |
| M23 | Action names | PASS | — | all lowercase with hyphens | tool rule reproduced | — | |
| M24 | Configuration profiles | NOT APPLICABLE | — | `charm/README.md` "Configuration" | — | — | Two options (`smo-url`, `credentials-secret`) are enough for most systems; the rest are per-need switches whose values depend on the operator's management system. Profiles would hide those choices without adding a sensible preset. |
| M25 | Sensible defaults; clear status; no false active | PASS | — | defaults: auto discovery of interfaces, polling only, no subscriptions, TLS always verified; status reflects the connector's own capability report (`degraded`, `certificate not trusted`, `blocked` with the missing item) | integration: blocked without address, active only after trust; unit tests for each blocked message | — | |
| M26 | Configuration names | PASS | — | all lowercase with hyphens | tool rule reproduced | — | |
| M27 | Charm-specific documentation link | PASS | documentation link to `charm/README.md` (the charm itself); upstream links to Juju, COS, 3GPP, TM Forum and ONAP | `charm/charmcraft.yaml`, `charm/README.md` | — | Reachable once public | No marketing page used as documentation. |

## Maintainer's self-review (2026-12-16, lab machine, local mode, after the repository went public)

8 passed, 3 failed, 26 manual. Passed: charm name, icon, contribution guidelines, licence, security statement, CI
(with `--ci-linting-url`), lock file, `requires-python`. Failed:

- `metadata_links` (A02): the `website` link to kaldrivon.com did not answer the tool's HEAD request from the lab.
  Fixed: every link now points to the public GitHub repository.
- `charmcraft_tooling` (A07): the tool runs `tox` directly when one is installed; a `tox` without the `tox-uv`
  plugin cannot use the `uv-venv-lock-runner`. Fixed: `tox.ini` `requires = tox-uv`, so tox installs it itself
  (checked: a plain `tox` 4.69 provisions it and `format`, `lint`, `unit` pass).
- `repository_name` (A06): expected, see A06.

## Maintainer's self-review, third run (2026-12-17, remote mode, renamed repository)

**11 passed, 0 failed, 26 manual review.** After installing `libatomic1` on the lab machine and renaming the
repository to `smo-observability-k8s-operator`, every automated check passes.

## Maintainer's self-review, second run (2026-12-17, remote mode)

9 passed, 2 failed, 26 manual. Fixed since the first run: `metadata_links`. Still failing:

- `charmcraft_tooling`: `tox -e format` and `tox -e unit` passed; `tox -e lint` stopped at pyright with
  `libatomic.so.1: cannot open shared object file`. pyright downloads its own Node.js, which needs that system
  library; the lab VM is a minimal image without it. Not a repository problem; `charm/CONTRIBUTING.md` lists it.
- `repository_name`: fixed by renaming the repository to `smo-observability-k8s-operator`.

## Integration run

Two runs on GitHub (Ubuntu 24.04 runner, Concierge, Juju 3.6, MicroK8s), commits `726b464` and `1a216c3`:

- Run 1: Concierge set-up and **charm pack with the uv plugin succeeded** (validates M18); preparing the test system
  failed (the rockcraft snap's `skopeo` writes to a private `/tmp`). Fixed: files under `$HOME`.
- Run 2: set-up, pack, rock build and test system succeeded. Tests: `test_deploy_blocks_until_configured` **PASSED**
  (deployed, `blocked` "set smo-url …"), `test_actions_read_only_and_without_secrets` **PASSED**; after configuration
  the unit went `active` "certificate not trusted …" as designed. `test_active_after_address_secret_and_certificate`
  FAILED: on Python 3.12 (the image) the connector could not read the certificate chain and offered the server
  certificate instead of the CA the server sent, so the fingerprint differed from the CA's. This was a real product
  bug: **fixed** in `security/fetchcert.py` (uses the chain on Python 3.10–3.12 too), with a unit test that fails
  without the fix on Python 3.12 and passes with it. The Prometheus, Grafana, Loki and certificate tests then
  failed after their 10-minute retry windows and the step hit its 60-minute limit before pytest printed the
  reasons; their cause is **not yet known** (one candidate: they reach pods by address from the runner). The
  workflow now stops at the first failure (`-x`), so the next run shows the reason within minutes.
- No further runs were started: the plan's Actions minutes were nearly used up (1,802 of 2,000).

- Runs 3 and 4 (after the repository went public, so on every push again): the certificate fix confirmed on the
  image; Prometheus passed once, then failed once because the test read Prometheus's pod address before Juju had
  published it; Grafana's admin-password action answered "not reachable yet" right after the unit went active.
  Fixed in the tests (addresses read on every retry, the action retried).
- **Run 5, commit `47ba3ad`: all 15 cases passed in 13 minutes** — deploy and blocked state, active after the
  token secret and the certificate confirmation, actions without secrets, Prometheus (alarms queried, every alert
  rule loaded), Grafana (every dashboard), Loki (logs), certificates (port 8443 verified with the provider CA),
  receive-ca-cert (CA in the workload), configuration error and recovery, workload restart, and removal of each of
  the five relations. CI on the same commit: success.

## Other changes made for listing

- Security: starlette 0.52.1 → 1.10.0 (`pyproject.toml` `>=1.3.1,<2`, `requirements.lock` regenerated with hashes,
  SBOM regenerated). Fixes PYSEC-2026-161, -248, -249, -2280, -2281. Connector tests 99/99 and a live check pass.
- Charm code: typing fixes found by pyright, files from the workload closed after reading.
- Docs: `charm/README.md`, `charm/CONTRIBUTING.md`, `docs/CHARM-INTEGRATION.md`, `charm/tests/integration/README.md`,
  `SECURITY.md`; updated `CONTRIBUTING.md`, `CONFIGURATION.md`, `SECURITY.md` (model) and the user guides.

## Remaining blockers to public listing

1. ~~The repository is private.~~ Public since 2026-12-16; the documentation link and the CI page answer
   anonymously. Re-run the remote self-review to confirm A02–A05 and A08.
2. ~~New name on Charmhub~~: `smo-observability-k8s` registered and released 2026-12-16.
3. ~~A revision with the new metadata on Charmhub~~: revision 3 (2026-12-16) shows the title, icon and GitHub links.
4. **Automatic edge releases are off** (M04) until `AUTO_RELEASE_EDGE` is set.
6. ~~Integration tests~~: green on every relevant push since `47ba3ad`.
5. ~~Stable release~~: revision 3 on `latest/stable` since 2026-12-16.

## Manual steps for the maintainer

1. Settings → Code security → enable *Private vulnerability reporting* (SECURITY.md relies on it) and *Dependabot
   security updates*.
2. Register the new charm name (needs your Charmhub login; the CI token cannot register names):
   `charmcraft login && charmcraft register smo-observability-k8s`. Then run the release workflow (it now uploads to
   the new name) and switch the lab: `juju refresh kaldrivon-smo-observability-k8s --switch smo-observability-k8s --channel=latest/edge`.
3. Turn on automatic edge releases: repository variable `AUTO_RELEASE_EDGE` = `true`.
4. Release a revision with the new metadata (tag or Actions → release), check the Charmhub page, then promote to
   `latest/stable` when ready.
5. Optional: a short demo video of the lab (M01).
6. Re-run the self-review (commands below) and submit the listing request.

## Pull and validate on the lab machine (Ubuntu)

```bash
cd ~/smo-observability-k8s-operator
git remote -v && git status && git pull --ff-only origin main
sudo snap install astral-uv --classic 2>/dev/null || true
cd charm
uvx --with tox-uv tox -e format,lint,unit           # all three must end with OK
uv lock --check && cmp ../LICENSE LICENSE && cmp ../SECURITY.md SECURITY.md
# integration tests on the lab's Juju (MicroK8s); about 30 minutes:
#   see charm/tests/integration/README.md
```

## Re-run the self-review

```bash
cd ~/smo-observability-k8s-operator
# local mode (works while the repository is private, except the link and CI URL checks)
uvx --from git+https://github.com/canonical/charmhub-listing-review self-review \
  --charm-name smo-observability-k8s \
  --repository "file://$(pwd)" \
  --branch main \
  --charm-dir charm \
  --ci-linting-url https://github.com/kaldrivon/smo-observability-k8s-operator/actions/workflows/ci.yaml

# remote mode (meaningful once the repository is public)
uvx --from git+https://github.com/canonical/charmhub-listing-review self-review \
  --charm-name smo-observability-k8s \
  --repository https://github.com/kaldrivon/smo-observability-k8s-operator \
  --branch main \
  --charm-dir charm \
  --ci-linting-url https://github.com/kaldrivon/smo-observability-k8s-operator/actions/workflows/ci.yaml
```

Expected: local mode passes everything except `metadata_links`, `coding_conventions` (URLs not reachable while
private) and `repository_name` (A06). Remote mode, public repository: everything except `repository_name`.

## Draft listing request

For <https://github.com/canonical/charmhub-listing-review/issues/new?template=listing-request.yml>. Do not submit
before the blockers above are resolved.

| Field | Value |
|---|---|
| Charm name | `smo-observability-k8s` |
| Demo | Tutorial: <https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/charm/README.md#try-it-without-a-management-system> (Juju on MicroK8s, synthetic test management system, real COS charms). Happy to demonstrate over a call. |
| Project Repository | <https://github.com/kaldrivon/smo-observability-k8s-operator> |
| Charm Directory | `charm` |
| CI Linting | <https://github.com/kaldrivon/smo-observability-k8s-operator/actions/workflows/ci.yaml> |
| CI Release | <https://github.com/kaldrivon/smo-observability-k8s-operator/actions/workflows/release.yaml> |
| CI Integration Tests | <https://github.com/kaldrivon/smo-observability-k8s-operator/actions/workflows/integration.yaml> |
| Documentation Link | <https://github.com/kaldrivon/smo-observability-k8s-operator/blob/main/charm/README.md> |
| Review Branch | (empty: `main`) |

Note for the reviewer (paste into the issue): integration tests run with `tox -e integration` rather than `charmcraft test` because they need the rock built from
the repository root. The charm was published as `kaldrivon-smo-observability-k8s` before; it was renamed to drop the
publisher from the name.

## Reviewer evidence package

| Evidence | Where |
|---|---|
| What the charm does, deployment, relations, configuration, actions, status, upgrade, limitations | `charm/README.md` |
| Relation contracts for other charms | `docs/CHARM-INTEGRATION.md` |
| Contributing, security policy, licence | `charm/CONTRIBUTING.md`, `charm/SECURITY.md`, `charm/LICENSE` (root copies identical) |
| Lint and unit CI | `.github/workflows/ci.yaml` |
| Integration tests (real Juju, real COS charms) | `charm/tests/integration/`, `.github/workflows/integration.yaml` |
| Releases (edge automatic when enabled, tags, manual promotion) | `.github/workflows/release.yaml`, `.github/workflows/promote.yaml` |
| Dependency monitoring | `.github/dependabot.yaml`, `dependency-audit` job in `ci.yaml` |
| Security model | `docs/SECURITY.md` |

## Assessment

**Ready to submit.** Every automated check of Canonical's self-review passes (third run, 2026-12-17). The
repository is public and named `smo-observability-k8s-operator`, the charm is `smo-observability-k8s` with revision 4
on `latest/stable`, the Charmhub page shows the title, icon, links, contact address and a correctly rendered README,
and the integration tests pass on every relevant change. Submit the request above; the human reviewer then assesses
the manual criteria.
