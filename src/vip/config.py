"""Load and validate VIP configuration.

The eight ``from_dict`` classmethods below (``ConnectConfig``,
``WorkbenchKubernetesConfig``, ``WorkbenchExtensionsConfig``, ``GitTestConfig``,
``WorkbenchConfig``, ``PackageManagerConfig``, ``AuthConfig``,
``PerformanceConfig``) share one parsing convention, stated here once instead
of eight times: a key missing from the raw dict falls back to the dataclass
field's default via ``raw.get(key, default)``, and a key present in the raw
dict that the classmethod doesn't recognize is silently ignored -- there is
no unknown-key validation. Secret fields (``api_key``, ``token``,
``password``) are passed through as given; when the raw dict leaves one
empty, the owning dataclass's ``__post_init__`` -- not ``from_dict`` itself --
resolves it from an environment variable.

Exceptions to the above: ``WorkbenchConfig.from_dict``'s ``git_test`` key,
when absent, does not fall back to the ``GitTestConfig`` field's ``None``
default -- it synthesizes an anonymous-clone ``GitTestConfig`` pointing at
``DEFAULT_PUBLIC_CLONE_URL``. ``WorkbenchExtensionsConfig.from_dict``'s
``vscode``/``positron``/``jupyterlab`` and ``WorkbenchConfig.from_dict``'s
``test_packages`` are validated via ``_as_str_list`` and raise ``ValueError``
on a non-string/non-list value, rather than silently accepting anything.
``GitTestConfig``'s ``token`` is not passed through as given: its
``__post_init__`` clears it to ``""`` whenever ``auth_method == "none"``, even
if one was supplied, and raises ``ValueError`` for an unsupported
``auth_method``.
"""

from __future__ import annotations

import os
import tomllib
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from vip.proxy import ProxyConfig


def _normalize_url(url: str) -> tuple[str, bool]:
    """Ensure a URL has a scheme and, for sub-path URLs, a trailing slash.

    Scheme normalization: if no scheme is present, ``https://`` is added --
    modern Posit Team deployments are essentially always TLS-terminated, and
    defaulting a bare hostname to plaintext HTTP breaks API-key minting (and
    anything else that doesn't follow redirects) against a deployment that
    redirects HTTP -> HTTPS (see #537). The returned bool reports whether the
    scheme was *inferred* (no scheme was given) rather than *explicit* (the
    caller wrote ``http://`` or ``https://`` themselves); an explicit scheme
    is authoritative and must never be second-guessed.

    A scheme-less host that turns out to only serve plain HTTP still needs a
    way back to ``http://`` -- that requires an actual network probe, which
    has no place here. This function must stay pure and network-free so
    config loading (including CI's ``--collect-only`` dry runs) never dials
    out. Callers that are about to talk to the URL for real use the returned
    "inferred" flag to decide whether ``vip.auth.resolve_url_scheme`` may
    fall back to ``http://`` if ``https://`` doesn't answer.

    Trailing-slash normalization: a trailing slash is added **only** when the
    URL has a non-root path component (e.g. ``/pwb`` or ``/connect``).  Without
    it, nginx redirects ``https://host/pwb`` → ``http://host/pwb/`` (note: HTTP,
    not HTTPS), which Playwright cannot follow in a headless HTTPS context.

    Host-only URLs (e.g. ``https://connect.example.com``) are left without a
    trailing slash so that callers can safely build API URLs via
    ``f"{url}/__api__/..."`` without introducing double slashes.
    """
    if not url:
        return url, False
    inferred = not url.startswith(("http://", "https://"))
    if inferred:
        url = f"https://{url}"
    parsed = urlparse(url)
    path = parsed.path
    if path and path != "/":
        # Sub-path URL: ensure trailing slash to prevent the nginx HTTP redirect.
        if not path.endswith("/"):
            path = path + "/"
    else:
        # Host-only URL: normalise to no trailing slash so f"{url}/..." is safe.
        path = ""
    return urlunparse(parsed._replace(path=path)), inferred


def _as_str_list(value: object, field_name: str) -> list[str]:
    """Normalize *value* to a list of strings, or raise on bad input."""
    if isinstance(value, list):
        invalid = next((v for v in value if not isinstance(v, str)), None)
        if invalid is not None:
            raise ValueError(
                f"{field_name} must be a list of strings, "
                f"got list containing {type(invalid).__name__}"
            )
        return value
    if isinstance(value, str):
        return [value]
    raise ValueError(f"{field_name} must be a list of strings, got {type(value).__name__}")


@dataclass
class ProductConfig:
    """Configuration for a single Posit product."""

    enabled: bool = True
    url: str = ""
    version: str | None = None
    # True when ``url`` was given without a scheme and ``https://`` was
    # inferred by ``_normalize_url``. ``vip.auth.resolve_url_scheme`` consults
    # this to decide whether an unreachable https:// may fall back to
    # http://, and resets it to False once resolved -- it tracks a transient
    # "has this URL been vetted yet" state, not a value the caller chose, so
    # it is excluded from equality/repr for the same reason a cache-hit flag
    # would be: two configs that are otherwise identical but differ only in
    # whether resolution has already run should compare equal, even though a
    # network probe happening on one and not the other is a real (if
    # temporary) behavioral difference this exclusion accepts as out of scope
    # for `==`. Nothing in this codebase compares ProductConfig with `==`
    # today, so the tradeoff is currently inert -- but it is intentional
    # should that change, not an oversight.
    url_scheme_inferred: bool = field(default=False, repr=False, compare=False)
    # The version the running server reported, filled in by ``vip.detect`` at
    # session start when ``version`` was not declared. Kept apart from
    # ``version`` so the version-match checks still compare against what the
    # operator declared, never against the server's own answer.
    detected_version: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        self.url, self.url_scheme_inferred = _normalize_url(self.url)

    @property
    def is_configured(self) -> bool:
        """Return True if this product is enabled and has a URL to reach it."""
        return self.enabled and bool(self.url)

    @property
    def effective_version(self) -> str | None:
        """The declared version, or the detected one when none was declared."""
        return self.version or self.detected_version


@dataclass
class OAuthTokenExchangeConfig:
    """Configuration for ``[connect.oauth_token_exchange]`` credential-exchange testing.

    Describes the OAuth application VIP registers on Connect as a throwaway custom
    Viewer integration, so the end-to-end token exchange can run without touching an
    integration an operator already manages.

    The client secret is never stored in the TOML file: set VIP_OAUTH_CLIENT_SECRET in
    the environment. Without one the integration is registered as a public client
    (PKCE only).
    """

    client_id: str = ""
    client_secret: str = ""
    authorization_uri: str = ""
    token_uri: str = ""
    scopes: str = "openid"

    def __post_init__(self) -> None:
        if not self.client_secret:
            self.client_secret = os.environ.get("VIP_OAUTH_CLIENT_SECRET", "")

    def __repr__(self) -> str:
        secret_repr = "'***'" if self.client_secret else "''"
        return (
            f"OAuthTokenExchangeConfig(client_id={self.client_id!r}, "
            f"client_secret={secret_repr}, "
            f"authorization_uri={self.authorization_uri!r}, "
            f"token_uri={self.token_uri!r}, scopes={self.scopes!r})"
        )

    @classmethod
    def from_dict(cls, raw: dict) -> OAuthTokenExchangeConfig:
        """Build an ``OAuthTokenExchangeConfig`` from a ``[connect.oauth_token_exchange]`` table."""
        missing = [
            key for key in ("client_id", "authorization_uri", "token_uri") if not raw.get(key)
        ]
        if missing:
            raise ValueError(
                f"connect.oauth_token_exchange is missing required field(s): {', '.join(missing)}"
            )
        return cls(
            client_id=raw["client_id"],
            authorization_uri=raw["authorization_uri"],
            token_uri=raw["token_uri"],
            scopes=raw.get("scopes", "openid"),
        )


@dataclass
class ConnectConfig(ProductConfig):
    """Connect-specific configuration."""

    api_key: str = ""
    deploy_timeout: int = 1200
    # Names of the OAuth integrations the deployment is expected to provide.
    oauth_integrations: list[str] = field(default_factory=list)
    # None = skip the end-to-end viewer token-exchange scenario.
    oauth_token_exchange: OAuthTokenExchangeConfig | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.api_key:
            self.api_key = os.environ.get("VIP_CONNECT_API_KEY", "")

    def __repr__(self) -> str:
        api_key_repr = "'***'" if self.api_key else "''"
        return (
            f"ConnectConfig(enabled={self.enabled!r}, url={self.url!r}, "
            f"version={self.version!r}, detected_version={self.detected_version!r}, "
            f"api_key={api_key_repr}, "
            f"deploy_timeout={self.deploy_timeout!r}, "
            f"oauth_integrations={self.oauth_integrations!r}, "
            f"oauth_token_exchange={self.oauth_token_exchange!r})"
        )

    @classmethod
    def from_dict(cls, raw: dict) -> ConnectConfig:
        """Build a ``ConnectConfig`` from a ``[connect]`` vip.toml table."""
        exchange_raw = raw.get("oauth_token_exchange")
        return cls(
            enabled=raw.get("enabled", True),
            url=raw.get("url", ""),
            version=raw.get("version"),
            api_key=raw.get("api_key", ""),
            deploy_timeout=raw.get("deploy_timeout", 1200),
            oauth_integrations=_as_str_list(
                raw.get("oauth_integrations", []), "connect.oauth_integrations"
            ),
            oauth_token_exchange=(
                OAuthTokenExchangeConfig.from_dict(exchange_raw)
                if exchange_raw is not None
                else None
            ),
        )


@dataclass
class WorkbenchKubernetesConfig:
    """Kubernetes-specific configuration for Workbench session capacity tests.

    Cluster access is **inherited from the ambient environment** — the default
    kubeconfig at ``~/.kube/config``, the ``KUBECONFIG`` env var, or an
    in-cluster service account token — exactly the same credentials that
    ``kubectl`` would use.  No separate credential fields are stored here.
    """

    enabled: bool = False
    namespace: str = "posit-team"
    # Node-pool name → resource profile label mapping.  Used to verify that
    # sessions with a given profile land on the expected node pool.
    # Example: {"cpu-pool": "Small", "gpu-pool": "GPU Large"}
    node_pool_profiles: dict[str, str] = field(default_factory=dict)
    # Hard session ceiling imposed by an LimitRange or a custom cap.
    max_sessions: int | None = None
    # Expected CPU limit (cores) for each named resource profile.
    # Example: {"Small": 1.0, "Large": 4.0}
    profile_cpu_limit: dict[str, float] = field(default_factory=dict)
    # Expected memory limit (GiB) for each named resource profile.
    profile_memory_limit_gib: dict[str, float] = field(default_factory=dict)

    @property
    def is_configured(self) -> bool:
        """Return True if Kubernetes capacity tests are enabled."""
        return self.enabled

    @classmethod
    def from_dict(cls, raw: dict) -> WorkbenchKubernetesConfig:
        """Build a ``WorkbenchKubernetesConfig`` from a ``[workbench.kubernetes]`` table."""
        return cls(
            enabled=raw.get("enabled", False),
            namespace=raw.get("namespace", "posit-team"),
            node_pool_profiles=raw.get("node_pool_profiles", {}),
            max_sessions=raw.get("max_sessions"),
            profile_cpu_limit=raw.get("profile_cpu_limit", {}),
            profile_memory_limit_gib=raw.get("profile_memory_limit_gib", {}),
        )


@dataclass
class WorkbenchExtensionsConfig:
    """Additional IDE extensions the admin expects to be installed.

    These are merged with the built-in Posit Workbench integration
    extension that is always validated.
    """

    vscode: list[str] = field(default_factory=list)
    positron: list[str] = field(default_factory=list)
    jupyterlab: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict) -> WorkbenchExtensionsConfig:
        """Build a ``WorkbenchExtensionsConfig`` from a ``[workbench.extensions]`` table.

        Raises ``ValueError`` if ``vscode``/``positron``/``jupyterlab`` is present but
        is not a string or a list of strings.
        """
        return cls(
            vscode=_as_str_list(raw.get("vscode", []), "workbench.extensions.vscode"),
            positron=_as_str_list(raw.get("positron", []), "workbench.extensions.positron"),
            jupyterlab=_as_str_list(raw.get("jupyterlab", []), "workbench.extensions.jupyterlab"),
        )


# Default anonymous-clone target used when [workbench.git_test] is absent, so
# the clone/connectivity scenarios have something to run against out-of-the-box.
DEFAULT_PUBLIC_CLONE_URL = "https://github.com/posit-dev/posit-cli.git"


@dataclass
class GitTestConfig:
    """Configuration for [workbench.git_test] Git operations testing.

    Enables terminal and GUI Git scenarios (clone, branch, commit, push)
    against a real Git repository.  When this block is absent from the config
    file, ``WorkbenchConfig.from_dict`` synthesizes a default pointing at a
    public repository (``DEFAULT_PUBLIC_CLONE_URL``) with ``auth_method =
    "none"``, so clone/connectivity scenarios run out-of-the-box; push/commit
    scenarios skip as read-only until the user configures a token.

    Token is never stored in the TOML file.  For ``auth_method = "https-token"``
    set VIP_GIT_TOKEN in the environment (same pattern as
    VIP_PACKAGE_MANAGER_TOKEN).  ``auth_method = "none"`` performs an anonymous
    HTTPS clone of a public repository and needs no token; in that mode the
    clone/connectivity scenarios run and the push/commit scenarios skip.
    """

    clone_url: str = ""
    auth_method: str = "https-token"  # "https-token" or "none" (anonymous clone)
    token: str = field(default="", repr=False)
    # True only for the default WorkbenchConfig.from_dict fills in when vip.toml has
    # no [workbench.git_test] block, so the deployment declared nothing about Git.
    synthesized: bool = False

    _SUPPORTED_AUTH_METHODS = ("https-token", "none")

    def __post_init__(self) -> None:
        if self.auth_method not in self._SUPPORTED_AUTH_METHODS:
            raise ValueError(
                f"workbench.git_test.auth_method={self.auth_method!r} is not supported. "
                f"Supported values: {', '.join(self._SUPPORTED_AUTH_METHODS)}"
            )
        if self.auth_method == "none":
            # Anonymous mode is genuinely tokenless: discard any token from the
            # environment or an explicit TOML/constructor value so clones never
            # inject credentials.
            self.token = ""
        elif not self.token:
            self.token = os.environ.get("VIP_GIT_TOKEN", "")

    def __repr__(self) -> str:
        token_repr = "'***'" if self.token else "''"
        return (
            f"GitTestConfig(clone_url={self.clone_url!r}, "
            f"auth_method={self.auth_method!r}, token={token_repr})"
        )

    @classmethod
    def from_dict(cls, raw: dict) -> GitTestConfig:
        """Build a ``GitTestConfig`` from a ``[workbench.git_test]`` table."""
        return cls(
            clone_url=raw.get("clone_url", ""),
            auth_method=raw.get("auth_method", "https-token"),
            token=raw.get("token", ""),
        )


@dataclass
class WorkbenchConfig(ProductConfig):
    """Workbench-specific configuration."""

    api_key: str = ""
    # Resource profiles to test for session capacity.  None = auto-detect
    # from the UI dropdown; explicit list = test only these profiles.
    session_profiles: list[str] | None = None
    session_count: int = 3  # sessions per profile in capacity tests
    # Maximum seconds to wait for a job (Background Job or Workbench Job) to
    # complete.  Increase for slow clusters or high-latency networks.
    job_timeout: int = 120
    # R or Python packages to install and verify in package-install scenarios.
    # Example: ["sf", "DBI", "Matrix"]
    test_packages: list[str] = field(default_factory=list)
    # The deployment's configured session idle timeout in minutes (from rsession.conf
    # session-timeout-minutes).  None = skip idle timeout scenarios.
    idle_timeout_minutes: int | None = None
    # Grace window (seconds) added on top of idle_timeout_minutes when waiting for
    # auto-suspend.  Increase for deployments with high clock drift or slow suspend.
    idle_grace_seconds: int = 60
    extensions: WorkbenchExtensionsConfig = field(default_factory=WorkbenchExtensionsConfig)
    kubernetes: WorkbenchKubernetesConfig = field(default_factory=WorkbenchKubernetesConfig)
    # None only when constructed directly (e.g. in tests); ``from_dict`` always
    # populates this, defaulting to an anonymous public-repo clone when
    # [workbench.git_test] is absent from the TOML file.
    git_test: GitTestConfig | None = None
    # Base path of Chronicle's on-disk data on the Workbench server.  Defaults
    # to the embedded-Workbench location under the shared-storage tree.  The
    # in-session probe reads the raw chunk files under this path directly
    # (Chronicle exposes no query API).  That data-collection test is gated by
    # the top-level ``[chronicle] enabled`` flag (VIPConfig.chronicle_enabled).
    chronicle_data_path: str = "/var/lib/rstudio-server/shared-storage/chronicle"
    # Names of the OAuth integrations (oauth-clients.conf) the deployment is expected to provide.
    oauth_integrations: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.api_key:
            self.api_key = os.environ.get("VIP_WORKBENCH_API_KEY", "")

    def __repr__(self) -> str:
        api_key_repr = "'***'" if self.api_key else "''"
        return (
            f"WorkbenchConfig(enabled={self.enabled!r}, url={self.url!r}, "
            f"version={self.version!r}, detected_version={self.detected_version!r}, "
            f"api_key={api_key_repr}, "
            f"session_profiles={self.session_profiles!r}, "
            f"session_count={self.session_count!r}, job_timeout={self.job_timeout!r}, "
            f"test_packages={self.test_packages!r}, "
            f"idle_timeout_minutes={self.idle_timeout_minutes!r}, "
            f"idle_grace_seconds={self.idle_grace_seconds!r}, "
            f"extensions={self.extensions!r}, kubernetes={self.kubernetes!r}, "
            f"git_test={self.git_test!r}, "
            f"chronicle_data_path={self.chronicle_data_path!r}, "
            f"oauth_integrations={self.oauth_integrations!r})"
        )

    @classmethod
    def from_dict(cls, raw: dict) -> WorkbenchConfig:
        """Build a ``WorkbenchConfig`` from a ``[workbench]`` vip.toml table.

        When ``git_test`` is absent, synthesizes a default ``GitTestConfig`` pointing
        at ``DEFAULT_PUBLIC_CLONE_URL`` with ``auth_method="none"`` instead of using
        the ``GitTestConfig`` field's own ``None`` default.
        """
        git_test_raw = raw.get("git_test")
        return cls(
            enabled=raw.get("enabled", True),
            url=raw.get("url", ""),
            version=raw.get("version"),
            api_key=raw.get("api_key", ""),
            session_profiles=raw.get("session_profiles"),
            session_count=raw.get("session_count", 3),
            job_timeout=raw.get("job_timeout", 120),
            test_packages=_as_str_list(raw.get("test_packages", []), "workbench.test_packages"),
            idle_timeout_minutes=raw.get("idle_timeout_minutes"),
            idle_grace_seconds=raw.get("idle_grace_seconds", 60),
            extensions=WorkbenchExtensionsConfig.from_dict(raw.get("extensions", {})),
            kubernetes=WorkbenchKubernetesConfig.from_dict(raw.get("kubernetes", {})),
            git_test=(
                GitTestConfig.from_dict(git_test_raw)
                if git_test_raw is not None
                else GitTestConfig(
                    clone_url=DEFAULT_PUBLIC_CLONE_URL, auth_method="none", synthesized=True
                )
            ),
            chronicle_data_path=raw.get(
                "chronicle_data_path", "/var/lib/rstudio-server/shared-storage/chronicle"
            ),
            oauth_integrations=_as_str_list(
                raw.get("oauth_integrations", []), "workbench.oauth_integrations"
            ),
        )


@dataclass
class PackageManagerConfig(ProductConfig):
    """Package Manager-specific configuration."""

    token: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.token:
            self.token = os.environ.get(
                "VIP_PACKAGE_MANAGER_TOKEN", os.environ.get("VIP_PM_TOKEN", "")
            )

    def __repr__(self) -> str:
        token_repr = "'***'" if self.token else "''"
        return (
            f"PackageManagerConfig(enabled={self.enabled!r}, url={self.url!r}, "
            f"version={self.version!r}, detected_version={self.detected_version!r}, "
            f"token={token_repr})"
        )

    @classmethod
    def from_dict(cls, raw: dict) -> PackageManagerConfig:
        """Build a ``PackageManagerConfig`` from a ``[package_manager]`` vip.toml table."""
        return cls(
            enabled=raw.get("enabled", True),
            url=raw.get("url", ""),
            version=raw.get("version"),
            token=raw.get("token", ""),
        )


@dataclass
class AuthConfig:
    """Authentication configuration."""

    provider: str = "password"
    username: str = ""
    password: str = ""
    idp: str = ""

    def __post_init__(self) -> None:
        if not self.username:
            self.username = os.environ.get("VIP_TEST_USERNAME", "")
        if not self.password:
            self.password = os.environ.get("VIP_TEST_PASSWORD", "")

    def __repr__(self) -> str:
        password_repr = "'***'" if self.password else "''"
        return (
            f"AuthConfig(provider={self.provider!r}, username={self.username!r}, "
            f"password={password_repr}, idp={self.idp!r})"
        )

    @classmethod
    def from_dict(cls, raw: dict) -> AuthConfig:
        """Build an ``AuthConfig`` from an ``[auth]`` vip.toml table."""
        return cls(
            provider=raw.get("provider", "password"),
            username=raw.get("username", ""),
            password=raw.get("password", ""),
            idp=raw.get("idp", ""),
        )


@dataclass
class DataSourceEntry:
    """A single external data source to verify."""

    name: str = ""
    type: str = ""
    connection_string: str = ""

    def __repr__(self) -> str:
        conn_repr = "'***'" if self.connection_string else "''"
        return (
            f"DataSourceEntry(name={self.name!r}, type={self.type!r}, "
            f"connection_string={conn_repr})"
        )


@dataclass
class RuntimesConfig:
    """Expected R and Python runtime versions."""

    r_versions: list[str] = field(default_factory=list)
    python_versions: list[str] = field(default_factory=list)
    r_excluded_versions: list[str] = field(default_factory=list)
    python_excluded_versions: list[str] = field(default_factory=list)


@dataclass
class PerformanceConfig:
    """Thresholds for performance tests."""

    page_load_timeout: float = 10.0  # seconds
    download_timeout: float = 30.0
    p95_response_time: float = 5.0
    avg_response_time: float = 5.0
    concurrent_requests: int = 10
    disk_usage_max_pct: float = 90.0
    memory_available_min_pct: float = 10.0

    # Load test configuration
    load_user_counts: list[int] = field(default_factory=lambda: [10, 100, 1_000, 10_000])
    load_max_connections: int = 200
    load_success_rate_threshold: float = 0.95
    load_test_tool: str = "auto"  # "auto" | "async" | "locust" | "threadpool"
    load_test_duration: int = 30  # seconds (locust only)
    load_test_spawn_rate: int = 10  # users/sec (locust only)

    @classmethod
    def from_dict(cls, raw: dict) -> PerformanceConfig:
        """Build a ``PerformanceConfig`` from a ``[performance]`` vip.toml table."""
        return cls(
            page_load_timeout=raw.get("page_load_timeout", 10.0),
            download_timeout=raw.get("download_timeout", 30.0),
            p95_response_time=raw.get("p95_response_time", 5.0),
            avg_response_time=raw.get("avg_response_time", 5.0),
            concurrent_requests=raw.get("concurrent_requests", 10),
            disk_usage_max_pct=raw.get("disk_usage_max_pct", 90.0),
            memory_available_min_pct=raw.get("memory_available_min_pct", 10.0),
            load_user_counts=raw.get("load_user_counts", [10, 100, 1_000, 10_000]),
            load_max_connections=raw.get("load_max_connections", 200),
            load_success_rate_threshold=raw.get("load_success_rate_threshold", 0.95),
            load_test_tool=raw.get("load_test_tool", "auto"),
            load_test_duration=raw.get("load_test_duration", 30),
            load_test_spawn_rate=raw.get("load_test_spawn_rate", 10),
        )


@dataclass
class VIPConfig:
    """Top-level VIP configuration."""

    deployment_name: str = "Posit Team"
    extension_dirs: list[str] = field(default_factory=list)

    connect: ConnectConfig = field(default_factory=ConnectConfig)
    workbench: WorkbenchConfig = field(default_factory=WorkbenchConfig)
    package_manager: PackageManagerConfig = field(default_factory=PackageManagerConfig)

    auth: AuthConfig = field(default_factory=AuthConfig)
    runtimes: RuntimesConfig = field(default_factory=RuntimesConfig)
    performance: PerformanceConfig = field(default_factory=PerformanceConfig)
    data_sources: list[DataSourceEntry] = field(default_factory=list)

    email_enabled: bool = False
    monitoring_enabled: bool = False
    chronicle_enabled: bool = False
    security_policy_checks_enabled: bool = False

    insecure: bool = False
    ca_bundle: Path | None = None
    cert_expiry_warning_days: int = 30

    # Outbound-proxy resolution for all HTTP egress (API clients, auth/probe
    # httpx calls, and the Playwright browser login).  Defaults to reading the
    # ambient HTTP_PROXY/HTTPS_PROXY/NO_PROXY environment (``trust_env=True``),
    # matching httpx's own default behaviour.
    proxy: ProxyConfig = field(default_factory=ProxyConfig)

    @property
    def verify(self) -> bool | str:
        """The httpx ``verify`` value derived from TLS config.

        - ``insecure=True``  → ``False`` (skip TLS verification)
        - ``ca_bundle`` set  → ``str`` path to the CA bundle
        - default            → ``True`` (use system trust store)
        """
        if self.insecure:
            return False
        if self.ca_bundle is not None:
            return str(self.ca_bundle)
        return True

    def product_config(self, product: str) -> ProductConfig:
        """Look up a product configuration by name."""
        mapping: dict[str, ProductConfig] = {
            "connect": self.connect,
            "workbench": self.workbench,
            "package_manager": self.package_manager,
        }
        if product not in mapping:
            raise ValueError(f"Unknown product: {product!r}")
        return mapping[product]


def _resolve_ca_bundle(raw: str | None) -> Path | None:
    """Return a validated ``Path`` for the CA bundle, or ``None``.

    Raises ``ValueError`` if the path is specified but does not point to an
    existing file, so misconfigured deployments fail fast with a clear message
    rather than producing an opaque SSL error on the first HTTP request.
    """
    if not raw:
        return None
    p = Path(raw)
    if not p.is_file():
        raise ValueError(f"[tls] ca_bundle path does not exist or is not a file: {p}")
    return p


def _validate_cert_expiry_warning_days(value: int) -> int:
    """Reject a negative threshold.

    ``0`` disables the expiry-margin check (documented behavior). A negative
    value would silently pass for a certificate already inside any expiry
    window, defeating the check -- fail fast on a config typo instead.

    Deliberate exception to this file's dominant convention: other plain
    numeric fields (``job_timeout``, ``deploy_timeout``, etc.) are
    unvalidated, and only ``ca_bundle``/``git_test.auth_method`` validate
    today. This one gets a validator anyway because, unlike a bad timeout,
    a negative threshold doesn't fail loudly on first use -- it silently
    turns off a security check the field exists to enforce.
    """
    if value < 0:
        raise ValueError(f"[tls] cert_expiry_warning_days must be >= 0, got {value}")
    return value


def load_config(path: str | Path | None = None) -> VIPConfig:
    """Load VIP configuration from a TOML file.

    Resolution order when *path* is ``None``:
    1. ``VIP_CONFIG`` environment variable
    2. ``vip.toml`` in the current working directory
    """
    if path is None:
        env = os.environ.get("VIP_CONFIG")
        path = Path(env) if env else Path("vip.toml")

    path = Path(path)
    if not path.exists():
        # Return default config when no file is present - tests will be
        # skipped for unconfigured products.
        warnings.warn(f"Config file not found: {path}", stacklevel=2)
        return VIPConfig()

    with path.open("rb") as f:
        raw = tomllib.load(f)
    return config_from_raw(raw)


def config_from_raw(raw: dict) -> VIPConfig:
    """Build a ``VIPConfig`` from parsed TOML. Secrets still come from the environment."""
    general = raw.get("general", {})
    data_sources_raw = raw.get("data_sources", {})
    email_raw = raw.get("email", {})
    monitoring_raw = raw.get("monitoring", {})
    chronicle_raw = raw.get("chronicle", {})
    security_raw = raw.get("security", {})
    runtimes_raw = raw.get("runtimes", {})
    performance_raw = raw.get("performance", {})
    tls_raw = raw.get("tls", {})
    proxy_raw = raw.get("proxy", {})

    data_sources: list[DataSourceEntry] = []
    for name, ds in data_sources_raw.items():
        conn_str = ds.get("connection_string", "")
        env_key = ds.get("connection_string_env")
        if env_key:
            conn_str = os.environ.get(env_key, conn_str)
        data_sources.append(
            DataSourceEntry(name=name, type=ds.get("type", ""), connection_string=conn_str)
        )

    return VIPConfig(
        deployment_name=general.get("deployment_name", "Posit Team"),
        extension_dirs=general.get("extension_dirs", []),
        connect=ConnectConfig.from_dict(raw.get("connect", {})),
        workbench=WorkbenchConfig.from_dict(raw.get("workbench", {})),
        package_manager=PackageManagerConfig.from_dict(raw.get("package_manager", {})),
        auth=AuthConfig.from_dict(raw.get("auth", {})),
        runtimes=RuntimesConfig(
            r_versions=runtimes_raw.get("r_versions", []),
            python_versions=runtimes_raw.get("python_versions", []),
            r_excluded_versions=runtimes_raw.get("r_excluded_versions", []),
            python_excluded_versions=runtimes_raw.get("python_excluded_versions", []),
        ),
        performance=PerformanceConfig.from_dict(performance_raw),
        data_sources=data_sources,
        email_enabled=email_raw.get("enabled", False),
        monitoring_enabled=monitoring_raw.get("enabled", False),
        chronicle_enabled=chronicle_raw.get("enabled", False),
        security_policy_checks_enabled=security_raw.get("policy_checks_enabled", False),
        insecure=tls_raw.get("insecure", False),
        ca_bundle=_resolve_ca_bundle(tls_raw.get("ca_bundle")),
        cert_expiry_warning_days=_validate_cert_expiry_warning_days(
            tls_raw.get("cert_expiry_warning_days", 30)
        ),
        proxy=ProxyConfig.from_dict(proxy_raw),
    )
