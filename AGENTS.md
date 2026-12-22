# Agent Guidelines for VIP

This document describes how AI coding agents should work with the VIP (Verified Installation of Posit) codebase. Follow these rules when making changes.

## Project overview

VIP is a BDD test suite that validates Posit Team deployments (Connect, Workbench, Package Manager). It uses pytest-bdd with Gherkin `.feature` files, Playwright for browser tests, and httpx for API calls. Test results are written to JSON and rendered into an HTML report with Quarto.

## Environment setup

``` bash
uv sync                          # install dependencies
uv run vip install               # system packages (dnf/apt) + Playwright Chromium
```

`vip install` detects the platform (RHEL family, Debian/Ubuntu, macOS), installs
only the Chromium runtime libs that are missing, and records what it added to
`.vip-install.json` so `vip uninstall` can reverse exactly those changes. On
non-root Linux it prints the `sudo dnf install` / `sudo apt install` command for
you to run, then claims those packages on the next `vip install` run.

Use `uv run` to execute all commands (pytest, ruff, quarto). Do not use bare `python` or `pip` -- everything runs through uv.

## Code quality

Ruff is the linter and formatter; CI enforces both. Always run checks before committing. See [docs/development.md](docs/development.md#linting-and-formatting) for the commands (`just check`/`just fix`, or the no-`just` ruff invocations), why they must run from the repo root, and the single-pin rule for the ruff version -- this file does not duplicate that.

## Comments

A comment says what the code does and why, in one or two sentences. Change history belongs in git and PR descriptions, not in the source -- don't leave a comment narrating what a line used to do or which PR changed it; the blame log already has that.

## Error handling

Framework code raises a `VipError` subclass (`src/vip/errors.py`) instead of calling `sys.exit`. `src/vip/cli/app.py`'s `except VipError` handler is the single top-level place that maps an error to a process exit code. Test steps and assertions under `src/vip_tests/` don't catch `VipError`; if a client call raises one, let it propagate so the test fails with the real cause instead of a laundered message (see docs/test-architecture.md's "Fail, warn, or skip" section). The exception is best-effort teardown: the end-of-run Connect sweep in `src/vip_tests/conftest.py` catches `ProductUnreachableError` and logs it, so a failed cleanup can't turn a green run red. A broad `except Exception` is allowed only where an exception is genuinely tolerated (not translated into a more specific error and re-raised) -- mark it `# noqa: BLE001` and add a comment naming what is being tolerated and why, the way `src/vip/workbench_ui.py` does at each of its blind excepts.

## Output

Never call `print()` (ruff `T201` enforces it); write through `src/vip/output.py`. `out()` is for command results a caller might pipe (report path, install plan, status table, JSON, version) and goes to stdout; `info()` (progress), `warn()`, `error()` and `debug()` (diagnostics) go to stderr. Pass the message exactly as it should appear: the module adds no prefix, so `>>> ` stays in the caller's string. The level is `quiet` (hides `info`), `normal`, or `verbose` (adds `debug`); `vip -q` / `vip -v` set it before the subcommand runs (`vip verify --verbose` still means full tracebacks and also enables `debug`, unless `-q` is given, which always wins). `VIP_VERBOSITY=quiet|normal|verbose` carries the level into the pytest subprocess that `vip verify` starts, so code under `vip.auth` and `vip.plugin` honours it, and the `vip_verbose` fixture is `False` under quiet even with `--vip-verbose`. `vip.*` `logging` records reach stderr through `output.configure_logging()`, which the CLI entry point calls once and `plugin/configure.py::pytest_configure` calls with `propagate=True` in the pytest subprocess and each xdist worker, so pytest's log capture still sees them. Selftests assert on `capsys.readouterr().out` or `.err` to match the stream; a test that needs `debug` output calls `set_verbosity(Verbosity.VERBOSE)`.

## Testing

There are two distinct test suites:

### Selftests (`selftests/`)

Framework tests that verify VIP's own config loading, plugin behavior, and reporting module. These run in CI and require no Posit products.

``` bash
uv run pytest selftests/ -v
```

Run selftests after any change to `src/vip/`. Coverage has a floor (`fail_under` in `pyproject.toml`); see [docs/development.md](docs/development.md#coverage). If you add new config fields, plugin hooks, or reporting features, add corresponding selftests. Plugin integration tests use the `pytester` fixture (subprocess isolation).

### Product tests (`src/vip_tests/`)

BDD tests that run against real Posit Team deployments. These are organized by category:

```         
src/vip_tests/prerequisites/     # Server reachability, auth
src/vip_tests/package_manager/   # CRAN/PyPI mirrors, repos
src/vip_tests/connect/           # Auth, deploy, data sources, packages, email
src/vip_tests/workbench/         # Auth, IDE launch, sessions, packages
src/vip_tests/cross_product/     # SSL, monitoring, system resources
src/vip_tests/performance/       # Load times, concurrency
src/vip_tests/security/          # HTTPS, auth policy, secrets
src/vip_tests/config_hygiene/    # VIP's own configuration (opt-in; excluded by default)
```

Product tests cannot run in CI (no products available). They are collected with `--collect-only` as a dry run in CI.

Run a specific category of product tests:

``` bash
uv run vip verify --config vip.toml --categories package-manager -- -v
```

Pass extra pytest args after `--` (e.g. `-k pattern` to filter, `-v` for verbose).

### Reading the results

`vip verify --ci` emits `results.json`, JUnit XML, and SARIF together, and switches to concise
tracebacks (`--tb=short`) -- the preset CI and other tooling should use instead of parsing
pytest's human-readable stdout:

``` bash
uv run vip verify --config vip.toml --ci
```

When a run has failures, VIP also writes `failures.json` next to `results.json`: a structured
per-failure record (`test`, `scenario`, `feature`, `error_summary`) for whoever -- human or agent
-- is triaging the run without re-running it.

`scripts/generate-test-catalog.py` and `scripts/generate-feature-matrix.py` parse all 52 feature
files under `src/vip_tests/` into the JSON the VIP website's test-catalog and feature-matrix pages
render. Generate both with `just website-data`:

``` bash
just website-data
```

Their outputs (`website/src/data/test-catalog.json`, `website/src/data/feature-matrix.json`) are
gitignored (`.gitignore:20-21`), so grepping the repo will not find them -- run `just website-data`
first if you need the generated catalog rather than reading the raw `.feature` files by hand.

### Website docs

The Getting Started page (`website/src/pages/getting-started.astro`) stays a short first-run path: install, a first test, and links onward. Put feature docs in the matching section of the User Guide (`website/src/pages/guide.astro`), and add a new section there if none fits.

### Known-flaky selftests

`selftests/test_load_engine.py::TestThreadpool::test_all_succeed` and
`TestAutoRouting::test_small_uses_threadpool` are known to flake on macOS on a clean tree. Neither
carries the `_skip_high_concurrency_on_macos` marker in that file (that marker is reserved for the
100+-request async/auto cases that reliably fail on macOS runners, per the comment above it); these
two run at lower concurrency (20 and 50 requests) and only flake occasionally. If you hit one, rerun
before assuming a real regression. This repo's convention for a genuinely environment-limited test
is `pytest.mark.skipif(..., reason="...")` with a specific reason, as `_skip_high_concurrency_on_macos`
does -- not `pytest.mark.xfail`, which does not appear anywhere in `selftests/`. Don't reach for
`xfail` to silence one of these; either fix the underlying nondeterminism or extend the existing
`skipif` pattern with a reason that explains why.

## How tests are structured

Every test is a pair of files:

1.  **`.feature` file** -- Gherkin scenarios with a product marker tag
2.  **`.py` file** -- Step definitions using `pytest_bdd`

Example feature file (`src/vip_tests/connect/test_auth.feature`):

``` gherkin
@connect
Feature: Connect authentication
  Scenario: Admin can log in via the web UI
    Given Connect is accessible at the configured URL
    When I log in with the test credentials
    Then I see the Connect dashboard
```

Example step file (`src/vip_tests/connect/test_auth.py`):

``` python
from pytest_bdd import scenario, given, when, then


@scenario("test_auth.feature", "Admin can log in via the web UI")
def test_login():
    pass


@given("Connect is accessible at the configured URL")
def connect_accessible(connect_client):
    assert connect_client is not None
```

Key rules:

-   The `@connect`, `@workbench`, or `@package_manager` tag in the feature file controls auto-skip when the product is not configured.
-   A scenario outside that product's directory that still needs it (a TLS probe, a load test) takes `@requires_connect`, `@requires_workbench`, or `@requires_package_manager`. These deselect the same way but don't imply credentials, and they join the product's `--categories` selection only under `--smoke`, so `--smoke --categories connect` keeps the Connect health and version checks. A `Given Connect is configured in vip.toml` step does not deselect on its own; `selftests/test_requires_tags.py` enforces the matching tag (Background steps included), and the plugin warns at collection when one is missing. A scenario that also needs credentials (one that deploys content) takes the product marker instead; one that needs only an API key can add `@api_auth`, which `--no-auth` drops.
-   Step function names should be descriptive. Use `target_fixture` to pass state between steps.
-   Tests must be non-destructive. Tag created content with `_vip_test` and clean it up in a final `then` step.
-   Use version gating for version-specific features: `@pytest.mark.min_version(product="connect", version="2024.09.0")`
-   Say what a skip *means*. `vip.attest.not_applicable(reason)` says there was nothing to check here (product not configured, tier lacks the feature) and keeps the run green. `vip.attest.unproven(reason)` says VIP was asked to check something and could not, which fails the run with exit code 6 unless `--allow-unproven` is passed. A bare `pytest.skip()` still behaves like `not_applicable`; prefer the explicit helper so the next reader does not have to infer which one you meant.

## Four-layer test architecture

VIP structures its tests into four layers, where each layer only communicates with the one directly below it:

```
Layer 1: Test           →  .feature files (Gherkin scenarios)
Layer 2: DSL            →  step definitions + fixtures (pytest_bdd)
Layer 3: Driver Port    →  client interfaces (src/vip/clients/)
Layer 4: Driver Adapter →  httpx (API) or Playwright (UI)
```

When writing new tests, work top-down through each layer. See `docs/test-architecture.md` for the full guide and `/.claude/agents/test-architect.md` for the automated test design agent.

Key principles:
-   Feature files contain only business language -- no URLs, status codes, or selectors.
-   Step definitions are thin; push logic down to the client layer.
-   Client methods return dicts and use raw httpx (no product SDKs).
-   Use `target_fixture` to pass state between steps, not module-level globals.
-   A product API change touches only the client. A UI redesign touches only the Playwright steps. Feature files only change when requirements change.

## Key source files

| File | Purpose |
|------------------------------------|------------------------------------|
| `src/vip/cli/` | CLI entry point, one module per command: `version.py`, `verify.py` (including `--basic` to skip `@slow`-tagged scenarios and `--smoke` to run only `@smoke`-tagged ones), `cleanup.py` (Connect content + orphaned Workbench sessions via `--workbench-url`), `install.py` (install, uninstall), `auth.py`, `report.py`, `bundle.py`, `status.py`, `scaffold.py`; `app.py` builds the parser and holds `main()` and the `--version` flag; `_common.py` holds helpers shared by several commands; `__init__.py` re-exports the names callers import from `vip.cli`, but a selftest must patch a helper on the submodule that calls it |
| `src/vip/bundle/` | `vip bundle` internals: `summary.py` (allowlisted config summary and the secret list, with a selftest that fails on an unclassified config field), `archive.py` (allowlisted report files, encoded-form secret scan, atomic zip write), and `stamp.py` (the `_output/.vip-render.json` stamp that `vip report` writes, so that a bundle holds only rendered files made from its own `results.json`) |
| `src/vip/config.py` | TOML config loader and dataclasses (includes `[proxy]` → `ProxyConfig`) |
| `src/vip/proxy.py` | Single source of truth for outbound-proxy resolution. `ProxyConfig` + `build_proxy_map` (mirrors httpx's `get_environment_proxies`, incl. NO_PROXY formatting), `build_mounts` (per-scheme `HTTPTransport` mounts that keep `verify`), `proxy_for_url` (httpx-identical most-specific-pattern selection, used by non-httpx probes), `playwright_proxy` (renders a Playwright `launch(proxy=)` dict). Every HTTP egress path routes through this so VIP never diverges from httpx's own env-proxy behavior — see "Outbound proxy support" below |
| `src/vip/auth/` | Interactive and headless browser authentication for OIDC providers, split into `browser.py` (Chromium launch, `InteractiveAuthSession`), `cache.py`, `flows.py` (`start_interactive_auth`, `start_headless_auth`), `sso.py`, `workbench.py`, `scheme.py` (`resolve_url_scheme`) and `apikey.py` (Connect API-key minting); `__init__.py` re-exports the names callers import from `vip.auth`, but a selftest must patch a helper on the submodule that calls it; under a native-form provider (password, LDAP) headless auth signs in to Workbench through its own login form after Connect, because no IdP session is shared (`_login_workbench_form`); `authenticated_page` opens a headless page from a cached auth session for `vip cleanup --workbench-url`; `auth_cache_path()` is the single source of truth for the `.vip-auth-cache.json` location, under the user cache dir (`%LOCALAPPDATA%` on Windows, else `$XDG_CACHE_HOME` or `~/.cache`) in `vip/auth/<hash of cwd>/`, never in cwd; it only computes the path (`None` when there is no home directory or cwd). `prepare_auth_cache()` runs on every `vip verify` (in `plugin/auth.py`, pytest controller only) and every `vip cleanup` (`cli/cleanup.py`), with or without a browser login, and both login paths must take the cache path from it: it makes `vip/` and `vip/auth/` owner-only, moves a legacy cwd cache there as a state+meta pair (deleting it if the move fails), and prunes other directories' caches past `AUTH_CACHE_PRUNE_AFTER_SECONDS` (a day, so a run that reused a cache just inside the 4-hour `AUTH_CACHE_TTL_SECONDS` keeps its storage state). `_load_cached_auth` treats a state file with no `.meta.json` as a miss and probes Workbench before trusting a cached session; `refresh_auth_cache_from_storage_state` writes a live context's cookies back over a cache whose session has been invalidated (atomic, 0600, existing caches only); both cache writers drop Entra's long-lived `ESTSAUTHPERSISTENT` cookie (`_CACHE_DROPPED_COOKIES`) because Entra sets it even when "Stay signed in?" is answered No |
| `src/vip/idp.py` | IdP login form strategies for headless auth (Keycloak, Okta, Snowflake, Entra ID). The Keycloak strategy resubmits once with the next window's code when Keycloak rejects a generated TOTP code, because it refuses a code it already accepted and every login in the same 30 s window gets the same code |
| `src/vip/attest.py` | The two skip helpers (`not_applicable`, `unproven`) that record whether a skipped check was out of scope or simply never verified |
| `src/vip/errors.py` | The `VipError` exception hierarchy for user-facing CLI failures (`ConfigError`, `AuthError`, `ProductUnreachableError`, `InstallError`, `ReportError`, `BundleError`, `AuthConfigError`, `AuthTimeoutError`), each carrying an `exit_code`; raise one instead of calling `sys.exit` from command code — see "Error handling" below |
| `src/vip/plugin/` | pytest plugin, split into `options.py` (`pytest_addoption`), `configure.py` (`pytest_configure`: markers, including `slow` used by `verify --basic` and `smoke` used by `verify --smoke`, and warning filters), `auth.py` (the `--interactive-auth`/`--headless-auth` login), `selection.py` (deselection and version auto-skip), `results.py` (JSON report output), `terminal.py` (concise display, heartbeat) and `state.py` (module-level mutable state; read and write it as `state.<name>`); `__init__.py` re-exports every hook, since pytest registers only the package module, plus the names callers import from `vip.plugin`, but a selftest must patch a helper on the submodule that calls it; `pytest_configure` also registers `vip.fixtures` as its own named plugin (`"vip-fixtures"`) so core fixtures resolve regardless of directory ancestry — see that module's docstring |
| `src/vip/fixtures.py` | VIP's core pytest fixtures and shared BDD "Given" steps (`vip_config`, `connect_client`, `browser_context_args`, etc.), registered by `vip.plugin.pytest_configure` rather than defined in a `conftest.py` — pytest scopes `conftest.py` fixtures by directory ancestry, which would hide them from extension directories |
| `src/vip/version.py` | `ProductVersion` parsing/comparison for `min_version` gating; `MINIMUM_SUPPORTED_POSIT_TEAM` support floor (powers `vip version`) |
| `src/vip/capabilities.py` | Capability attestation (#626): `declared(cfg)` turns `vip.toml` into the capability ids a deployment claims, and `evaluate` marks each verified (a tagged scenario passed), unproven (one ran, none passed) or not checked (none was selected). A scenario names what it proves with a `@proves_<id>` Gherkin tag (dots become underscores, e.g. `@proves_connect_login`); the plugin registers one marker per `CATALOG` entry, so the tag works on Examples blocks and under `--strict-markers`. The result is the `capabilities` block of `results.json` and the report's Declared Capabilities section, and an unproven capability fails the run with exit code 6 like an unproven check (`--allow-unproven` opts out). That includes a declared capability whose only check skipped as not applicable. Workbench R and Python versions are probed in-session by `src/vip_tests/workbench/runtime_probe.py` (every interpreter under `/opt/R` and `/opt/python` plus the one on `PATH`, matched exactly), since on Kubernetes they come from the session image rather than a New Session selector. `selftests/test_capabilities.py` fails if a capability has no `@proves` scenario or a tag names an unknown id |
| `src/vip/detect.py` | Best-effort Connect and Package Manager version detection for `min_version` gating. `plugin/selection.py` calls it from `pytest_collection_finish`, after every deselection, only for products a selected test gates on and only when no version is declared; the result goes to `ProductConfig.detected_version`, never `version`, so the version-match checks still compare against the declared value. `--collect-only` never probes |
| `src/vip/workbench_ui.py` | Browser-driven Workbench session-cleanup sweep (`quit_vip_sessions_via_ui`), shared by the per-test cleanup fixture and `vip cleanup --workbench-url`; takes an `owner` so a per-test sweep only quits its own xdist worker's sessions |
| `src/vip/reporting.py` | Report data model for Quarto templates |
| `src/vip/report_content.py` | Format-neutral report content shared by both rendering backends: titles, outcome/badge styling (colors drift-guarded against `styles.css` by `selftests/test_report_content.py`), grouping, skip wording, provenance rows |
| `src/vip/report_html.py` | HTML backend: renders `report_content` into the fragments `index.qmd`/`details.qmd` display |
| `src/vip/report_typst.py` | Typst backend: renders the same content as Typst markup for `report/vip-report.qmd` → `_output/vip-report.pdf`; every dynamic value passes through `_lit` (Typst-injection escaping) |
| `src/vip/clients/connect.py` | httpx client for Connect API, including the OAuth integration calls (`list_oauth_integrations`, `create_oauth_integration`, `verify_oauth_integration`, content associations and environment) |
| `src/vip_tests/connect/oauth.py` | Helpers for the Connect OAuth integration scenarios, importable from a selftest: the exchange content item's FastAPI source and manifest (reads only the standard library, reports whether a token came back, never the token), the custom Viewer integration config built from `[connect.oauth_token_exchange]`, and the authorization/token endpoint probe. `test_oauth_exchange.py` registers the integration for the whole session and deletes it at the end, so `test_oauth_integrations.py` (which sorts after it) can check it; Workbench has no API to list or verify integrations, so its scenario is `unproven` when `[workbench] oauth_integrations` is set |
| `src/vip/clients/workbench.py` | httpx client for Workbench; authenticates with `Authorization: Bearer <token>`. The documented token API (`launch_session`, `get_session`, `stop_session`, `get_compute_envs`, `wait_for_session_running`) returns the `result` dict and raises `WorkbenchApiError` for an HTTP failure or the HTTP-200 `{"error": ...}` envelope; `get_session` yields `result["sessions"]`, matched by `id`. `quit_vip_sessions_via_api` is the cookie-free sweep; `quit_vip_sessions` (cookie-based) warns loudly (not silently) when a VIP session persists after all retries. `session_owner` / `is_vip_session_for_owner` decide whether a VIP session belongs to the sweeping worker — see "Session ownership" below |
| `src/vip/clients/workbench_pages.py` | Workbench `Homepage` (with version-specific variants such as `Homepage_2026_05`, `get_homepage`) and `LoginPage` selectors; framework code so `vip.workbench_ui` and `vip_tests` share one copy. `selftests/test_framework_boundary.py` fails if `vip` imports `vip_tests` |
| `src/vip/clients/connect_pages.py` | Connect `Dashboard` (`CURRENT_USER`, the account menu only an authenticated session renders) and `LoginPage` selectors, mirroring Connect's `data-automation` hooks; the Connect login scenarios assert on `CURRENT_USER`, never on the URL, because `/__login__` redirects before any credential is submitted |
| `src/vip/clients/packagemanager.py` | httpx client for Package Manager API |
| `src/vip/install/platform.py` | Distro detection (rhel/debian/macos) + canonical Chromium package lists |
| `src/vip/install/manifest.py` | `.vip-install.json` read/write (atomic), schema gate, pending-package helpers |
| `src/vip/install/packages.py` | `rpm -q` / `dpkg-query` wrappers for pre-existing detection |
| `src/vip/install/playwright.py` | Playwright cache detection + `playwright install chromium` wrapper |
| `src/vip/install/plan.py` | Pure `build_install_plan` / `build_uninstall_plan` builders |
| `src/vip/install/runner.py` | Plan executor: dry-run formatting + execute (system packages, Playwright, manifest writes) |
| `src/vip_tests/conftest.py` | Directory-scoped warning filter (kept out of the global plugin deliberately) plus the three autouse Connect content-cleanup fixtures — see that file's docstring for why those stay directory-scoped instead of moving to `src/vip/fixtures.py` |
| `src/vip_tests/workbench/naming.py` | Worker-scoped Workbench session names: `current_worker_id`, `vip_session_prefix`, `capacity_session_prefix`, `k8s_session_prefix`, `unique_session_name` — see "Workbench session ownership" below; also `worker_username`, the per-worker account behind `VIP_TEST_USERNAME_PER_WORKER` |
| `src/vip_tests/workbench/capacity.py` | Resource-profile detection and capping shared by `test_session_capacity.py` and `test_session_capacity_k8s.py` (`ResourceProfileDisabledError`) |
| `src/vip_tests/workbench/cleanup.py` | Cookie-based Workbench session cleanup, the API-token sweep used when there are no cookies (`--api-auth`), and the autouse cleanup fixtures. `@api_auth` scenarios get the token sweep and never request `page` |
| `src/vip_tests/workbench/sessions.py` | Session-state waits, failure/timeout messages, and the unproven-skip helpers for Workbench scenarios, plus `wait_for_vscode_load` (a timeout is `not_applicable`; any other Playwright error fails) and `join_session` — the one way to click a session's join link (waits for Active; if the browser is not inside the session within the timeout it reloads the homepage and clicks once more with a warning, because Workbench 2026.12 sometimes never answers the first request for a session page and Playwright holds a second click until that request ends; fails if the browser never enters the session). Don't hand-roll `a[title='join ...']` clicks in step files |
| `src/vip_tests/workbench/barrier.py` | Cross-worker barrier: each xdist worker drops a done-marker at session end, and `wait_for_other_workers` holds the sign-out scenario until the others are done |
| `src/vip_tests/workbench/login.py` | Workbench login: the cross-worker OIDC login lock, silent SSO, and `workbench_login` |
| `src/vip_tests/workbench/exec.py` | In-session execution primitives for Workbench IDE tests, using marker-bracketed capture to extract console output. Before typing into the VS Code or Positron terminal, every command after the first in a session dismisses any open quick input, runs `Terminal: Focus Terminal` and checks the terminal input holds focus, raising `ExecError` ("command was not delivered") instead of timing out when it does not; the first command types straight into the terminal, because the refocus sequence made first clones go missing. A terminal that `terminal_run` had to create gets 3 s to start its shell first, and in VS Code (15 s) and Positron (20 s, checked through the R console) a line whose capture file cannot be confirmed is cleared with Ctrl+U (which never interrupts a running command), the Terminal tab reselected, and typed once more before the error is raised. The typed line does nothing when the capture file already exists, so a retype after a submission that did start cannot run the command twice, and the capture files are created owner-only (`umask 077` applies to creating them, not to the command) and written with `>|`, so a shell with `noclobber` set still runs it; an exit trap writes the exit status, so it is recorded under `set -e` too. The completion timeout starts after the delivery check. VS Code and Positron can lose a second or later `terminal_run` in a session, so prefer one `terminal_run` per scenario (the VS Code clone-only scenario tests for the cloned directory inside the clone command for this reason); the Positron push scenario runs its plan through the R console (`positron_shell_run`, which writes the command to an owner-only self-deleting script and runs it with `bash <script>` through the active R or Python console, so a credential never shows in a process list) because the integrated terminal intermittently drops typed lines, while the Positron clone-only scenario keeps using the terminal; the Git push scenarios run clone, identity, branch, file, commit, push, remote check and remote delete as one command built by `vip_tests/workbench/git_plan.py`, which prints a single `@@VIP:<stage>:<exit code>:<base64 output tail>;;...@@END` result line (one line, because a Positron readback was seen dropping lines from the middle of multi-line output; base64, so Git output cannot contain the markers; the token is masked before the encoding and each output line is cut to 240 bytes, so the whole result fits in one line the VS Code editor renders). That command gets four times the timeout of one Git network operation. The token reaches Git (the push plan, the authenticated clone-only scenarios and the end-of-session cleanup alike) through the `VIP_GIT_TOKEN` environment variable and a credential helper registered for the Git server's own origin only (`credential.<origin>.helper`, appended after any `GIT_CONFIG_*` entries the session already has), never a command-line argument or a remote URL, and the `ls-remote` stage uses `--exit-code` so an absent branch fails it. A `clone_url` that carries a username or password is refused (`unproven`, without printing it). The typed command does hold the token, so it can stay in the test account's shell or console history; `vip.toml.example` asks for a dedicated account and a short-lived token for the test repo only. A readback through R treats a capture file that does not exist yet as empty, because an R error would drop the end marker and use up the whole timeout. The final "delete the pushed branch" step fails, with the redacted result, when the delete stage failed or did not report, and leaves the branch queued for the cleanup; `--showlocals` is off for these scenarios when a token is configured, because local variables hold it; the push step saves a `push-delete` diagnostic in that case without failing. In VS Code it then opens the command's capture file and raises the same error if the file does not appear within 15 s (each UI step is capped by the time left) or the active tab cannot be confirmed as that file; editor shortcuts use `Meta` on macOS and `Control` elsewhere, since a readback otherwise left tabs and the Open File picker open |
| `src/vip_tests/workbench/publish.py` | The Workbench-to-Connect deploy command and GUID parsing, split out of the step file so a selftest can import them. The VS Code readback only sees Monaco's rendered viewport, so `deploy_command` logs rsconnect's output to a file and echoes `VIP_GUID=<guid>` first, then only the last 20 lines |
| `src/vip_tests/workbench/quarto_pdf.py` | The Quarto PDF render check's shell command and result parsing, split out of `test_quarto_pdf.py` so a selftest can run them. It renders a small `pdf-engine: lualatex` document in the session user's own home directory with no TeX or cache settings, since a TinyTeX tree only root can write to breaks LuaLaTeX's font cache for every other user. Exit codes tell the outcomes apart: no Quarto or no TeX is `not_applicable`, a failed render is a real failure that keeps `render.log` in the session |
| `src/vip_tests/workbench/chronicle_probe.py` | Builds the in-session Chronicle raw-chunk probe expression from `chronicle_probe.R`, kept separate so it's unit-testable without a browser |
| `src/vip_tests/workbench/timeouts.py` | Scaled Playwright timeout constants and session-poll settings (`TIMEOUT_QUICK`, `TIMEOUT_PAGE_LOAD`, `TIMEOUT_DIALOG_PROBE` are defined in `vip.timeouts` and re-exported); imports nothing from the other Workbench modules, so all of them can depend on it |
| `report/index.qmd` | Quarto summary page |
| `report/details.qmd` | Quarto detailed results page |
| `report/vip-report.qmd` | Quarto/Typst PDF edition (summary + full listing in one archivable file) |

## Extension examples

VIP ships two canonical extension examples in `examples/`:

| Directory | Purpose |
|---|---|
| `examples/custom_tests/` | Minimal HTTP health-check extension (simpler starting point) |
| `examples/cross_product_validation/` | GxP/regulated-environment pattern: runtime version checks + DESeq2/PyDeSEQ2 package installability across Connect and Workbench |

Generate either one in a new directory with `vip scaffold` (`--template` defaults to
`cross-product`, so bare `vip scaffold --output DIR` is unchanged):

```bash
vip scaffold --list
vip scaffold --template minimal --output ./my-custom-tests
vip scaffold --template cross-product --output ./my-custom-tests
```

Every scaffolded directory also gets an `AGENTS.md`, generated from the single shared source
`examples/_shared/AGENTS.md`. It's the extension contract for whoever (human or agent) writes the
new tests: the auto-skip rules, `min_version` gating, and an enumerated inventory of public
fixtures, registered markers, and client entry points. `selftests/test_scaffold_agents_md.py`
parses the real source and fails if that inventory ever drifts -- keep it in sync when fixtures or
markers change.

When writing a new extension example, follow the same four-layer architecture and tag every
scenario with only the products it uses: `@connect` / `@workbench` / `@package_manager` for a test
of that product, or `@requires_connect` / `@requires_workbench` / `@requires_package_manager` for one
that only needs it configured. pytest-bdd turns Feature-, Scenario- and Examples-level tags into
pytest markers, so the tag alone deselects; a Feature-level tag applies to every scenario in the
file. The shipped examples also put the matching `@pytest.mark.<product>` decorator on each
`@scenario` function so the requirement shows in the Python file too.

## Fixtures available in product tests

These are defined in `src/vip/fixtures.py` and registered as part of VIP's own pytest plugin
(`vip.plugin.pytest_configure`), so they are available to every test collected in a run —
including extension directories loaded via `--vip-extensions`, not just tests under
`src/vip_tests`:

-   `vip_config` -- the full `VIPConfig` object
-   `connect_client` / `workbench_client` / `pm_client` -- httpx API clients (or `None` if not configured)
-   `connect_url` / `workbench_url` / `pm_url` -- product URLs from config
-   `test_username` / `test_password` -- auth credentials
-   `auth_provider` -- e.g. `"password"`, `"saml"`, `"oidc"`, `"oauth2"`
-   `expected_r_versions` / `expected_python_versions` -- version lists from config
-   `data_sources` -- list of `DataSourceEntry` objects
-   `email_enabled` / `monitoring_enabled` -- feature flags

**Note:** `vip verify` flags (product URLs and versions, `--idp`/`--provider`, `--insecure`/`--ca-bundle`, `--proxy`/`--no-proxy`) override the config file, whether it comes from `--config` or `./vip.toml`. With a product URL flag and no `--config`, no `vip.toml` is needed: the run starts from defaults and a product without a URL flag is disabled. Either way the config is loaded once, and the pytest subprocess gets the file's raw TOML with the overrides merged in (a temp file; env-resolved secrets are never written to it).

## API clients

Clients live in `src/vip/clients/` and use plain httpx. Rules:

-   Do not add product SDK dependencies. Use raw HTTP.
-   Return dicts from JSON responses, not custom model objects.
-   Add methods only when tests need them.
-   All clients take a base URL and optional API key in their constructor.
-   `BaseClient` needs a custom `transport=` (for `retries` and transport-level `verify`), which makes httpx ignore env proxies. It therefore resolves the proxy itself via `vip.proxy` and passes per-scheme `mounts=`. Any new ad-hoc `httpx.get`/`httpx.Client` in the client layer must route through the same proxy — pass `proxy=proxy_for_url(url, self._proxy_map)` (see `fetch_content`), never rely on httpx's ambient env pickup, so an explicit `[proxy]` config applies uniformly. See "Outbound proxy support" below.

## Configuration

Configuration is in `vip.toml` (see `vip.toml.example` for the template). Secrets come from environment variables:

-   `VIP_CONNECT_API_KEY`
-   `VIP_WORKBENCH_API_KEY` — Workbench API token (`Authorization: Bearer`). Under `--api-auth` it launches IDE sessions through the Workbench API and lets cleanup run without a browser; use a super-admin token (see `vip.toml.example`)
-   `VIP_OAUTH_CLIENT_SECRET` — client secret for the throwaway Viewer integration that `[connect.oauth_token_exchange]` registers on Connect. Never read from `vip.toml`; without it the integration is registered as a public (PKCE) client
-   `VIP_TEST_USERNAME`
-   `VIP_TEST_PASSWORD`
-   `VIP_TEST_USERNAME_PER_WORKER` — set to `1` to give each xdist worker its own Workbench account, `<username>-gw<N>`, sharing the configured password. Workbench refuses a repeat sign-in by one user within `auth-sign-in-throttle-seconds` (5 s by default), which parallel workers sharing an account hit as "Temporary server error". The accounts must already exist; `workbench-smoke.yml` creates them. Serial runs ignore it
-   `VIP_TEST_TOTP_SECRET` — optional base32 TOTP seed (at least 112 bits after decoding, i.e. 23 or more base32 characters; a shorter seed is rejected) used by `--headless-auth` to auto-fill MFA codes for a dedicated test service account. **Equivalent to bypassing 2FA — never use a personal account's seed.**

The plugin loads config via `--vip-config` or defaults to `./vip.toml`. If no config file exists, all product tests are skipped.

## Outbound proxy support

`src/vip/proxy.py` is the single source of truth that makes VIP's three HTTP egress paths (product API clients, bare httpx calls, and Playwright's Chromium) agree on which proxy to use, including a deliberate divergence from httpx for a lone `HTTP_PROXY` and the Chromium-specific bypass-list translation `NO_PROXY` needs. See [docs/proxy.md](docs/proxy.md) for the full design and the sharp edges to know before touching it.

## Workbench session ownership (parallel safety)

Every Workbench session VIP creates encodes the xdist worker that created it, and cleanup uses that to decide what it may quit. This is not cosmetic: a sweep that matches on the bare `VIP ` prefix quits sessions a *sibling worker is still driving*, which surfaces as a vanished session row, an "Abnormal exits" toast, a `Session status: Quit` banner inside a live IDE, or `jsonrpc error 1 (Unable to connect to service)` in an RStudio console — all of them looking like deployment faults rather than a test-suite bug.

The naming contract:

| Generator | Format | Example |
|---|---|---|
| `unique_session_name(filename)` | `VIP <file> - <worker>-<ns>` | `VIP test_git_ops.py - gw1-1785380284140718000` |
| `vip_session_prefix(kind)` | `_vip_<kind>_<worker>_<ts>_` | `_vip_cap_gw1_1785380282_Small_0` |

All of them live in `src/vip_tests/workbench/naming.py` next to `current_worker_id()`, and `vip.clients.workbench.session_owner` parses the worker back out.

**Name every session through one of those two helpers.** Scenarios that don't fit `unique_session_name` (capacity, k8s capacity) take a thin wrapper over `vip_session_prefix` — `capacity_session_prefix()`, `k8s_session_prefix()` — rather than formatting a prefix by hand. `_VIP_OWNER_PATTERNS` is generic over `<kind>`, so a new scheme routed through the helper is attributable for free; a hand-rolled one that omits the worker segment is treated as unowned, and unowned means **no in-run sweep will ever clean it up**. If you change either format, update `_VIP_OWNER_PATTERNS` in `src/vip/clients/workbench.py` in the same commit.

Rules for cleanup code:

- Anything running *during* a test run (the autouse `_cleanup_sessions` fixture, the per-worker end-of-run sweep) must pass `owner=current_worker_id()`.
- Only `vip cleanup --workbench-url` sweeps globally (`owner=None`), because it runs when no worker is left to disturb. That is also what clears orphans a crashed worker left behind, and orphans from an older VIP whose names carry no worker segment.

## Quarto report

The report lives in `report/` and reads `report/results.json` (written by pytest by default). The `.qmd` files use `IPython.display.Markdown` with `display()` to render content. Always wrap `Markdown()` calls with `display()` -- bare expressions are silently swallowed inside conditionals.

Every render also produces `_output/vip-report.pdf` from `report/vip-report.qmd` -- a native Quarto/Typst document, deliberately not a browser print, because the report exists partly to show off Quarto. `vip report` renders each document with its own `quarto render <doc>` call so a Quarto older than 1.4 (no Typst) still hands over the HTML report and only warns about the PDF. It cannot reuse the HTML pages (pandoc drops `IPython.display.HTML` content to its repr when targeting Typst), so `src/vip/report_typst.py` renders the same `report_content` as Typst markup. Two invariants when touching it: every dynamic value must go through `_lit` (a `#`/`*`/`$` in test output is live Typst markup otherwise), and visual changes must land in `report_content`/`styles.css` in the same commit so the HTML and PDF editions stay identical -- `selftests/test_report_content.py` guards the colors. The faces (Source Sans 3, Source Code Pro; both OFL) are vendored in `report/fonts/` so renders match across laptops, CI, and air-gapped hosts; the font files are part of `_REPORT_TEMPLATE_FILES` and the pyproject force-include block, which `selftests/test_cli_report.py` keeps in sync.

## CI workflows

-   **`ci.yml`** -- on every PR/push: ruff lint/format (version resolved from `pyproject.toml`'s `dev` extra by `astral-sh/ruff-action`), mypy type-check, zizmor actions-lint (scans both `.github/workflows/` and the composites in `.github/actions/`, so the SHA-pin and credential checks cover steps that live in a composite; editing a composite also triggers it), a runtime dependency audit, and selftests (Ubuntu + macOS, Python 3.11, 3.12 and 3.15; plus an informational, non-blocking `selftest-windows` job on `windows-latest` / 3.12 that is not part of `Selftests Status`). A `changes` path-filter gates the expensive jobs, while `Lint & Format`, `Selftests Status` and `CI Status` always run as required checks. Uses uv cache. `CI Status` is the scope-aware aggregator for the four path-gated jobs (`Type Check`, `Actions Lint (zizmor)`, `Dependency Audit`, `Lockfile Guard`): none of them can be a required check directly, because each is conditional on `changes` and a failed change-detection job would skip them all and report a green gate. A legitimately skipped job counts as passing; only failure or cancellation is fatal.
-   **`copilot-setup-steps.yml`** -- on `workflow_dispatch` and pushes that touch the workflow file itself, checks out the repo and installs uv so GitHub Copilot's coding agent has a working environment. The job must be named exactly `copilot-setup-steps` for Copilot to recognize it, and runs with `contents: read` only since Copilot supplies its own scoped token.
-   **`security-audit.yml`** -- `schedule` (daily) plus `workflow_dispatch`; audits the full dependency tree (`uv sync --all-extras`, `pip-audit`), unlike `ci.yml`'s PR-time audit which is scoped to shipped runtime deps. A vulnerability here never blocks a PR -- it opens or refreshes a single tracking issue instead, so a newly disclosed CVE in the wild doesn't turn unrelated PRs red.
-   **`example-report.yml`** -- `workflow_call` only, no direct trigger; the reusable workflow that `website.yml` and `website-preview.yml` call to stand up Connect (required -- the job fails loudly if `CONNECT_LICENSE` is missing) and, when their license secrets are configured, Workbench and Package Manager, run the cross-product example suite, and render the Quarto report that becomes the published example report.
-   **`website-preview.yml`** -- on PR open/reopen/synchronize (paths-gated to `website/`, `src/`, `report/`, `scripts/generate-test-catalog.py`, `scripts/generate-feature-matrix.py`, `pyproject.toml`, `uv.lock`) calls `example-report.yml` once and publishes two per-PR previews to `gh-pages` via `rossjrw/pr-preview-action` from that one build: the report alone under `pr-preview/` and the Astro site with the report embedded under `pr-preview-site/`. It posts a sticky comment with QR codes linking to both; on PR close it tears both previews down instead. The report is built once here rather than in a separate workflow because each build starts licensed Connect, Workbench and Package Manager containers and takes about eight minutes. Dependabot PRs skip the build (and so both previews), since they get no repository secrets.
-   **`website.yml`** -- on push to `main` (paths-gated) or `workflow_dispatch`; calls `example-report.yml`, builds the Astro site, renders the `se-overview`/`qa-overview` reveal.js decks into it, and deploys the result to GitHub Pages (`gh-pages`) via `JamesIves/github-pages-deploy-action`, excluding the PR-preview directories from cleanup.
-   **`pr-title.yml`** -- validates PR titles follow conventional commit format. Squash merges use the PR title as the commit message.
-   **`release.yml`** -- cuts VIP's calver release train: `schedule` (Thursday evenings) plus `workflow_dispatch` for out-of-band releases. `scripts/next_version.py` computes the version (`YYYY.M.0` for the first release of a calendar month, `YYYY.M.PATCH` for later ones that month); a scheduled or blank-`version` dispatch run exits cleanly when there are no commits since the last tag, while a dispatch run with an explicit `version` skips that gate but must still be strictly greater than the last release. `cliff.toml` (git-cliff) generates the `CHANGELOG.md` entry for the tag before it exists, so it lands inside the release commit rather than needing a second commit. `just relock` keeps `uv.lock`'s own `posit-vip` entry in sync with the version just stamped -- see docs/development.md ("Versioning and the release cadence") for the full rule and issue #559 for why the relock step matters.
-   **`docker.yml`** -- on PR to `main` (build only, no push), push to `main`, or a `v*` tag; builds and pushes the multi-arch (`linux/amd64`, `linux/arm64` via QEMU) container image to `ghcr.io/posit-dev/vip` with `latest`/semver/sha tags via `docker/metadata-action`, and smoke-tests the pushed image on both platforms (`docker run ... version`) when the push was a version tag.
-   **`publish.yml`** -- on push of a `v*` tag; builds the wheel/sdist, asserts the tag matches `pyproject.toml`'s version, attests build provenance for both the package and an exported locked-constraints file, publishes a GitHub release (constraints file attached before the release goes out of draft) with notes pulled from `CHANGELOG.md`, then publishes to PyPI via trusted publishing (`id-token: write`, no stored token) and smoke-tests the published package with a retry loop for PyPI indexing lag.
-   `recent-production-versions.yml` -- `workflow_call` only; the single source of product versions for CI. Queries a public `ghcr.io/posit-dev/*` repository's tag list anonymously (no `docker login`, no `packages: read` -- and note that `example-report.yml` must not request `packages` either, since a called workflow may only reduce its caller's permissions and neither of its two callers grants that scope; it declares `contents: read`, a reduction of the `contents: write` both grant, rather than omitting the block and inheriting a write token). Emits `latest` and a `versions` JSON array holding the newest release tag from each of the last `count` calendar months. It fails, naming the tag, when a resolved tag has no linux/amd64 image, since the smoke job would otherwise die at `docker pull` with "no matching manifest" before any test runs. One tag per month is what guarantees no resolved version is a substring of another, which the job-rename steps in the smoke workflows rely on to find their own check run by name.
-   **Smoke workflows** (`connect-smoke.yml`, `workbench-smoke.yml`, `packagemanager-smoke.yml`, `mock-idp-e2e.yml`, `ldap-e2e.yml`) -- run the product suites against real containers. On PR/push each tests a single latest version (change-gated via a `changes` paths-filter job); on `schedule` (nightly, staggered hourly) and `workflow_dispatch` a `set-matrix` job fans each out across the product version support window (current + 2 back). There are no pinned tags to bump: every `set-matrix` job calls `recent-production-versions.yml`, which resolves versions from the product's own GHCR tag list at run time. Each workflow's `*-status` aggregation job is scope-aware: it passes when the suite was legitimately out of scope (the PR's paths didn't match) but **fails** when the suite was in scope (`changes.relevant == 'true'`) yet did not succeed -- so a path-gated skip, an excluded actor, or a missing license secret cannot report a green required check without the suite having run. The Connect, Workbench, and Package Manager `*-status` jobs are required merge checks.
    `connect-smoke.yml` also starts a Mailpit container and points Connect's SMTP settings at it (through with-connect's `env:` input, using `CONNECT_<SECTION>_<PROPERTY>` overrides), gives the bootstrap admin an email address, and enables `[email]`, so `test_email` performs a real send instead of skipping. A follow-up step fails the job if Mailpit received nothing. The `full` tier (nightly or dispatch) also runs `connect/test_quarto_pdf.py`, which deploys a `format: pdf` / `pdf-engine: lualatex` document and fails if Connect cannot render it with its default TeX settings; it skips as not applicable only when the log says Quarto found no TeX installation.
    `mock-idp-e2e.yml` is structured the same way so `Mock-IdP E2E Status` can be promoted to a required check via a separate admin action. It seeds a Keycloak realm and has no Entra lane: Entra ID is a Microsoft-hosted login app that can't be stood up in a container, so the `entra` strategy in `src/vip/idp.py` is validated against a real tenant instead of mock-IdP CI. That test account must also be excluded from Conditional Access device-compliance policies, since headless auth runs in an unmanaged browser Entra's CA would otherwise block.
    `mock-idp-e2e.yml` also runs the Connect OAuth integration scenarios (`docker/keycloak/vip-oauth-integration.toml`): VIP registers a custom Viewer integration backed by the `vip-oauth-integration` Keycloak client, deploys a FastAPI app that exchanges the viewer's session token for an access token, signs the test user in to the integration in the browser, and a python block fails the step unless both scenarios passed rather than skipped.
    `mock-idp-e2e.yml` runs `docker compose build` and `up --no-build --wait` as separate steps so the timings show both. The Connect and Workbench images are thin wrappers over multi-GB product images, so their time is the base-image pull and a GHA layer cache would only add export cost; only the runner image is cached (`scope=mock-idp-runner`).
    `ldap-e2e.yml` signs in as a seeded OpenLDAP user (`docker/ldap/seed.ldif`) with `provider = "ldap"`, so `--headless-auth` fills each product's own login form and the product checks the password against the directory. Connect reads it through `docker/connect/rstudio-connect-ldap.gcfg`; Workbench has no LDAP setting, so `docker/workbench/Dockerfile.ldap` adds an sssd domain to the stock image's existing PAM/sssd wiring. The stack is plain HTTP on a private Compose network (no certificates; Connect and Workbench get separate `*.vip.test` names in `/etc/hosts` so their cookies do not collide). A step fails the job unless all five named login scenarios passed, because a sign-in failure can surface as a skip. `LDAP E2E Status` aggregates it like `Mock-IdP E2E Status`. There is no OAuth2 lane: for sign-in OIDC is OAuth2's flow and both products configure it the same way, so `selftests/test_auth_provider_wording.py` covers VIP's `oauth2` versus `oidc` config handling and error wording instead.
    `workbench-smoke.yml` runs the suite in parallel with one Workbench account per xdist worker: a step creates `<user>-gw0..N-1` in the container (N = the runner's `nproc`, also passed as `-n`) and the test step sets `VIP_TEST_USERNAME_PER_WORKER=1`. One shared account fails under xdist because Workbench throttles repeat sign-ins by the same user (`auth-sign-in-throttle-seconds`, 5 s by default). With the flag set, the Workbench conftest groups scenarios by IDE and by module, as it does under a shared auth session; without it, every Workbench scenario stays in one `workbench` xdist group, so a single account signs in from one worker.
    `workbench-smoke.yml` additionally splits into two tiers via a `suite` value: PR/push runs `gate` (the fast subset), the nightly schedule runs `full` (every Workbench file), and `workflow_dispatch` can pick either. The split is based on a measured run rather than taste — `full` buys 8 more real passes for ~523s more test time, which is worth a nightly but not a merge gate. Skip reasons do **not** appear in the log even with `-rs`, because VIP's plugin owns the terminal reporter; read them from `<skipped message=...>` in the uploaded `smoke-results.xml`.
    The `full` tier also starts a throwaway Gitea (`scripts/ci/git-server.sh`, https with a self-signed certificate) on a private Docker network that the Workbench container is joined to, with the certificate added to the container's trust store, and writes an `https-token` `[workbench.git_test]` block into `vip.toml`. The token reaches pytest as `VIP_GIT_TOKEN` step env, never in the file, so `test_git_ops` runs its three push scenarios for real; a step (`scripts/ci/expect_passed.py`, which matches each name against the whole JUnit test name (the part after the first `::`) with only a `[param]` and an xdist `@group` suffix allowed, and wants exactly one match) fails the job unless `test_push_rstudio`, `test_push_vscode`, `test_push_positron` and `test_git_pane_rstudio` passed rather than skipped. Because a failed push puts the token-bearing URL in the JUnit message, a step scrubs the token from `smoke-results.xml` (and the text diagnostics) before upload, and the uploads are skipped if that fails; files that were never written (a run that died before the JUnit report) are skipped, so the diagnostics still upload. When a Git terminal command raises an `ExecError` or a stage of the push plan fails, `vip_tests/workbench/git_diagnostics.py` saves (only when the step used no credential and no `VIP_GIT_TOKEN` is set, because an image cannot be scrubbed; otherwise a text report with the command and error, where `redact` masks the token itself, token-bearing URLs and assignments, and the base64 stage output, the open tab names and a count of visible elements per region) a screenshot with the terminal, console, editor and quick-input regions painted over, plus the visible terminal, console, editor and tab text under `git-ops-diagnostics/`, and a step adds what the Workbench container holds (a listing of the Git scenarios' own `vip_term_git_*` capture files, never their content, since they hold raw command output; the end of each `vip_done_git_*` file, read as the test user that wrote it; the git processes and the Git server log); both go up as the `workbench-git-diagnostics-<version>` artifact. `test_git_pane_rstudio` (commit and push through the RStudio Git pane) is the fourth scenario in that check; on failure it saves a screenshot (only when no Git token is configured; console and terminal regions painted over), the HTML and an accessibility snapshot of every open window under `git-pane-diagnostics/`, both without the console and terminal regions (a terminal can split the token across elements, where no text search finds it) and with the token redacted from the rest and scrubbed again by the workflow step before it is uploaded with `smoke-results.xml`. The scenario gives its clone a repo-local credential helper, registered for the Git server's origin only like the push plan's, that reads the token from an owner-only file in `.git` (written from `VIP_GIT_TOKEN`, never an argument of a program), so the pane's own Git calls can authenticate, reads the token from the environment for its clone (the same `VIP_GIT_TOKEN` mechanism as the push plan), registers its branch for cleanup before the first push (an empty test repository gets a seed commit first, since an unborn branch cannot be pushed), and in its last step deletes the branch from the clone's terminal and removes the helper and file; a finalizer removes the file if an earlier step failed. Switching to the project sets the user's persistent `save_workspace` preference to `never` so no save prompt blocks the restart; the step puts the original value back once the project is open, and the finalizer does if the switch failed. It opens the clone as a project (the Git pane only exists in a session started in a project), and the Review Changes window is driven by role and name from `src/vip_tests/workbench/pages/rstudio_git_pane.py` alone. The `gate` tier starts no server and keeps the anonymous clone default. To run the server by hand against any running Workbench container: `bash scripts/ci/git-server.sh up <container>` (which undoes only what it created if it fails part-way, and refuses to overwrite a certificate that is already in the container's trust store) prints `GIT_CLONE_URL` and `GIT_TOKEN` (use them as `[workbench.git_test] clone_url` and `VIP_GIT_TOKEN`); `bash scripts/ci/git-server.sh down <container>` removes it (only a container and network carrying the label `up` puts on them), takes the certificate back out of the container's trust store (only if `up` installed it; if the store cannot be refreshed it exits non-zero and keeps its marker, so a second `down` tries again) and detaches it from the network (the container is required, because Docker will not remove a network that is still attached).
    `workbench-smoke.yml` also has an `API-auth smoke test` job that runs `vip verify --api-auth` over `workbench/test_ide_launch_api.py` against the same kind of container with no browser installed. It appends `workbench-api-enabled=1` and `workbench-api-super-admin-enabled=1` to `rserver.conf`, restarts the container with `docker restart` (the image's supervisor stops the container if rserver alone exits), mints a super-admin token with `rstudio-server generate-api-token ... --token-env`, and hands it to VIP as `VIP_WORKBENCH_API_KEY` step env, never in `vip.toml`. It then reruns the RStudio scenario with a `user` token owned by the test user, the other documented launch path. A final step fails the job unless the RStudio scenario passed, rather than skipped, under both tokens. `Workbench Smoke Tests Status` aggregates it with the main job.
    After the main suite, each of the three product smoke workflows reruns a few checks against a deliberately broken deployment and requires them to fail (#625): Connect with a wrong API key and an unreachable URL, Workbench with a wrong password, an unreachable URL, and `pam_rootok` added to the auth section of `/etc/pam.d/rstudio` (the wrong-password scenario must then fail, #861), Package Manager with an unreachable URL. `scripts/ci/expect_red.py` reads the JUnit report and fails the job if any named check passed, skipped, or matched no test case, since a check that stays green against a broken deployment cannot tell it from a working one. With `--message TEXT` each failure's JUnit `message` attribute (not the traceback, whose source excerpt can quote the expected text) must also contain TEXT; the PAM probe uses it so a run that failed before submitting a password (a missing `VIP_TEST_PASSWORD`, say) does not count. Rename one of those scenarios and the step fails until the workflow is updated.
    `connect-smoke.yml` also has a `connect-tls` job (schedule and `workflow_dispatch` only, never the PR gate) that puts an nginx proxy in front of plain-HTTP Connect, so `security/test_https.py` and `cross_product/test_ssl.py` run against a real `https://` URL instead of skipping. `scripts/ci/start-tls-proxy.sh` generates a throwaway CA and a leaf certificate for `localhost` with openssl and starts the proxy (TLS 1.2+ on 443; port 80 answers a 301 to HTTPS). The CA is trusted, never bypassed: `[tls] ca_bundle` for httpx, `SSL_CERT_FILE` for the SSL checks' own context, and Chromium's NSS store for the browser; `tls.insecure` stays unset. `scripts/ci/expect_green.py` fails the job unless the five Connect HTTPS and SSL checks passed rather than skipped. The job then swaps in broken proxies (an untrusted CA, an expired certificate, one inside the 30-day warning window, and plain HTTP served on port 80) and `expect_red.py` requires the matching checks to fail. The proxy cannot terminate TLS in the product itself for Workbench (`ssl-enabled` breaks rserver's loopback RPC to the launcher), so a Workbench lane would use the same proxy arrangement.
    The three cross-cutting suites (`cross_product/test_resources`, `security/test_auth_policy`, `config_hygiene/test_secrets`) run in all three product workflows. `test_secrets` asserts no plaintext `api_key`/`password` in the generated `vip.toml`, so credentials must be passed to pytest as step `env` (`VIP_CONNECT_API_KEY`, `VIP_TEST_PASSWORD`) and never written into the config file.
-   **Concurrency** -- every workflow with a `pull_request` trigger cancels a PR's older run when the PR gets a new push (several of them start licensed product containers). `ci.yml`, `docker.yml`, `pr-title.yml`, the three product smoke workflows, `ldap-e2e.yml`, `install-flow-smoke.yml`, `linux-smoke.yml` and `mac-smoke.yml` key on `github.event.pull_request.number || github.run_id`, so their runs on `main`, schedules and tags each get their own group and are never cancelled. `website-preview.yml` is PR-only and keys on the PR number. Two older workflows key on `github.ref` with `cancel-in-progress: true` instead, so a newer run on the same ref cancels an older one even on `main`: `mock-idp-e2e.yml` and `connect-integration.yml` (which has no PR trigger). `website.yml` and `security-audit.yml` use a fixed group with `cancel-in-progress: false` because those runs must finish. Reusable `workflow_call` workflows (`example-report.yml`, `recent-production-versions.yml`) carry no block, since a group there would clash with the caller's.
-   **Shared CI building blocks** -- the smoke workflows (and `connect-integration.yml` and `example-report.yml` where noted) share their repeated steps through local composite actions under `.github/actions/` and scripts under `scripts/ci/`. A composite cannot read `secrets.*` or `needs`, so callers pass values in as inputs, and every `run:` step in one needs an explicit `shell: bash` (which adds `-eo pipefail`, unlike a workflow's implicit shell). A job that calls one needs `actions/checkout` first, and each smoke workflow lists the composites and scripts it uses in its push `paths:` and its `changes` filter so editing one reruns the suite. Third-party actions inside composites keep the same full-SHA pins zizmor requires.
    -   `check-license-errors` -- the `if: failure()` step that reads the product container's logs for an expired or invalid license and surfaces it as an annotation and job summary. Takes the product, the secret's name, and either `image` (find the container by image ancestor, which needs the tag) or `container` (a fixed name, as Package Manager uses). Used by Connect, Workbench and Package Manager in the smoke workflows, by `connect-integration.yml`, and by `example-report.yml`.
    -   `setup-vip` -- `setup-uv`, `uv sync --frozen`, the Playwright-version-keyed browser cache and `vip install --skip-system`. Used by the three smoke workflows, `connect-integration.yml` and `example-report.yml`. The Workbench API-auth job keeps its own setup because it deliberately installs no browser.
    -   `write-smoke-summary` -- the job summary table and JUnit pass/fail counts. `rename-smoke-job` -- renames the matrix job's check run to the resolved version; it finds the job by the `Smoke test against` prefix plus the requested version, so a smoke job must keep that name. `check-smoke-status` -- the scope-aware rule behind each `* Status` job, which keeps its own `needs:` and passes the results in; an optional `resolvers` input covers extra version jobs, like `mock-idp-e2e.yml`'s `connect-version`. All three are used by the three product smoke workflows. `connect-integration.yml` also uses `write-smoke-summary` (with its own `title`), and `mock-idp-e2e.yml` also uses `check-smoke-status`.
    -   `scripts/ci/wait-for-package-manager.sh` (`packagemanager-smoke.yml`, `example-report.yml`) and `scripts/ci/resolve-connect-version.sh` (`connect-smoke.yml`, `connect-integration.yml`) hold the two retry loops that were copied between workflows. `scripts/ci/expect_red.py` (all three product smoke workflows) is the broken-deployment checker described above, and `scripts/ci/expect_green.py` (the Connect TLS job) is its counterpart that requires named checks to have passed rather than skipped. `scripts/ci/start-tls-proxy.sh` (the Connect TLS job) starts the nginx TLS proxy and its throwaway CA. `scripts/ci/git-server.sh` (`workbench-smoke.yml`, full tier) starts and removes the Git server for the push scenarios, and `scripts/ci/expect_passed.py` is the mirror of `expect_red.py` that requires named scenarios to pass.
-   **`connect-integration.yml`** -- push to `main`, `schedule` (daily), and `workflow_dispatch`; deliberately no `pull_request` trigger and not a required check (decided in #421). Runs the full VIP Connect category (`vip verify --api-auth --categories connect`) against two ephemeral Connect servers via `with-connect`: the current production release (resolved by `recent-production-versions.yml`) and `ghcr.io/posit-dev/connect-preview:daily`, the nightly build, so an unreleased upstream build never blocks a PR. It's a drift detector, not a gate: failures post to Slack via the `SLACK_WEBHOOK_CONNECT_CI` secret instead of failing anyone's merge.
-   **`install-flow-smoke.yml`** -- push to `main` or PR (paths-gated to `src/vip/install/**`, `src/vip/cli/**`, `pyproject.toml`, `uv.lock`) or `workflow_dispatch`; reproduces the documented default install flow from the README (`uv tool install posit-vip` then `vip install`) on Ubuntu-as-root and macOS. Distinct from the product smoke workflows above: `uv tool install` only puts vip's own entry point on `PATH`, a topology every other install test misses because it runs `uv run vip install` from inside the project venv.
-   **`linux-smoke.yml`** -- push to `main` or PR (paths-gated to `docker/rhel*/`, `docker/opensuse-leap/`, `docker/ubuntu2404/`, `docker/playwright-smoke.py`, `scripts/rhel-smoke.sh`, `scripts/opensuse-leap-smoke.sh`, `scripts/ubuntu2404-smoke.sh`, `justfile`, `pyproject.toml`, `uv.lock`, `src/**`, `selftests/**`); builds a Docker image per distro (`rhel9`, `rhel10`, `opensuse-leap`, `ubuntu2404`) that exercises `vip install`'s `apt`/`zypper` system-package path, then runs the smoke script inside it. `ubuntu2404`'s Dockerfile also checks t64 package detection at build time: it installs the four renamed packages under their old names, then a second `vip install --dry-run` must report nothing left to install and the written manifest must name the t64 packages apt actually installed rather than the requested aliases, failing the build (not just the container run) if either regresses. Each Dockerfile installs the locked dependencies (`uv sync --frozen --no-install-project`) before `COPY . .`, so a source-only change reuses that layer, and the build uses the default docker driver with no persisted layer cache (exporting to the GHA cache cost more than a hit saved).
-   **`mac-smoke.yml`** -- push to `main` or PR (paths-gated to `docker/playwright-smoke.py`, `pyproject.toml`, `uv.lock`, `src/**`); runs `vip install` and a Playwright smoke script natively on `macos-latest`, the one CI job that exercises the install flow on real macOS rather than in a container.
-   **`add-to-team-project.yml`** -- when a `team: connect`, `team: workbench`, or `team: package manager` label is added to an issue, adds it to that product team's org-level GitHub project board. Ported from rstudio/helm. Requires the cross-org `POSIT_PLATFORM_CLIENT_ID`/`POSIT_PLATFORM_PEM` app secrets.
-   **`weekly-summary.yml`** -- Mondays (and on demand via `workflow_dispatch`) gathers the week's merged PRs, has Claude pick the highlights via Bedrock, and posts a Slack summary. It has no `pull_request` trigger, so a PR never assumes the AWS role. Requires the `SLACK_WEBHOOK_VIP_WEEKLY_SUMMARY` secret and permission to assume the `gha-claude-code` AWS role (account `935931255537`). That role's OIDC trust is generated entirely from the `repositories` list in `pulumi/aws/account/aws-platform-team/aws_platform_team/iam.py` in `posit-dev/platform-infra`, so `posit-dev/vip` has to be listed there.

## Issue titles

Start every issue title with one of four prefixes and set the matching GitHub issue type:

| Prefix | Issue type | Use for |
|---|---|---|
| `[Bug]` | Bug | Something in VIP is broken, or a test gives the wrong answer |
| `[Feature]` | Enhancement | A new capability, test area, or CLI option |
| `[Test]` | Test | Adding or hardening tests and CI coverage |
| `[Task]` | Task | Maintenance: refactors, lint, dependency work |

The issue templates set `[Bug]` and `[Feature]` and their types for you. When filing from the CLI, pass both the prefix and the type (`--title "[Bug] ..." --type Bug`). Conventional-commit prefixes (`feat:`, `fix(workbench):`) and module names (`proxy.py:`) belong in PR titles, not issue titles. Put the product in a `team:` label instead of the title.

Bot-filed issues (the dependency audit and nightly smoke failures) keep their fixed titles, because their workflows find the open issue by its exact title.

## PR titles

PR titles must use conventional commit format. CI enforces this via `.github/workflows/pr-title.yml`. Squash merges use the PR title as the commit message, so the title directly becomes the git history.

For Copilot-authored PRs, set the PR title to conventional format before requesting review. If the generated title is not conventional, rename it immediately instead of waiting for CI feedback.

### Format

```
<type>: <description>
<type>(scope): <description>
```

### Valid types

| Type | Use when |
|------------|----------------------------------------------|
| `feat` | Adding a wholly new feature or capability |
| `fix` | Fixing a bug |
| `docs` | Documentation-only changes |
| `style` | Formatting, whitespace, no code logic changes |
| `refactor` | Code restructuring without behavior changes |
| `perf` | Performance improvements |
| `test` | Adding or updating tests |
| `build` | Build system or dependency changes |
| `ci` | CI workflow or configuration changes |
| `chore` | Maintenance tasks (releases, deps, tooling) |
| `revert` | Reverting a previous commit |

### Rules

-   Scope is optional. Use it to narrow the area of change (e.g. `fix(config): ...`, `feat(connect): ...`).
-   A `!` after the type or scope marks a breaking change (e.g. `feat!: ...`, `fix(config)!: ...`).
-   The description (subject) must not be empty.
-   Do not capitalize the first letter of the description (e.g. `feat: add auth` not `feat: Add auth`).
-   Do not end the description with a period.
-   Keep the title under 70 characters.

### Examples

```
feat: add four-layer test architecture guide
fix(plugin): handle missing config file gracefully
docs: update AGENTS.md with PR title requirements
ci: update PR title check workflow
chore(deps): bump boto3 from 1.42.63 to 1.42.65
refactor(connect)!: rename client constructor parameters
```

### Common mistakes

-   Using an invalid type (e.g. `update`, `change`, `add` — use `feat` or `fix` instead).
-   Capitalizing the description (e.g. `feat: Add feature` — use lowercase `feat: add feature`).
-   Missing the colon and space after the type (e.g. `feat add feature` — must be `feat: add feature`).
-   Using a PR title that is not conventional when the branch will be squash-merged.

## xdist groups

`--dist loadgroup` (the default in `pyproject.toml`) keeps every test with the same `xdist_group` on one worker. `plugin/selection.py` groups tests in a `connect/`, `workbench/` or `package_manager/` directory by that name and leaves everything else ungrouped; the Workbench conftest refines its group by IDE and module when concurrent logins are safe. pytest-xdist reads the groups in its own `pytest_collection_modifyitems` on each worker, so every hook that adds a group must be `@pytest.hookimpl(tryfirst=True)` -- a group added after xdist's hook is silently ignored. `selftests/test_workbench_parallel.py::TestXdistSeesVipGroups` runs real workers to guard this. pytest stays below 9.2 (pin in `pyproject.toml`, ignore in `.github/dependabot.yml`) until a pytest-xdist release after 3.8.0: pytest 9.2 moved node ids where xdist 3.8.0 writes the group, so every group is ignored (pytest-dev/pytest-xdist#1407).

## Pytest warning filters

Register warning filters in `src/vip/plugin/configure.py::pytest_configure` (via `config.addinivalue_line("filterwarnings", ...)`), not in `pyproject.toml`'s `[tool.pytest.ini_options]`. Filters in `pyproject.toml` only apply when pytest runs from this repo's rootdir -- users who install vip into another project pick up the plugin but not the config, so the warnings reappear there. Keeping the filters in the plugin means they travel with the installed package.

## Common mistakes to avoid

-   Using `Markdown()` without `display()` in Quarto `.qmd` files.
-   Adding a ruff version anywhere other than the `dev` extra in `pyproject.toml` -- `ci.yml` and `.pre-commit-config.yaml` must keep reading the pin, not carrying their own copy.
-   Adding product SDK imports (use httpx directly).
-   Writing tests that modify or delete existing customer content.
-   Adding a Workbench scenario that ends the shared auth session (sign-out, session revocation, password change) without ordering it last *and* restoring the session afterwards. Under `--interactive-auth` / `--headless-auth` every Workbench scenario shares one account, so ending that session breaks every scenario still running on other xdist workers, plus the cached auth session on disk. `test_workbench_signout` is the worked example; it also needs its own xdist group (`_OWN_GROUP_SCENARIOS` in the Workbench conftest), because xdist dispatches whole groups and a group that starts early would run it early. Queued last is still not finished last: xdist hands the last group to the first free worker while the others finish theirs, so the step also requests the `_other_workers_finished` fixture, which waits on `src/vip_tests/workbench/barrier.py` until every other worker's session has ended (`VIP_SIGNOUT_BARRIER_TIMEOUT`, 1800 s by default, then `unproven`). Both the barrier and the restore (`restore_session_after_signout`) run only when a pre-loaded auth session exists (`has_shared_auth_session`); under password auth the silent SSO restore cannot work and would only wait out `TIMEOUT_SSO_ROUNDTRIP` (60 s) on the sign-in form. Workbench sign-out revokes every cookie the account holds, so signing out from a separate login does not avoid this.
-   Creating `.py` step files without a matching `.feature` file (or vice versa).
-   Forgetting the `@connect`/`@workbench`/`@package_manager` tag in feature files (breaks auto-skip).
-   Reading pytest-bdd internals anywhere other than `_scenario_for` and `_scenario_given_steps` in `src/vip/plugin/results.py`. pytest-bdd 9 has no public collection-time scenario API, so those two helpers are the only places allowed to touch its registry, its scenario templates or its `_pytest_bdd_example` parameter.
-   Adding a bare `pytest.skip()` anywhere under `src/vip_tests/`. Every skip there has been deliberately classified, and `selftests/test_skip_triage.py` fails the build if a new unclassified one appears — use `attest.unproven()` or `attest.not_applicable()`. The one exception is the module-level skip in `prerequisites/test_expected_failure.py`, because the `attest` helpers do not take `allow_module_level`.
-   Reaching for a bare `pytest.skip()` when the real situation is "I could not check this". Skipping there lets an unverified deployment report itself as a passing one. If the product was configured and you still could not run the check, use `vip.attest.unproven()`.
-   Using non-conventional PR titles (must be `type: description`).
-   Relying on multi-line formatting to shorten lines -- `ruff format` will collapse list comprehensions back to one line if they fit within 100 chars. Extract a helper function instead.
-   Importing a pytest-bdd step module (anything under `src/vip_tests/**` that calls `@scenario` / `scenarios()`) from inside a selftest. `@scenario` inspects the caller's frame at import time, so importing it mid-test raises `IndexError: list index out of range` — and only under some orderings, so it can pass in one run and fail in another as xdist redistributes tests across workers. Put the helper you want to test in `conftest.py` and import it from there, or assert via `--collect-only` in a subprocess the way `selftests/test_workbench_ordering.py` does.
-   Bypassing `vip install` with raw `uv run playwright install --with-deps chromium` (or `playwright install chromium`) in setup recipes, Dockerfiles, CI workflows, or docs. The whole `vip uninstall` reversibility relies on the `.vip-install.json` manifest that only `vip install` writes -- a raw `playwright install` leaves no record. The only acceptable alternative is `uv run vip install --skip-system` (used by CI workflows where the runner already has system libs), which still records the Playwright cache.
