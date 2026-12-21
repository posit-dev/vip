"""Lightweight Posit Connect API client for VIP tests.

This client uses plain ``httpx`` rather than a product-specific SDK to
avoid tight coupling to a particular release of the Connect client library.
"""

from __future__ import annotations

import json
import math
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from vip.clients.base import BaseClient
from vip.errors import ProductUnreachableError
from vip.proxy import ProxyConfig, proxy_for_url, verify_with_env_ca
from vip.timeouts import scaled

_VIP_CONTENT_TAG = "_vip_test"


class ContentNameConflictError(RuntimeError):
    """A content name VIP wants is taken by an item VIP did not create."""


# Longest server-side hold Connect allows for GET /v1/tasks/{id}?wait=N.
_MAX_TASK_WAIT = 20

_TRANSIENT_STATUS_CODES = frozenset({404, 502, 503, 504})


def _backoff(attempt: int, *, initial: float = 0.5, cap: float = 5.0) -> float:
    """Return the delay before retry number *attempt* (0-based): doubles up to *cap*."""
    return min(cap, initial * (2 ** max(0, attempt)))


def _normalized_port(scheme: str | None, port: int | None) -> int | None:
    """Return the effective TCP port for a URL, filling in defaults for http/https."""
    if port is not None:
        return port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


class ConnectClient(BaseClient):
    """Minimal Connect API wrapper."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float | None = None,
        insecure: bool = False,
        ca_bundle: Path | None = None,
        auth: httpx.Auth | None = None,
        cookies: httpx.Cookies | None = None,
        proxy: ProxyConfig | None = None,
    ) -> None:
        api_key = (api_key or "").strip()
        # Send the Connect API key via ``X-RSC-Authorization`` rather than the
        # standard ``Authorization`` header. Connect honors both, but an SPCS
        # ingress (Snowflake Native App) consumes ``Authorization`` for its own
        # ``Snowflake Token="..."`` — supplied per request by *auth* — so the two
        # auth layers would otherwise collide on a single header. Using the
        # alternate header lets ingress auth and the Connect key coexist; it is
        # also harmless for non-Snowflake deployments.
        super().__init__(
            base_url,
            api_prefix="/__api__",
            timeout=timeout,
            insecure=insecure,
            ca_bundle=ca_bundle,
            auth=auth,
            extra_headers={"X-RSC-Authorization": f"Key {api_key}"} if api_key else None,
            cookies=cookies,
            proxy=proxy,
        )
        # self._verify is set by BaseClient.__init__; fetch_content also reads
        # the resolved proxy via the public self.proxy_map property.

    # -- Server info --------------------------------------------------------

    def server_settings(self) -> dict[str, Any]:
        """Return the server's ``/server_settings`` payload."""
        resp = self._client.get("/server_settings")
        resp.raise_for_status()
        return resp.json()

    def health(self) -> int:
        """Return the HTTP status code for the server health endpoint."""
        resp = self._client.get("/server_settings")
        return resp.status_code

    def chronicle_status(self) -> dict[str, Any]:
        """Return the embedded Chronicle usage-data subprocess status.

        Reports ``enabled`` (Chronicle is on in the server config) and
        ``ready`` (the subprocess is running and accepting work). Requires an
        admin API key.
        """
        resp = self._client.get("/v1/system/chronicle")
        resp.raise_for_status()
        return resp.json()

    # -- Users --------------------------------------------------------------

    def current_user(self) -> dict[str, Any]:
        """Return the profile of the user identified by the client's API key."""
        resp = self._client.get("/v1/user")
        resp.raise_for_status()
        return resp.json()

    def list_users(self) -> list[dict[str, Any]]:
        """Return all users registered on the server."""
        resp = self._client.get("/v1/users")
        resp.raise_for_status()
        return resp.json().get("results", [])

    def list_groups(self) -> list[dict[str, Any]]:
        """Return all groups registered on the server."""
        resp = self._client.get("/v1/groups")
        resp.raise_for_status()
        return resp.json().get("results", [])

    # -- Content ------------------------------------------------------------

    def create_content(self, name: str, **kwargs: Any) -> dict[str, Any]:
        """Create a new content item tagged for VIP cleanup.

        If content with the same name already exists (409 Conflict) and that
        item carries VIP's cleanup tag, it is a leftover from an earlier VIP
        run: it is deleted and creation is retried. An item without the tag
        is never deleted; ContentNameConflictError is raised instead.
        """
        payload: dict[str, Any] = {"name": name, **kwargs}
        resp = self._client.post("/v1/content", json=payload)
        if resp.status_code == 409:
            existing = self._find_content_by_name(name)
            if existing:
                if not self._has_vip_tag(existing["guid"]):
                    raise ContentNameConflictError(
                        f"Content named {name!r} already exists on Connect and is not "
                        f"tagged {_VIP_CONTENT_TAG!r}, so VIP will not delete it. "
                        "Rename or remove it, or run VIP with a different content name."
                    )
                self.delete_content(existing["guid"])
            resp = self._client.post("/v1/content", json=payload)
        resp.raise_for_status()
        content = resp.json()
        # Tag the content so we can identify and clean it up later.
        self._tag_content(content["guid"], _VIP_CONTENT_TAG)
        return content

    def _find_content_by_name(self, name: str) -> dict[str, Any] | None:
        """Return the first content item matching *name*, or ``None``."""
        resp = self._client.get("/v1/content", params={"name": name})
        if resp.status_code == 200:
            items = resp.json()
            return items[0] if items else None
        return None

    def _has_vip_tag(self, guid: str) -> bool:
        """Return True only when content *guid* is confirmed to carry VIP's cleanup tag."""
        try:
            resp = self._client.get(f"/v1/content/{guid}/tags")
            resp.raise_for_status()
            return any(tag.get("name") == _VIP_CONTENT_TAG for tag in resp.json())
        except Exception:  # noqa: BLE001
            # Tolerated: if the tags cannot be read, treat the item as not VIP's,
            # so create_content refuses to delete it rather than guessing.
            return False

    def delete_content(self, guid: str) -> None:
        """Delete the content item identified by *guid*."""
        resp = self._client.delete(f"/v1/content/{guid}")
        resp.raise_for_status()

    def _delete_content_verified(
        self, guid: str, *, retries: int = 2, settle_seconds: float = 1.0
    ) -> bool:
        """Delete a content item and confirm it is gone.  Never raises.

        Treats a 404 (already gone) as success.  After deleting, GETs the item
        to confirm a 404, making up to *retries* delete-and-verify attempts
        total while it is still present (at least one attempt is always made,
        even if *retries* is 0).  Returns True once it is confirmed gone.
        """
        for attempt in range(max(1, retries)):
            try:
                resp = self._client.delete(f"/v1/content/{guid}")
                if resp.status_code == 404:
                    return True
            except Exception:  # noqa: BLE001
                pass
            try:
                check = self._client.get(f"/v1/content/{guid}")
                if check.status_code == 404:
                    return True
            except Exception:  # noqa: BLE001
                pass
            if attempt < retries - 1:
                time.sleep(_backoff(attempt, initial=0.25, cap=settle_seconds))
        return False

    def cleanup_content(self, guids, *, retries: int = 2, settle_seconds: float = 1.0) -> int:
        """Delete the given content GUIDs, verifying each is gone.  Never raises.

        Skips falsy GUIDs.  Returns the number of items confirmed deleted.
        """
        deleted = 0
        for guid in guids:
            if not guid:
                continue
            if self._delete_content_verified(guid, retries=retries, settle_seconds=settle_seconds):
                deleted += 1
        return deleted

    def get_content(self, guid: str) -> dict[str, Any]:
        """Return the metadata for the content item identified by *guid*."""
        resp = self._client.get(f"/v1/content/{guid}")
        resp.raise_for_status()
        return resp.json()

    def upload_bundle(self, guid: str, archive: bytes) -> dict[str, Any]:
        """Upload a gzip source bundle *archive* to the content item *guid*."""
        resp = self._client.post(
            f"/v1/content/{guid}/bundles",
            content=archive,
            headers={"Content-Type": "application/gzip"},
        )
        resp.raise_for_status()
        return resp.json()

    def deploy_bundle(self, guid: str, bundle_id: str) -> dict[str, Any]:
        """Trigger a deployment of a previously uploaded bundle for content *guid*."""
        resp = self._client.post(
            f"/v1/content/{guid}/deploy",
            json={"bundle_id": bundle_id},
        )
        resp.raise_for_status()
        return resp.json()

    def get_task(self, task_id: str, *, wait: int = 1) -> dict[str, Any]:
        """Return the current state of the async task identified by *task_id*.

        Connect holds the request open for up to *wait* seconds (server max
        ``_MAX_TASK_WAIT``) until the task has new output or finishes.  The
        request's read timeout is raised above *wait* so the long-poll is not
        mistaken for a hung connection.
        """
        read = self._client.timeout.read
        base = self._client.timeout
        timeout = httpx.Timeout(
            connect=base.connect,
            read=None if read is None else max(read, wait + 10.0),
            write=base.write,
            pool=base.pool,
        )
        resp = self._client.get(
            f"/v1/tasks/{task_id}", params={"first": 0, "wait": wait}, timeout=timeout
        )
        resp.raise_for_status()
        return resp.json()

    def wait_for_task(self, task_id: str, timeout: float | None = None) -> dict[str, Any]:
        """Wait for a task to finish or *timeout* to be reached.

        Relies on Connect's server-side long-poll (``wait`` on ``get_task``), so
        there is no client-side sleep between successful polls.  Transient
        HTTP errors (ReadTimeout, 404/502/503/504) are retried with exponential
        backoff until the deadline.  ``first=0`` always returns the full output,
        so nothing is lost between polls.

        Returns the finished task dict.  If the deadline is reached without the
        task finishing, returns the most recent (unfinished) task dict so that
        callers can inspect the output and report an appropriate failure.
        """
        effective_timeout = scaled(60.0) if timeout is None else timeout
        deadline = time.time() + effective_timeout
        task: dict[str, Any] = {}
        errors = 0
        while time.time() < deadline:
            wait = min(_MAX_TASK_WAIT, max(1, math.ceil(deadline - time.time())))
            try:
                task = self.get_task(task_id, wait=wait)
            except httpx.ReadTimeout:
                time.sleep(_backoff(errors))
                errors += 1
                continue
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in _TRANSIENT_STATUS_CODES:
                    time.sleep(_backoff(errors))
                    errors += 1
                    continue
                raise
            errors = 0
            if task.get("finished"):
                return task

        # Deadline reached — attempt one final fetch for up-to-date logs.
        for attempt in range(3):
            try:
                task = self.get_task(task_id)
                break
            except httpx.ReadTimeout:
                time.sleep(_backoff(attempt))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in _TRANSIENT_STATUS_CODES:
                    time.sleep(_backoff(attempt))
                    continue
                raise

        return task

    def list_vip_content(self) -> list[dict[str, Any]]:
        """Return all content items tagged with the VIP test tag.

        Raises :class:`ProductUnreachableError` if the tag lookup or content
        fetch fails -- an empty result must mean "no tagged content exists",
        never "we couldn't tell".
        """
        try:
            resp = self._client.get("/v1/tags", params={"name": _VIP_CONTENT_TAG})
            resp.raise_for_status()
            tags = resp.json()
            if not tags:
                return []
            tag_id = tags[0]["id"]
            resp = self._client.get(f"/v1/tags/{tag_id}/content")
            resp.raise_for_status()
            # Unlike the paginated list endpoints, this returns a bare array.
            return resp.json()
        except Exception as exc:
            raise ProductUnreachableError(f"could not list VIP-tagged content: {exc}") from exc

    def cleanup_vip_content(self) -> int:
        """Delete all content tagged with the VIP test tag.

        Returns the number of items deleted.  Raises :class:`ProductUnreachableError`
        if the tag lookup fails -- callers must not treat that the same as
        "nothing was tagged".
        """
        guids = [item.get("guid") for item in self.list_vip_content()]
        return self.cleanup_content(guids)

    # -- OAuth integrations -------------------------------------------------

    @staticmethod
    def _raise_with_detail(resp: httpx.Response) -> None:
        """Like ``raise_for_status``, but the error message carries Connect's error text."""
        if resp.is_success:
            return
        try:
            detail = str(resp.json().get("error", ""))
        except ValueError:
            detail = resp.text[:200]
        raise httpx.HTTPStatusError(
            f"{resp.status_code} for {resp.request.method} {resp.request.url.path}: {detail}",
            request=resp.request,
            response=resp,
        )

    def list_oauth_integrations(self) -> list[dict[str, Any]]:
        """Return every OAuth integration visible to the client's API key.

        Raises :class:`httpx.HTTPStatusError` when the server lacks the feature
        (404, or 402 when the license tier does not include it).
        """
        resp = self._client.get("/v1/oauth/integrations")
        self._raise_with_detail(resp)
        return resp.json()

    def create_oauth_integration(
        self, name: str, config: dict[str, Any], *, template: str = "custom", description: str = ""
    ) -> dict[str, Any]:
        """Create an OAuth integration from *template*; needs an administrator key."""
        payload = {"name": name, "description": description, "template": template, "config": config}
        resp = self._client.post("/v1/oauth/integrations", json=payload)
        self._raise_with_detail(resp)
        return resp.json()

    def delete_oauth_integration(self, guid: str) -> None:
        """Delete an OAuth integration; an integration that is already gone is not an error."""
        resp = self._client.delete(f"/v1/oauth/integrations/{guid}")
        if resp.status_code != 404:
            self._raise_with_detail(resp)

    def verify_oauth_integration(self, guid: str) -> dict[str, Any]:
        """Ask Connect to simulate a credential exchange for the integration.

        Returns ``{"status": <HTTP status>, "error": <message or "">}``. No token is
        returned by the server. A 400 means the integration type does not support it.
        """
        resp = self._client.post(f"/v1/oauth/integrations/{guid}/verify")
        error = ""
        if resp.status_code >= 400:
            try:
                error = str(resp.json().get("error", ""))
            except ValueError:
                error = resp.text[:200]
        return {"status": resp.status_code, "error": error}

    def set_content_oauth_integrations(
        self, content_guid: str, integration_guids: list[str]
    ) -> None:
        """Replace the OAuth integrations associated with a content item."""
        body = [{"oauth_integration_guid": guid} for guid in integration_guids]
        resp = self._client.put(
            f"/v1/content/{content_guid}/oauth/integrations/associations", json=body
        )
        self._raise_with_detail(resp)

    def set_content_environment(self, guid: str, variables: dict[str, str]) -> None:
        """Set environment variables on a content item."""
        body = [{"name": name, "value": value} for name, value in variables.items()]
        resp = self._client.patch(f"/v1/content/{guid}/environment", json=body)
        self._raise_with_detail(resp)

    def cleanup_oauth_integrations(self, name_prefix: str, *, older_than_seconds: float) -> int:
        """Delete stale OAuth integrations whose name starts with *name_prefix*.

        Only integrations created more than *older_than_seconds* ago are removed, so a
        run that is still using a younger one is left alone. An integration without a
        parseable ``created_time`` is never deleted. Never raises: this is a best-effort
        sweep for integrations a killed run left behind. Returns the number deleted.
        """
        deleted = 0
        try:
            integrations = self.list_oauth_integrations()
        except httpx.HTTPError:
            return 0
        now = datetime.now(UTC)
        for item in integrations:
            if not str(item.get("name") or "").startswith(name_prefix):
                continue
            try:
                created = datetime.fromisoformat(str(item["created_time"]))
            except (KeyError, ValueError):
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if (now - created).total_seconds() < older_than_seconds:
                continue
            try:
                self.delete_oauth_integration(item["guid"])
                deleted += 1
            except httpx.HTTPError:
                continue
        return deleted

    # -- Variants and schedules ---------------------------------------------
    #
    # Connect's public v1 API can only read schedule history. Creating and
    # removing a schedule goes through the unversioned /__api__/schedules
    # endpoints the dashboard itself uses.

    def list_variants(self, guid: str) -> list[dict[str, Any]]:
        """Return the variants (report outputs) of the content item *guid*."""
        resp = self._client.get(f"/applications/{guid}/variants")
        resp.raise_for_status()
        return resp.json()

    def list_renderings(self, variant_id: int | str) -> list[dict[str, Any]]:
        """Return every stored rendering of a variant, each with an ``id``."""
        resp = self._client.get(f"/variants/{variant_id}/renderings")
        resp.raise_for_status()
        return resp.json()

    def create_schedule(
        self,
        app_id: int | str,
        variant_id: int | str,
        *,
        every_minutes: int = 1,
        start_time: datetime | None = None,
    ) -> dict[str, Any]:
        """Schedule a variant to re-render every *every_minutes* minutes (UTC).

        *start_time* defaults to now; Connect treats a start within the last
        few minutes as due and runs it on its next scheduler pass. *app_id* is
        the numeric content ``id``, not the GUID.
        """
        start = (start_time or datetime.now(UTC)).astimezone(UTC)
        resp = self._client.post(
            "/schedules",
            json={
                "app_id": int(app_id),
                "variant_id": int(variant_id),
                "type": "minute",
                "schedule": json.dumps({"N": every_minutes}),
                "timezone": "UTC",
                "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "activate": True,
                "email": False,
            },
        )
        resp.raise_for_status()
        return resp.json()

    def delete_schedule(self, schedule_id: int | str) -> None:
        """Remove the schedule identified by *schedule_id*."""
        resp = self._client.delete(f"/schedules/{schedule_id}")
        resp.raise_for_status()

    # -- Tags ---------------------------------------------------------------

    def _tag_content(self, guid: str, tag_name: str) -> None:
        """Apply a tag to content for identification / cleanup."""
        # Best-effort: ignore errors so tests don't fail if tagging isn't
        # supported on this version.
        try:
            # Ensure the tag exists.
            resp = self._client.get("/v1/tags", params={"name": tag_name})
            resp.raise_for_status()
            tags = resp.json()
            if tags:
                tag_id = tags[0]["id"]
            else:
                resp = self._client.post("/v1/tags", json={"name": tag_name})
                resp.raise_for_status()
                tag_id = resp.json()["id"]
            self._client.post(f"/v1/content/{guid}/tags", json={"tag_id": tag_id})
        except Exception:  # noqa: BLE001
            pass

    # -- R / Python versions ------------------------------------------------

    def r_versions(self) -> list[str]:
        """Return the R versions installed on the server, or ``[]`` if unavailable."""
        resp = self._client.get("/v1/server_settings/r")
        if resp.status_code == 200:
            installations = resp.json().get("installations", [])
            return [i["version"] for i in installations]
        return []

    def python_versions(self) -> list[str]:
        """Return the Python versions installed on the server, or ``[]`` if unavailable."""
        resp = self._client.get("/v1/server_settings/python")
        if resp.status_code == 200:
            installations = resp.json().get("installations", [])
            return [i["version"] for i in installations]
        return []

    def quarto_versions(self) -> list[str]:
        """Return the Quarto versions installed on the server, or ``[]`` if unavailable."""
        resp = self._client.get("/v1/server_settings/quarto")
        if resp.status_code == 200:
            installations = resp.json().get("installations", [])
            return [i.get("version", i.get("path", "")) for i in installations]
        return []

    # -- Git-backed publishing ----------------------------------------------

    def set_repository(
        self,
        guid: str,
        repo_url: str,
        branch: str = "main",
        directory: str = ".",
    ) -> dict[str, Any]:
        """Link a content item to a git repository via PUT."""
        payload: dict[str, Any] = {
            "repository": repo_url,
            "branch": branch,
            "directory": directory,
            "polling": False,
        }
        resp = self._client.put(f"/v1/content/{guid}/repository", json=payload)
        resp.raise_for_status()
        return resp.json()

    def deploy_from_repository(self, guid: str) -> dict[str, Any]:
        """Trigger a deployment from the linked git repository."""
        resp = self._client.post(f"/v1/content/{guid}/deploy", json={})
        resp.raise_for_status()
        return resp.json()

    # -- Content fetching (authenticated, redirect-safe) -----------------------

    def fetch_content(self, url: str, *, timeout: float = 30.0) -> httpx.Response:
        """Fetch a content URL with API-key auth, following only same-origin redirects.

        This avoids leaking the API key to external domains if Connect
        redirects to a CDN or OAuth provider.  A redirect is followed only
        when ALL of scheme, hostname, and effective port match the client's
        base URL, and the target scheme is http or https.
        """
        origin = urlparse(self.base_url)
        origin_key = (origin.scheme, origin.hostname, _normalized_port(origin.scheme, origin.port))
        max_redirects = 10
        # Carry the Connect API key via its alternate header (so an SPCS ingress
        # can still own ``Authorization``) plus any per-request ingress auth
        # (Authorization: Snowflake Token), applied by *self._auth*. The
        # same-origin redirect guard below ensures these are never sent off-origin.
        rsc = self._client.headers.get("X-RSC-Authorization")
        auth_headers = {"X-RSC-Authorization": rsc} if rsc else {}
        # Route this ad-hoc request through the same proxy the pooled client
        # resolved, and pin trust_env=False so that decision is authoritative —
        # otherwise httpx re-reads the ambient proxy env and would ignore a
        # NO_PROXY bypass (or a disabled [proxy]) that resolved this URL to
        # direct. verify_with_env_ca keeps SSL_CERT_FILE/SSL_CERT_DIR honored
        # despite trust_env=False, matching the pooled client's TLS trust.
        ad_hoc_verify = verify_with_env_ca(self._verify)
        resp = httpx.get(
            url,
            headers=auth_headers,
            auth=self._auth,
            cookies=self._cookies,
            follow_redirects=False,
            timeout=timeout,
            verify=ad_hoc_verify,
            proxy=proxy_for_url(url, self.proxy_map),
            trust_env=False,
        )
        for _ in range(max_redirects):
            if not resp.is_redirect:
                break
            location = resp.headers.get("location", "")
            # Resolve relative Location values (e.g. "/content/{guid}/x.html")
            # against the current response URL before checking the origin.
            absolute_location = urljoin(str(resp.url), location)
            target = urlparse(absolute_location)
            # Reject non-http(s) schemes (e.g. file:, javascript:, ftp:).
            if target.scheme not in ("http", "https"):
                break
            # Only follow redirects to the exact same origin (scheme + host + port).
            target_key = (
                target.scheme,
                target.hostname,
                _normalized_port(target.scheme, target.port),
            )
            if target_key != origin_key:
                break
            resp = httpx.get(
                absolute_location,
                headers=auth_headers,
                auth=self._auth,
                cookies=self._cookies,
                follow_redirects=False,
                timeout=timeout,
                verify=ad_hoc_verify,
                proxy=proxy_for_url(absolute_location, self.proxy_map),
                trust_env=False,
            )
        return resp

    # -- System checks ------------------------------------------------------

    def list_system_checks(self) -> list[dict[str, Any]]:
        """Return a list of system check runs."""
        resp = self._client.get("/v1/system/checks")
        resp.raise_for_status()
        return resp.json()

    def run_system_check(self) -> dict[str, Any]:
        """Trigger a new system check run and return the run object."""
        resp = self._client.post("/v1/system/checks", json={})
        resp.raise_for_status()
        return resp.json()

    def get_system_check(self, check_id: str | int) -> dict[str, Any]:
        """Get the status of a system check run."""
        resp = self._client.get(f"/v1/system/checks/{check_id}")
        resp.raise_for_status()
        return resp.json()

    def get_system_check_results(self, check_id: str | int) -> dict[str, Any]:
        """Return the system check results as structured JSON."""
        resp = self._client.get(f"/v1/system/checks/{check_id}/results")
        resp.raise_for_status()
        return resp.json()

    def wait_for_system_check(
        self, check_id: str | int, timeout: float | None = None
    ) -> dict[str, Any]:
        """Poll a system check run until it completes or timeout is reached.

        There is no long-poll endpoint, so polls are spaced with exponential
        backoff (0.5 s doubling, capped at 5 s) rather than a fixed delay.
        """
        effective_timeout = scaled(300.0) if timeout is None else timeout
        deadline = time.time() + effective_timeout
        last_exception: Exception | None = None
        polls = 0

        while time.time() < deadline:
            try:
                check = self.get_system_check(check_id)
            except httpx.ReadTimeout as exc:
                last_exception = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in _TRANSIENT_STATUS_CODES:
                    raise
                last_exception = exc
            else:
                last_exception = None
                if check.get("status") == "done":
                    return check
            time.sleep(min(_backoff(polls), max(0.0, deadline - time.time())))
            polls += 1

        for attempt in range(3):
            try:
                return self.get_system_check(check_id)
            except httpx.ReadTimeout as exc:
                last_exception = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in _TRANSIENT_STATUS_CODES:
                    raise
                last_exception = exc
            time.sleep(_backoff(attempt, initial=0.25, cap=1.0))

        if last_exception is not None:
            raise last_exception
        return self.get_system_check(check_id)

    # -- Email --------------------------------------------------------------

    def send_test_email(self) -> None:
        """Ask the server to send a test email to the authenticated user.

        Uses ``GET /__api__/server_settings/mail/test`` -- the endpoint behind the
        admin UI's "Send Test Email" button. Connect's OpenAPI marks it internal; VIP
        depends on it deliberately because the admin UI does. It takes no parameters:
        the message goes to the API key owner's address, requires an administrator
        key, and returns an empty 200 on success. A misconfigured mailer (e.g. no
        ``Server.SenderEmail``) comes back as a 4xx/5xx and raises
        ``httpx.HTTPStatusError``.
        """
        resp = self._client.get("/server_settings/mail/test")
        resp.raise_for_status()
