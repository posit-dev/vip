# Development

## Setup

```bash
# Install uv (if you don't have it)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install all dependencies, including the dev tools (ruff, mypy) that live in the dev extra
uv sync --extra dev

# Or with pip
pip install -e ".[dev]"
```

## Linting and formatting

VIP uses [ruff](https://docs.astral.sh/ruff/) for both linting and code
formatting.  The easiest way to run checks is with [just](https://just.systems/):

```bash
just check          # run both lint and format checks
just fix            # auto-fix lint issues and reformat

# Or individually
just lint           # ruff check
just format-check   # ruff format --check
just lint-fix       # ruff check --fix
just format         # ruff format
```

Without just, run ruff directly from the repo root. CI's `astral-sh/ruff-action`
appends the repo root to whatever paths you pass it, so `src/ selftests/
examples/ docker/` alone under-scopes relative to CI (it misses `scripts/`,
for example) -- run these from the repo root with no path arguments to match
what CI actually checks:

```bash
uv run --extra dev ruff check .          # lint
uv run --extra dev ruff format --check . # format check
uv run --extra dev ruff check --fix .    # auto-fix lint
uv run --extra dev ruff format .         # reformat
```

Ruff's rule set is the `select` list in `pyproject.toml` under
`[tool.ruff.lint]`; line length is 100. The set includes `T201`, so `print()` is a
lint error: write through `vip.output` instead (`out()` for stdout results,
`info()`/`warn()`/`error()`/`debug()` for stderr; see "Output" in `AGENTS.md`).

`TRY003`, `EM101` and `EM102` are deliberately not enabled (#735). `VipError`
subclasses are categories with exit codes, and each raise site carries its own
user-facing message, so passing the message at the call site is the intended
pattern.

### Pre-commit hooks (optional)

`.pre-commit-config.yaml` runs `ruff --fix` and `ruff-format` on staged files
before each commit, catching lint and format issues locally instead of
waiting for CI. It's optional -- `just check` remains the CI-equivalent gate,
and CI enforces both regardless of whether the hook is installed.

`pre-commit` itself isn't in the `dev` extra, so install and run it with
[uvx](https://docs.astral.sh/uv/guides/tools/) rather than `uv run`:

```bash
uvx pre-commit install
```

The ruff version is pinned exactly once, as `ruff==<version>` in the `dev`
extra in `pyproject.toml` (and `uv.lock`). Dependabot bumps that one pin; CI's
`astral-sh/ruff-action` steps and the local pre-commit hook both read it
instead of carrying their own copy, so they can't drift out of sync -- see
AGENTS.md's "Common mistakes to avoid" for the history of why that mattered.

## Type checking

```bash
just typecheck

# Without just. `--all-extras`, not `--extra dev`: src/vip/load_engine.py imports
# locust, which lives in the `load` extra, and ignore_missing_imports silently
# drops that import's real errors when it isn't installed. CI also type-checks
# src/vip_tests/ and selftests/, not just src/vip/.
uv run --all-extras mypy src/vip src/vip_tests selftests
```

## Coverage

Selftest coverage is measured with `just coverage` (`coverage erase`, `coverage run -m pytest selftests/`, `coverage combine`, `coverage report`), and CI's selftest step runs the same commands. `coverage` ships with `pytest-cov` in the dev extra. `[tool.coverage.report] fail_under` in `pyproject.toml` is the floor: `coverage report` exits non-zero below it, so the number can only go up. Raise it when you add tests that move the total up. `src/vip/load_users.py` is omitted via `[tool.coverage.report] omit` (opt-in, locust-backed load generation).

Use `coverage run -m pytest` rather than `pytest --cov`: the vip pytest plugin imports `config.py`, `idp.py` and others at startup, before pytest-cov begins measuring, so under `--cov` their `class`/`def`/import lines always show as missed. The xdist workers are subprocesses, so `[tool.coverage.run]` sets `patch = ["subprocess"]` and `parallel = true`, which is why `coverage combine` runs before the report.

## The lockfile

`uv.lock` is committed and must stay reproducible across machines. The uv
version is pinned so relocking always produces the same output:

- `pyproject.toml`'s `[tool.uv] required-version = ">=0.11"` rejects any uv
  older than 0.11 for **every** uv command in this repo. Older uv (e.g. the
  0.6.x still shipped by some package managers) strips the `upload-time` wheel
  annotations and writes an older lockfile revision, which churns ~2000 lines
  on any relock. If uv refuses to run, upgrade it (`uv self update`, or
  `brew upgrade uv`).
- `just relock` regenerates the lockfile with an **exact** pinned uv version
  (`UV_VERSION` in the `justfile`), fetched via `uvx` — so the output is
  identical even when your local uv is a different version. Always relock with
  this recipe rather than a bare `uv lock`:

  ```bash
  just relock
  ```

  When bumping the pin, change both `UV_VERSION` in the `justfile` and the
  `required-version` floor in `pyproject.toml` together.

### Fixing a CVE in a transitive dependency

When the `Dependency Audit` job flags a package VIP does not declare directly,
raise a floor in `[tool.uv] constraint-dependencies` (for example
`"urllib3>=2.8.0"`) and run `just relock`. The `Lockfile Guard` job rejects a
`uv.lock` change that is not paired with a `pyproject.toml` change, and the
constraint is that paired change. It also stops a later relock from resolving
back to a vulnerable version.

### Resolving a uv.lock merge conflict

Never hand-edit conflict markers in `uv.lock`. Take either side wholesale, then
regenerate deterministically:

```bash
git checkout --theirs -- uv.lock   # or --ours; the starting point doesn't matter
just relock                     # re-resolves from pyproject.toml with the pinned uv
git add uv.lock
```

Because the uv version is pinned, the regenerated lockfile is identical to what
CI and other contributors produce, so the conflict resolves cleanly.

## Dependency pinning policy

The wheel published to PyPI carries the version constraints declared in
`pyproject.toml`'s `[project.dependencies]`, so `uv tool install posit-vip` and
`pip install posit-vip` resolve against them. To keep a fresh install
predictable (see [#399](https://github.com/posit-dev/vip/issues/399)):

- **Exact `==` pins** for the dependencies that shape a `vip` run's output —
  `pytest`, `pytest-bdd`, `pytest-order`, `pytest-playwright`, `pytest-xdist`,
  and `playwright`. Each pin must equal the version resolved in `uv.lock`;
  `selftests/test_dependency_pins.py` fails if they drift apart.
- **Next-major caps** (e.g. `requests>=2.33.0,<3`) on every other runtime
  dependency, so a breaking major release cannot land on install. The `report`
  and `load` optional groups are capped the same way; the `dev` group is left
  uncapped by this policy (aside from `ruff`'s pre-existing exact pin).

Bumps flow through Dependabot's `uv` job (weekly, 7-day cooldown): it raises the
pin or cap in `pyproject.toml` and updates `uv.lock` in one PR, which CI gates
before merge. The next release then ships the tested set. To bump a pin by hand,
edit the constraint and run `just relock` in the same commit.

## Releasing

Releases run on a weekly train, not on every merge. `release.yml` runs on a
`schedule` (Thursday evenings) and on `workflow_dispatch` for out-of-band
releases. It computes the next version, exits cleanly if there are no commits
since the last release, bumps the version in `pyproject.toml` and
`src/vip/__init__.py`, relocks `uv.lock`, updates `CHANGELOG.md`, and pushes a
single `chore(release): <version>` commit plus a `vX.Y.Z` tag.

The tag push triggers two workflows:

- `publish.yml` -- builds the wheel/sdist, asserts the tag matches the
  `pyproject.toml` version, attaches the locked constraints file to the GitHub
  release via draft-then-publish (so the asset lands before immutable releases
  lock it), publishes to PyPI with PEP 740 attestations, then smoke-tests the
  published package by installing `posit-vip==<version>` from PyPI and running
  `vip --version`.
- `docker.yml` -- builds and pushes the container image to
  `ghcr.io/posit-dev/vip` for `linux/amd64` and `linux/arm64` (arm64 under
  QEMU emulation), then pulls the pushed tag back for each platform and runs
  `vip version` as a sanity check.

### Versioning and the release cadence

VIP's version is calendar-based (`YYYY.M.PATCH`), matching the product train
it validates rather than semver. `scripts/next_version.py` implements the
one rule this reduces to: **the first release of a calendar month is
`YYYY.M.0`; every later release that month bumps the patch instead.** The
first Thursday of a month is always the first release of that month, so this
single rule covers both the monthly and the weekly cadence without any
day-of-month or nth-weekday logic. A version like `2026.7.3` says "the fourth
VIP release cut in July 2026" -- it is not a promise that this build targets
Posit Team `2026.07.x` specifically, and it makes no statement about which
product versions VIP supports (see `MINIMUM_SUPPORTED_POSIT_TEAM` in
`src/vip/version.py` for that).

Conventional commit types (`feat`, `fix`, `chore`, ...) still group entries in
`CHANGELOG.md` and are still enforced by `pr-title.yml`, but they no longer
influence the version number. The release gate is simply whether any commit
landed since the last tag -- a week of nothing but `chore(deps)` bumps still
ships, rather than being silently skipped the way semantic-release would.

`git-cliff` (configured in `cliff.toml`) replaced `python-semantic-release`'s
changelog generation. It is invoked as `git-cliff --tag v<version>
--unreleased --prepend CHANGELOG.md`, which sets the tag for a version that
does not exist yet, so the changelog entry lands *inside* the release commit,
before the tag is created -- semantic-release's changelog step could not do
this, since its changelog is tag-driven and can only write an entry for a tag
that already exists.

`workflow_dispatch`'s optional `version` input is the escape hatch for an
urgent out-of-band release. Leaving it blank behaves exactly like a scheduled
run, including the no-commits gate -- it's a "release now" button, not an
override. Supplying an explicit version bypasses that gate, on the grounds
that supplying a version is a deliberate act.

Whichever way the version was arrived at, the workflow then refuses to release
it unless it is strictly greater than the last release tag. This applies to
the *computed* version too, not only a dispatched one, because the rule keys
off today's calendar month: if a tag ever lands in a future month, every
scheduled run until the calendar catches up computes something lower than the
highest tag. One stray `v2026.12.0` cut in July would otherwise poison
August, September, October and November in turn. A PyPI version cannot be
reused once published, so each of those would be unrecoverable.

`scripts/next_version.py --verify <version> --last-tag <tag>` is that check,
kept in the script rather than inline in the workflow so `selftests/`
can cover it.

## Design principles

- **Non-destructive** — tests create, verify, and clean up their own content.
  They never modify or delete existing customer content.
- **Diagnostic** — tests are sequenced so failures localize problems.
  Prerequisites run first; product tests follow.
- **Loosely coupled** — the suite avoids tight coupling to product client
  libraries.  API calls use plain HTTP where practical.
- **Duplication over coupling** — code duplication with product-internal test
  suites is acceptable if it keeps VIP independent and version-flexible.
