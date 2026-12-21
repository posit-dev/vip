[![PyPI](https://img.shields.io/pypi/v/posit-vip)](https://pypi.org/project/posit-vip/)
[![CI](https://github.com/posit-dev/vip/actions/workflows/ci.yml/badge.svg)](https://github.com/posit-dev/vip/actions/workflows/ci.yml)
[![Python](https://img.shields.io/pypi/pyversions/posit-vip)](https://pypi.org/project/posit-vip/)

# VIP - Verified Installation of Posit

An open-source, extensible test suite that validates Posit Team deployments are
installed correctly and functioning properly.

VIP uses BDD-style tests (pytest-bdd + Playwright) to verify Connect,
Workbench, and Package Manager deployments. Results can be viewed
from the command-line output or compiled into an HTML report.

**Documentation:** https://posit-dev.github.io/vip/

## Quick start

```bash
uv tool install posit-vip
vip install
vip verify --connect-url https://connect.example.com --interactive-auth
```

Run VIP from your own workstation or a CI runner, not the Connect, Workbench,
or Package Manager servers themselves: VIP checks the deployment the way a
real client would (over the same URL, proxy, and TLS termination your users
go through), and `--interactive-auth` opens a visible browser window that
those servers typically don't have a display for. On a headless server, use
`--headless-auth` or `--api-auth` instead (see below).

### Reproducible install

`uv tool install posit-vip` resolves the newest versions each release allows. To
install the exact set a release was tested against, pass that release's
constraints file (attached to every GitHub release as `constraints-<version>.txt`):

```bash
uv tool install posit-vip \
  -c https://github.com/posit-dev/vip/releases/download/vX.Y.Z/constraints-X.Y.Z.txt
```

Replace `X.Y.Z` with the release you are installing (see the
[releases page](https://github.com/posit-dev/vip/releases)).

For a fully pinned, batteries-included environment, use the container image,
which installs from the committed `uv.lock`:

```bash
docker run --rm -v "$PWD/vip.toml:/app/vip.toml" ghcr.io/posit-dev/vip:latest
```

On a headless server (no display), use `--headless-auth` instead:

```bash
vip verify --config vip.toml --headless-auth
```

Run a specific test by name:

```bash
vip verify --connect-url https://connect.example.com --filter test_login
```

With a configuration file:

```bash
# Download the template for your installed version (see `vip --version`),
# replacing X.Y.Z, then edit it with your deployment details
curl -fsSL https://raw.githubusercontent.com/posit-dev/vip/vX.Y.Z/vip.toml.example -o vip.toml
vip verify --config vip.toml
```

Fast confidence check — skip the detailed/long-running checks:

```bash
vip verify --config vip.toml --basic
```

Smoke check: is each product up? No login is needed. If `vip.toml` sets a
Connect version, set `VIP_CONNECT_API_KEY` for the version check, or add
`--no-auth` to skip it:

```bash
vip verify --config vip.toml --smoke
```

### Credentials on disk

`--interactive-auth` and `--headless-auth` cache a live session for 4 hours:
the identity provider (IdP), Connect, and Workbench cookies, plus a Connect
API key that VIP creates. VIP keeps one cache for each directory you run it
from, in a folder named after a hash of that directory:

| Platform | Location |
|---|---|
| Linux, macOS | `$XDG_CACHE_HOME/vip/auth/<hash>/`, or `~/.cache/vip/auth/<hash>/` when `XDG_CACHE_HOME` is unset |
| Windows | `%LOCALAPPDATA%\vip\auth\<hash>\` |

Only your user can read these folders. Each `vip verify` or `vip cleanup`
deletes caches that have not been written for a day. VIP never reuses a cache
older than 4 hours, and the next login deletes the API keys of expired caches
from Connect. To sign out now,
delete the `vip/auth` folder. With no home directory and no `XDG_CACHE_HOME`,
VIP skips the cache.

Earlier releases wrote `.vip-auth-cache.json` and `.vip-auth-cache.meta.json`
into the working directory. The first `vip verify` or `vip cleanup` of this
release moves them to the cache folder, or deletes them if it cannot. Never
share those files.

`vip.toml` can hold `api_key` and `password` values. Remove or redact them
before you share a VIP directory. Prefer the `VIP_CONNECT_API_KEY`,
`VIP_WORKBENCH_API_KEY`, and `VIP_TEST_PASSWORD` environment variables over
inline secrets.

## Uninstalling

To reverse what `vip install` (or `just setup`) did:

```bash
vip uninstall        # dry run; prints the full plan including any sudo command
vip uninstall --yes  # remove Playwright cache + manifest; prints the sudo command
                     # for any system packages so you can remove them yourself

uv tool uninstall posit-vip  # remove vip itself once you're done
```

`vip uninstall` only removes packages and files that `vip install` recorded
in `.vip-install.json`; anything that was already on your machine before
running `vip install` is left alone.

If a Connect URL is configured (in `vip.toml` or via `--connect-url`),
`vip uninstall` chains `vip cleanup` first to remove `_vip_test`-tagged
content from Connect.

## CLI commands

| Command | Description |
|---|---|
| `vip verify` | Run verification tests against a Posit Team deployment |
| `vip status` | Quick health check for each configured product |
| `vip cleanup` | Delete VIP `_vip_test` content from Connect |
| `vip report` | Render the HTML report from test results (requires [Quarto CLI](https://quarto.org/docs/download/)) |
| `vip bundle` | Write a zip of the report output to share. It leaves out vip.toml and the auth cache, and checks each file for known credentials. |
| `vip auth` | Authentication tools (e.g. mint Connect API keys) |
| `vip version` | Print the vip version and the minimum supported Posit Team version |
| `vip --version` | Print the installed vip version |

Run `vip --help` or `vip <command> --help` for full usage details.

## CI / pipeline integration

VIP emits machine-readable output for security-ops and CI/CD pipelines.

`vip verify` always writes `report/results.json` (and `report/failures.json` on
failures). Add JUnit XML and/or SARIF with `--format`:

```bash
vip verify --format json,junit,sarif
# report/results.json   (always)
# report/junit.xml       (--format junit)  -> CI test dashboards
# report/results.sarif   (--format sarif)  -> GitHub code scanning / secops
```

Skip messages in the JUnit and SARIF output carry the actual skip reason
instead of a generic "skipped" label. A check VIP was asked to run but could
not -- a configured product whose authentication never completed, say -- is
reported as **unproven** rather than as an ordinary skip: it carries an
`UNPROVEN:` prefix in JUnit, SARIF level `warning`, and exits **6** so a
pipeline can tell "the deployment is broken" (exit 1) from "the deployment
could not be checked" (exit 6). The same applies to a capability `vip.toml` declares (a configured product, a listed runtime, an enabled feature) when no check proved it: the report's Declared Capabilities section names it, and the run exits 6. Pass `--allow-unproven` to exit 0 anyway. `results.json` also records provenance
for the run (VIP version, duration, Python version, platform, and whether the
slow checks were excluded) so an archived report can be traced back to what
produced it.

The `--ci` preset bundles all three formats with concise tracebacks (`--tb=short`)
and overrides `--format` if both are given. Run it without `--interactive-auth`/
`--headless-auth` -- combining them is an error, since `--ci` is meant for
non-interactive pipelines:

```bash
vip verify --ci
```

### Container

An official image is published to `ghcr.io/posit-dev/vip`. The entrypoint is the
`vip` CLI; the default subcommand is `verify`. Because `docker run` args replace
the default command (they do not append to it), name the `verify` subcommand
explicitly when passing verify flags:

```bash
# bare invocation runs `vip verify`:
docker run --rm -v "$PWD/vip.toml:/app/vip.toml" ghcr.io/posit-dev/vip
# CI preset (name the subcommand so args don't replace it):
docker run --rm -v "$PWD/vip.toml:/app/vip.toml" ghcr.io/posit-dev/vip verify --ci
# other subcommands are reachable too:
docker run --rm -v "$PWD/vip.toml:/app/vip.toml" ghcr.io/posit-dev/vip status --json
```

## Development

See [docs/development.md](docs/development.md) for dev setup, linting, and formatting.

For the test architecture and four-layer design, see [docs/test-architecture.md](docs/test-architecture.md).

## License

MIT — see [LICENSE](LICENSE).
